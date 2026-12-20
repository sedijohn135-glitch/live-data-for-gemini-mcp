"""Phase 9: Fair Value Gap detection, opposing FVG lifecycle, and Inversion FVG (IFVG) gate.

- Respects explicit contract boundary mode: 'WICK' vs 'BODY' (conflict C07 — never guessed silently).
- Tracks full lifecycle: FRESH, PARTIALLY_MITIGATED, FULLY_MITIGATED, INVERTED, FAILED_INVERSION, RECLAIMED.
- Monitors M5 and M15 opposing FVGs created during the approach into the real zone (plus pre-existing ones).
- Body-close inversion ONLY (wick penetration NEVER counts).
- Marks gate NOT_APPLICABLE when no qualifying opposing FVG exists.
- Keeps IFVG_CONFIRMATION separate from IFVG_RETEST_ENTRY.
- Flags Type 4 CHoCH Trap when a break stays on the wrong side of an opposing FVG's 50% CE.
"""
from dataclasses import dataclass
from decimal import Decimal

from .decimal_utils import fmt_price, midpoint, to_decimal
from .market_feed import Bar


@dataclass
class FVG:
    fvg_id: str
    tf: str
    side: str          # "BULL" | "BEAR"
    lower: Decimal
    upper: Decimal
    ce: Decimal        # 50% Consequent Encroachment
    created_candle_id: str
    created_at_ms: int
    status: str = "FRESH"  # FRESH | PARTIALLY_MITIGATED | FULLY_MITIGATED | INVERTED | FAILED_INVERSION | RECLAIMED
    opposing_to_setup: bool = False
    approach_created: bool = False
    boundary_mode: str = "WICK"
    inversion_candle_id: str | None = None
    inversion_close: Decimal | None = None
    inversion_ts_ms: int | None = None
    reclaim_ts_ms: int | None = None

    def to_dict(self, digits: int = 2) -> dict:
        return {
            "fvg_id": self.fvg_id,
            "tf": self.tf,
            "side": self.side,
            "lower": fmt_price(self.lower, digits),
            "upper": fmt_price(self.upper, digits),
            "ce": fmt_price(self.ce, digits),
            "created_candle_id": self.created_candle_id,
            "created_at_ms": self.created_at_ms,
            "status": self.status,
            "opposing_to_setup": self.opposing_to_setup,
            "approach_created": self.approach_created,
            "boundary_mode": self.boundary_mode,
            "inversion_candle_id": self.inversion_candle_id,
            "inversion_close": fmt_price(self.inversion_close, digits) if self.inversion_close is not None else None,
            "inversion_ts_ms": self.inversion_ts_ms,
            "reclaim_ts_ms": self.reclaim_ts_ms,
        }


def detect_fvg_at(bars: list[Bar], k: int, boundary_mode: str, min_gap: Decimal = Decimal("0")) -> FVG | None:
    """Detect a 3-candle FVG completed at finalized bar index k (c1=k-2, c2=k-1, c3=k)."""
    if k < 2 or k >= len(bars):
        return None
    a, mid, c = bars[k - 2], bars[k - 1], bars[k]
    if boundary_mode == "WICK":
        a_hi, a_lo = a.high, a.low
        c_hi, c_lo = c.high, c.low
    elif boundary_mode == "BODY":
        a_hi, a_lo = max(a.open, a.close), min(a.open, a.close)
        c_hi, c_lo = max(c.open, c.close), min(c.open, c.close)
    else:
        raise ValueError(f"Unsupported FVG boundary_mode: {boundary_mode!r}")

    if a_hi < c_lo and (c_lo - a_hi) >= min_gap and (c_lo - a_hi) > 0:
        lo, hi = a_hi, c_lo
        return FVG(
            fvg_id=f"{c.tf}:BULL:{mid.open_ms}:{boundary_mode}",
            tf=c.tf, side="BULL", lower=lo, upper=hi, ce=midpoint(lo, hi),
            created_candle_id=c.bar_id, created_at_ms=c.close_ms,
            boundary_mode=boundary_mode,
        )
    if a_lo > c_hi and (a_lo - c_hi) >= min_gap and (a_lo - c_hi) > 0:
        lo, hi = c_hi, a_lo
        return FVG(
            fvg_id=f"{c.tf}:BEAR:{mid.open_ms}:{boundary_mode}",
            tf=c.tf, side="BEAR", lower=lo, upper=hi, ce=midpoint(lo, hi),
            created_candle_id=c.bar_id, created_at_ms=c.close_ms,
            boundary_mode=boundary_mode,
        )
    return None


def update_fvg_lifecycle(fvg: FVG, bars_after: list[Bar]) -> FVG:
    """Advance FVG lifecycle strictly on finalized bars after creation (no forming bars, no wick inversion)."""
    is_bull = fvg.side == "BULL"
    for b in bars_after:
        if b.close_ms <= fvg.created_at_ms:
            continue
        if fvg.status == "INVERTED":
            # A close back strictly inside/beyond the original direction fails the inversion & reclaims
            reclaimed = (b.close > fvg.upper) if is_bull else (b.close < fvg.lower)
            if reclaimed:
                fvg.status = "RECLAIMED"
                fvg.reclaim_ts_ms = b.close_ms
            elif (b.close > fvg.ce) if is_bull else (b.close < fvg.ce):
                fvg.status = "FAILED_INVERSION"
            continue

        # Body-close inversion check FIRST (strictly body close beyond far boundary)
        inverted = (b.close < fvg.lower) if is_bull else (b.close > fvg.upper)
        if inverted:
            fvg.status = "INVERTED"
            fvg.inversion_candle_id = b.bar_id
            fvg.inversion_close = b.close
            fvg.inversion_ts_ms = b.close_ms
            continue

        if fvg.status in ("FAILED_INVERSION", "RECLAIMED"):
            continue

        # Mitigation check (wick or price entering the gap)
        if is_bull:
            if b.low <= fvg.lower:
                fvg.status = "FULLY_MITIGATED"
            elif b.low < fvg.upper and fvg.status == "FRESH":
                fvg.status = "PARTIALLY_MITIGATED"
        else:
            if b.high >= fvg.upper:
                fvg.status = "FULLY_MITIGATED"
            elif b.high > fvg.lower and fvg.status == "FRESH":
                fvg.status = "PARTIALLY_MITIGATED"
    return fvg


def load_existing_opposing_fvgs(contract_fvgs: list[dict], setup_side: str) -> list[FVG]:
    """Load pre-existing opposing FVGs supplied by Gemini in pda_context.existing_opposing_fvgs."""
    opp_side = "BULL" if setup_side.upper() == "SHORT" else "BEAR"
    out: list[FVG] = []
    for idx, item in enumerate(contract_fvgs):
        lo, hi = to_decimal(item["lower"]), to_decimal(item["upper"])
        side = str(item.get("side", opp_side)).upper()
        tf = str(item.get("tf", "M15")).upper()
        created_ms = int(item.get("created_at_ms", 0))
        out.append(FVG(
            fvg_id=str(item.get("fvg_id", f"{tf}:EXISTING:{idx}")),
            tf=tf,
            side=side,
            lower=lo,
            upper=hi,
            ce=midpoint(lo, hi),
            created_candle_id=str(item.get("created_candle_id", f"EXISTING:{idx}")),
            created_at_ms=created_ms,
            status=str(item.get("status", "FRESH")).upper(),
            opposing_to_setup=(side == opp_side),
            approach_created=bool(item.get("approach_created", True)),
            boundary_mode=str(item.get("boundary_mode", "CONTRACT")).upper(),
        ))
    return out


def evaluate_opposing_fvg_gate(
    *,
    setup_side: str,
    bars_by_tf: dict[str, list[Bar]],
    contract: dict,
    approach_start_ms: int,
    approach_end_ms: int | None,
    candidate_mss_close: Decimal | None = None,
) -> dict:
    """Evaluate the mandatory Opposing FVG Inversion Gate (Phase 9).

    Returns status in:
    - NOT_APPLICABLE (no qualifying opposing FVG exists)
    - PASS (every qualifying opposing FVG has confirmed body-close inversion)
    - FAIL / PENDING (qualifying opposing FVG remains un-inverted, or Type 4 trap detected)
    - CONFLICT_UNRESOLVED (boundary_mode missing when dynamic detection is required)
    """
    pda = contract["pda_context"]
    rules = pda["opposing_fvg_rules"]
    inv_rules = pda["ifvg_confirmation_rules"]
    opp_side = "BULL" if setup_side.upper() == "SHORT" else "BEAR"

    boundary_mode = rules.get("boundary_mode")
    if pda["dynamic_opposing_fvg_detection"] and boundary_mode not in ("WICK", "BODY"):
        return {
            "status": "CONFLICT_UNRESOLVED",
            "reason": "C07_FVG_BOUNDARY_BODY_VS_WICK: boundary_mode ('WICK' or 'BODY') must be explicitly set",
            "opposing_fvgs": [],
            "type4_trap_detected": False,
            "inversion_ts_ms": None,
        }

    min_gap = to_decimal(rules["min_gap_size"]) if rules.get("min_gap_size") is not None else Decimal("0")
    monitored_tfs = tuple(rules.get("timeframes") or ("M5", "M15"))
    inversion_tfs = tuple(inv_rules.get("inversion_timeframes") or monitored_tfs)

    # Start with contract-supplied existing opposing FVGs
    tracked: dict[str, FVG] = {}
    for f in load_existing_opposing_fvgs(pda["existing_opposing_fvgs"], setup_side):
        if f.opposing_to_setup:
            tracked[f.fvg_id] = f

    # Dynamically detect fresh opposing FVGs created during the approach into the real zone
    if pda["dynamic_opposing_fvg_detection"] and boundary_mode in ("WICK", "BODY"):
        for tf in monitored_tfs:
            bars = bars_by_tf.get(tf) or []
            for k in range(2, len(bars)):
                fg = detect_fvg_at(bars, k, boundary_mode, min_gap)
                if fg is None or fg.side != opp_side:
                    continue
                if fg.created_at_ms < approach_start_ms:
                    continue
                if approach_end_ms is not None and fg.created_at_ms > approach_end_ms:
                    continue
                fg.opposing_to_setup = True
                fg.approach_created = True
                tracked[fg.fvg_id] = fg

    # Update lifecycle strictly on finalized candles of allowed inversion timeframes
    for fg in tracked.values():
        inv_bars: list[Bar] = []
        for tf in inversion_tfs:
            inv_bars.extend(bars_by_tf.get(tf) or [])
        inv_bars.sort(key=lambda b: b.close_ms)
        update_fvg_lifecycle(fg, inv_bars)

    qualifying = [fg for fg in tracked.values() if fg.opposing_to_setup and fg.approach_created]
    if not qualifying:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "no qualifying opposing FVG created during the approach",
            "opposing_fvgs": [],
            "type4_trap_detected": False,
            "inversion_ts_ms": None,
        }

    # Type 4 CHoCH Trap check: candidate MSS close remains on the wrong side of any opposing FVG's 50% CE
    type4 = False
    if candidate_mss_close is not None:
        for fg in qualifying:
            if fg.status != "INVERTED":
                wrong_side = (candidate_mss_close > fg.ce) if setup_side.upper() == "SHORT" else (candidate_mss_close < fg.ce)
                if wrong_side:
                    type4 = True
                    break

    uninverted = [fg for fg in qualifying if fg.status != "INVERTED"]
    digits = int(contract.get("symbol_spec", {}).get("digits", 2))
    if uninverted:
        statuses = ", ".join(f"{fg.fvg_id}:{fg.status}" for fg in uninverted)
        return {
            "status": "FAIL" if type4 else "PENDING",
            "reason": (
                f"Type 4 CHoCH Trap: break remained on wrong side of opposing FVG CE ({statuses})"
                if type4 else f"opposing FVG awaiting body-close inversion ({statuses})"
            ),
            "opposing_fvgs": [fg.to_dict(digits) for fg in qualifying],
            "type4_trap_detected": type4,
            "inversion_ts_ms": None,
        }

    latest_inv = max(fg.inversion_ts_ms for fg in qualifying if fg.inversion_ts_ms is not None)
    return {
        "status": "PASS",
        "reason": f"{len(qualifying)} opposing FVG(s) inverted by finalized body close",
        "opposing_fvgs": [fg.to_dict(digits) for fg in qualifying],
        "type4_trap_detected": False,
        "inversion_ts_ms": latest_inv,
    }
