"""MULTISNIPER07 v6.0 legacy scenario tracker (non-executable compatibility layer).

IMPORTANT (Phase 2 / Phase 3 upgrade):
- The fixed M1 +0.5R momentum close trigger (`MOMENTUM_R = 0.5`) has been REMOVED.
- H4 30-bar-only trend authorization has been REMOVED.
- The silent 3-hour `MOMENTUM_WINDOW` override has been REMOVED (lifecycle follows explicit `not_after` or watch expiry).
- Legacy scenarios registered WITHOUT a validated `execution_json` contract are explicitly marked
  `contract_version="legacy_v0"` and `non_executable=True`. They can track zone touches, invalidations
  (M5/M15 close breach), TP1-first, and expiration, but they NEVER emit `HYR TANI` or
  `REAL CONFIRMATION — ENTER NOW`.
- All executable REAL CONFIRMATION logic lives exclusively in the `zf_v6` Zero Float Live Execution Engine.
"""
import math
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MIN = 60_000
HOUR = 3_600_000
TREND_BARS = 30           # retained only as an informational constant for legacy callers
LIFETIME = 24 * HOUR      # default watch lifetime when no explicit not_after is provided
LEGACY_CONTRACT_VERSION = "legacy_v0"
ACTIVE = ("waiting", "touched")
NY = ZoneInfo("America/New_York")
TIRANA = ZoneInfo("Europe/Tirane")


def ensure_state(root):
    """root['v6'] = {'watches': {symbol: watch}, 'sent': [keys]} (anything else from older versions is dropped)."""
    box = root.get("v6") if isinstance(root.get("v6"), dict) else {}
    watches = {s: w for s, w in (box.get("watches") or {}).items()
               if isinstance(w, dict) and isinstance(w.get("scenarios"), list) and "until" in w}
    sent = [k for k in (box.get("sent") or []) if isinstance(k, str)][-500:]
    root["v6"] = {"watches": watches, "sent": sent}
    return root["v6"]


def stamp(ms, day=False):
    t = datetime.fromtimestamp(ms / 1000, timezone.utc)
    d = f"{t.astimezone(TIRANA):%d.%m} " if day else ""
    return f"{d}{t.astimezone(TIRANA):%H:%M} Tiranë / {t.astimezone(NY):%H:%M} NY"


def _window_ms(value, slot, label):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as e:
        raise ValueError(f"Scenario {slot}: {label} must be ISO-8601 with a UTC offset, e.g. 2026-12-17T07:00:00-05:00") from e
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"Scenario {slot}: {label} must include a UTC offset")
    return int(parsed.timestamp() * 1000)


def scenario(slot, side, zone_low, zone_high, entry, sl, tps, invalidation, name, bid, digits,
             not_before="", not_after="", require_mss=False, required_sweep=0.0, required_ifvg_level=0.0):
    """A checked scenario, or ValueError saying what to correct."""
    side = side.upper()
    if side not in ("LONG", "SHORT"):
        raise ValueError(f"Scenario {slot}: side must be LONG or SHORT")
    s = 1 if side == "LONG" else -1
    tps = [t for t in tps if t]
    if not 0 < zone_low < zone_high:
        raise ValueError(f"Scenario {slot}: needs 0 < zone_low < zone_high")
    if not tps:
        raise ValueError(f"Scenario {slot}: needs tp1")
    chain = [sl, entry, *tps]
    if any((b - a) * s <= 0 for a, b in zip(chain, chain[1:])):
        raise ValueError(f"Scenario {slot}: {side} needs "
                         + ("SL < entry < TP1 < TP2 < TP3" if s > 0 else "SL > entry > TP1 > TP2 > TP3"))
    if not (sl < zone_low if s > 0 else sl > zone_high):
        raise ValueError(f"Scenario {slot}: the SL must be beyond the zone")
    if invalidation is None:
        raise ValueError(f"Scenario {slot}: explicitly provide invalidation; pass 0 to use the SL")
    try:
        invalidation_value = float(invalidation)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"Scenario {slot}: invalidation must be a finite non-negative price") from e
    if isinstance(invalidation, bool) or not math.isfinite(invalidation_value) or invalidation_value < 0:
        raise ValueError(f"Scenario {slot}: invalidation must be a finite non-negative price")
    inv = sl if invalidation_value == 0 else invalidation_value
    if (entry - inv) * s <= 0:
        raise ValueError(f"Scenario {slot}: the invalidation must be on the SL side of the entry")
    if bid and (bid - inv) * s <= 0:
        raise ValueError(f"Scenario {slot}: Bid {bid:.{digits}f} is already beyond the invalidation {inv:.{digits}f}")
    before_ms, after_ms = _window_ms(not_before, slot, "not_before"), _window_ms(not_after, slot, "not_after")
    if required_sweep and required_sweep <= 0:
        raise ValueError(f"Scenario {slot}: required_sweep must be a positive price or 0")
    if required_ifvg_level and required_ifvg_level <= 0:
        raise ValueError(f"Scenario {slot}: required_ifvg_level must be a positive price or 0")
    if before_ms is not None and after_ms is not None and before_ms >= after_ms:
        raise ValueError(f"Scenario {slot}: not_after must be later than not_before")
    return {"slot": slot, "side": side, "name": (name or "").strip()[:80], "zone": [zone_low, zone_high],
            "entry": entry, "sl": sl, "tps": tps, "inv": inv,
            "invalidation_input": invalidation_value,
            "invalidation_source": "SL_DEFAULT" if invalidation_value == 0 else "EXPLICIT",
            "not_before": before_ms, "not_after": after_ms,
            "require_mss": bool(require_mss), "required_sweep": required_sweep or None,
            "required_ifvg_level": required_ifvg_level or None, "ifvg_confirmed": False,
            "sweep_breached": False, "sweep_confirmed": False, "mss_confirmed": False,
            "confirm_m1": [], "confirm_m5": [],
            "contract_version": LEGACY_CONTRACT_VERSION, "non_executable": True,
            "trigger": None,
            "status": "waiting", "touch_t": None, "touch_px": None, "sl_touched_at": None, "trend": None}


def _append_closed(history, new, limit):
    seen = {b[0] for b in history}
    history.extend(b for b in new if b[0] not in seen)
    history.sort(key=lambda b: b[0])
    del history[:-limit]


def _mss_displacement(sc, m1, m5):
    """A post-touch, closed swing break in the setup direction plus a directional displacement candle."""
    s = 1 if sc["side"] == "LONG" else -1
    mss = False
    for bars in (m1, m5):
        highs, lows = swings(bars, 2)
        pivots = highs if s > 0 else lows
        for i in pivots:
            level = bars[i][2] if s > 0 else bars[i][3]
            if any((b[4] - level) * s > 0 for b in bars[i + 3:]):
                mss = True
                break
        if mss:
            break
    displaced = False
    for bars in (m1, m5):
        for j in range(10, len(bars)):
            b = bars[j]
            span = b[2] - b[3]
            if span > 0 and (b[4] - b[1]) * s > 0 and abs(b[4] - b[1]) >= 0.6 * span \
                    and displacement(bars, j) >= 1.8:
                displaced = True
                break
        if displaced:
            break
    return mss and displaced


def advance(sc, m1, m5, bid, now, created, until, m15=()):
    """One step of a legacy_v0 scenario on closed candles since the last step and the live Bid.

    Legacy v0 scenarios NEVER return 'entered' or 'against_trend' and NEVER emit HYR TANI /
    REAL CONFIRMATION — ENTER NOW. The fixed M1 +0.5R close trigger, H4-only authorization,
    and silent 3-hour momentum window override have all been removed.
    -> 'touched' | 'cancelled' | 'tp1_first' | 'expired' | None.
    """
    s = 1 if sc["side"] == "LONG" else -1
    near = sc["zone"][1] if s > 0 else sc["zone"][0]
    # Ignore a partial M1 candle that opened before this watch existed: its wick may predate registration.
    m1 = [b for b in m1 if b[0] >= created and b[0] + MIN <= now]
    m5 = [b for b in m5 if b[0] + 5 * MIN > created and b[0] + 5 * MIN <= now]
    m15 = [b for b in m15 if b[0] + 15 * MIN > created and b[0] + 15 * MIN <= now]
    breaches = []
    for tf, bars, span in (("M5", m5, 5 * MIN), ("M15", m15, 15 * MIN)):
        for b in bars:
            close_ms = b[0] + span
            if (close_ms > created and close_ms <= now and (b[4] - sc["inv"]) * s < 0):
                breaches.append((close_ms, tf, b))
    if breaches:
        close_ms, tf, bar = min(breaches, key=lambda item: item[0])
        sc.update(status="cancelled", end_px=bar[4], end_tf=tf, end_t=close_ms)
        return "cancelled"
    if sc["status"] in ACTIVE and sc.get("not_after") is not None and now > sc["not_after"]:
        sc["status"] = "expired"
        return "expired"
    eligible_from = max(created, sc.get("not_before") or created)
    out = None
    if sc["status"] == "waiting":
        hit = next((b for b in m1 if b[0] >= eligible_from and ((b[3] if s > 0 else b[2]) - near) * s <= 0), None)
        if hit:
            sc["touch_t"], sc["touch_px"] = hit[0], hit[3] if s > 0 else hit[2]
        elif now >= eligible_from and bid and (bid - near) * s <= 0:
            sc["touch_t"], sc["touch_px"] = now // MIN * MIN, bid
        elif now >= until:
            sc["status"] = "expired"
            return "expired"
        else:
            return None
        sc["status"], out = "touched", "touched"
    for b in m1:                                         # post-touch monitoring only (NO legacy 0.5R entry!)
        if b[0] < max(sc["touch_t"], eligible_from):
            continue
        if ((b[3] if s > 0 else b[2]) - sc["sl"]) * s <= 0 and not sc.get("sl_touched_at"):
            # A protective SL excursion before any valid entry is evidence, not thesis invalidation.
            sc["sl_touched_at"] = b[0] + MIN
        # The first-touch candle is sequence-ambiguous: its high/low may have printed before the zone touch.
        if b[0] > sc["touch_t"] and ((b[2] if s > 0 else b[3]) - sc["tps"][0]) * s >= 0:
            if sc.get("sl_touched_at") is None:
                sc.update(status="tp1_first", end_t=b[0] + MIN)
                return "tp1_first"
            # The no-entry price path already touched the protective SL; a later TP1 is not a missed winner.
    if sc["status"] == "touched" and now >= until:
        sc["status"] = "expired"
        return "expired"
    return out


def text(symbol, sc, event, digits, now):
    f = lambda x: f"{x:.{digits}f}"  # noqa: E731
    lo, hi = sc["zone"]
    head = f"v6 (legacy_v0) · {symbol} · Skenari {sc['slot']} {sc['side']}" + (f" ({sc['name']})" if sc["name"] else "")
    plan = f"Plani i AI-së: Entry {f(sc['entry'])} · SL {f(sc['sl'])} · " + \
           " · ".join(f"TP{i} {f(t)}" for i, t in enumerate(sc["tps"], 1))
    if event == "touched":
        return "\n".join([
            f"🟡 {head}",
            f"ZONA U PREK {f(lo)}–{f(hi)} (te {f(sc['touch_px'])}) · {stamp(sc['touch_t'])}",
            "Ky është skenar legacy_v0 pa execution_json të strukturuar — nuk lëshon REAL CONFIRMATION / ENTER NOW.",
            plan,
        ])
    if event == "cancelled":
        when = sc.get("end_t") or now
        tf = sc.get("end_tf") or "M5/M15"
        return (f"⛔ {head}\nU ANULUA para hyrjes: qiriri {tf} u mbyll përtej Invalid "
                f"{f(sc['inv'])} (close {f(sc.get('end_px', sc['inv']))}) · {stamp(when)}. "
                "Kërkohet analizë e re; skenari i vjetër nuk riaktivizohet.")
    reason = {
        "tp1_first": f"TP1 {f(sc['tps'][0])} u prek pas zonës pa hyrje të vlefshme. Rezultat hipotetik pas vendimit; "
                       "nuk është trade/P&L real dhe nuk provon se hyrja ishte e vlefshme, e dërguar apo e ekzekutuar",
        "expired": "skenari u mbyll pa konfirmim të strukturuar (valid_until / afati i skenarit)",
    }.get(event, f"mbyllje ({event})")
    when = sc.get("end_t") if event == "tp1_first" else None
    return f"⚪ {head}\nMbyllet: {reason} · {stamp(when or now)}"


def register(root, symbol, digits, bid, raw, now):
    """raw: [(slot, dict(side, zone_low, zone_high, entry, sl, tps, invalidation, name)), ...] -> summary text.
    Replaces the symbol's scenarios; raises ValueError (nothing stored) when one is wrong."""
    box = ensure_state(root)
    scs = [scenario(slot, digits=digits, bid=bid, **d) for slot, d in raw]
    box["watches"][symbol] = {"created": now, "until": now + LIFETIME, "digits": digits, "checked": now,
                              "id": f"{symbol}-{now}", "scenarios": scs}
    return summary(symbol, box["watches"][symbol])


def summary(symbol, w):
    f = lambda x: f"{x:.{w['digits']}f}"  # noqa: E731
    lines = [f"{symbol}: {len(w['scenarios'])} legacy_v0 scenario(s) watched until {stamp(w['until'], day=True)} "
             "(non-executable: pass execution_json for Zero Float v6.0 REAL CONFIRMATION):"]
    for sc in w["scenarios"]:
        window = ((f"; entry window {stamp(sc['not_before'])}" if sc.get("not_before") else "")
                  + (f" to {stamp(sc['not_after'])}" if sc.get("not_after") else ""))
        lines.append(f"- {sc['slot']} {sc['side']} zone {f(sc['zone'][0])}-{f(sc['zone'][1])}: {sc['status']}"
                     + (f" (touched {stamp(sc['touch_t'])})" if sc["touch_t"] else "")
                     + f"; legacy_v0 NON-EXECUTABLE (0.5R trigger & H4-only auth removed){window}; "
                       f"SL {f(sc['sl'])}, TP1 {f(sc['tps'][0])}")
    return "\n".join(lines)


async def step(root, now, quote_fn, history_fn, trend_fn, send_fn, save_fn):
    """Every 10 s: track legacy_v0 watches (touch / invalidation / TP1-first / expiry).
    NEVER emits HYR TANI or REAL CONFIRMATION — ENTER NOW.
    """
    box = ensure_state(root)
    for symbol in list(box["watches"]):
        w = box["watches"].get(symbol)
        if w is None:
            continue
        _, bid, _ = await quote_fn(symbol)
        if box["watches"].get(symbol) is not w:
            continue  # a fresh analysis replaced this watch while live data was being fetched
        m1 = m5 = m15 = []
        if now // MIN > w["checked"] // MIN:
            m1 = [b for b in await history_fn(symbol, "M1", min(300, (now - w["checked"]) // MIN + 3), bid, now)
                  if b[0] > w["checked"] - MIN and b[0] + MIN <= now]
            m5 = [b for b in await history_fn(symbol, "M5", min(100, (now - w["checked"]) // (5 * MIN) + 3), bid, now)
                  if b[0] > w["checked"] - 5 * MIN and b[0] + 5 * MIN <= now]
            m15 = [b for b in await history_fn(symbol, "M15", min(40, (now - w["checked"]) // (15 * MIN) + 3), bid, now)
                   if b[0] > w["checked"] - 15 * MIN and b[0] + 15 * MIN <= now]
        if box["watches"].get(symbol) is not w:
            continue
        out = []
        for sc in w["scenarios"]:
            if sc["status"] not in ACTIVE:
                continue
            ev = advance(sc, m1, m5, bid, now, w["created"], w["until"], m15=m15)
            if ev and ev not in ("entered", "against_trend"):
                out.append((f"{w['id']}:{sc['slot']}:{ev}", text(symbol, sc, ev, w["digits"], now)))
        if box["watches"].get(symbol) is not w:
            continue
        if m1 or m5 or m15:
            w["checked"] = now
        finished = not any(sc["status"] in ACTIVE for sc in w["scenarios"])
        if out or m1 or m5 or m15:
            save_fn()
        for key, msg in out:
            if box["watches"].get(symbol) is not w:
                break
            if key not in box["sent"] and await send_fn(msg):
                box["sent"] = (box["sent"] + [key])[-500:]
                save_fn()
        if finished and box["watches"].get(symbol) is w:
            del box["watches"][symbol]
            save_fn()
