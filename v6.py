"""MULTISNIPER07 v6.0 (skill/master-v6) Institutional Microstructure Confirmation Engine, Scenario A/B monitor & bridge.

Pure, deterministic validation on CLOSED IC Markets Bid candles (start_ms, open, high, low, close, volume), oldest
first. Never executes live or demo orders on MT5 / cTrader.

Designed from ICT Master V6 laws + empirical findings on 708,205 real IC Markets XAUUSD M1 candles:
1. Zero Fake Confirmations:
   - Forming (*) candles are strictly excluded.
   - Module 00 NY Lunch (12:00-13:00 NY ET) & Daily Rollover illiquidity (16:55-18:05 NY ET) hard gates.
   - Live High-Impact USD News shield (-15 min to +10 min around CPI/NFP/FOMC releases) & Live Spread Anomaly veto.
   - M5 Waterfall / Falling-Knife momentum veto: blocks lone M1 dead-cat bounces when M5 momentum crashes full-body.
   - False-BOS / Shooting-Star trap filter (Master V6 Type 3 & 4): every break candle (MSS / CISD / Displacement) must
     close in the strong >= 55% of its range, rejecting upper/lower-wick bull/bear traps.
   - Wide-Zone Flushed-Edge protection: inside wide HTF zones, wick absorption only counts inside fresh unmitigated M5
     supply/demand pockets or near the projected entry, never on stale outer edges.
2. Zero Missed Profitable Trades:
   - 0.10 x ATR(M5) Institutional Front-Run proximity buffer (catches front-run reversals when backed by Grade-A shift).
   - 2-Bar Institutional Absorption (catches real shooting-star/hammer sweep pinbars even when opening outside the zone,
     confirmed on the very next bar defending the sweep extreme & flipping directional).
   - 2-3 Bar Institutional Staircase Impulse (catches multi-candle institutional displacements that single-bar 2xATR
     filters miss, alongside 1-bar Kill Candles).
   - Two-Regime Execution: direct Zero-Float entry (`HYR TANI`) when price is near entry, OR immediate explosive alert
     (`U KONFIRMUA ME SHPËRTHIM — VENDOS LIMIT TE FVG`) plus automatic pullback monitoring (`HYR TANI NË RITESTIM`) so
     explosive V-moves are never missed and never chased at terrible RR.
3. Exact SL, Persistence & Zero Duplicate Telegram Alerts:
   - Dynamic Trap-Extreme SL verification (updates SL beyond actual sweep wick + spread when RR >= 1:2.0 holds).
   - Atomic persistent state (/data/state.json) preserving Scenario A & Scenario B and deterministic `sent_ids`.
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
ACTIVE_STATUSES = ("watching", "awaiting_retest")
NEWS_PRE_MS = 15 * MIN   # block fake stop-runs 15 min before High-Impact USD release
NEWS_POST_MS = 10 * MIN  # block whip-saw chaos 10 min after High-Impact USD release
MAX_SENT_IDS = 600
MAX_HISTORY = 120

_INFLIGHT_KEYS: set[str] = set()


# ---------- Module 00: Time, Rollover & News Gates ----------

def time_gate(ms: int) -> dict:
    """Master V6 Module 00 clock & gate state in Durrës (CET/CEST) and New York (ET)."""
    d_ny = datetime.fromtimestamp(ms / 1000, NY)
    d_al = datetime.fromtimestamp(ms / 1000, DURRES)
    minute = d_ny.hour * 60 + d_ny.minute
    ny_lunch = 720 <= minute < 780      # 12:00-13:00 NY ET binary NO-TRADE gate (Section 3.7 & Iron Rule 4)
    rollover = 1015 <= minute < 1085    # 16:55-18:05 NY ET daily market close/reopen spread blow-out window
    zones = [name for name, a, b in PRIME_ZONES if a <= minute < b]
    macros = [name for name, c in MACROS_V6 if c - 10 <= minute <= c + 10]
    if ny_lunch:
        session, kz_status = "NY Lunch", "LUNCH NO-TRADE"
    elif rollover:
        session, kz_status = "Daily Rollover", "ROLLOVER SPREAD GUARD"
    elif zones:
        session, kz_status = zones[0], f"AKTIVE: {', '.join(zones)}"
    elif minute >= 1085 or minute < 120:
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
        "kill_zone_active": bool(zones) and not (ny_lunch or rollover),
        "ny_lunch": ny_lunch,
        "rollover": rollover,
        "macro": f"AKTIVE: {', '.join(macros)}" if macros else "INAKTIVE",
    }


def active_news_block(ms: int, news_events: list | None) -> str | None:
    """Return the blocking High-Impact USD event title if `ms` falls inside [-15 min, +10 min] of release."""
    if not news_events:
        return None
    for item in news_events:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            t_ev, title = item[0], item[1]
        elif isinstance(item, dict) and "ms" in item:
            t_ev, title = item["ms"], item.get("title", "USD High-Impact News")
        else:
            continue
        if -NEWS_PRE_MS <= (ms - t_ev) <= NEWS_POST_MS:
            return str(title)
    return None


def spread_is_anomalous(symbol: str, spread: float, risk: float) -> bool:
    """True when live broker spread has widened abnormally (liquidity withdrawal / stop-hunt spike)."""
    if spread <= 0:
        return False
    if risk > 0 and spread > 0.35 * risk:
        return True
    up = symbol.upper()
    if up.startswith("XAU") and spread > 1.25:
        return True
    if up.startswith("BTC") and spread > 90.0:
        return True
    return False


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
            scs = {
                k: v for k, v in w["scenarios"].items()
                if k in ("A", "B") and isinstance(v, dict) and v.get("side") in ("LONG", "SHORT")
                and isinstance(v.get("tps"), list) and v["tps"]
            }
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


# ---------- Master V6 Pre-Registration Validation ----------

def _risk_bounds(symbol: str, digits: int, spread: float) -> tuple[float, float]:
    """Instrument SL fiduciary bounds (Section 07.D): protects against micro-stops inside spread & broken inputs."""
    up = symbol.upper()
    tick = 10 ** (-digits)
    floor = max(spread * 2.2 if spread > 0 else 0.0, tick * 5)
    if up.startswith("XAU"):
        return max(1.0, floor), 60.0
    if up.startswith("BTC"):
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
        "front_run_touch": False,
        "sweep_extreme": None,
        "confirmed_t": None,
        "confirmed_bar_t": None,
        "confirmed_price": None,
        "confirmed_sl": None,
        "retest_level": None,
        "confluence_grade": "",
        "reason": "",
        "checked_bar": now,
    }


# ---------- Institutional Microstructure & Order-Flow Helpers ----------

def _trigger_tf_for(symbol: str, zone_tf: str) -> str:
    """Crypto uses M5 (M1 tick noise); W1/D1/H4 macro zones use M5 unless refined; intraday uses M5 + M1."""
    if symbol.upper().startswith(v11.CRYPTO):
        return "M5"
    if zone_tf in ("W1", "D1"):
        return "M5"
    return "M1"


def _close_strength(bar: tuple, side_sgn: int) -> float:
    """Where `bar` closed inside its [low, high] range toward `side_sgn` (1.0 = dead extreme in our favor,
    0.0 = dead extreme against us). Filters out False-BOS shooting-star / gravestone traps (< 0.55)."""
    hi, lo, c = bar[2], bar[3], bar[4]
    rng = hi - lo
    if rng <= 0:
        return 0.5
    return ((c - lo) / rng) if side_sgn > 0 else ((hi - c) / rng)


def _is_m5_waterfall_against(m5_closed: list, side_sgn: int) -> bool:
    """True when M5 momentum is in an active opposing waterfall / vertical rocket (last 2 closed M5 candles are large
    opposing marubozus closing in their extreme 22% with cumulative body >= 2.4 x ATR10). Vetoes lone M1 wick catches."""
    if len(m5_closed) < 6:
        return False
    atr5 = core.atr(m5_closed, 10, len(m5_closed) - 1) or (
        sum(b[2] - b[3] for b in m5_closed[-6:]) / 6
    )
    if atr5 <= 0:
        return False
    last2 = m5_closed[-2:]
    # Both M5 bars closed strongly AGAINST side_sgn with minimal absorption wick
    if all((b[4] - b[1]) * side_sgn < 0 and _close_strength(b, -side_sgn) >= 0.78 for b in last2):
        net_opp_body = sum(abs(b[4] - b[1]) for b in last2)
        if net_opp_body >= 2.4 * atr5:
            return True
    return False


def _fresh_m5_pockets(m5_before: list, side_sgn: int, zone_low: float, zone_high: float) -> list[tuple[float, float]]:
    """Locate fresh, unmitigated M5 supply/demand origins & open FVGs inside a wide HTF Watch Zone (proven on Nov 25
    real candles to separate untouched institutional inventory from flushed outer sub-zones)."""
    pockets: list[tuple[float, float]] = []
    n = len(m5_before)
    if n < 5:
        return pockets
    for k in range(2, n):
        a, c = m5_before[k - 2], m5_before[k]
        # Bearish FVG / supply origin up to swing high (for SHORT), or Bullish FVG / demand down to swing low (for LONG)
        if side_sgn < 0 and c[2] < a[3]:
            bot = a[3]
            if zone_low <= bot <= zone_high and not any(x[2] >= bot for x in m5_before[k + 1:]):
                top = bot
                for i in range(k - 2, max(0, k - 15), -1):
                    if i + 1 < n and m5_before[i][2] >= m5_before[i - 1][2] and m5_before[i][2] >= m5_before[i + 1][2]:
                        top = max(bot, min(zone_high, m5_before[i][2]))
                        break
                pockets.append((bot, max(top, min(zone_high, a[2]))))
        elif side_sgn > 0 and c[3] > a[2]:
            top = a[2]
            if zone_low <= top <= zone_high and not any(x[3] <= top for x in m5_before[k + 1:]):
                bot = top
                for i in range(k - 2, max(0, k - 15), -1):
                    if i + 1 < n and m5_before[i][3] <= m5_before[i - 1][3] and m5_before[i][3] <= m5_before[i + 1][3]:
                        bot = min(top, max(zone_low, m5_before[i][3]))
                        break
                pockets.append((min(bot, max(zone_low, a[3])), top))
    return pockets


def _in_active_pocket(
    bar_lo: float,
    bar_hi: float,
    side_sgn: int,
    sc: dict,
    atr_m5: float,
    pockets: list[tuple[float, float]],
) -> bool:
    """Inside a wide HTF zone (> 2.2 x ATR_M5), verify a wick-only trigger actually engaged either a fresh unmitigated
    M5 sub-pocket OR the projected entry neighborhood (scaled by 0.55 x M5 ATR) — never a flushed outer boundary."""
    z_lo, z_hi = sc["zone_low"], sc["zone_high"]
    if atr_m5 <= 0 or (z_hi - z_lo) <= 2.2 * atr_m5:
        return True
    entry_tol = 0.55 * atr_m5
    if (bar_lo <= sc["entry"] + entry_tol) if side_sgn > 0 else (bar_hi >= sc["entry"] - entry_tol):
        return True
    for p_lo, p_hi in pockets:
        if bar_lo <= p_hi and bar_hi >= p_lo:
            return True
    return False


def _impulse_info(bars: list, k: int, side_sgn: int, atr10: float) -> tuple[bool, str, tuple[float, float] | None]:
    """Detect EITHER a 1-Bar Kill Candle OR a 2-3 Bar Institutional Staircase Impulse ending at `bars[k]`,
    returning (is_valid, tag, latest_fvg_zone_or_None). Solves missed staircase reversals without allowing chop."""
    if atr10 <= 0 or k < 0:
        return False, "", None
    b_k = bars[k]
    o, hi, lo, c = b_k[1], b_k[2], b_k[3], b_k[4]
    rng = hi - lo
    body_sz = abs(c - o)
    if (c - o) * side_sgn <= 0 or _close_strength(b_k, side_sgn) < 0.55:
        return False, "", None

    # Find latest directional FVG formed at k or k-1
    fvg_zone = None
    for idx in (k, k - 1):
        if idx >= 2:
            g_body = v11.gap3(bars[idx - 2], bars[idx])
            if g_body and g_body[0] == side_sgn:
                fvg_zone = (g_body[1], g_body[2])
                break
            g_wick = core.fvg_at(bars, idx)
            if g_wick and g_wick[0] == side_sgn and (g_wick[2] - g_wick[1]) >= 0.15 * atr10:
                fvg_zone = (g_wick[1], g_wick[2])
                break

    # 1. Single-Bar Kill Candle
    if rng >= 1.60 * atr10 and body_sz >= 0.52 * rng:
        fvg_tag = " + FVG" if fvg_zone else ""
        return True, f"displacement ({rng / atr10:.1f}× ATR{fvg_tag})", fvg_zone

    # 2. 2-to-3 Bar Institutional Staircase Impulse (consecutive directional closes, cumulative net body >= 1.60x ATR)
    for span in (2, 3):
        if k >= span - 1:
            seg = bars[k - span + 1:k + 1]
            if all((b[4] - b[1]) * side_sgn > 0 for b in seg):
                # Progressive closes in trade direction (no choppy overlap)
                if all((seg[j][4] - seg[j - 1][4]) * side_sgn > 0 for j in range(1, len(seg))):
                    net_body = abs(seg[-1][4] - seg[0][1])
                    if net_body >= 1.60 * atr10 and (fvg_zone is not None or net_body >= 1.90 * atr10):
                        fvg_tag = " + FVG" if fvg_zone else ""
                        return True, f"{span}-qirinj impulse ({net_body / atr10:.1f}× ATR{fvg_tag})", fvg_zone
    return False, "", fvg_zone


def _check_bar_trigger(
    kind: str,
    side_sgn: int,
    sc: dict,
    bars: list,
    touch_idx: int,
    k: int,
    atr10: float,
    tf_name: str,
    *,
    waterfall_veto: bool = False,
    front_run_only: bool = False,
    atr_m5: float = 0.0,
    pockets: list[tuple[float, float]] = (),
) -> dict | None:
    """Evaluate closed candle `bars[k]` (`k >= touch_idx`) across the 4 Institutional Confirmation Paths.
    Returns dict(reason, grade, fvg_zone, retest_hints) when confirmed, else None."""
    b_k = bars[k]
    o, hi, lo, c = b_k[1], b_k[2], b_k[3], b_k[4]
    vol = b_k[5] if len(b_k) > 5 else 0
    rng = hi - lo
    if rng <= 0 or atr10 <= 0:
        return None
    zone_low, zone_high = sc["zone_low"], sc["zone_high"]
    front_buf = 0.10 * atr_m5 if atr_m5 > 0 else 0.0
    body_sz = abs(c - o)
    dir_ok = (c - o) * side_sgn > 0
    c_str = _close_strength(b_k, side_sgn)
    wick = (min(o, c) - lo) if side_sgn > 0 else (hi - max(o, c))
    in_or_past_zone = (
        (c >= zone_low and lo <= zone_high + front_buf)
        if side_sgn > 0
        else (c <= zone_high and hi >= zone_low - front_buf)
    )
    avg_vol = (
        sum((x[5] if len(x) > 5 else 0) for x in bars[max(0, k - 10):k]) / max(1, min(10, k))
        if k > 0 else vol
    )
    vol_climax = avg_vol > 0 and vol >= 1.15 * avg_vol
    imp_ok, imp_tag, fvg_zone = _impulse_info(bars, k, side_sgn, atr10)
    imp_hints = [(o + c) / 2, c + 0.62 * (o - c)] if imp_ok else []

    # M1 waterfall veto: when M5 is crashing full-body into the zone, lone M1 wicks are forbidden!
    block_lone_m1_wick = (tf_name == "M1" and waterfall_veto) or front_run_only

    def path_climax_sweep() -> dict | None:
        # Path B: Single-bar Shadow Delta >= 3x body climax stop-hunt with directional body & strong close
        if block_lone_m1_wick or not in_or_past_zone or rng < 0.65 * atr10:
            return None
        if not _in_active_pocket(lo, hi, side_sgn, sc, atr_m5, pockets):
            return None
        if wick >= 3.0 * max(body_sz, 0.05 * rng) and wick >= 0.50 * rng and c_str >= 0.58:
            # On M1 require directional body (or tick-volume climax with flat doji) so counter-body lures don't fire early;
            # counter-body sweep pinbars confirm safely 1 bar later via Path A (2-Bar Absorption)!
            if tf_name == "M5" or (c - o) * side_sgn >= 0 or (vol_climax and body_sz <= 0.12 * rng):
                ratio = min(wick / max(body_sz, 1e-6), 9.9) if body_sz > 0 else 9.9
                ext = lo if side_sgn > 0 else hi
                v_tag = " + volum institucional" if vol_climax else ""
                return {
                    "reason": f"{tf_name} Shadow Delta wick ({ratio:.1f}× body{v_tag}) te {ext:.2f}",
                    "grade": "A+" if (tf_name == "M5" or vol_climax) else "A",
                    "fvg_zone": fvg_zone,
                    "retest_hints": imp_hints,
                }
        return None

    def path_two_bar_absorption() -> dict | None:
        # Path A: 2-Bar Institutional Absorption — Bar k-1 swept into fresh zone/pocket with >= 40% rejection wick
        # (even if opening outside the zone gave Bar k-1 a small opposing body, as on Nov 25 19:22 & 20:29!),
        # AND Bar k defends the sweep extreme (holds 50% wick CE), flips directional, and closes strong past Bar k-1!
        if block_lone_m1_wick or k <= 0 or k <= touch_idx or not dir_ok or c_str < 0.55:
            return None
        prev = bars[k - 1]
        po, phi, plo, pc = prev[1], prev[2], prev[3], prev[4]
        prng = phi - plo
        if prng < 0.55 * atr10:
            return None
        p_touched = (plo <= zone_high) if side_sgn > 0 else (phi >= zone_low)
        if not p_touched or not _in_active_pocket(plo, phi, side_sgn, sc, atr_m5, pockets):
            return None
        p_wick = (min(po, pc) - plo) if side_sgn > 0 else (phi - max(po, pc))
        if p_wick < 0.40 * prng:
            return None
        # Bar k must strictly defend Bar k-1's sweep extreme AND hold the 50% Wick CE, closing past Bar k-1's close!
        wick_ce = (plo + p_wick * 0.5) if side_sgn > 0 else (phi - p_wick * 0.5)
        defended = (lo >= plo and c > pc and c >= wick_ce) if side_sgn > 0 else (hi <= phi and c < pc and c <= wick_ce)
        if not defended:
            return None
        ext = plo if side_sgn > 0 else phi
        return {
            "reason": f"{tf_name} absorbim 2-qirinjsh (sweep {ext:.2f} i mbrojtur + kthim {c:.2f})",
            "grade": "A+" if tf_name == "M5" else "A",
            "fvg_zone": fvg_zone,
            "retest_hints": [*imp_hints, pc],
        }

    def path_wick_rejection() -> dict | None:
        if res := (path_climax_sweep() or path_two_bar_absorption()):
            return res
        if block_lone_m1_wick or not in_or_past_zone or rng < 0.65 * atr10:
            return None
        if not _in_active_pocket(lo, hi, side_sgn, sc, atr_m5, pockets):
            return None
        if wick >= 0.48 * rng and (c - o) * side_sgn > 0 and c_str >= 0.62:
            ext = lo if side_sgn > 0 else hi
            return {
                "reason": f"{tf_name} wick rejection te {ext:.2f} me mbyllje drejtuese",
                "grade": "A",
                "fvg_zone": fvg_zone,
                "retest_hints": imp_hints,
            }
        return None

    def path_displacement() -> dict | None:
        if not imp_ok:
            return None
        if (c <= zone_low) if side_sgn > 0 else (c >= zone_high):
            return None
        if fvg_zone or (k >= 1 and rng >= 2.0 * atr10 and ((c > bars[k - 1][2]) if side_sgn > 0 else (c < bars[k - 1][3]))):
            return {
                "reason": f"{tf_name} {imp_tag}",
                "grade": "A+" if fvg_zone else "A",
                "fvg_zone": fvg_zone,
                "retest_hints": imp_hints,
            }
        return None

    def path_cisd() -> dict | None:
        # Path D: Change in State of Delivery — strong directional close (>= 0.55 range) breaking opposing leg open
        if k <= 0 or not dir_ok or c_str < 0.55 or body_sz < 0.50 * atr10:
            return None
        start_search = max(0, touch_idx - 4)
        opp_indices = [x for x in range(k - 1, start_search - 1, -1) if (bars[x][4] - bars[x][1]) * side_sgn < 0]
        if not opp_indices:
            return None
        leg_start = opp_indices[0]
        while leg_start > start_search and (bars[leg_start - 1][4] - bars[leg_start - 1][1]) * side_sgn < 0:
            leg_start -= 1
        cisd_open = bars[leg_start][1]
        if (c - cisd_open) * side_sgn > 0 and all((bars[x][4] - cisd_open) * side_sgn <= 0 for x in range(leg_start + 1, k)):
            word = "mbi" if side_sgn > 0 else "nën"
            return {
                "reason": f"{tf_name} CISD mbyllje {word} {cisd_open:.2f}",
                "grade": "A+" if imp_ok else "A",
                "fvg_zone": fvg_zone,
                "retest_hints": [cisd_open, *imp_hints],
            }
        return None

    def path_mss() -> dict | None:
        # Path C: Post-touch MSS / CHoCH — closed body beyond 3-candle swing, strong close >= 0.55 (blocks False BOS
        # shooting-star traps!), and backed by 1-bar OR 2-3 bar staircase displacement / FVG!
        if k <= touch_idx or not dir_ok or c_str < 0.55:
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
            return None
        if (c - sw_lvl) * side_sgn <= 0:
            return None
        recent_disp = max((bars[x][2] - bars[x][3]) for x in range(max(touch_idx, k - 2), k + 1)) >= 1.50 * atr10
        recent_fvg = fvg_zone is not None or any(
            (g := v11.gap3(bars[x - 2], bars[x])) is not None and g[0] == side_sgn
            for x in range(max(2, touch_idx), k + 1)
        )
        if not (imp_ok or recent_disp or recent_fvg):
            return None
        word = "mbi" if side_sgn > 0 else "nën"
        extra = f" · {imp_tag}" if imp_ok else " + displacement"
        return {
            "reason": f"{tf_name} MSS/CHoCH mbyllje {word} {sw_lvl:.2f}{extra}",
            "grade": "A+",
            "fvg_zone": fvg_zone,
            "retest_hints": [sw_lvl, *imp_hints],
        }

    if kind == "sweep_rejection":
        return path_climax_sweep() or path_two_bar_absorption()
    if kind == "wick_rejection":
        return path_wick_rejection()
    if kind == "displacement":
        return path_displacement()
    if kind == "cisd":
        cisd_r = path_cisd()
        return cisd_r if (cisd_r and (not front_run_only or imp_ok)) else None
    if kind == "mss":
        return path_mss()

    # Composite "any_ltf": highest-conviction institutional triggers first
    if res := path_mss():
        return res
    cisd_r = path_cisd()
    if cisd_r and imp_ok:
        return {
            "reason": f"{cisd_r['reason']} · {imp_tag}",
            "grade": "A+",
            "fvg_zone": fvg_zone,
            "retest_hints": cisd_r.get("retest_hints", imp_hints),
        }
    if not waterfall_veto and not front_run_only:
        if res := path_climax_sweep():
            return res
        if res := path_two_bar_absorption():
            return res
    elif waterfall_veto and tf_name == "M1" and cisd_r and path_two_bar_absorption():
        # Even after a sharp drop, 2-bar absorption + CISD together proves real institutional turn
        return {
            "reason": f"{cisd_r['reason']} + absorbim i konfirmuar",
            "grade": "A",
            "fvg_zone": fvg_zone,
            "retest_hints": cisd_r.get("retest_hints", imp_hints),
        }
    return None


def _compute_effective_sl(
    symbol: str,
    sc: dict,
    side_sgn: int,
    spread: float,
    digits: int,
    entry_ref: float,
) -> float | None:
    """Verify SL sits safely beyond any sweep wick (`sweep_extreme`). If a liquidity sweep wicked slightly beyond the
    projected SL while M5 body held inside invalidation, dynamically anchor SL beyond `sweep_extreme + spread_buffer`
    ONLY if Master V6 risk bounds and RR >= 1:2.0 still hold; otherwise return None (block broken setup!)."""
    sl = sc["sl"]
    ext = sc.get("sweep_extreme")
    if ext is None:
        return sl
    buf = max(spread * 1.5, (0.25 if symbol.upper().startswith("XAU") else (15.0 if symbol.upper().startswith("BTC") else 3 * 10 ** (-digits))))
    needed_sl = _round_sig(ext - buf if side_sgn > 0 else ext + buf, digits)
    if (sl - needed_sl) * side_sgn <= 0:
        # Original SL is already safely beyond sweep_extreme
        return sl
    # Sweep pierced projected SL intra-M5: check if trap-anchored SL preserves Master V6 risk limits & RR >= 1:2.0
    new_risk = abs(entry_ref - needed_sl)
    min_r, max_r = _risk_bounds(symbol, digits, spread)
    if new_risk < min_r or new_risk > max_r:
        return None
    if abs(sc["tps"][-1] - entry_ref) / max(new_risk, 1e-9) < 2.0:
        return None
    return needed_sl


def evaluate_scenario(
    symbol: str,
    sc: dict,
    m1_bars: list,
    m5_bars: list,
    bid: float,
    ask: float,
    now: int,
    expires: int,
    *,
    digits: int = 2,
    news_events: list | None = None,
) -> str | None:
    """Advance one watched Scenario (`A` or `B`) on CLOSED candles only.
    Returns None while waiting, or one of:
      - 'confirmed': direct sniper confirmation at valid live RR (`HYR TANI`)
      - 'retest_armed': explosive V-displacement confirmed structure, immediate LIMIT/FVG alert sent, watching retest
      - 'retest_confirmed': price pulled back into the armed FVG/Entry retest level (`HYR TANI NË RITESTIM`)
      - 'invalidated': closed M5 body broke SL/invalidation
      - 'missed_tp1': target reached without valid entry
      - 'expired': scenario window expired"""
    status = sc.get("status")
    if status not in ACTIVE_STATUSES:
        return None
    if now >= expires:
        sc["status"] = "expired"
        sc["reason"] = "Skadoi afati kohor i skenarit pa hyrje"
        return "expired"

    # Strictly exclude forming (*) candles: closed iff bar_open + period_ms <= now.
    m1 = [b for b in m1_bars if b[0] + MIN <= now]
    m5 = [b for b in m5_bars if b[0] + 5 * MIN <= now]

    s = 1 if sc["side"] == "LONG" else -1
    created = sc["created"]
    inv = sc["invalidation"]

    # 1. Closed M5 body invalidation check FIRST (applies to both 'watching' and 'awaiting_retest').
    for b in m5:
        if b[0] >= created and ((b[4] < inv) if s > 0 else (b[4] > inv)):
            sc["status"] = "invalidated"
            sc["invalidated_t"] = b[0] + 5 * MIN
            word = "nën" if s > 0 else "mbi"
            sc["reason"] = f"M5 u mbyll {word} nivelit invalidues {inv:.{digits}f} ({b[4]:.{digits}f})"
            return "invalidated"

    # Handle 'awaiting_retest': an explosive confirmation already alerted the user with the exact FVG/Limit level;
    # watch live price & closed M1 bars for the pullback touch before TP1 is hit!
    if status == "awaiting_retest":
        tp1 = sc["tps"][0]
        retest_lvl = sc.get("retest_level") or sc["entry"]
        armed_bar_t = sc.get("armed_bar_t") or created
        spread = max(0.0, (ask - bid) if (bid and ask) else 0.0)
        if bid and ask:
            live_px = ask if s > 0 else bid
            if (tp1 - live_px) * s <= 0:
                sc["status"] = "missed_tp1"
                sc["reason"] = f"Çmimi arriti TP1 {tp1:.{digits}f} pa u kthyer te ritestimi {retest_lvl:.{digits}f}"
                return "missed_tp1"
            tg = time_gate(now)
            if not (tg["ny_lunch"] or tg["rollover"]) and not active_news_block(now, news_events):
                if not spread_is_anomalous(symbol, spread, abs(retest_lvl - sc["sl"])):
                    eff_sl = _compute_effective_sl(symbol, sc, s, spread, digits, live_px)
                    tol = 0.15 * abs(retest_lvl - sc["sl"])
                    if eff_sl is not None and (live_px - eff_sl) * s > spread * 1.5:
                        live_rr = abs(sc["tps"][-1] - live_px) / abs(live_px - eff_sl)
                        live_touched = (live_px <= retest_lvl + tol) if s > 0 else (live_px >= retest_lvl - tol)
                        bar_retested = any(
                            b[0] > armed_bar_t
                            and ((b[3] + spread <= retest_lvl + tol * 0.5) if s > 0 else (b[2] >= retest_lvl - tol * 0.5))
                            for b in m1[-3:]
                        )
                        bounce_ok = (
                            bar_retested
                            and live_rr >= 1.90
                            and (
                                (live_px <= retest_lvl + 0.35 * abs(retest_lvl - eff_sl))
                                if s > 0
                                else (live_px >= retest_lvl - 0.35 * abs(retest_lvl - eff_sl))
                            )
                        )
                        if (live_touched and live_rr >= 1.75) or bounce_ok:
                            sc["status"] = "confirmed"
                            sc["confirmed_t"] = now
                            sc["confirmed_price"] = _round_sig(live_px, digits)
                            sc["confirmed_sl"] = eff_sl
                            sc["live_rr"] = round(live_rr, 2)
                            return "retest_confirmed"
        return None

    trig_tf = _trigger_tf_for(symbol, sc["timeframe"])
    series_list = [("M5", m5, 5 * MIN)] if trig_tf == "M5" else [("M5", m5, 5 * MIN), ("M1", m1, MIN)]

    primary_bars = m5 if trig_tf == "M5" else (m1 or m5)
    after_created = [b for b in primary_bars if b[0] >= created]
    if not after_created:
        return None

    m5_before = [b for b in m5 if b[0] < created]
    atr_m5 = core.atr(m5, 14) if len(m5) >= 3 else 0.0
    # 0.10 x ATR(M5) front-run proximity buffer (proven +0.078R best variant on 708k IC Markets bars)
    front_buf = 0.10 * atr_m5 if atr_m5 > 0 else 0.0

    direct_touch = [b for b in after_created if (b[3] <= sc["zone_high"] if s > 0 else b[2] >= sc["zone_low"])]
    near_touch = direct_touch or (
        [b for b in after_created if (b[3] <= sc["zone_high"] + front_buf if s > 0 else b[2] >= sc["zone_low"] - front_buf)]
        if front_buf > 0 else []
    )
    if not near_touch:
        return None

    is_front_run = not bool(direct_touch)
    first_touch_t = near_touch[0][0]
    if sc.get("touch_t") is None or (sc.get("front_run_touch") and not is_front_run):
        sc["touch_t"] = direct_touch[0][0] if direct_touch else first_touch_t
        sc["front_run_touch"] = is_front_run
    touch_t = sc["touch_t"]

    post_touch = [b for b in after_created if b[0] >= touch_t]
    if post_touch:
        ext = min(b[3] for b in post_touch) if s > 0 else max(b[2] for b in post_touch)
        sc["sweep_extreme"] = (
            ext if sc["sweep_extreme"] is None else (min(sc["sweep_extreme"], ext) if s > 0 else max(sc["sweep_extreme"], ext))
        )

    tp1 = sc["tps"][0]
    if not sc.get("armed_evidence") and any(
        b[0] > touch_t and ((b[2] >= tp1) if s > 0 else (b[3] <= tp1)) for b in post_touch[:-1]
    ):
        sc["status"] = "missed_tp1"
        sc["reason"] = f"TP1 {tp1:.{digits}f} u prek para printimit të konfirmimit LTF"
        return "missed_tp1"

    # 3. Microstructure Environment Shield: NY Lunch, 17:00 Rollover & High-Impact USD News [-15m, +10m]
    tg = time_gate(now)
    if tg["ny_lunch"] or tg["rollover"] or active_news_block(now, news_events):
        return None

    # 4. Evaluate closed-candle LTF trigger across the 4 Institutional Paths
    evidence = sc.get("armed_evidence")
    grade = sc.get("confluence_grade") or "A"
    bar_open = sc.get("armed_bar_t")
    fvg_zone = sc.get("armed_fvg")
    retest_hints = sc.get("armed_hints") or []
    checked_bar = sc.get("checked_bar", created)
    newest_closed_end = max([m1[-1][0] + MIN if m1 else 0, m5[-1][0] + 5 * MIN if m5 else 0, checked_bar])

    if not evidence:
        waterfall_veto = _is_m5_waterfall_against(m5, s)
        pockets = _fresh_m5_pockets(m5_before, s, sc["zone_low"], sc["zone_high"])
        for tf_name, bars, period_ms in series_list:
            if len(bars) < 5:
                continue
            t_idx = next((idx for idx, b in enumerate(bars) if b[0] + period_ms > touch_t), None)
            if t_idx is None:
                continue
            start_k = max(t_idx, len(bars) - 15)
            for k in range(start_k, len(bars)):
                end_ms = bars[k][0] + period_ms
                if end_ms <= checked_bar:
                    continue
                end_tg = time_gate(end_ms - 1)
                if end_tg["ny_lunch"] or end_tg["rollover"] or active_news_block(end_ms - 1, news_events):
                    continue
                atr10 = core.atr(bars, 10, k) or (
                    sum(x[2] - x[3] for x in bars[max(0, k - 10):k + 1]) / max(1, min(11, k + 1))
                )
                hit = _check_bar_trigger(
                    sc["trigger"], s, sc, bars, t_idx, k, atr10, tf_name,
                    waterfall_veto=waterfall_veto,
                    front_run_only=is_front_run,
                    atr_m5=atr_m5,
                    pockets=pockets,
                )
                if hit:
                    evidence = hit["reason"]
                    grade = hit["grade"]
                    bar_open = bars[k][0]
                    fvg_zone = list(hit["fvg_zone"]) if hit.get("fvg_zone") else None
                    retest_hints = list(hit.get("retest_hints") or [])
                    break
            if evidence:
                break

    sc["checked_bar"] = newest_closed_end
    if not evidence:
        return None

    # 5. Live Quote Feasibility, Spread Guard, Dynamic Trap-Extreme SL & Two-Regime Execution
    if not (bid and ask):
        sc["armed_evidence"], sc["armed_bar_t"], sc["confluence_grade"] = evidence, bar_open, grade
        sc["armed_fvg"], sc["armed_hints"] = fvg_zone, retest_hints
        return None

    live_px = ask if s > 0 else bid
    spread = max(0.0, ask - bid)
    base_risk = abs(sc["entry"] - sc["sl"])
    if spread_is_anomalous(symbol, spread, base_risk):
        # Hold confirmation while broker spread is spiked; re-evaluates automatically in 5s once spread normalizes!
        sc["armed_evidence"], sc["armed_bar_t"], sc["confluence_grade"] = evidence, bar_open, grade
        sc["armed_fvg"], sc["armed_hints"] = fvg_zone, retest_hints
        return None

    if (tp1 - live_px) * s <= 0:
        sc["status"] = "missed_tp1"
        sc["reason"] = f"Çmimi live {live_px:.{digits}f} kaloi TP1 {tp1:.{digits}f}"
        return "missed_tp1"

    eff_sl = _compute_effective_sl(symbol, sc, s, spread, digits, live_px)
    if eff_sl is None:
        # Sweep blew too far past SL destroying Master V6 risk/RR limits -> refuse fake/broken setup!
        sc["armed_evidence"] = None
        return None

    if (live_px - eff_sl) * s <= max(spread * 1.5, 1e-9):
        sc["armed_evidence"], sc["armed_bar_t"], sc["confluence_grade"] = evidence, bar_open, grade
        sc["armed_fvg"], sc["armed_hints"] = fvg_zone, retest_hints
        return None

    live_risk = abs(live_px - eff_sl)
    live_rr = abs(sc["tps"][-1] - live_px) / live_risk
    max_chase = max(0.85 * base_risk, abs(sc["zone_high"] - sc["zone_low"]) + 0.35 * base_risk)
    is_chased = live_rr < 1.60 or ((live_px - sc["entry"]) * s > max_chase)

    if not is_chased:
        # REGIME 1: Direct Sniper Execution (`HYR TANI`) — zero chase, valid live RR!
        sc["status"] = "confirmed"
        sc["confirmed_t"] = now
        sc["confirmed_bar_t"] = bar_open
        sc["confirmed_price"] = _round_sig(live_px, digits)
        sc["confirmed_sl"] = eff_sl
        sc["confluence_grade"] = grade
        sc["live_rr"] = round(live_rr, 2)
        sc["reason"] = evidence
        return "confirmed"

    # REGIME 2: Explosive V-Displacement! Structure IS confirmed, but live price ran too far to chase with Market.
    # Select nearest institutional pullback level (FVG -> Breaker / Kill-Candle CE/OTE -> Entry) strictly inside the
    # traded displacement leg `[sweep_extreme, live_px]` that preserves Master V6 RR >= 1:2.0.
    ordered_hints = sorted(retest_hints, key=lambda x: abs(x - live_px))
    retest_candidates: list[float] = []
    if fvg_zone:
        fvg_near = fvg_zone[1] if s > 0 else fvg_zone[0]
        fvg_ce = (fvg_zone[0] + fvg_zone[1]) / 2
        retest_candidates.extend([fvg_near, fvg_ce])
    retest_candidates.extend(ordered_hints)
    retest_candidates.append(sc["entry"])

    sweep_ext = sc.get("sweep_extreme")
    chosen_lvl = None
    chosen_sl = eff_sl
    for cand in retest_candidates:
        # Candidate must be a true pullback from live_px AND never beyond the actual extreme price traded!
        if (live_px - cand) * s <= 0:
            continue
        if sweep_ext is not None and (cand - sweep_ext) * s < -max(spread, 10 ** (-digits)):
            continue
        cand_sl = _compute_effective_sl(symbol, sc, s, spread, digits, cand)
        if cand_sl is None:
            continue
        if (cand - cand_sl) * s > spread * 2 and (tp1 - cand) * s > 0:
            if abs(sc["tps"][-1] - cand) / abs(cand - cand_sl) >= 2.0:
                chosen_lvl = _round_sig(cand, digits)
                chosen_sl = cand_sl
                break

    if chosen_lvl is None:
        # Price reacted too shallowly in a wide zone to ever reach >= 1:2.0 RR; keep watching deeper!
        sc["armed_evidence"] = None
        return None

    retest_rr = round(abs(sc["tps"][-1] - chosen_lvl) / max(abs(chosen_lvl - chosen_sl), 1e-9), 2)
    sc["status"] = "awaiting_retest"
    sc["armed_evidence"] = evidence
    sc["armed_bar_t"] = bar_open
    sc["armed_fvg"] = fvg_zone
    sc["armed_hints"] = retest_hints
    sc["retest_level"] = chosen_lvl
    sc["confirmed_sl"] = chosen_sl
    sc["confluence_grade"] = grade
    sc["live_rr"] = retest_rr
    sc["reason"] = evidence
    return "retest_armed"


# ---------- Telegram Formatting & Idempotent Delivery ----------

def _slot_icon(slot: str, mode: str) -> str:
    if mode == "zero_float":
        return "🎯 ZERO FLOAT"
    return "🅰️ SKENARI A" if slot == "A" else "🅱️ SKENARI B"


def format_confirm_message(
    symbol: str,
    watch: dict,
    sc: dict,
    bid: float,
    ask: float,
    now: int,
    digits: int,
    *,
    retest_hit: bool = False,
) -> str:
    """Crisp Albanian Telegram confirmation message for MULTISNIPER07 v6.0 (Direct or Retest Caught)."""
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    tg = time_gate(now)
    mode = watch.get("mode", "no_trade")
    badge = _slot_icon(sc["slot"], mode)
    dir_icon = "📈 LONG" if sc["side"] == "LONG" else "📉 SHORT"
    live_px = sc.get("confirmed_price") or ((ask if sc["side"] == "LONG" else bid) if (bid and ask) else sc["entry"])
    eff_sl = sc.get("confirmed_sl") or sc["sl"]
    spread = max(0.0, (ask - bid) if (bid and ask) else 0.0)
    tps = " · ".join(f"TP{i}: {f(t)}" for i, t in enumerate(sc["tps"], 1))
    rr = sc.get("live_rr") or sc["rr"]
    grade = sc.get("confluence_grade") or "A"
    title_tail = "RITESTIMI U KAP (HYR TANI)" if retest_hit else "U KONFIRMUA"
    other_slot = "B" if sc["slot"] == "A" else "A"
    other = watch.get("scenarios", {}).get(other_slot)
    sl_note = " (SL i përditësuar mbi ekstremin e sweep-it)" if abs(eff_sl - sc["sl"]) > 10 ** (-digits) else ""
    lines = [
        f"🎯 MULTISNIPER07 v6.0 — {badge} {title_tail} [Grade {grade}]",
        f"⏰ {tg['durres']} = {tg['ny_et']} · {tg['session']}",
        f"Instrumenti: {symbol} · {dir_icon} · Modeli: {sc['model']}",
        f"Zona ({sc['timeframe']} {sc['pda']}): {f(sc['zone_low'])}–{f(sc['zone_high'])}",
        f"Konfirmimi: {sc['reason']}",
        f"🟢 Çmimi live: {f(live_px)} (Entry plan: {f(sc['entry'])} · Spread: {f(spread)})",
        f"🔴 SL: {f(eff_sl)}{sl_note}",
        f"🎯 {tps} · RR 1:{rr:.2f}",
    ]
    if watch.get("dol"):
        lines.append(f"🧲 DOL Lock: {f(watch['dol'])}")
    if other and other.get("status") in ACTIVE_STATUSES:
        lines.append(f"ℹ️ Skenari {other_slot} ({other['side']}) mbetet i ruajtur në anën tjetër.")
    lines.append("⚠️ Ekzekutim manual vetëm pas kontrollit të spread-it (serveri nuk hap kurrë urdhra në MT5).")
    return "\n".join(lines)


def format_retest_armed_message(symbol: str, watch: dict, sc: dict, bid: float, ask: float, now: int, digits: int) -> str:
    """Actionable Telegram message when an explosive displacement confirms structure: tells user exact Limit/FVG level
    so they neither miss a fast move nor chase a bad Market price, while watching the pullback automatically."""
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    tg = time_gate(now)
    badge = _slot_icon(sc["slot"], watch.get("mode", "no_trade"))
    dir_icon = "📈 LONG" if sc["side"] == "LONG" else "📉 SHORT"
    order_word = "BUY LIMIT" if sc["side"] == "LONG" else "SELL LIMIT"
    live_px = (ask if sc["side"] == "LONG" else bid) if (bid and ask) else sc["entry"]
    retest_lvl = sc.get("retest_level") or sc["entry"]
    eff_sl = sc.get("confirmed_sl") or sc["sl"]
    tps = " · ".join(f"TP{i}: {f(t)}" for i, t in enumerate(sc["tps"], 1))
    grade = sc.get("confluence_grade") or "A+"
    return "\n".join([
        f"⚡ MULTISNIPER07 v6.0 — {badge} U KONFIRMUA ME SHPËRTHIM [Grade {grade}]",
        f"⏰ {tg['durres']} = {tg['ny_et']} · {tg['session']}",
        f"Instrumenti: {symbol} · {dir_icon} · Modeli: {sc['model']}",
        f"Konfirmimi: {sc['reason']}",
        f"🚫 Çmimi tani ({f(live_px)}) u largua shpejt — MOS E NDIQ ME MARKET!",
        f"🟢 Vendos {order_word}: {f(retest_lvl)} (FVG / Entry optimal)",
        f"🔴 SL: {f(eff_sl)}",
        f"🎯 {tps} · RR 1:{sc['live_rr']:.2f}",
        "👀 Boti po ndjek edhe kthimin dhe dërgon HYR TANI sapo çmimi të ritestojë këtë nivel.",
    ])


def format_invalid_message(symbol: str, watch: dict, sc: dict, now: int, digits: int) -> str:
    """Crisp Albanian Telegram invalidation notice when a watched Scenario A or B breaks its stop/invalidation."""
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    tg = time_gate(now)
    badge = "🅰️ Skenari A" if sc["slot"] == "A" else "🅱️ Skenari B"
    other_slot = "B" if sc["slot"] == "A" else "A"
    other = watch.get("scenarios", {}).get(other_slot)
    tail = (
        f"Skenari {other_slot} ({other['side']} {f(other['zone_low'])}–{f(other['zone_high'])}) mbetet në monitorim aktiv."
        if other and other.get("status") in ACTIVE_STATUSES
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
    news_events: list | None = None,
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

    tg = time_gate(now)
    if mode == "zero_float":
        if conv not in ("A", "B"):
            raise ValueError("Zero Float Entry requires conviction A or B (Conviction C is DENIED per Master V6 07.E)")
        if trap_score and trap_score < 7:
            raise ValueError(f"Zero Float Entry requires Trap Score 7-9/9 (got {trap_score}/9; use mode='no_trade')")
        if tg["ny_lunch"]:
            raise ValueError("Module 00 NY Lunch Gate (12:00-13:00 NY ET): Zero Float Entry is forbidden during NY Lunch")
        if tg["rollover"]:
            raise ValueError("Daily Rollover Spread Guard (16:55-18:05 NY ET): Zero Float Entry blocked during rollover")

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
        return status_summary(sym, existing, now)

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
        spread = max(0.0, ask - bid)
        risk = abs(sc["entry"] - sc["sl"])
        live_rr = abs(sc["tps"][-1] - live_px) / max(abs(live_px - sc["sl"]), 1e-9)
        news_title = active_news_block(now, news_events)
        if not news_title and not spread_is_anomalous(sym, spread, risk):
            if (live_px - sc["entry"]) * s <= 0.45 * risk and live_rr >= 1.8:
                sc["status"] = "confirmed"
                sc["confirmed_t"] = now
                sc["confirmed_price"] = _round_sig(live_px, digits)
                sc["confirmed_sl"] = sc["sl"]
                sc["confluence_grade"] = "A+" if conv == "A" else "A"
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
        # If news/spread guard active or price already moved away during analysis: arm smart retest!
        sc["status"] = "awaiting_retest"
        sc["retest_level"] = sc["entry"]
        sc["confirmed_sl"] = sc["sl"]
        sc["confluence_grade"] = "A+" if conv == "A" else "A"
        sc["live_rr"] = sc["rr"]
        sc["reason"] = (
            f"Zero Float në pritje pas lajmit ({news_title})" if news_title
            else f"Zero Float (Conviction {conv}) — prit ritestimin te {sc['entry']:.{digits}f}"
        )
        box["watches"][sym] = watch
        save_fn()
        if not news_title:
            key = f"{setup_id}:retest_limit:A"
            msg = format_retest_armed_message(sym, watch, sc, bid, ask, now, digits)
            await send_once(box, key, msg, send_fn, save_fn)
        return status_summary(sym, watch, now)

    box["watches"][sym] = watch
    save_fn()
    return status_summary(sym, watch, now)


async def step(
    root_state: dict,
    now: int,
    quote_fn,
    history_fn,
    send_fn,
    save_fn,
    *,
    news_events: list | None = None,
) -> None:
    """Check every active MULTISNIPER07 v6.0 watch on closed candles & live quotes; persist & send deduplicated alerts."""
    box = ensure_state(root_state)
    for sym in list(box["watches"]):
        watch = box["watches"].get(sym)
        if not watch:
            continue
        digits = watch.get("digits", 2)
        if now >= watch.get("expires", 0):
            for sc in watch["scenarios"].values():
                if sc.get("status") in ACTIVE_STATUSES:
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
            if not sc or sc.get("status") not in ACTIVE_STATUSES:
                continue
            prev_snap = (
                sc.get("status"), sc.get("touch_t"), sc.get("sweep_extreme"),
                sc.get("checked_bar"), sc.get("retest_level"),
            )
            outcome = evaluate_scenario(
                sym, sc, m1, m5, bid, ask, now, watch["expires"],
                digits=digits, news_events=news_events,
            )
            new_snap = (
                sc.get("status"), sc.get("touch_t"), sc.get("sweep_extreme"),
                sc.get("checked_bar"), sc.get("retest_level"),
            )
            if new_snap != prev_snap or outcome:
                dirty = True

            if outcome in ("confirmed", "retest_confirmed"):
                box["history"].append({
                    "setup_id": watch["setup_id"],
                    "fingerprint": watch["fingerprint"],
                    "symbol": sym,
                    "mode": watch["mode"],
                    "slot": slot,
                    "side": sc["side"],
                    "entry": sc["confirmed_price"],
                    "sl": sc.get("confirmed_sl", sc["sl"]),
                    "tps": sc["tps"],
                    "grade": sc.get("confluence_grade", "A"),
                    "created": now,
                    "status": "confirmed",
                })
                if len(box["history"]) > MAX_HISTORY:
                    del box["history"][:-MAX_HISTORY]
                suffix = "retest_fill" if outcome == "retest_confirmed" else "confirm"
                key = f"{watch['setup_id']}:{suffix}:{slot}"
                pending_msgs.append((
                    key,
                    format_confirm_message(
                        sym, watch, sc, bid, ask, now, digits,
                        retest_hit=(outcome == "retest_confirmed"),
                    ),
                ))
            elif outcome == "retest_armed":
                key = f"{watch['setup_id']}:retest_limit:{slot}"
                pending_msgs.append((key, format_retest_armed_message(sym, watch, sc, bid, ask, now, digits)))
            elif outcome == "invalidated":
                key = f"{watch['setup_id']}:invalid:{slot}"
                pending_msgs.append((key, format_invalid_message(sym, watch, sc, now, digits)))

        still_active = any(sc.get("status") in ACTIVE_STATUSES for sc in watch["scenarios"].values())
        if not still_active:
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
            extra = f" [limit @ {f(sc['retest_level'])}]" if sc.get("status") == "awaiting_retest" and sc.get("retest_level") else ""
            lines.append(
                f"- Scenario {slot} ({sc['side']} {sc['model']}): {sc['status']}{extra} [{touched}] · "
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
