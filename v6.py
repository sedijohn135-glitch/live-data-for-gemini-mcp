"""MULTISNIPER07 v6.0 (skill master-v6): the server follows the AI's NO TRADE scenarios and tells the user on Telegram.

The AI draws everything: Scenario A / B with its zone, entry, SL, TPs and invalidation (Bid prices). The server never
changes them and never places an order. It only follows price:
- ZONA U PREK: the first price inside the zone.
- HYR TANI (momentum): after the touch, the first closed M1 candle that closes 0.5R beyond the zone's far edge
  (R = |entry - SL| of the plan), within 3 hours of the touch and before the SL or TP1, with the H4 trend on the
  trade's side (last closed H4 close beyond the one 30 candles earlier). A late entry: less RR, hit more often.
  Measured on 7 years of XAUUSD M1 (2020-2026, OTE zones of H1 legs): with the H4 trend this entry reached the leg
  high 60% of the time in both 2020-2023 and 2024-2026; against it 50-52%, so against the trend the user only gets
  a notice, not HYR TANI. Candle patterns (engulfing, big wicks, SMT, QM, MSS) added nothing beyond the price move.
- ANULUA: a closed M5 candle beyond the invalidation, or the SL, before the entry.
- An end notice whenever a scenario ends without an entry: TP1 first, no momentum within 3 h, or expired.
No trading hours anywhere.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MIN = 60_000
HOUR = 3_600_000
MOMENTUM_R = 0.5          # how far beyond the zone the M1 close must be, in R
MOMENTUM_WINDOW = 3 * HOUR
TREND_BARS = 30           # H4 candles back for the trend
LIFETIME = 24 * HOUR      # a registered scenario waits this long for its touch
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


def scenario(slot, side, zone_low, zone_high, entry, sl, tps, invalidation, name, bid, digits):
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
    inv = invalidation or sl
    if (entry - inv) * s <= 0:
        raise ValueError(f"Scenario {slot}: the invalidation must be on the SL side of the entry")
    if bid and (bid - inv) * s <= 0:
        raise ValueError(f"Scenario {slot}: Bid {bid:.{digits}f} is already beyond the invalidation {inv:.{digits}f}")
    edge = zone_high if s > 0 else zone_low
    return {"slot": slot, "side": side, "name": (name or "").strip()[:80], "zone": [zone_low, zone_high],
            "entry": entry, "sl": sl, "tps": tps, "inv": inv,
            "trigger": round(edge + s * MOMENTUM_R * abs(entry - sl), digits),
            "status": "waiting", "touch_t": None, "touch_px": None, "trend": None}


def advance(sc, m1, m5, bid, now, created, until):
    """One step of a scenario on the candles closed since the last step (m1, m5: (t, o, h, l, c, v), oldest first)
    and the live Bid. -> 'touched' | 'entered' | 'cancelled' | 'tp1_first' | 'no_momentum' | 'expired' | None.
    'entered' means the momentum close printed; the caller then checks the H4 trend."""
    s = 1 if sc["side"] == "LONG" else -1
    near = sc["zone"][1] if s > 0 else sc["zone"][0]
    for b in m5:                                         # closed M5 beyond the invalidation, before any entry
        if b[0] >= created and (b[4] - sc["inv"]) * s < 0:
            sc["status"], sc["end_px"] = "cancelled", b[4]
            return "cancelled"
    out = None
    if sc["status"] == "waiting":
        hit = next((b for b in m1 if b[0] >= created and ((b[3] if s > 0 else b[2]) - near) * s <= 0), None)
        if hit:
            sc["touch_t"], sc["touch_px"] = hit[0], hit[3] if s > 0 else hit[2]
        elif bid and (bid - near) * s <= 0:
            sc["touch_t"], sc["touch_px"] = now // MIN * MIN, bid
        elif now >= until:
            sc["status"] = "expired"
            return "expired"
        else:
            return None
        sc["status"], out = "touched", "touched"
    for b in m1:                                         # after the touch, oldest first
        if b[0] < sc["touch_t"]:
            continue
        if b[0] - sc["touch_t"] >= MOMENTUM_WINDOW:
            break
        if ((b[3] if s > 0 else b[2]) - sc["sl"]) * s <= 0:
            sc["status"], sc["end_px"] = "cancelled", sc["sl"]
            return "cancelled"
        if ((b[2] if s > 0 else b[3]) - sc["tps"][0]) * s >= 0:
            sc["status"] = "tp1_first"
            return "tp1_first"
        if (b[4] - sc["trigger"]) * s >= 0:
            sc["status"], sc["entry_px"], sc["entry_t"] = "entered", b[4], b[0] + MIN
            return "entered"
    if sc["status"] == "touched" and now - sc["touch_t"] >= MOMENTUM_WINDOW + MIN:
        sc["status"] = "no_momentum"
        return "no_momentum"
    return out


def text(symbol, sc, event, digits, now):
    f = lambda x: f"{x:.{digits}f}"  # noqa: E731
    lo, hi = sc["zone"]
    head = f"v6 · {symbol} · Skenari {sc['slot']} {sc['side']}" + (f" ({sc['name']})" if sc["name"] else "")
    plan = f"Plani i AI-së: Entry {f(sc['entry'])} · SL {f(sc['sl'])} · " + \
           " · ".join(f"TP{i} {f(t)}" for i, t in enumerate(sc["tps"], 1))
    if event == "touched":
        word = "mbi" if sc["side"] == "LONG" else "nën"
        return "\n".join([f"🟡 {head}", f"ZONA U PREK {f(lo)}–{f(hi)} (te {f(sc['touch_px'])}) · {stamp(sc['touch_t'])}",
                          f"Pritet momentumi: HYR TANI vjen kur një qiri M1 mbyllet {word} {f(sc['trigger'])} "
                          "(+0.5R jashtë zonës) brenda 3 orëve, në drejtim të trendit H4.", plan])
    if event in ("entered", "against_trend"):
        px, sl = sc["entry_px"], sc["sl"]
        rr = " · ".join(f"TP{i} {f(t)} (RR 1:{abs(t - px) / abs(px - sl):.1f})" for i, t in enumerate(sc["tps"], 1))
        if event == "entered":
            return "\n".join([f"🟢 {head}", f"HYR TANI (momentum) · çmimi {f(px)} · {stamp(sc['entry_t'])}",
                              f"SL {f(sl)} · {rr}",
                              "Zona u prek dhe çmimi u largua +0.5R në drejtim të trendit H4: hyrje e vonë, "
                              "RR më i vogël, saktësi më e madhe.",
                              "Boti nuk hap urdhra: kontrollo spread-in para hyrjes."])
        return "\n".join([f"⚪ {head}", f"Momentumi erdhi ({f(px)} · {stamp(sc['entry_t'])}) por KUNDËR trendit H4: "
                          "pa HYR TANI, sepse në histori kjo hyrje e kapi TP-në më rrallë.", f"SL {f(sl)} · {rr}"])
    if event == "cancelled":
        return f"⛔ {head}\nU ANULUA para hyrjes: çmimi kaloi invalidimin / SL-në ({f(sc.get('end_px', sc['sl']))}) · {stamp(now)}"
    reason = {"tp1_first": f"çmimi arriti TP1 {f(sc['tps'][0])} pa sinjal hyrjeje",
              "no_momentum": "momentumi nuk erdhi brenda 3 orëve pas prekjes, pa hyrje",
              "expired": "zona nuk u prek brenda 24 orëve"}[event]
    return f"⚪ {head}\nMbyllet: {reason} · {stamp(now)}"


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
    lines = [f"{symbol}: {len(w['scenarios'])} scenario(s) watched until {stamp(w['until'], day=True)}:"]
    for sc in w["scenarios"]:
        word = "above" if sc["side"] == "LONG" else "below"
        lines.append(f"- {sc['slot']} {sc['side']} zone {f(sc['zone'][0])}-{f(sc['zone'][1])}: {sc['status']}"
                     + (f" (touched {stamp(sc['touch_t'])})" if sc["touch_t"] else "")
                     + f"; HYR TANI on an M1 close {word} {f(sc['trigger'])} with the H4 trend; "
                       f"SL {f(sc['sl'])}, TP1 {f(sc['tps'][0])}")
    return "\n".join(lines)


async def step(root, now, quote_fn, history_fn, trend_fn, send_fn, save_fn):
    """Every 10 s: the live Bid for touches; the M1 / M5 candles only when a new M1 candle has closed.
    trend_fn(symbol, side, bid, now) -> True / False (H4 trend on the trade's side) / None (unknown)."""
    box = ensure_state(root)
    for symbol in list(box["watches"]):
        w = box["watches"].get(symbol)
        if w is None:
            continue
        _, bid, _ = await quote_fn(symbol)
        m1 = m5 = []
        if now // MIN > w["checked"] // MIN:
            m1 = [b for b in await history_fn(symbol, "M1", min(300, (now - w["checked"]) // MIN + 3), bid, now)
                  if b[0] > w["checked"] - MIN and b[0] + MIN <= now]
            m5 = [b for b in await history_fn(symbol, "M5", min(100, (now - w["checked"]) // (5 * MIN) + 3), bid, now)
                  if b[0] > w["checked"] - 5 * MIN and b[0] + 5 * MIN <= now]
        out = []
        for sc in w["scenarios"]:
            if sc["status"] not in ACTIVE:
                continue
            ev = advance(sc, m1, m5, bid, now, w["created"], w["until"])
            if ev == "entered":
                sc["trend"] = await trend_fn(symbol, sc["side"], bid, now)
                if sc["trend"] is False:
                    sc["status"] = ev = "against_trend"
            if ev:
                out.append((f"{w['id']}:{sc['slot']}:{ev}", text(symbol, sc, ev, w["digits"], now)))
        if m1 or m5:
            w["checked"] = now
        if not any(sc["status"] in ACTIVE for sc in w["scenarios"]):
            del box["watches"][symbol]
        if out or m1 or m5:
            save_fn()
        for key, msg in out:
            if key not in box["sent"] and await send_fn(msg):
                box["sent"] = (box["sent"] + [key])[-500:]
                save_fn()
