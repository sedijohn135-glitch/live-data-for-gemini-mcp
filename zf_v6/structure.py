"""Phase 8: Module 05 non-repainting dynamic market structure engine.

Zero repainting. Zero future candles. Zero look-ahead bias.
- Confirmed swing pivot at index `i` is ONLY visible at index `i + k` (never earlier).
- Bid OHLC only.
- Body-close breaks strictly require candle close beyond the swing level (wicks never count).
- Pre-collection breaks are tagged MANIPULATION_ARTIFACT and CANNOT authorize reversal.
- Every confirmed shift preserves full 7-field provenance:
  reference_swing_id, reference_swing_level, reference_timeframe,
  break_candle_id, break_candle_close, displacement_evidence, confirmation_timestamp.
"""
from dataclasses import dataclass
from decimal import Decimal

from .decimal_utils import fmt_price
from .market_feed import Bar


@dataclass(frozen=True)
class SwingPivot:
    swing_id: str
    tf: str
    kind: str  # "HIGH" | "LOW"
    level: Decimal
    candle_index: int
    candle_open_ms: int
    confirmed_at_index: int
    confirmed_at_ms: int


@dataclass(frozen=True)
class StructureBreak:
    break_type: str  # "BOS" | "MSS" | "CHOCH" | "CISD"
    direction: str   # "BULLISH" | "BEARISH"
    reference_swing_id: str
    reference_swing_level: Decimal
    reference_timeframe: str
    break_candle_id: str
    break_candle_close: Decimal
    displacement_evidence: dict | None
    confirmation_timestamp: int
    post_collection: bool
    validity: str    # "VALID" | "INVALID" | "MANIPULATION_ARTIFACT"

    def to_dict(self, digits: int = 2) -> dict:
        return {
            "break_type": self.break_type,
            "direction": self.direction,
            "reference_swing_id": self.reference_swing_id,
            "reference_swing_level": fmt_price(self.reference_swing_level, digits),
            "reference_timeframe": self.reference_timeframe,
            "break_candle_id": self.break_candle_id,
            "break_candle_close": fmt_price(self.break_candle_close, digits),
            "displacement_evidence": self.displacement_evidence,
            "confirmation_timestamp": self.confirmation_timestamp,
            "post_collection": self.post_collection,
            "validity": self.validity,
        }


def compute_atr(bars: list[Bar], end_idx: int, period: int) -> Decimal | None:
    """Mean True Range strictly over bars[end_idx - period : end_idx] (no look-ahead)."""
    if period <= 0 or end_idx < period:
        return None
    total = Decimal("0")
    for i in range(end_idx - period, end_idx):
        b = bars[i]
        hi, lo = b.high, b.low
        if i > 0:
            pc = bars[i - 1].close
            hi = max(hi, pc)
            lo = min(lo, pc)
        total += hi - lo
    return total / Decimal(period)


def check_displacement_candle(bars: list[Bar], idx: int, direction: str, disp_def: dict) -> dict | None:
    """Evaluate candle `idx` strictly against explicit contract displacement parameters.

    Returns evidence dict if qualified, None if not. Never invents unapproved defaults:
    caller must verify required keys exist before relying on result.
    """
    if idx < 0 or idx >= len(bars):
        return None
    atr_period = int(disp_def["atr_period"])
    min_atr_mult = Decimal(str(disp_def["min_atr_multiple"]))
    min_body_ratio = Decimal(str(disp_def["min_body_ratio"]))
    atr_val = compute_atr(bars, idx, atr_period)
    if atr_val is None or atr_val <= 0:
        return None
    b = bars[idx]
    if b.range <= 0:
        return None
    want_bull = direction.upper() in ("BULLISH", "LONG", "BUY")
    if want_bull and not b.is_bullish:
        return None
    if not want_bull and not b.is_bearish:
        return None
    body_ratio = b.body / b.range
    atr_mult = b.range / atr_val
    if atr_mult >= min_atr_mult and body_ratio >= min_body_ratio:
        return {
            "candle_id": b.bar_id,
            "tf": b.tf,
            "direction": "BULLISH" if want_bull else "BEARISH",
            "atr_period": atr_period,
            "atr_value": str(atr_val),
            "range_over_atr": str(atr_mult.quantize(Decimal("0.01"))),
            "body_ratio": str(body_ratio.quantize(Decimal("0.01"))),
            "close_ms": b.close_ms,
        }
    return None


def confirmed_swings(bars: list[Bar], k: int = 2) -> list[SwingPivot]:
    """Non-repainting fractal swings. Pivot at index i is confirmed strictly at i + k (all bars closed)."""
    if k < 1 or len(bars) < 2 * k + 1:
        return []
    out: list[SwingPivot] = []
    for i in range(k, len(bars) - k):
        conf = i + k
        left = bars[i - k:i]
        right = bars[i + 1:i + k + 1]
        b = bars[i]
        if all(x.high < b.high for x in left) and all(x.high <= b.high for x in right):
            out.append(SwingPivot(
                swing_id=f"{b.tf}:{b.open_ms}:H",
                tf=b.tf,
                kind="HIGH",
                level=b.high,
                candle_index=i,
                candle_open_ms=b.open_ms,
                confirmed_at_index=conf,
                confirmed_at_ms=bars[conf].close_ms,
            ))
        if all(x.low > b.low for x in left) and all(x.low >= b.low for x in right):
            out.append(SwingPivot(
                swing_id=f"{b.tf}:{b.open_ms}:L",
                tf=b.tf,
                kind="LOW",
                level=b.low,
                candle_index=i,
                candle_open_ms=b.open_ms,
                confirmed_at_index=conf,
                confirmed_at_ms=bars[conf].close_ms,
            ))
    return out


def find_approach_swing(
    bars: list[Bar],
    side: str,
    zone_low: Decimal,
    zone_high: Decimal,
    k: int = 2,
    since_ms: int = 0,
    before_ms: int | None = None,
) -> SwingPivot | None:
    """Identify the relevant approach swing before/at entry into the institutional real zone:
    - SHORT: relevant swing LOW of the bullish approach into the zone
    - LONG: relevant swing HIGH of the bearish approach into the zone
    Uses strictly confirmed non-repainting pivots visible at the time.
    """
    pivots = confirmed_swings(bars, k)
    want_kind = "LOW" if side.upper() == "SHORT" else "HIGH"
    eligible = [
        p for p in pivots
        if p.kind == want_kind
        and p.candle_open_ms >= since_ms
        and (before_ms is None or p.confirmed_at_ms <= before_ms)
    ]
    if not eligible:
        return None
    # Prefer the most recent confirmed swing during the approach leg prior to/at zone interaction
    if side.upper() == "SHORT":
        below_zone = [p for p in eligible if p.level <= zone_high]
        return below_zone[-1] if below_zone else eligible[-1]
    above_zone = [p for p in eligible if p.level >= zone_low]
    return above_zone[-1] if above_zone else eligible[-1]


def find_protected_swing(
    bars: list[Bar],
    side: str,
    k: int = 2,
    since_ms: int = 0,
    before_ms: int | None = None,
) -> SwingPivot | None:
    """C06 PROTECTED_SWING: the reference swing for the post-sweep MSS is the most recent
    confirmed non-repainting pivot on the protective side of the setup:
    - LONG  -> most recent still-protected swing HIGH (no closed body above it)
    - SHORT -> most recent still-protected swing LOW  (no closed body below it)
    Only pivots formed at/after `since_ms` and confirmed at/before `before_ms` (the sweep
    close) qualify. A pivot stops being protected once a candle closes beyond its level
    between confirmation and `before_ms`; an older still-protected pivot is then used.
    Returns None when no protected swing exists (the caller fails closed: no implicit k=2).
    """
    if k < 1:
        return None
    want_kind = "HIGH" if side.upper() == "LONG" else "LOW"
    pivots = [
        p for p in confirmed_swings(bars, k)
        if p.kind == want_kind
        and p.candle_open_ms >= since_ms
        and (before_ms is None or p.confirmed_at_ms <= before_ms)
    ]
    # Eligibility is judged strictly on closed bars up to `before_ms`: bars after the sweep close
    # or still-forming bars can never decide whether a pivot is protected yet.
    closed = [b for b in bars if b.closed and (before_ms is None or b.close_ms <= before_ms)]
    for p in sorted(pivots, key=lambda x: (x.confirmed_at_ms, x.candle_open_ms, x.candle_index), reverse=True):
        broken = False
        for b in closed:
            if b.close_ms <= p.confirmed_at_ms:
                continue
            if (p.kind == "HIGH" and b.close > p.level) or (p.kind == "LOW" and b.close < p.level):
                broken = True
                break
        if not broken:
            return p
    return None


def detect_cisd(
    bars: list[Bar],
    side: str,
    after_ms: int,
    *,
    disp_def: dict | None = None,
    require_displacement: bool = False,
) -> StructureBreak | None:
    """Change in State of Delivery (CISD): closed body breaks the open of the opposing candle run
    immediately preceding a directional move after `after_ms`.
    When `require_displacement=True` (Phase 5C Model #19), the breaking candle OR prior directional
    impulse candle must satisfy `check_displacement_candle(..., disp_def)`!
    """
    want_bull = side.upper() == "LONG"
    want_dir = "BULLISH" if want_bull else "BEARISH"
    last_opp_open: Decimal | None = None
    last_opp_bar: Bar | None = None
    in_run = False
    for j, b in enumerate(bars):
        is_opp = b.is_bearish if want_bull else b.is_bullish
        if is_opp:
            if not in_run:
                last_opp_open = b.open
                last_opp_bar = b
                in_run = True
            continue
        in_run = False
        if b.close_ms <= after_ms or last_opp_open is None or last_opp_bar is None:
            continue
        broke = b.close > last_opp_open if want_bull else b.close < last_opp_open
        if broke:
            disp_ev = None
            if disp_def:
                disp_ev = check_displacement_candle(bars, j, want_dir, disp_def)
                if disp_ev is None and j > 0:
                    disp_ev = check_displacement_candle(bars, j - 1, want_dir, disp_def)
            if require_displacement and disp_ev is None:
                continue
            return StructureBreak(
                break_type="CISD",
                direction=want_dir,
                reference_swing_id=f"CISD:{last_opp_bar.bar_id}",
                reference_swing_level=last_opp_open,
                reference_timeframe=b.tf,
                break_candle_id=b.bar_id,
                break_candle_close=b.close,
                displacement_evidence=disp_ev,
                confirmation_timestamp=b.close_ms,
                post_collection=True,
                validity="VALID",
            )
    return None


def detect_structure_events(
    bars: list[Bar],
    *,
    k: int = 2,
    setup_side: str,
    collection_ts_ms: int | None = None,
    disp_def: dict | None = None,
    explicit_reference_level: Decimal | None = None,
    explicit_reference_id: str | None = None,
    require_displacement: bool = True,
    lure_bar_ids: set[str] | None = None,
) -> dict:
    """Scan finalized bars strictly chronologically with zero repainting.

    Returns:
        swings: list[SwingPivot]
        protected_high: SwingPivot | None
        protected_low: SwingPivot | None
        events: list[StructureBreak]
        valid_mss: list[StructureBreak]  (strictly post-collection, body-close, not lure/artifact)
    """
    pivots = confirmed_swings(bars, k)
    by_conf: dict[int, list[SwingPivot]] = {}
    for p in pivots:
        by_conf.setdefault(p.confirmed_at_index, []).append(p)

    lure_ids = lure_bar_ids or set()
    want_bull = setup_side.upper() == "LONG"
    last_high: SwingPivot | None = None
    last_low: SwingPivot | None = None
    used_swings: set[str] = set()
    trend: str | None = None  # "BULLISH" | "BEARISH"
    protected_high: SwingPivot | None = None
    protected_low: SwingPivot | None = None
    events: list[StructureBreak] = []

    for j, b in enumerate(bars):
        # Strictly reveal ONLY pivots confirmed on or before bar j (no look-ahead!)
        for p in by_conf.get(j, ()):
            if p.kind == "HIGH":
                last_high = p
            else:
                last_low = p

        # Check explicit reference swing override if provided by contract
        candidates: list[tuple[str, str, Decimal, str]] = []
        if explicit_reference_level is not None and explicit_reference_id is not None:
            if explicit_reference_id not in used_swings:
                candidates.append((
                    explicit_reference_id,
                    "BULLISH" if want_bull else "BEARISH",
                    explicit_reference_level,
                    b.tf,
                ))
        else:
            if last_high is not None and last_high.swing_id not in used_swings:
                candidates.append((last_high.swing_id, "BULLISH", last_high.level, last_high.tf))
            if last_low is not None and last_low.swing_id not in used_swings:
                candidates.append((last_low.swing_id, "BEARISH", last_low.level, last_low.tf))

        for ref_id, direction, level, ref_tf in candidates:
            is_bull = direction == "BULLISH"
            # Strict body-close enforcement: wicks NEVER trigger close-based breaks
            closed_beyond = b.close > level if is_bull else b.close < level
            if not closed_beyond:
                continue
            used_swings.add(ref_id)
            disp_ev = None
            if disp_def and b.bar_id not in lure_ids:
                disp_ev = check_displacement_candle(bars, j, direction, disp_def)
            if disp_ev is None and j > 0 and disp_def:
                prev_b = bars[j - 1]
                if prev_b.bar_id not in lure_ids:
                    disp_ev = check_displacement_candle(bars, j - 1, direction, disp_def)

            post_col = collection_ts_ms is not None and b.close_ms > collection_ts_ms
            is_explicit_ref = (explicit_reference_id is not None and ref_id == explicit_reference_id)
            if is_explicit_ref and post_col and ((want_bull and is_bull) or (not want_bull and not is_bull)):
                btype = "MSS" if (disp_ev is not None or not require_displacement) else "CHOCH"
            elif trend is None:
                btype = "BOS"
            elif trend != direction:
                btype = "MSS" if (disp_ev is not None or not require_displacement) else "CHOCH"
            else:
                btype = "BOS"

            if not post_col:
                validity = "MANIPULATION_ARTIFACT"
            elif require_displacement and disp_ev is None:
                validity = "INVALID"
            elif (want_bull and is_bull) or (not want_bull and not is_bull):
                validity = "VALID"
            else:
                validity = "INVALID"

            if is_bull:
                if last_low is not None and disp_ev is not None:
                    protected_low = last_low
            else:
                if last_high is not None and disp_ev is not None:
                    protected_high = last_high

            trend = direction
            events.append(StructureBreak(
                break_type=btype,
                direction=direction,
                reference_swing_id=ref_id,
                reference_swing_level=level,
                reference_timeframe=ref_tf,
                break_candle_id=b.bar_id,
                break_candle_close=b.close,
                displacement_evidence=disp_ev,
                confirmation_timestamp=b.close_ms,
                post_collection=post_col,
                validity=validity,
            ))

    want_dir = "BULLISH" if want_bull else "BEARISH"
    valid_mss = [
        e for e in events
        if e.break_type in ("MSS", "CHOCH")
        and e.direction == want_dir
        and e.post_collection
        and e.validity == "VALID"
        and (not require_displacement or e.displacement_evidence is not None)
    ]
    return {
        "swings": pivots,
        "protected_high": protected_high,
        "protected_low": protected_low,
        "events": events,
        "valid_mss": valid_mss,
        "trend": trend,
    }
