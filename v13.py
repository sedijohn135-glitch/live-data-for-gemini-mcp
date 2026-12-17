"""V13 Zero Float Sniper (skill v13-zero-float-sniper): the server fires HYR TANI at the first touch of the AI's entry
zone and follows the trade on Telegram. V13 is Zero Float only: the entry is a LIMIT at the trap's (kurthi) wick
extreme, and waiting for a confirmation would lose the zero float (Turtle Soup Deferred and momentum setups go
to watch_v6).

The AI registers side, kurthi extreme, entry zone, SL, TP1-TP3, invalidation and the unswept BSL / SSL levels of its
pre-check (Bid prices). The server never places an order and never changes a level. Telegram:
- the registration, with the BSL / SSL pre-check: unswept BSL above a SHORT's entry (SSL below a LONG's) is where a
  Stage 2 sweep goes, so it is a warning there and again in HYR TANI (V13 PATCH 01);
- ZONA U PREK -> HYR TANI at the first price at the zone's near edge: the live Bid or a wick of the forming M1 candle,
  seen every 10 s, no close awaited; within 3 h of the registration, else ANULUA. The entry is the near edge, where a
  LIMIT fills. In the registration minute only the live Bid counts: that candle holds prices from before it;
- then the trade, on final M1 candles (a later candle exists, so even the close is final): STAGE 2 SWEEP once, when a
  wick goes beyond the zone's far edge short of the stop; INVALIDATION when an M5 candle (its last M1 candle) closes
  beyond the invalidation: close the trade; TP1-TP3 / SL / BE with old.trade_bar, as the factory follows its trades.
  Within one candle the adverse side comes first. An M5 close beyond the invalidation cannot come before the touch:
  price crosses the zone first.
No trading hours anywhere.
"""
import json
import logging

import old
from v6 import stamp

log = logging.getLogger("v13")
MIN = old.MIN
M5 = 5 * MIN
LIFETIME = 3 * old.HOUR  # the zone must be touched within this, else ANULUA
ACTIVE = ("waiting", "open")
SIDES = {"LONG": "BUY", "SHORT": "SELL"}


def register(root, symbol, digits, bid, now, side, kurthi_extreme, entry_zone_low, entry_zone_high, sl, tps,
             invalidation, bsl_levels, ssl_levels):
    """The AI's Zero Float setup -> summary text; ValueError (nothing stored) when a level is wrong. Replaces the
    symbol's setups not entered yet; an open trade keeps being followed."""
    f = lambda x: f"{x:.{digits}f}"  # noqa: E731
    side = SIDES.get(side.strip().upper())
    if not side:
        raise ValueError("side must be LONG or SHORT")
    s = 1 if side == "BUY" else -1
    tps = [t for t in tps if t]
    if not 0 < entry_zone_low < entry_zone_high:
        raise ValueError("needs 0 < entry_zone_low < entry_zone_high")
    if not tps:
        raise ValueError("needs tp1")
    far, near = sorted((entry_zone_low * s, entry_zone_high * s))  # BUY terms: price comes down to near
    chain = [sl * s, far, near] + [t * s for t in tps]
    if any(b <= a for a, b in zip(chain, chain[1:])):
        raise ValueError("LONG needs sl < entry_zone_low < entry_zone_high < tp1 < tp2 < tp3" if s > 0 else
                         "SHORT needs sl > entry_zone_high > entry_zone_low > tp1 > tp2 > tp3")
    word = "below" if s > 0 else "above"
    if kurthi_extreme * s <= sl * s:
        raise ValueError(f"the SL must be {word} the kurthi extreme {f(kurthi_extreme)}: SL 5-15 pt beyond the wick")
    if invalidation * s > far:
        raise ValueError(f"the invalidation must be at or {word} the zone's far edge {f(far * s)}: an M5 close "
                         "beyond it ends the setup, a wick beyond the zone before it is the Stage 2 sweep")
    if bid * s < far:
        raise ValueError(f"Bid {f(bid)} is already {word} the zone ({f(far * s)}): price ran through it; draw a new "
                         "setup from the candles")
    box = old.ensure_state(root, "v13")
    gone = [x for x in box["setups"] if x["symbol"] == symbol and x["status"] != "open"]
    old_headers = {f"V13 · {x['symbol']} {x['side']}" for x in gone}

    def obsolete_notice(item):
        msg = str(item[1])
        if not any(header in msg for header in old_headers):
            return False
        # Superseded pending setups can only have registration, first-touch, or expiry notices queued.
        return any(term in msg for term in ("Zero Float u regjistrua", "ZONA U PREK → HYR TANI", "ANULUA"))

    box["outbox"][:] = [item for item in box["outbox"] if not obsolete_notice(item)]
    box["setups"] = [x for x in box["setups"] if x not in gone]
    pool = ssl_levels if s > 0 else bsl_levels  # the liquidity on the SL side: where a Stage 2 sweep goes
    st = {"id": f"{symbol}-{now}", "symbol": symbol, "digits": digits, "side": side,
          "zone": [entry_zone_low, entry_zone_high], "kurthi": kurthi_extreme, "sl": sl, "tps": tps,
          "inv": invalidation, "risk": sorted({x for x in pool if x * s < near}, key=lambda x: -x * s),
          "created": now, "until": now + LIFETIME, "checked": now // MIN * MIN + MIN, "status": "waiting",
          "bid0": bid, "replaced": len(gone)}
    box["setups"].append(st)
    box["outbox"].append([now, text(st, "registered", now)])
    return summary(st) + (f"\nIt replaces {len(gone)} earlier {symbol} V13 setup(s) not entered yet." if gone else "")


async def advance(st, now, quote_fn, history_fn):
    """One look at a setup -> its new events [(event, ms)], oldest first."""
    s = 1 if st["side"] == "BUY" else -1
    far, near = sorted(z * s for z in st["zone"])
    if st["status"] == "open" and now < st["checked"] + MIN:
        return []  # no candle can have become final since the last look
    _, bid, ask = await quote_fn(st["symbol"])
    # ponytail: catch-up limited to 300 M1 candles (5 h of downtime)
    got = await history_fn(st["symbol"], "M1", min(300, (now - st["checked"]) // MIN + 3), bid, now)
    bars = [old.flip(b, s) for b in got if b[0] >= st["checked"]]  # BUY terms, oldest first, the forming one last
    if st["status"] == "waiting":
        hit = next((b for b in bars if b[3] <= near and b[0] < st["until"]), None)
        if hit:
            touch = hit[0]
        elif bid and bid * s <= near and now < st["until"]:
            touch = now
        elif now >= st["until"]:
            st["status"] = "expired"
            return [("expired", st["until"])]
        else:
            if len(bars) > 1:  # final candles without a touch: not fetched again
                st["checked"] = bars[-2][0] + MIN
            return []
        t = max(st["checked"], touch // MIN * MIN)  # the trade's first candle, never the registration minute
        st["entry"] = {"px": st["zone"][1] if s > 0 else st["zone"][0], "t": t, "sl": st["sl"], "bid": bid, "ask": ask}
        st.update(status="open", touch_t=touch, checked=t, stop=st["sl"], hit=0)
        return [("entered", touch)]  # the trade from the next look, so HYR TANI never waits on another fetch
    out, inv = [], st["inv"] * s
    for b, later in zip(bars, bars[1:]):  # a candle with a later one is final
        if b[0] == st["touch_t"] // MIN * MIN:  # the touch candle: its favourable wick may predate the touch
            b = (*b[:2], min(b[2], near), *b[3:])
        st["checked"] = b[0] + MIN
        if "stage2" not in st and st["stop"] * s < b[3] < far:
            st["stage2"] = b[3] * s
            out.append(("stage2", b[0]))
        out += [(ev, b[0]) for ev in old.trade_bar(st, b, s)]
        if st["status"] != "open":
            break
        if later[0] >= b[0] // M5 * M5 + M5 and b[4] < inv:  # b closed its M5 candle beyond the invalidation
            st.update(status="invalidated", end_px=b[4] * s)
            out.append(("invalidated", b[0] + MIN))
            break
    if st["status"] == "open" and now - st["entry"]["t"] >= old.FOLLOW:
        st["status"] = "timeout"
        out.append(("timeout", now))
    return out


def text(st, ev, at):
    """The Telegram message of an event at `at` (ms), in the user's Albanian."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    buy, n = st["side"] == "BUY", len(st["tps"])
    s = 1 if buy else -1
    lo, hi = st["zone"]
    near, far = (hi, lo) if buy else (lo, hi)
    dn = "nën" if buy else "mbi"  # beyond the entry, on the SL side
    head, when, pool = f"V13 · {st['symbol']} {st['side']}", stamp(at), "SSL" if buy else "BSL"
    inv = f"Invalidimi: M5 mbyllet {dn} {f(st['inv'])}"
    level = lambda x: f(x) + (" (përtej SL-së)" if (x - st["sl"]) * s <= 0 else "")  # noqa: E731
    check = (f"⚠️ PRE-CHECK: {pool} e papastruar {dn} hyrjen {f(near)}: {', '.join(map(level, st['risk']))} → "
             "rrezik STAGE 2 SWEEP" if st["risk"] else f"✓ PRE-CHECK: asnjë {pool} e listuar {dn} hyrjen {f(near)}")
    if ev == "registered":
        return "\n".join([
            f"📝 {head} · Zero Float u regjistrua", f"Zona {f(lo)}–{f(hi)} · Kurthi {f(st['kurthi'])} · SL {f(st['sl'])}",
            " · ".join(f"TP{i} {f(t)}" for i, t in enumerate(st["tps"], 1)), inv, check, f"Bid {f(st['bid0'])} · {when}",
            "Boti ndjek:",
            f"1) 🟢 HYR TANI në prekjen e parë të {f(near)} (wick, pa pritur mbylljen), deri {stamp(st['until'])}; "
            "pa prekje → ANULUA;",
            f"2) ⚠️ STAGE 2 SWEEP kur çmimi kalon {dn} {f(far)} pa mbyllje M5 {dn} {f(st['inv'])};",
            f"3) ⛔ INVALIDATION kur M5 mbyllet {dn} {f(st['inv'])} → mbyll trade-in; pastaj TP1–TP{n} / SL."]
            + ([f"(Zëvendëson {st['replaced']} setup V13 të pa-hyrë.)"] if st["replaced"] else []))
    if ev == "entered":
        e = st["entry"]
        risk = abs(e["px"] - e["sl"])
        return "\n".join([
            f"🟢 {head} · ZONA U PREK → HYR TANI",
            f"Zero Float: {st['side']} @ {f(e['px'])} (prekja e parë e zonës {f(lo)}–{f(hi)}) · {when}",
            f"SL {f(e['sl'])} ({f(risk)} pikë, {dn} kurthin {f(st['kurthi'])})",
            " · ".join(f"TP{i} {f(t)} (1:{abs(t - e['px']) / risk:.1f})" for i, t in enumerate(st["tps"], 1)),
            check, inv + " → dil.",
            *([f"Tani: Bid {f(e['bid'])}" + (f" · Ask {f(e['ask'])}" if e["ask"] else "")] if e["bid"] else []),
            f"Hyr vetëm nëse çmimi nuk ka kaluar {f(e['px'] + s * risk * old.CHASE_R)}; më larg = mos hyr.",
            old.management(st),
            f"MT5: {'BUY hyn me Ask (Bid + spread)' if buy else 'SL / TP e SELL preken me Ask'}. Boti nuk hap urdhra."])
    if ev == "stage2":
        e, x = st["entry"], st["stage2"]
        taken = [f(v) for v in st["risk"] if (x - v) * s <= 0]
        left = [level(v) for v in st["risk"] if (x - v) * s > 0]
        pools = ([f"{pool} e marrë: {', '.join(taken)}"] if taken else []) + \
                ([f"ende e papastruar: {', '.join(left)}"] if left else [])
        kurthi = "u kalua" if (x - st["kurthi"]) * s < 0 else "mbajti"
        return "\n".join([
            f"⚠️ {head} · STAGE 2 SWEEP", f"Çmimi shkoi te {f(x)}, {dn} zonën {f(lo)}–{f(hi)} · {when}",
            *([" · ".join(pools)] if pools else []),
            f"DD −{abs(x - e['px']) / abs(e['px'] - e['sl']):.2f}R · SL {f(e['sl'])} i paprekur · "
            f"kurthi {f(st['kurthi'])} {kurthi}",
            f"Teza mban derisa asnjë M5 të mos mbyllet {dn} {f(st['inv'])} (invalidimi)."])
    if ev == "invalidated":
        return "\n".join([
            f"⛔ {head} · INVALIDATION", f"M5 u mbyll {f(st['end_px'])} {dn} {f(st['inv'])} · {when}",
            f"Teza Zero Float dështoi: mbyll trade-in tani, mos prit SL-në {f(st['sl'])}.",
            f"Rezultati i trade-it: {old.result(dict(st, stop=st['end_px'])):+.2f}R"])
    if ev == "expired":
        return (f"⚪ {head} · ANULUA\nZona {f(lo)}–{f(hi)} nuk u prek brenda {LIFETIME // old.HOUR} orëve · {when}. "
                "Mos hyr; fshi LIMIT-in nëse e ke vendosur.")
    return old.trade_text(st, ev, head, when)


def summary(st):
    """One line for the AI: the setup and where it stands, then the pre-check warning."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    buy = st["side"] == "BUY"
    lo, hi = st["zone"]
    line = (f"{st['symbol']} {st['side']} Zero Float zone {f(lo)}-{f(hi)}, kurthi {f(st['kurthi'])}, SL {f(st['sl'])}, "
            + ", ".join(f"TP{i} {f(t)}" for i, t in enumerate(st["tps"], 1))
            + f", invalidation an M5 close {'below' if buy else 'above'} {f(st['inv'])}: {st['status']}")
    if st["status"] == "waiting":
        line += f", HYR TANI at the first touch of {f(hi if buy else lo)} until {stamp(st['until'], day=True)}"
    elif st["status"] == "open":
        line += (f", entered {f(st['entry']['px'])} at {stamp(st['touch_t'])}, stop now {f(st['stop'])}, TPs hit "
                 f"{st['hit']}" + (f", STAGE 2 swept to {f(st['stage2'])}" if "stage2" in st else ""))
    if st["risk"]:
        line += (f"\nPRE-CHECK WARNING: unswept {'SSL below' if buy else 'BSL above'} the entry: "
                 + ", ".join(f(x) for x in st["risk"]) + ". A Stage 2 sweep goes there (V13 PATCH 01: the zone must sit "
                 "beyond all free liquidity, or wait for its sweep): tell the user.")
    return line


async def step(root, now, quote_fn, history_fn, send_fn, save_fn, muted_fn=None):
    """Every 10 s: one look at each setup, then the queued messages, oldest first. A setup followed by the live
    factory (st['factory']) goes to muted_fn; pre-merge setups not tracked by the factory keep sending via send_fn."""
    box = old.ensure_state(root, "v13")
    mute = muted_fn if muted_fn and muted_fn is not send_fn else None
    changed = False
    for st in list(box["setups"]):
        if not any(current is st for current in box["setups"]):
            continue  # a fresh analysis removed this waiting setup during another network fetch
        before = json.dumps(st, sort_keys=True)
        try:
            events = await advance(st, now, quote_fn, history_fn)
        except Exception as e:  # one setup's failure (a timeout, a symbol gone) must not hold the others' messages
            log.warning("v13 %s: %s", st["id"], e)
            continue
        if not any(current is st for current in box["setups"]):
            continue
        msgs = [text(st, ev, at) for ev, at in events]
        if mute and st.get("factory"):
            for m in msgs:
                await mute(m)
        else:
            box["outbox"] += [[now, m] for m in msgs]
        changed |= json.dumps(st, sort_keys=True) != before
    if changed:
        box["setups"][:] = [x for x in box["setups"] if x["status"] in ACTIVE]
        box["outbox"][:] = box["outbox"][-old.OUTBOX:]
        save_fn()
    await old.flush(box, now, send_fn, save_fn)
