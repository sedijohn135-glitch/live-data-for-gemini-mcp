"""MULTISNIPER07 v6.0 (skill/master-v6) live validation, Scenario A/B monitoring, persistent state and Telegram alerts.

Pure, deterministic validation on CLOSED IC Markets Bid candles (start_ms, open, high, low, close, volume), oldest
first. Never executes live or demo orders on MT5 / cTrader. Preserves Master V6 rules:
- Module 00 Time Gate: Durrës (Europe/Tirane) & NY ET (America/New_York); NY Lunch 12:00-13:00 NY ET = ZERO TRADE.
- Format A (Zero Float Entry): Conviction A or B only, Trap Score 7-9/9, SL beyond PDA/trap + spread buffer, RR >= 1:2.
- Format B (NO TRADE): preserves both Scenario A (primary thesis side) and Scenario B (opposite side) simultaneously.
- Anti-false-confirmation engine: forming (*) candles are excluded; pre-touch structure is ignored (Iron Rule 13);
  zone engagement is required first; closed M5 body beyond SL/invalidation cancels the scenario; confirmation requires
  a closed-candle LTF trigger (MSS + displacement, Shadow Delta >= 3x body sweep rejection, CISD, displacement + FVG,
  or wick rejection) plus a live quote anti-chase & RR check.
- Telegram deduplication: deterministic fingerprints in persistent state guarantee zero duplicate notifications across
  ticks, retries and Railway server restarts.
"""
import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import core
import v11

NY = ZoneInfo("America/New_York")
DURRES = ZoneInfo("Europe/Tirane")
MIN, HOUR = 60_000, 3_600_000

# Master V6 Section 3.4 / 3.9 / 3.10 windows in NY ET minutes of the day [from, to).
# Iron Rule 9: 3:00-4:00 PM is Last Hour, NEVER Silver Bullet.
PRIME_ZONES = (
    ("London Open KZ", 120, 300),
    ("London Silver Bullet", 180, 240),
    ("NY Pre-Market", 420, 480),
    ("NY Pre-Open", 480, 570),
    ("RTH Open", 570, 600),
    ("AM Silver Bullet", 600, 660),
    ("PM Session", 810, 960),
    ("PM Silver Bullet", 840, 900),
    ("Last Hour", 900, 960),
)
# Master V6 Section 3.8 Macro windows: +/- 10 minutes around the stated NY ET minute.
MACROS_V6 = (
    ("London Open 02:33", 153),
    ("London Continuation 04:03", 243),
    ("Pre-NY Open 08:00", 480),
    ("Pre-Open 09:00", 540),
    ("NY Open 10:00", 600),
    ("London Close 11:00", 660),
    ("NY Lunch 12:00", 720),
    ("PM Session Start 13:20", 800),
    ("PM Macro 15:00", 900),
    ("Last Hour 15:15", 915),
    ("Last Hour 15:40", 940),
    ("Last Hour 15:50", 950),
    ("Last Hour 16:00", 960),
)

EXPIRY_HOURS = {"W1": 48, "D1": 36, "H4": 24, "H1": 24, "M30": 12, "M15": 12, "M5": 8, "M1": 6}
VALID_TFS = tuple(EXPIRY_HOURS)
VALID_TRIGGERS = ("any_ltf", "mss", "displacement", "sweep_rejection", "wick_rejection", "cisd")
MAX_SENT_IDS = 600
MAX_HISTORY = 120

_INFLIGHT_KEYS: set[str] = set()


# ---------- Module 00: Time Gate ----------

def time_gate(ms: int) -> dict:
    """Master V6 Module 00 clock & gate state in Durrës (CET/CEST) and New York (ET)."""
    d_ny = datetime.fromtimestamp(ms / 1000, NY)
    d_al = datetime.fromtimestamp(ms / 1000, DURRES)
    minute = d_ny.hour * 60 + d_ny.minute
    ny_lunch = 720 <= minute < 780  # 12:00-13:00 NY ET binary NO-TRADE gate (Section 3.7 & Iron Rule 4)
    zones = [name for name, a, b in PRIME_ZONES if a <= minute < b]
    macros = [name for name, c in MACROS_V6 if c - 10 <= minute <= c + 10]
    if ny_lunch:
        session, kz_status = "NY Lunch", "LUNCH NO-TRADE"
    elif zones:
        session, kz_status = zones[0], f"AKTIVE: {', '.join(zones)}"
    elif minute >= 1080 or minute < 120:
        session, kz_status = "Asia / Pre-London", "INAKTIVE"
    else:
        session, kz_status = "Neutral", "INAKTIVE"
    tz_al = d_al.tzname() or "CET"
    return {
        "durres": f"{d_al:%H:%M} {tz_al}",
        "ny_et": f"{d_ny:%H:%M} NY ET",
        "stamp_et": f"{d_ny:%Y-%m-%d %H:%M} ET",
        "session": session,
        "kill_zone": kz_status,
        "kill_zone_active": bool(zones) and not ny_lunch,
        "ny_lunch": ny_lunch,
        "macro": f"AKTIVE: {', '.join(macros)}" if macros else "INAKTIVE",
    }


# ---------- Persistent State Normalization ----------

def ensure_state(root_state: dict) -> dict:
    """Guarantee `root_state['v6']` has a valid, crash-proof structure after startup or reload."""
    raw = root_state.get("v6")
    if not isinstance(raw, dict):
        raw = {}
    watches = raw.get("watches")
    if not isinstance(watches, dict):
        watches = {}
    clean_watches = {}
    for sym, w in watches.items():
        if isinstance(sym, str) and isinstance(w, dict) and isinstance(w.get("scenarios"), dict):
            scs = {k: v for k, v in w["scenarios"].items()
                   if k in ("A", "B") and isinstance(v, dict) and v.get("side") in ("LONG", "SHORT")
                   and isinstance(v.get("tps"), list) and v["tps"]}
            if scs:
                w["scenarios"] = scs
                clean_watches[sym] = w
    sent_ids = raw.get("sent_ids")
    if not isinstance(sent_ids, list):
        sent_ids = []
    sent_ids = [x for x in sent_ids if isinstance(x, str)][-MAX_SENT_IDS:]
    history = raw.get("history")
    if not isinstance(history, list):
        history = []
    history = [x for x in history if isinstance(x, dict)][-MAX_HISTORY:]
    box = {"watches": clean_watches, "sent_ids": sent_ids, "history": history}
    root_state["v6"] = box
    return box


def _round_sig(x: float, digits: int) -> float:
    return round(float(x), digits)


def setup_fingerprint(symbol: str, mode: str, dol: float, scenarios: dict, digits: int) -> str:
    """Deterministic SHA-256 fingerprint so duplicate MCP calls from Gemini never re-trigger or duplicate alerts."""
    norm = {
        "symbol": symbol.upper(),
        "mode": mode,
        "dol": _round_sig(dol, digits) if dol else 0.0,
        "scenarios": {
            slot: {
                "side": sc["side"],
                "zone_low": _round_sig(sc["zone_low"], digits),
                "zone_high": _round_sig(sc["zone_high"], digits),
                "timeframe": sc["timeframe"],
                "trigger": sc["trigger"],
                "entry": _round_sig(sc["entry"], digits),
                "sl": _round_sig(sc["sl"], digits),
                "tps": [_round_sig(t, digits) for t in sc["tps"]],
                "invalidation": _round_sig(sc["invalidation"], digits),
            }
            for slot, sc in sorted(scenarios.items())
        },
    }
    blob = json.dumps(norm, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


# ---------- Master V6 Validation Engine ----------

def _risk_bounds(symbol: str, digits: int, spread: float) -> tuple[float, float]:
    """Instrument SL fiduciary bounds (Section 07.D): protects against micro-stops inside spread & broken inputs."""
    up = symbol.upper()
    tick = 10 ** (-digits)
    floor = max(spread * 2.2 if spread > 0 else 0.0, tick * 5)
    if up.startswith("XAU"):
        # 07.D: min 10 pip ($1.00 on gold); upper cap accommodates M1 Zero Float up to H4 Scenario A/B swings.
        return max(1.0, floor), 60.0
    if up.startswith("BTC"):
        # 07.D: BTCUSD min $50; upper cap accommodates M5 Zero Float ($50-$150) and HTF Scenario A/B zones.
        return max(50.0, floor), 2500.0
    if digits >= 4:
        return max(5 * 10 ** (-(digits - 1)), floor), 0.08
    return floor, float("inf")


def validate_scenario(
    slot: str,
    symbol: str,
    mode: str,
    side: str,
    name: str,
    zone_low: float,
    zone_high: float,
    timeframe: str,
    pda: str,
    trigger: str,
    model: str,
    entry: float,
    sl: float,
    tp1: float,
    tp2: float,
    tp3: float,
    invalidation: float,
    reeval: str,
    bid: float,
    ask: float,
    digits: int,
    now: int,
) -> dict:
    """Validate one Master V6 scenario or Zero Float setup; raises ValueError with exact correction hint on failure."""
    label = f"Scenario {slot}" if mode == "no_trade" else "Zero Float Entry"
    side = side.strip().upper()
    if side not in ("LONG", "SHORT"):
        raise ValueError(f"{label}: side must be LONG or SHORT")
    tf = (timeframe or "M15").strip().upper()
    if tf not in VALID_TFS:
        raise ValueError(f"{label}: timeframe '{timeframe}' invalid; use {', '.join(VALID_TFS)}")
    trig = (trigger or "any_ltf").strip().lower()
    if trig not in VALID_TRIGGERS:
        raise ValueError(f"{label}: trigger '{trigger}' invalid; use {', '.join(VALID_TRIGGERS)}")
    if zone_low <= 0 or zone_high <= 0:
        raise ValueError(f"{label}: zone_low and zone_high must be > 0")
    if zone_low > zone_high:
        raise ValueError(f"{label}: zone_low ({zone_low}) must be <= zone_high ({zone_high})")
    if entry <= 0 or sl <= 0 or tp1 <= 0:
        raise ValueError(f"{label}: entry, sl and tp1 must all be > 0")

    s = 1 if side == "LONG" else -1
    # Master V6 07.A #4 & 07.D & Iron Rule 11: SL must sit strictly BEYOND the PDA / Watch Zone, never inside it.
    if s > 0 and not (sl < zone_low):
        raise ValueError(f"{label}: LONG requires sl ({sl}) strictly below zone_low ({zone_low})")
    if s < 0 and not (sl > zone_high):
        raise ValueError(f"{label}: SHORT requires sl ({sl}) strictly above zone_high ({zone_high})")

    tps = [tp1] + [t for t in (tp2, tp3) if t and t > 0]
    chain = [sl, entry, *tps]
    if not all((b - a) * s > 0 for a, b in zip(chain, chain[1:])):
        order = "sl < entry < tp1 < tp2 < tp3" if s > 0 else "sl > entry > tp1 > tp2 > tp3"
        raise ValueError(f"{label}: {side} requires {order}")

    inv = invalidation if invalidation and invalidation > 0 else sl
    if (entry - inv) * s <= 0:
        raise ValueError(f"{label}: invalidation ({inv}) must lie on the stop side of entry ({entry})")

    spread = max(0.0, (ask - bid) if (bid and ask) else 0.0)
    risk = abs(entry - sl)
    min_risk, max_risk = _risk_bounds(symbol, digits, spread)
    if risk < min_risk - 1e-9:
        raise ValueError(
            f"{label}: SL distance {risk:.{digits}f} is below the minimum {min_risk:.{digits}f} for {symbol} "
            f"(live spread {spread:.{digits}f}; Master V6 07.D)"
        )
    if risk > max_risk + 1e-9:
        raise ValueError(
            f"{label}: SL distance {risk:.{digits}f} exceeds maximum {max_risk:.{digits}f} for {symbol}"
        )

    rr_tp1 = abs(tp1 - entry) / risk
    rr_max = abs(tps[-1] - entry) / risk
    # Master V6 07.D: RR min 1:2 (allows Equilibrium TP1 >= 1:1 per Iron Rule 24 when TP2/DOL >= 1:2).
    if rr_max < 2.0 - 1e-6:
        raise ValueError(f"{label}: projected RR 1:{rr_max:.2f} is below Master V6 minimum 1:2 (07.D)")
    if rr_tp1 < 1.0 - 1e-6:
        raise ValueError(f"{label}: TP1 RR 1:{rr_tp1:.2f} is below 1:1; noise target not allowed")

    if bid and ask:
        if mode == "zero_float":
            if (bid >= tp1) if s > 0 else (bid <= tp1):
                raise ValueError(f"{label}: Bid {bid:.{digits}f} is already beyond TP1 {tp1:.{digits}f}")
            if (bid <= inv) if s > 0 else (ask >= inv):
                raise ValueError(f"{label}: live quote already breached invalidation/SL {inv:.{digits}f}")
        else:
            # Waiting scenario: reject if live price has already invalidated the stop side.
            if (bid <= inv) if s > 0 else (ask >= inv):
                raise ValueError(
                    f"{label}: live price (Bid {bid:.{digits}f} / Ask {ask:.{digits}f}) is already beyond "
                    f"invalidation/SL {inv:.{digits}f}"
                )

    r = lambda x: _round_sig(x, digits)  # noqa: E731
    return {
        "slot": slot,
        "side": side,
        "name": (name or f"{side} {pda or tf}").strip()[:120],
        "zone_low": r(zone_low),
        "zone_high": r(zone_high),
        "timeframe": tf,
        "pda": (pda or "PDA").strip()[:60],
        "trigger": trig,
        "model": (model or "Master V6").strip()[:80],
        "entry": r(entry),
        "sl": r(sl),
        "tps": [r(t) for t in tps],
        "invalidation": r(inv),
        "reeval": (reeval or "").strip()[:160],
        "rr": round(rr_max, 2),
        "rr_tp1": round(rr_tp1, 2),
        "initial_price": r(bid) if bid else r(entry),
        "status": "watching",
        "touch_t": None,
        "sweep_extreme": None,
        "confirmed_t": None,
        "confirmed_bar_t": None,
        "confirmed_price": None,
        "confirmed_sl": None,
        "reason": "",
        "checked_bar": now,
    }


# ---------- Closed-Candle LTF Trigger Validation ----------

def _trigger_tf_for(symbol: str, zone_tf: str) -> str:
    """Crypto uses M5 (M1 tick noise); HTF zones (W1/D1/H4) require closed M5 structure; intraday uses M1/M5."""
    if symbol.upper().startswith(v11.CRYPTO):
        return "M5"
    if zone_tf in ("W1", "D1", "H4"):
        return "M5"
    return "M1"


def _check_bar_trigger(
    kind: str,
    side_sgn: int,
    zone_low: float,
    zone_high: float,
    bars: list,
    touch_idx: int,
    k: int,
    atr10: float,
    tf_name: str,
) -> str | None:
    """Evaluate whether closed candle `bars[k]` (with `k >= touch_idx`) satisfies Master V6 trigger `kind`.
    Returns an Albanian evidence string when strictly satisfied, else None."""
    _, o, hi, lo, c, _ = bars[k]
    rng = hi - lo
    if rng <= 0 or atr10 <= 0:
        return None
    body_sz = abs(c - o)
    dir_ok = (c - o) * side_sgn > 0
    wick = (min(o, c) - lo) if side_sgn > 0 else (hi - max(o, c))
    in_or_past_zone = (c >= zone_low and lo <= zone_high) if side_sgn > 0 else (c <= zone_high and hi >= zone_low)

    def has_sweep_rejection() -> str | None:
        # Master V6 03.A & 6.4 Shadow Delta Rule: Wick >= 3x Body and >= 50% of candle range, closing back inside.
        if not in_or_past_zone or rng < 0.6 * atr10:
            return None
        if wick >= 3.0 * max(body_sz, 0.05 * rng) and wick >= 0.50 * rng:
            mid = (lo + hi) / 2
            if (c - mid) * side_sgn >= 0:
                ratio = wick / max(body_sz, 1e-6) if body_sz > 0 else 9.9
                ext = lo if side_sgn > 0 else hi
                return f"{tf_name} Shadow Delta wick ({min(ratio, 9.9):.1f}× body) te {ext:.2f}"
        return None

    def has_wick_rejection() -> str | None:
        if not in_or_past_zone or rng < 0.6 * atr10:
            return None
        if wick >= 0.45 * rng and (c - o) * side_sgn >= 0:
            ext = lo if side_sgn > 0 else hi
            return f"{tf_name} wick rejection te {ext:.2f} me mbyllje brenda zonës"
        return None

    def has_displacement() -> str | None:
        if not dir_ok or rng < 1.8 * atr10 or body_sz < 0.55 * rng:
            return None
        if (c <= zone_low) if side_sgn > 0 else (c >= zone_high):
            return None
        fvg = v11.gap3(bars[k - 2], bars[k]) if k >= 2 else None
        if (fvg and fvg[0] == side_sgn) or (k >= 1 and rng >= 2.2 * atr10 and ((c > bars[k - 1][2]) if side_sgn > 0 else (c < bars[k - 1][3]))):
            tag = " + FVG" if (fvg and fvg[0] == side_sgn) else ""
            return f"{tf_name} displacement ({rng / atr10:.1f}× ATR{tag})"
        return None

    def has_cisd() -> str | None:
        if k <= 0 or not dir_ok or body_sz < 0.6 * atr10:
            return None
        start_search = max(0, touch_idx - 3)
        opp_indices = [x for x in range(k - 1, start_search - 1, -1) if (bars[x][4] - bars[x][1]) * side_sgn < 0]
        if not opp_indices:
            return None
        # Opening price of the opposite delivery leg into the PDA (Master V6 07.B #19 & 07.C)
        leg_start = opp_indices[0]
        while leg_start > start_search and (bars[leg_start - 1][4] - bars[leg_start - 1][1]) * side_sgn < 0:
            leg_start -= 1
        cisd_open = bars[leg_start][1]
        if (c - cisd_open) * side_sgn > 0 and all((bars[x][4] - cisd_open) * side_sgn <= 0 for x in range(leg_start + 1, k)):
            word = "mbi" if side_sgn > 0 else "nën"
            return f"{tf_name} CISD mbyllje {word} {cisd_open:.2f}"
        return None

    def has_mss() -> str | None:
        # Iron Rule 13: Structure BEFORE collection/touch is a manipulation artifact; require k > touch_idx!
        if k <= touch_idx or not dir_ok:
            return None
        picks = [
            i for i in range(1, k - 1)
            if i >= max(1, touch_idx - 20)
            and (
                (bars[i][2] >= bars[i - 1][2] and bars[i][2] > bars[i + 1][2])
                if side_sgn > 0
                else (bars[i][3] <= bars[i - 1][3] and bars[i][3] < bars[i + 1][3])
            )
        ]
        if not picks:
            return None
        sw_i = picks[-1]
        sw_lvl = bars[sw_i][2] if side_sgn > 0 else bars[sw_i][3]
        if any((bars[x][4] - sw_lvl) * side_sgn > 0 for x in range(sw_i + 1, k)):
            return None  # already broken earlier
        if (c - sw_lvl) * side_sgn <= 0:
            return None
        # Module 05.B: Structure VALID only when supported by displacement (not a slow micro-grind)
        recent_disp = max((bars[x][2] - bars[x][3]) for x in range(max(touch_idx, k - 2), k + 1)) >= 1.5 * atr10
        recent_fvg = any(
            (g := v11.gap3(bars[x - 2], bars[x])) is not None and g[0] == side_sgn
            for x in range(max(2, touch_idx), k + 1)
        )
        if not (recent_disp or recent_fvg):
            return None
        word = "mbi" if side_sgn > 0 else "nën"
        return f"{tf_name} MSS/CHoCH mbyllje {word} {sw_lvl:.2f} + displacement"

    if kind == "sweep_rejection":
        return has_sweep_rejection()
    if kind == "wick_rejection":
        return has_sweep_rejection() or has_wick_rejection()
    if kind == "displacement":
        return has_displacement()
    if kind == "cisd":
        return has_cisd()
    if kind == "mss":
        return has_mss()
    # "any_ltf": high-integrity composite Master V6 confirmation (never confirms a raw touch or slow grind)
    if ev := has_mss():
        return ev
    if ev := has_sweep_rejection():
        return ev
    cisd_ev, disp_ev = has_cisd(), has_displacement()
    if cisd_ev and disp_ev:
        return f"{cisd_ev} · {disp_ev}"
    return None


def evaluate_scenario(
    symbol: str,
    sc: dict,
    m1_bars: list,
    m5_bars: list,
    bid: float,
    ask: float,
    now: int,
    expires: int,
) -> str | None:
    """Advance one watched Scenario (`A` or `B`) on CLOSED candles only.
    Returns None while still watching, or one of: 'confirmed', 'invalidated', 'missed_tp1', 'expired'."""
    if sc.get("status") != "watching":
        return None
    if now >= expires:
        sc["status"] = "expired"
        sc["reason"] = "Skadoi afati kohor i skenarit pa konfirmim"
        return "expired"

    # Exclude any forming (*) candle strictly: closed iff bar_open + period_ms <= now.
    m1 = [b for b in m1_bars if b[0] + MIN <= now]
    m5 = [b for b in m5_bars if b[0] + 5 * MIN <= now]

    s = 1 if sc["side"] == "LONG" else -1
    created = sc["created"]
    inv = sc["invalidation"]

    # 1. Closed M5 body invalidation check FIRST (wicks beyond zone that close back inside are sweeps, not failures).
    for b in m5:
        if b[0] >= created and ((b[4] < inv) if s > 0 else (b[4] > inv)):
            sc["status"] = "invalidated"
            sc["invalidated_t"] = b[0] + 5 * MIN
            word = "nën" if s > 0 else "mbi"
            sc["reason"] = f"M5 u mbyll {word} nivelit invalidues {inv:.2f} ({b[4]:.2f})"
            return "invalidated"

    trig_tf = _trigger_tf_for(symbol, sc["timeframe"])
    series_list = [("M5", m5, 5 * MIN)] if trig_tf == "M5" else [("M5", m5, 5 * MIN), ("M1", m1, MIN)]

    # 2. Zone touch check on closed bars from `created` onward.
    primary_bars = m5 if trig_tf == "M5" else (m1 or m5)
    after_created = [b for b in primary_bars if b[0] >= created]
    if not after_created:
        return None

    touched_bars = [b for b in after_created if (b[3] <= sc["zone_high"] if s > 0 else b[2] >= sc["zone_low"])]
    if not touched_bars:
        return None

    if sc.get("touch_t") is None:
        sc["touch_t"] = touched_bars[0][0]
    touch_t = sc["touch_t"]
    post_touch = [b for b in after_created if b[0] >= touch_t]
    if post_touch:
        ext = min(b[3] for b in post_touch) if s > 0 else max(b[2] for b in post_touch)
        sc["sweep_extreme"] = ext if sc["sweep_extreme"] is None else (min(sc["sweep_extreme"], ext) if s > 0 else max(sc["sweep_extreme"], ext))

    # If after touching the zone (and without an armed displacement/MSS waiting for pullback) price already hit TP1:
    tp1 = sc["tps"][0]
    if not sc.get("armed_evidence") and any(
        b[0] > touch_t and ((b[2] >= tp1) if s > 0 else (b[3] <= tp1)) for b in post_touch[:-1]
    ):
        sc["status"] = "missed_tp1"
        sc["reason"] = f"TP1 {tp1:.2f} u prek para printimit të konfirmimit LTF"
        return "missed_tp1"

    # 3. Module 00 NY Lunch Binary Gate (12:00-13:00 NY ET = ZERO TRADE).
    if time_gate(now)["ny_lunch"]:
        return None

    # 4. Evaluate closed-candle LTF trigger strictly from `touch_t` onward (or use already-armed trigger on pullback).
    evidence = sc.get("armed_evidence")
    bar_open = sc.get("armed_bar_t")
    checked_bar = sc.get("checked_bar", created)
    newest_closed_end = max(
        [m1[-1][0] + MIN if m1 else 0, m5[-1][0] + 5 * MIN if m5 else 0, checked_bar]
    )
    if not evidence:
        for tf_name, bars, period_ms in series_list:
            if len(bars) < 5:
                continue
            t_idx = next((idx for idx, b in enumerate(bars) if b[0] + period_ms > touch_t), None)
            if t_idx is None:
                continue
            # Inspect only newly closed bars (up to the newest 3 closed bars) so stale history never fires late.
            start_k = max(t_idx, len(bars) - 3)
            for k in range(start_k, len(bars)):
                end_ms = bars[k][0] + period_ms
                if end_ms <= checked_bar:
                    continue
                if time_gate(end_ms - 1)["ny_lunch"]:
                    continue
                atr10 = core.atr(bars, 10, k) or (
                    sum(x[2] - x[3] for x in bars[max(0, k - 10):k + 1]) / max(1, min(11, k + 1))
                )
                if ev := _check_bar_trigger(sc["trigger"], s, sc["zone_low"], sc["zone_high"], bars, t_idx, k, atr10, tf_name):
                    evidence, bar_open = ev, bars[k][0]
                    break
            if evidence:
                break

    sc["checked_bar"] = newest_closed_end
    if not evidence:
        return None

    # 5. Live Quote Feasibility & Anti-Chase Gate right before confirming.
    if not (bid and ask):
        sc["armed_evidence"], sc["armed_bar_t"] = evidence, bar_open
        return None
    live_px = ask if s > 0 else bid
    spread = max(0.0, ask - bid)
    sl = sc["sl"]
    if (live_px - sl) * s <= max(spread * 1.5, 1e-9):
        sc["armed_evidence"], sc["armed_bar_t"] = evidence, bar_open
        return None
    if (tp1 - live_px) * s <= 0:
        sc["status"] = "missed_tp1"
        sc["reason"] = f"Çmimi live {live_px:.2f} kaloi TP1 {tp1:.2f}"
        return "missed_tp1"
    live_risk = abs(live_px - sl)
    live_rr = abs(sc["tps"][-1] - live_px) / live_risk
    max_chase = max(0.85 * abs(sc["entry"] - sl), abs(sc["zone_high"] - sc["zone_low"]) + 0.35 * abs(sc["entry"] - sl))
    if live_rr < 1.5 or ((live_px - sc["entry"]) * s > max_chase):
        # Overextended displacement candle: arm trigger & wait for pullback into valid non-chased RR!
        sc["armed_evidence"], sc["armed_bar_t"] = evidence, bar_open
        return None

    sc["status"] = "confirmed"
    sc["confirmed_t"] = now
    sc["confirmed_bar_t"] = bar_open
    sc["confirmed_price"] = round(live_px, 5)
    sc["confirmed_sl"] = sl
    sc["live_rr"] = round(live_rr, 2)
    sc["reason"] = evidence
    return "confirmed"


# ---------- Telegram Formatting & Idempotent Delivery ----------

def _slot_icon(slot: str, mode: str) -> str:
    if mode == "zero_float":
        return "🎯 ZERO FLOAT"
    return "🅰️ SKENARI A" if slot == "A" else "🅱️ SKENARI B"


def format_confirm_message(symbol: str, watch: dict, sc: dict, bid: float, ask: float, now: int, digits: int) -> str:
    """Crisp Albanian Telegram confirmation message for MULTISNIPER07 v6.0 (Zero Float or Scenario A/B)."""
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    tg = time_gate(now)
    mode = watch.get("mode", "no_trade")
    badge = _slot_icon(sc["slot"], mode)
    dir_icon = "📈 LONG" if sc["side"] == "LONG" else "📉 SHORT"
    live_px = sc.get("confirmed_price") or ((ask if sc["side"] == "LONG" else bid) if (bid and ask) else sc["entry"])
    spread = max(0.0, (ask - bid) if (bid and ask) else 0.0)
    tps = " · ".join(f"TP{i}: {f(t)}" for i, t in enumerate(sc["tps"], 1))
    rr = sc.get("live_rr") or sc["rr"]
    other_slot = "B" if sc["slot"] == "A" else "A"
    other = watch.get("scenarios", {}).get(other_slot)
    lines = [
        f"🎯 MULTISNIPER07 v6.0 — {badge} U KONFIRMUA",
        f"⏰ {tg['durres']} = {tg['ny_et']} · {tg['session']}",
        f"Instrumenti: {symbol} · {dir_icon} · Modeli: {sc['model']}",
        f"Zona ({sc['timeframe']} {sc['pda']}): {f(sc['zone_low'])}–{f(sc['zone_high'])}",
        f"Konfirmimi: {sc['reason']}",
        f"🟢 Çmimi live: {f(live_px)} (Entry plan: {f(sc['entry'])} · Spread: {f(spread)})",
        f"🔴 SL: {f(sc['sl'])}",
        f"🎯 {tps} · RR 1:{rr:.2f}",
    ]
    if watch.get("dol"):
        lines.append(f"🧲 DOL Lock: {f(watch['dol'])}")
    if other and other.get("status") == "watching":
        lines.append(f"ℹ️ Skenari {other_slot} ({other['side']}) mbetet i ruajtur në anën tjetër.")
    lines.append("⚠️ Ekzekutim manual vetëm pas kontrollit të spread-it (serveri nuk hap kurrë urdhra në MT5).")
    return "\n".join(lines)


def format_invalid_message(symbol: str, watch: dict, sc: dict, now: int, digits: int) -> str:
    """Crisp Albanian Telegram invalidation notice when a watched Scenario A or B breaks its stop/invalidation."""
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    tg = time_gate(now)
    badge = "🅰️ Skenari A" if sc["slot"] == "A" else "🅱️ Skenari B"
    other_slot = "B" if sc["slot"] == "A" else "A"
    other = watch.get("scenarios", {}).get(other_slot)
    tail = (
        f"Skenari {other_slot} ({other['side']} {f(other['zone_low'])}–{f(other['zone_high'])}) mbetet në monitorim aktiv."
        if other and other.get("status") == "watching"
        else "Asnjë skenar aktiv nuk mbetet për këtë simbol — kërko analizë të re me 'v6'."
    )
    return "\n".join([
        f"⛔ MULTISNIPER07 v6.0 — {badge} U ANULUA ({symbol})",
        f"⏰ {tg['durres']} = {tg['ny_et']}",
        f"Drejtimi: {sc['side']} ({sc['model']}) · Zona {f(sc['zone_low'])}–{f(sc['zone_high'])}",
        f"Arsyeja: {sc['reason']}",
        tail,
    ])


async def send_once(box: dict, event_key: str, text: str, send_fn, save_fn) -> bool:
    """Send a Telegram notification AT MOST ONCE across overlapping ticks, retries, and Railway restarts."""
    if event_key in box["sent_ids"] or event_key in _INFLIGHT_KEYS:
        return False
    _INFLIGHT_KEYS.add(event_key)
    try:
        ok = await send_fn(text)
        if ok:
            if event_key not in box["sent_ids"]:
                box["sent_ids"].append(event_key)
                if len(box["sent_ids"]) > MAX_SENT_IDS:
                    del box["sent_ids"][:-MAX_SENT_IDS]
            save_fn()
        return bool(ok)
    finally:
        _INFLIGHT_KEYS.discard(event_key)


# ---------- Bridge Registration & Watch Step ----------

async def register(
    root_state: dict,
    symbol: str,
    digits: int,
    bid: float,
    ask: float,
    now: int,
    save_fn,
    send_fn,
    *,
    mode: str = "no_trade",
    dol: float = 0.0,
    trap_score: int = 0,
    conviction: str = "",
    gate_failed: str = "",
    scenarios_raw: list[tuple[str, dict]] = (),
) -> str:
    """Register a Master V6 outcome (`no_trade`, `zero_float`, or `clear`) into persistent state."""
    box = ensure_state(root_state)
    sym = symbol.upper()

    if mode == "clear":
        removed = box["watches"].pop(sym, None)
        save_fn()
        return f"{sym}: MULTISNIPER07 v6.0 scenarios cleared." if removed else f"{sym}: no active v6 scenarios."

    if mode not in ("no_trade", "zero_float"):
        raise ValueError("mode must be 'no_trade', 'zero_float' or 'clear'")

    conv = (conviction or "").strip().upper()
    if conv not in ("", "A", "B", "C"):
        raise ValueError("conviction must be A, B, C or empty")

    if mode == "zero_float":
        # Master V6 1.4 #13, 1.7 CHECK 4, 07.E: Conviction C -> ZERO FLOAT DENIED.
        if conv not in ("A", "B"):
            raise ValueError("Zero Float Entry requires conviction A or B (Conviction C is DENIED per Master V6 07.E)")
        if trap_score and trap_score < 7:
            raise ValueError(f"Zero Float Entry requires Trap Score 7-9/9 (got {trap_score}/9; use mode='no_trade')")
        if time_gate(now)["ny_lunch"]:
            raise ValueError("Module 00 NY Lunch Gate (12:00-13:00 NY ET): Zero Float Entry is forbidden during NY Lunch")

    active_inputs = [(slot, d) for slot, d in scenarios_raw if d.get("side", "").strip()]
    if not active_inputs:
        raise ValueError("Provide at least Scenario A (and Scenario B for opposite side in mode='no_trade')")
    if mode == "zero_float" and len(active_inputs) > 1:
        active_inputs = [active_inputs[0]]

    scenarios = {}
    for slot, d in active_inputs:
        sc = validate_scenario(
            slot=slot,
            symbol=sym,
            mode=mode,
            bid=bid,
            ask=ask,
            digits=digits,
            now=now,
            **d,
        )
        sc["created"] = now
        scenarios[slot] = sc

    if mode == "no_trade" and len(scenarios) == 2:
        sides = {scenarios["A"]["side"], scenarios["B"]["side"]}
        if sides != {"LONG", "SHORT"}:
            raise ValueError("Master V6 NO TRADE requires Scenario A and Scenario B to be opposite sides (one LONG, one SHORT)")

    fp = setup_fingerprint(sym, mode, dol, scenarios, digits)
    existing = box["watches"].get(sym)
    if existing and existing.get("fingerprint") == fp:
        # Idempotent call: preserve ongoing progress & never re-send Telegram alerts!
        return status_summary(sym, existing, now)

    # Also check recent history for duplicate `zero_float` retry within 30 minutes.
    if mode == "zero_float" and any(
        h.get("fingerprint") == fp and now - h.get("created", 0) < 30 * MIN for h in box["history"]
    ):
        return f"{sym}: Zero Float Entry ({fp[:8]}) already registered and notified (duplicate skipped)."

    tf_hours = max(EXPIRY_HOURS[sc["timeframe"]] for sc in scenarios.values())
    setup_id = f"v6-{sym}-{fp}"
    watch = {
        "setup_id": setup_id,
        "fingerprint": fp,
        "symbol": sym,
        "digits": digits,
        "mode": mode,
        "created": now,
        "expires": now + tf_hours * HOUR,
        "dol": _round_sig(dol, digits) if dol and dol > 0 else 0.0,
        "trap_score": int(trap_score or 0),
        "conviction": conv,
        "gate_failed": (gate_failed or "").strip()[:160],
        "scenarios": scenarios,
    }

    if mode == "zero_float":
        sc = scenarios["A"]
        s = 1 if sc["side"] == "LONG" else -1
        live_px = ask if s > 0 else bid
        risk = abs(sc["entry"] - sc["sl"])
        live_rr = abs(sc["tps"][-1] - live_px) / max(abs(live_px - sc["sl"]), 1e-9)
        # Immediate HYR TANI only when live price is still within 40% of risk distance from entry and RR >= 1.8.
        if (live_px - sc["entry"]) * s <= 0.40 * risk and live_rr >= 1.8:
            sc["status"] = "confirmed"
            sc["confirmed_t"] = now
            sc["confirmed_price"] = _round_sig(live_px, digits)
            sc["confirmed_sl"] = sc["sl"]
            sc["live_rr"] = round(live_rr, 2)
            sc["reason"] = f"Zero Float CONFIRMED (Conviction {conv}, Trap {trap_score or 7}/9)"
            box["watches"].pop(sym, None)
            box["history"].append({
                "setup_id": setup_id,
                "fingerprint": fp,
                "symbol": sym,
                "mode": "zero_float",
                "slot": "A",
                "side": sc["side"],
                "entry": sc["confirmed_price"],
                "sl": sc["sl"],
                "tps": sc["tps"],
                "created": now,
                "status": "confirmed",
            })
            if len(box["history"]) > MAX_HISTORY:
                del box["history"][:-MAX_HISTORY]
            save_fn()
            key = f"{setup_id}:confirm:A"
            msg = format_confirm_message(sym, watch, sc, bid, ask, now, digits)
            await send_once(box, key, msg, send_fn, save_fn)
            return (
                f"{sym}: ZERO FLOAT CONFIRMED @ {live_px:.{digits}f} (SL {sc['sl']:.{digits}f}, "
                f"RR 1:{live_rr:.2f}) — Telegram notification sent once."
            )
        # Price already moved away during analysis: do NOT chase; watch for a confirmed retest of the PDA!
        sc["reason"] = "Çmimi lëvizi larg entry-t gjatë analizës — pa chase, në pritje të ritestimit të konfirmuar"

    box["watches"][sym] = watch
    save_fn()
    return status_summary(sym, watch, now)


async def step(root_state: dict, now: int, quote_fn, history_fn, send_fn, save_fn) -> None:
    """Check every active MULTISNIPER07 v6.0 watch once on closed candles; persist changes & send deduplicated alerts."""
    box = ensure_state(root_state)
    for sym in list(box["watches"]):
        watch = box["watches"].get(sym)
        if not watch:
            continue
        digits = watch.get("digits", 2)
        if now >= watch.get("expires", 0):
            for sc in watch["scenarios"].values():
                if sc.get("status") == "watching":
                    sc["status"] = "expired"
            box["watches"].pop(sym, None)
            save_fn()
            continue

        _, bid, ask = await quote_fn(sym)
        if not (bid and ask):
            continue
        span_m1 = min(600, max(60, (now - watch["created"]) // MIN + 30))
        span_m5 = min(300, max(60, (now - watch["created"]) // (5 * MIN) + 30))
        m1 = await history_fn(sym, "M1", span_m1, bid, now)
        m5 = await history_fn(sym, "M5", span_m5, bid, now)

        dirty = False
        pending_msgs: list[tuple[str, str]] = []
        for slot in ("A", "B"):
            sc = watch["scenarios"].get(slot)
            if not sc or sc.get("status") != "watching":
                continue
            prev_touch = (sc.get("touch_t"), sc.get("sweep_extreme"), sc.get("checked_bar"))
            outcome = evaluate_scenario(sym, sc, m1, m5, bid, ask, now, watch["expires"])
            if (sc.get("touch_t"), sc.get("sweep_extreme"), sc.get("checked_bar")) != prev_touch or outcome:
                dirty = True
            if outcome == "confirmed":
                box["history"].append({
                    "setup_id": watch["setup_id"],
                    "fingerprint": watch["fingerprint"],
                    "symbol": sym,
                    "mode": watch["mode"],
                    "slot": slot,
                    "side": sc["side"],
                    "entry": sc["confirmed_price"],
                    "sl": sc["sl"],
                    "tps": sc["tps"],
                    "created": now,
                    "status": "confirmed",
                })
                if len(box["history"]) > MAX_HISTORY:
                    del box["history"][:-MAX_HISTORY]
                key = f"{watch['setup_id']}:confirm:{slot}"
                pending_msgs.append((key, format_confirm_message(sym, watch, sc, bid, ask, now, digits)))
            elif outcome == "invalidated":
                key = f"{watch['setup_id']}:invalid:{slot}"
                pending_msgs.append((key, format_invalid_message(sym, watch, sc, now, digits)))

        still_watching = any(sc.get("status") == "watching" for sc in watch["scenarios"].values())
        if not still_watching:
            box["watches"].pop(sym, None)
            dirty = True

        if dirty:
            save_fn()

        for key, text in pending_msgs:
            await send_once(box, key, text, send_fn, save_fn)


def status_summary(symbol: str, watch: dict | None, now: int) -> str:
    """Human- and AI-readable status summary for one symbol (contains zero secrets)."""
    tg = time_gate(now)
    head = f"MULTISNIPER07 v6.0 · {symbol.upper()} · {tg['durres']} ({tg['ny_et']}) · Kill Zone: {tg['kill_zone']}"
    if not watch:
        return f"{head}\nNo active Scenario A/B watch."
    digits = watch.get("digits", 2)
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    exp_et = datetime.fromtimestamp(watch["expires"] / 1000, NY).strftime("%m-%d %H:%M ET")
    lines = [
        head,
        f"Mode: {watch['mode']} · Setup: {watch['fingerprint'][:8]} · Expires: {exp_et}"
        + (f" · DOL: {f(watch['dol'])}" if watch.get("dol") else ""),
    ]
    for slot in ("A", "B"):
        if sc := watch["scenarios"].get(slot):
            tps = "/".join(f(t) for t in sc["tps"])
            touched = "touched" if sc.get("touch_t") else "untouched"
            lines.append(
                f"- Scenario {slot} ({sc['side']} {sc['model']}): {sc['status']} [{touched}] · "
                f"zone {f(sc['zone_low'])}-{f(sc['zone_high'])} ({sc['timeframe']} {sc['pda']}), "
                f"trigger={sc['trigger']}, entry {f(sc['entry'])}, SL {f(sc['sl'])}, TP {tps}, RR 1:{sc['rr']:.2f}"
            )
    return "\n".join(lines)


def full_status_json(root_state: dict, symbol: str, now: int) -> str:
    """Structured JSON status of MULTISNIPER07 v6.0 for `symbol` (or all symbols when empty), with zero secrets."""
    box = ensure_state(root_state)
    tg = time_gate(now)
    sym = symbol.strip().upper() if symbol else ""
    watches = {sym: box["watches"][sym]} if sym and sym in box["watches"] else (
        {} if sym else box["watches"]
    )
    recent = [h for h in box["history"] if not sym or h.get("symbol") == sym][-10:]
    payload = {
        "engine": "MULTISNIPER07 v6.0",
        "live_trading_enabled": False,
        "time": tg,
        "active_watches": watches,
        "recent_confirmations": recent,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
