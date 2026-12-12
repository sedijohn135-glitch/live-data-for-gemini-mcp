"""Old Sniper (skill old-sniper, "old xau" / "old btc"): the server confirms the AI's one JSON setup on live candles and
sends the user every status on Telegram, so the user can enter on MT5 at the message.

The AI registers its setup: bias, entry zone, entry timeframe, SL and TP1-TP3 (Bid prices). The server never places
an order. It checks the Old Sniper's own confirmation, "reversal on the LTF (BOS / CHOCH) from the origin zone" by an
impulse that "leaves behind an FVG", on CLOSED candles of the confirmation timeframe, one below the entry timeframe
(H4 / H1 -> M15, M30 / M15 -> M5, M5 / M1 -> M1):
1. ZONA U PREK: the first price inside the zone (live Bid or an M1 wick) within 24 h of the registration.
2. The zone holds: no candle closes beyond its far edge and the SL is not touched (a wick beyond = a sweep, allowed).
3. CHOCH: a candle closes beyond the last swing high (SELL: low) before the extreme reached since the touch. The
   candle that makes a new extreme moves that level and cannot confirm.
4. Displacement: the leg from the extreme to that close left an FVG whose middle candle is at least an average candle
   (range >= ATR10 of the candles before it).
5. Against the H4 trend the prompt asks for two confirmations: the extreme must also have swept the last swing low
   (SELL: high) before it.
Then HYR TANI at that close, with the SL just beyond the extreme (the low the CHOCH protects; never beyond the AI's SL)
and the AI's TPs, only if the last TP still pays 1:2. All within 48 candles of the touch, else the setup fails with
its reason. The trade, on closed M1 candles: TP1 -> close 1/n, SL to BE; TP2 -> close 1/n, SL to TP1; the last TP ->
closed; the stop -> closed. No trading hours anywhere.
"""
import json
import logging

from core import atr, displacement, fvg_at, swings
from v6 import stamp

log = logging.getLogger("old")
MIN = 60_000
HOUR = 60 * MIN
CONF_TF = {"H4": "M15", "H1": "M15", "M30": "M5", "M15": "M5", "M5": "M1", "M1": "M1"}
TF_MIN = {"M1": 1, "M5": 5, "M15": 15}
LIFETIME = 24 * HOUR    # a setup waits this long for its first touch
CONFIRM_BARS = 48       # confirmation-timeframe candles after the touch (M1 48 min, M5 4 h, M15 12 h)
LOOK = 30               # candles before the extreme searched for its swing high / low
DISPLACEMENT = 1.0      # the FVG's middle candle: range >= this x ATR10 of the candles before it
SL_BUFFER = 0.2         # the SL goes beyond the extreme by this x ATR14 of the confirmation timeframe
MIN_RR = 2.0            # the last TP must pay at least this from the entry
CHASE_R = 0.25          # the message: enter only while price is within this many R of the entry
FOLLOW = 7 * 24 * HOUR  # an open trade is followed this long at most
OUTBOX = 50             # messages kept while Telegram does not take them
ACTIVE = ("waiting", "touched", "open")


def ensure_state(root, key="old"):
    """root[key] = {'setups': [setup], 'outbox': [[queued ms, text]]}; anything else is dropped. V13 keeps its own
    box the same way under 'v13'."""
    box = root.get(key) if isinstance(root.get(key), dict) else {}
    setups = [x for x in box.get("setups") or [] if isinstance(x, dict) and x.get("status") in ACTIVE]
    outbox = [m for m in box.get("outbox") or [] if isinstance(m, list) and len(m) == 2][-OUTBOX:]
    root[key] = {"setups": setups, "outbox": outbox}
    return root[key]


def flip(b, s):
    """A candle in BUY terms: a SELL's prices negated, so its high becomes the low and one code serves both sides."""
    return b if s > 0 else (b[0], -b[1], -b[3], -b[2], -b[4]) + tuple(b[5:])


def last_swing(bars, end, high=True, fallback=True):
    """The last swing high (low) among bars[:end], LOOK candles back at most: 2 candles on each side, all inside
    bars[:end]. No swing there: the highest high (lowest low) of those candles, or None without fallback."""
    w = bars[max(0, end - LOOK):end]
    found = swings(w)[0 if high else 1]
    if found:
        return w[found[-1]][2 if high else 3]
    return (max if high else min)((b[2 if high else 3] for b in w), default=None) if fallback else None


def leg_fvg(bars, k, n):
    """The first FVG of the leg from the extreme k to the close n with a displacement middle candle: (lo, hi)."""
    for j in range(k + 2, n + 1):
        g = fvg_at(bars, j)
        if g and g[0] > 0 and displacement(bars, j - 1) >= DISPLACEMENT:
            return g[1], g[2]
    return None


def confirm(bars, touch_t, period, far, sl, tp1, strict):
    """The confirmation on closed candles of the confirmation timeframe, in BUY terms (a SELL comes flipped), oldest
    first, with context before the touch. far = the zone's far edge. -> dict: event None (still waiting) |
    'cancelled' (SL touched) | 'broken' (a close beyond the far edge) | 'tp1_first' | 'confirmed'; n = the candle of
    the event; k = the extreme since the touch; level = the CHOCH level now; seen = candles checked since the touch."""
    start = next((i for i, b in enumerate(bars) if b[0] + period > touch_t), len(bars))
    out = {"event": None, "n": None, "k": None, "level": last_swing(bars, start), "seen": 0}
    for n in range(start, min(len(bars), start + CONFIRM_BARS)):
        out["seen"] = n - start + 1
        _, _, h, l, c = bars[n][:5]
        k = out["k"]
        if l <= sl:
            return dict(out, event="cancelled", n=n)
        if c < far:
            return dict(out, event="broken", n=n)
        if k is None or l < bars[k][3]:
            out.update(k=n, level=last_swing(bars, n + 1))
            continue
        if h >= tp1:
            return dict(out, event="tp1_first", n=n)
        if c > out["level"] and (gap := leg_fvg(bars, k, n)):
            low = last_swing(bars, k, high=False, fallback=False)  # resting liquidity: a real swing only
            swept = low is not None and bars[k][3] < low
            if swept or not strict:
                return dict(out, event="confirmed", n=n, fvg=gap, swept=swept, swept_level=low)
    return out


def register(root, symbol, digits, bid, now, bias, zone_low, zone_high, entry_timeframe, stop_loss, tps,
             strategy="", confidence=0.0):
    """The AI's JSON setup -> summary text; ValueError (nothing stored) when a level is wrong. Replaces the symbol's
    setups that have not entered yet; an open trade keeps being followed."""
    f = lambda x: f"{x:.{digits}f}"  # noqa: E731
    side = {"BUY": "BUY", "SELL": "SELL", "LONG": "BUY", "SHORT": "SELL"}.get(bias.strip().upper())
    if not side:
        raise ValueError("bias must be buy or sell")
    tf = entry_timeframe.strip().upper()
    if tf not in CONF_TF:
        raise ValueError(f"entry_timeframe must be one of {', '.join(CONF_TF)}")
    s = 1 if side == "BUY" else -1
    tps = [t for t in tps if t]
    if not 0 < zone_low < zone_high:
        raise ValueError("needs 0 < entry_zone_low < entry_zone_high")
    if not tps:
        raise ValueError("needs tp1")
    far, near = sorted((zone_low * s, zone_high * s))
    chain = [stop_loss * s, far, near] + [t * s for t in tps]
    if any(b <= a for a, b in zip(chain, chain[1:])):
        raise ValueError(f"{side} needs " + ("stop_loss < entry_zone_low < entry_zone_high < tp1 < tp2 < tp3" if s > 0
                                             else "stop_loss > entry_zone_high > entry_zone_low > tp1 > tp2 > tp3"))
    if bid * s < far:
        raise ValueError(f"Bid {f(bid)} is already {'below' if s > 0 else 'above'} the zone ({f(far * s)}): "
                         "the zone has broken; answer no-setup or draw a new zone from the candles")
    box = ensure_state(root)
    gone = [x for x in box["setups"] if x["symbol"] == symbol and x["status"] != "open"]
    box["setups"] = [x for x in box["setups"] if x not in gone]
    st = {"id": f"{symbol}-{now}", "symbol": symbol, "digits": digits, "side": side, "zone": [zone_low, zone_high],
          "sl": stop_loss, "tps": tps, "tf": tf, "conf": CONF_TF[tf], "strategy": strategy.strip()[:150],
          "confidence": confidence, "created": now, "until": now + LIFETIME, "checked": now // MIN * MIN + MIN,
          "status": "waiting", "bid0": bid, "replaced": len(gone)}
    box["setups"].append(st)
    box["outbox"].append([now, text(st, "registered", now)])
    return summary(st) + (f"\nIt replaces {len(gone)} earlier {symbol} setup(s) not entered yet." if gone else "")


async def advance(st, now, quote_fn, history_fn, trend_fn):
    """One look at a setup -> its new events, oldest first."""
    s = 1 if st["side"] == "BUY" else -1
    sym, out = st["symbol"], []
    _, bid, ask = await quote_fn(sym)
    px = bid * s if bid else None  # the live Bid in BUY terms
    far, near = sorted(z * s for z in st["zone"])
    sl, tps = st["sl"] * s, [t * s for t in st["tps"]]
    m1 = []
    if st["status"] in ("waiting", "open") and now >= st["checked"] + MIN:
        # ponytail: catch-up limited to 300 M1 candles (5 h of downtime); page the history if longer outages matter
        got = await history_fn(sym, "M1", min(300, (now - st["checked"]) // MIN + 3), bid, now)
        m1 = [flip(b, s) for b in got if b[0] >= st["checked"] and b[0] + MIN <= now]
        if m1:
            st["checked"] = m1[-1][0] + MIN
    if st["status"] == "waiting":
        hit = next((b for b in m1 if b[3] <= near), None)
        if hit:
            st["touch_t"], st["touch_px"] = hit[0], hit[3] * s
        elif px is not None and px <= near:
            st["touch_t"], st["touch_px"] = now, bid
        elif now >= st["until"]:
            st.update(status="expired", at=now)
            return ["expired"]
        else:
            return out
        st.update(status="touched", seen_t=0, at=st["touch_t"])
        out.append("touched")
    if st["status"] == "touched":
        if px is not None and px <= sl:
            st.update(status="cancelled", at=now)
            return out + ["cancelled"]
        period = TF_MIN[st["conf"]] * MIN
        if now // period <= st["seen_t"] // period:  # no new confirmation candle closed since the last look
            return out
        st["trend"] = await trend_fn(sym, "LONG" if s > 0 else "SHORT", bid, now)
        count = min(2000, (now - st["touch_t"]) // period + LOOK + 3)
        bars = [flip(b, s) for b in await history_fn(sym, st["conf"], count, bid, now) if b[0] + period <= now]
        st["seen_t"] = now  # only once the candles came: a failed fetch is retried at the next look
        r = confirm(bars, st["touch_t"], period, far, sl, tps[0], strict=st["trend"] is False)
        st["level"] = None if r["level"] is None else r["level"] * s
        if r["event"] is None:
            if r["seen"] >= CONFIRM_BARS:
                st.update(status="no_confirm", at=now)
                out.append("no_confirm")
            return out
        b = bars[r["n"]]
        st.update(at=b[0] + period, end_px=b[4] * s)
        if r["event"] != "confirmed":
            st["status"] = r["event"]
            return out + [r["event"]]
        stop = max(sl, bars[r["k"]][3] - SL_BUFFER * atr(bars, 14, r["n"] + 1))
        entry = b[4]
        st["entry"] = {"px": entry * s, "t": b[0] + period, "close_t": b[0], "sl": round(stop * s, st["digits"]),
                       "level": r["level"] * s, "extreme": bars[r["k"]][3] * s, "fvg": sorted(x * s for x in r["fvg"]),
                       "swept": r["swept"], "swept_level": None if r["swept_level"] is None else r["swept_level"] * s,
                       "trend": st["trend"], "bid": bid, "ask": ask, "rr_last": (tps[-1] - entry) / (entry - stop)}
        if st["entry"]["rr_last"] < MIN_RR:
            st["status"] = "late"
            return out + ["late"]
        st.update(status="open", stop=st["entry"]["sl"], hit=0, checked=st["entry"]["t"])
        return out + ["entered"]
    if st["status"] == "open":
        for b in m1:  # closed M1 candles
            if b[0] >= st["entry"]["t"]:
                out += trade_bar(st, b, s)
                if st["status"] != "open":
                    break
        if st["status"] == "open" and now - st["entry"]["t"] >= FOLLOW:
            st.update(status="timeout", at=now)
            out.append("timeout")
    return out


def trade_bar(st, b, s):
    """One closed M1 candle of an open trade, in BUY terms -> its events. Within one candle the stop is checked before
    the TPs; TP1 moves the stop to the entry, TP2 to TP1; the last TP closes the trade ('won')."""
    tps = [t * s for t in st["tps"]]
    if b[3] <= st["stop"] * s:
        st.update(status=("sl", "be", "locked")[min(st["hit"], 2)], at=b[0])
        return [st["status"]]
    out = []
    while st["hit"] < len(tps) and b[2] >= tps[st["hit"]]:
        st["hit"] += 1
        stop = st["entry"]["px"] * s if st["hit"] == 1 else tps[st["hit"] - 2]
        st.update(stop=stop * s, at=b[0])
        out.append(f"tp{st['hit']}")
    if st["hit"] == len(tps):
        st["status"] = "won"
    return out


def result(st):
    """Realised R: 1/n of the position closed at each of the n TPs reached, the rest at the stop."""
    e, n, s = st["entry"], len(st["tps"]), 1 if st["side"] == "BUY" else -1
    r = lambda p: (p - e["px"]) * s / abs(e["px"] - e["sl"])  # noqa: E731
    got = sum(r(t) for t in st["tps"][:st["hit"]]) / n
    return got if st["status"] == "won" else got + (n - st["hit"]) / n * r(st["stop"])


def text(st, ev, now):
    """The Telegram message of an event, in the user's Albanian."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    buy, n = st["side"] == "BUY", len(st["tps"])
    up, dn, swing = ("mbi", "nën", "high") if buy else ("nën", "mbi", "low")
    lo, hi = st["zone"]
    far = lo if buy else hi
    when = stamp(st.get("at") or now)
    head = f"OLD SNIPER · {st['symbol']} {st['side']}"
    tps = " · ".join(f"TP{i} {f(t)}" for i, t in enumerate(st["tps"], 1))
    minutes = CONFIRM_BARS * TF_MIN[st["conf"]]
    window = f"{CONFIRM_BARS} qirinj {st['conf']} (~{minutes} min)" if minutes < 60 else \
        f"{CONFIRM_BARS} qirinj {st['conf']} (~{minutes / 60:g} orë)"
    trend = {True: "në anën e trade-it", False: "KUNDËR trade-it (duhet edhe sweep i likuiditetit)",
             None: "i panjohur"}.get(st.get("trend"))
    fail = f"⛔ {head} · SETUP-I DËSHTOI"
    if ev == "registered":
        info = " · ".join(x for x in (st["strategy"], f"besueshmëria {st['confidence']:g}/10" if st["confidence"] else "")
                          if x)
        return "\n".join([f"📝 {head} · setup-i u regjistrua", f"Zona {f(lo)}–{f(hi)} ({st['tf']}) · SL {f(st['sl'])}",
                          tps] + ([info] if info else []) + [
            f"Bid {f(st['bid0'])} · {stamp(st['created'])}",
            "Boti ndjek:",
            f"1) ZONA U PREK — çmimi hyn në zonë (deri {stamp(st['until'], day=True)});",
            f"2) KONFIRMIMI REAL në {st['conf']}: zona mban (asnjë mbyllje {dn} {f(far)}), CHOCH (mbyllje {up} "
            f"swing {swing}-it të fundit) me displacement (FVG); kundër trendit H4 duhet edhe sweep;",
            f"3) 🟢 HYR TANI me SL dhe TP, vetëm nëse TP{n} paguan ≥ 1:{MIN_RR:g}.",
            "Mos hyr para mesazhit HYR TANI."]
            + ([f"(Zëvendëson {st['replaced']} setup të mëparshëm të pa-hyrë.)"] if st.get("replaced") else []))
    if ev == "touched":
        level = f(st["level"]) if st.get("level") is not None else f"swing {swing}-it të fundit"
        return "\n".join([
            f"🟡 {head} · ZONA U PREK", f"Zona {f(lo)}–{f(hi)} u prek te {f(st['touch_px'])} · {when}",
            f"Mos hyr ende. Pritet konfirmimi në {st['conf']}:",
            f"• qiri {st['conf']} mbyllet {up} {level} (swing {swing}-i i fundit → CHOCH) dhe lë FVG; "
            f"niveli përditësohet nëse çmimi bën {'low' if buy else 'high'} të ri",
            f"• asnjë mbyllje {dn} {f(far)} dhe SL {f(st['sl'])} i paprekur",
            f"• brenda {window}", f"Trendi H4: {trend}"])
    if ev in ("entered", "late"):
        e = st["entry"]
        risk = abs(e["px"] - e["sl"])
        rr = " · ".join(f"TP{i} {f(t)} (1:{abs(t - e['px']) / risk:.1f})" for i, t in enumerate(st["tps"], 1))
        checks = [
            f"✓ zona {f(lo)}–{f(hi)} u prek ({stamp(st['touch_t'])}) dhe mbajti",
            f"✓ CHOCH: qiri {st['conf']} {stamp(e['close_t'])} u mbyll {f(e['px'])} {up} {f(e['level'])}",
            f"✓ displacement: FVG {f(e['fvg'][0])}–{f(e['fvg'][1])}",
            (f"✓ sweep: {f(e['extreme'])} mori likuiditetin {dn} {f(e['swept_level'])}" if e["swept"]
             else "· pa sweep likuiditeti"),
            f"{'✓' if e['trend'] else '⚠️' if e['trend'] is False else '·'} trendi H4: {trend}"]
        if ev == "late":
            return "\n".join([fail + " (hyrje e vonë)", *checks,
                              f"Por nga {f(e['px'])} me SL {f(e['sl'])}, TP{n} paguan vetëm 1:{e['rr_last']:.1f} "
                              f"(< 1:{MIN_RR:g}). Mos hyr · {when}"])
        limit = e["px"] + (risk if buy else -risk) * CHASE_R
        now_px = f"Tani: Bid {f(e['bid'])}" + (f" · Ask {f(e['ask'])}" if e["ask"] else "")
        return "\n".join([
            f"🟢 {head} · HYR TANI", f"{st['side']} @ {f(e['px'])} (market) · {stamp(e['t'])}",
            f"SL {f(e['sl'])} ({f(risk)} pikë, {dn} ekstremin e reagimit {f(e['extreme'])})", rr,
            "KONFIRMIMI REAL ✅", *checks, now_px,
            f"Hyr vetëm nëse çmimi nuk ka kaluar {f(limit)}; më larg = mos hyr.",
            management(st),
            f"MT5: {'BUY hyn me Ask (Bid + spread)' if buy else 'SL / TP e SELL preken me Ask'}. "
            "Boti nuk hap urdhra."])
    if ev == "cancelled":
        return f"{fail}\nÇmimi preku SL-në {f(st['sl'])} para konfirmimit · {when}. Mos hyr."
    if ev == "broken":
        return f"{fail}\nZona u thye: qiri {st['conf']} u mbyll {f(st['end_px'])} {dn} {f(far)} · {when}. Mos hyr."
    if ev == "no_confirm":
        return f"{fail}\nKonfirmimi nuk erdhi brenda {window} pas prekjes · {when}. Mos hyr."
    if ev == "tp1_first":
        return f"⚪ {head} · SETUP-I MBYLLET pa hyrje\nÇmimi arriti TP1 {f(st['tps'][0])} para konfirmimit · {when}."
    if ev == "expired":
        return f"⚪ {head} · SETUP-I SKADOI\nZona {f(lo)}–{f(hi)} nuk u prek brenda 24 orëve · {when}."
    return trade_text(st, ev, head, when)


def management(st):
    """The management line of an entry, as trade_bar follows it: 1/n at each TP, the stop to BE at TP1, to TP1 at TP2."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    n = len(st["tps"])
    steps = ([f"TP1 → mbyll 1/{n}, SL në BE ({f(st['entry']['px'])})"] + [f"TP2 → mbyll 1/{n}, SL te TP1"] * (n > 2)
             + [f"TP{n} → mbyll pjesën e mbetur"]) if n > 1 else ["TP1 → mbyll gjithçka"]
    return "Menaxhimi: " + " · ".join(steps) + "."


def trade_text(st, ev, head, when):
    """The Telegram message of an open trade's event (trade_bar's): tp1..tpN, sl, be, locked, else the timeout."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    e, n = st["entry"], len(st["tps"])
    total = f"Rezultati i trade-it: {result(st):+.2f}R" + (f" (1/{n} te çdo TP)" if n > 1 else "")
    if ev.startswith("tp"):
        k = int(ev[2:])
        r = abs(st["tps"][k - 1] - e["px"]) / abs(e["px"] - e["sl"])
        if k == n:
            return f"🏆 {head} · TP{k} U ARRIT\nTP{k} {f(st['tps'][k - 1])} · +{r:.2f}R · {when}\n" \
                   f"Trade-i u mbyll plotësisht. {total}"
        move = f"çoje SL-në në BE ({f(e['px'])})" if k == 1 else f"çoje SL-në te TP{k - 1} ({f(st['tps'][k - 2])})"
        return f"✅ {head} · TP{k} U ARRIT\nTP{k} {f(st['tps'][k - 1])} · +{r:.2f}R · {when}\nMbyll 1/{n} dhe {move}."
    if ev == "sl":
        return f"🛑 {head} · SL U PREK\nSL {f(e['sl'])} · −1R · {when}. Trade-i u mbyll me humbje."
    if ev == "be":
        return f"⚖️ {head} · BE U PREK\nÇmimi u kthye te hyrja {f(e['px'])} pas TP1 · {when}. {total}"
    if ev == "locked":
        return f"🔒 {head} · SL TE TP{st['hit'] - 1} U PREK\nPjesa e mbetur u mbyll te {f(st['stop'])} · {when}. {total}"
    return f"⏱ {head} · NDJEKJA MBAROI\n7 ditë pa SL dhe pa TP{n}: boti nuk e ndjek më; vendos vetë në MT5."


def summary(st):
    """One line for the AI: the setup and where it stands."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    line = (f"{st['symbol']} {st['side']} zone {f(st['zone'][0])}-{f(st['zone'][1])} ({st['tf']}, confirmation on "
            f"{st['conf']}), SL {f(st['sl'])}, " + ", ".join(f"TP{i} {f(t)}" for i, t in enumerate(st["tps"], 1))
            + f": {st['status']}")
    if st["status"] == "waiting":
        return line + f", waiting for the zone until {stamp(st['until'], day=True)}"
    if st["status"] == "touched":
        return line + f" since {stamp(st['touch_t'])}" + (f", CHOCH level {f(st['level'])}" if st.get("level") else "")
    if st["status"] == "open":
        e = st["entry"]
        return line + f", entered {f(e['px'])} at {stamp(e['t'])}, stop now {f(st['stop'])}, TPs hit {st['hit']}"
    return line


async def step(root, now, quote_fn, history_fn, trend_fn, send_fn, save_fn):
    """Every 10 s: one look at each setup, then the queued messages, oldest first. quote_fn(symbol) -> (digits, bid,
    ask); history_fn(symbol, tf, count, bid, now) -> candles, the forming one last; trend_fn(symbol, 'LONG' / 'SHORT',
    bid, now) -> True / False (the H4 trend on the trade's side) / None; send_fn(text) -> True when sent."""
    box = ensure_state(root)
    changed = False
    for st in box["setups"]:
        before = json.dumps(st, sort_keys=True)
        try:
            events = await advance(st, now, quote_fn, history_fn, trend_fn)
        except Exception as e:  # one setup's failure (a timeout, a symbol gone) must not hold the others' messages
            log.warning("old sniper %s: %s", st["id"], e)
            continue
        box["outbox"] += [[now, text(st, ev, now)] for ev in events]
        changed |= json.dumps(st, sort_keys=True) != before
    if changed:
        box["setups"][:] = [x for x in box["setups"] if x["status"] in ACTIVE]
        box["outbox"][:] = box["outbox"][-OUTBOX:]
        save_fn()
    await flush(box, now, send_fn, save_fn)


async def flush(box, now, send_fn, save_fn):
    """The queued messages, oldest first, until Telegram refuses one (it is retried at the next look); a message
    that waited 2+ minutes says so."""
    while box["outbox"]:
        queued, msg = box["outbox"][0]
        late = (now - queued) // MIN
        if not await send_fn(f"⚠️ I VONUAR {late} min (Telegram nuk e mori në kohë)\n{msg}" if late >= 2 else msg):
            break
        box["outbox"].pop(0)
        save_fn()
