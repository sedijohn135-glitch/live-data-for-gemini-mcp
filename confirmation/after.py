"""After the decision the agents keep following the setup on live candles and say on Telegram what happened, with
proof from the market (contract.follow_mode says what is followed):

- trade (after ENTER NOW): TP / SL / BE as old.trade_bar manages a trade (1/n at each TP, the SL to BE at TP1, to TP1
  at TP2), the Trade Health Manager's warnings (DANGER at once, CAUTION every 10 min at most), the recovery, the
  half-way milestone of each leg, the False Confirmation Agent's check of the first 30 min; after the SL, the hunt.
- hunt (the SL taken or the zone broken): for 60 min the Manipulation Detector looks for the reclaim. A proven stop
  hunt becomes a new setup (-SH) that every agent judges from zero; otherwise 'not worth following any more', and when
  the SL was never taken a quiet outcome that speaks only if TP1 came anyway (a mistake of the agents is told too).
- retest (a missed move): a new setup on the same zone (-RT), for a pullback.
- outcome (a touched setup that ended without an entry): which came first in the next 24 h, TP1 or the SL.

Every answer of the market pays the agents: box['ledger'][agent] = [right, wrong] from each agent's stance at the
decision (rec['board']), and goes to the scoreboard box['score'] (state.new_score): the win rate of the ENTER NOWs,
the R of the closed trades, and the setups without an entry that would have won (missed) or lost (avoided).
begin() / advance() return actions for the caller: ('send', text) and ('derive', raw setup, text or None).
Read-only like the rest: nothing here can touch an order or a position."""
from old import FOLLOW, flip, result, trade_bar, trade_text
from v6 import stamp

from .agents import accountant, first30, hunter, manager, supervisor
from .contract import DERIVED, MIN, fmt, follow_mode, geo, source_tag
from .orchestrator import View

HUNT_MS = 60 * MIN
OUTCOME_MS = 24 * 60 * MIN
COOLDOWN = 10 * MIN  # between two CAUTION notes of the manager (DANGER goes at once)
NOTES = 15           # manager notes per trade at most
MANUAL = "Vendimi është yti në MT5: bot-i nuk hap, nuk ndryshon dhe nuk mbyll pozicione."


def pay(box, rec, worked, now=None):
    """The accountant pays the books; on a wrong decision the Përgjegjësi explains why, once per setup."""
    first = not rec.get("paid")
    accountant.pay(box, rec, worked, now)
    if not first:
        return
    supervisor.gate_costs(box, rec, worked)
    text = supervisor.post_mortem(rec, worked, box, now)
    if text:
        box["outbox"].append([now or rec.get("updated") or rec["setup"]["timestamp"], text])


def name(st):
    return f"MULTI-AGENT ({source_tag(st)}) · {st['symbol']} {st['direction']} · {st['setupId']}"


def begin(box, rec, ev, snap, now):
    """A record that just ended -> its follow-up in rec['follow'], and the first actions."""
    st, dec, inv = rec["setup"], ev["final"]["finalDecision"], ev["reports"]["invalidation"]
    touched = rec["touch"] is not None
    if touched and dec == "INVALIDATED" and inv.get("invalidationType") == "SL_TOUCHED":
        pay(box, rec, False, now)
    if dec == "MISSED_MOVE":
        pay(box, rec, True, now)  # TP1 traded: the setup worked, without a confirmed entry
    mode = follow_mode(dec, inv.get("invalidationType"), st["setupId"], touched)
    if mode == "trade":
        px = (snap["ask"] if st["direction"] == "BUY" else snap["bid"]) or snap["bid"]  # what a manual entry paid
        rec["follow"] = {"mode": "trade", "until": now + FOLLOW, "seen": now // MIN * MIN - MIN, "m5": 0, "notes": 0,
                         "noteAt": 0, "flags": [], "warned": False, "legs": [], "fcDone": False,
                         "trade": {"side": st["direction"], "digits": st["digits"], "tps": list(st["takeProfits"]),
                                   "stop": st["stopLoss"], "hit": 0, "status": "open", "at": None, "best": px,
                                   "mae": 0.0, "mfe": 0.0, "entryMode": ev["final"].get("entryMode") or "-",
                                   "entry": {"px": px, "t": now, "sl": st["stopLoss"]}}}
    elif mode == "hunt":
        rec["follow"] = {"mode": "hunt", "from": rec["touch"]["t"] if touched else st["timestamp"],
                         "until": now + HUNT_MS, "seen": 0, "why": inv.get("reason") or ""}
    elif mode == "outcome":
        rec["follow"] = {"mode": "outcome", "since": now, "until": now + OUTCOME_MS, "seen": now // MIN * MIN - MIN,
                         "quiet": False}
    elif mode == "retest":
        return [("derive", dict(st, setupId=st["setupId"] + "-RT", source="RETEST", timestamp=now,
                                name="Retest of the zone"), None)]
    return []


def advance(box, rec, snap, now):
    """One look at a followed record on the live snapshot -> actions."""
    return {"trade": trade, "hunt": hunt, "outcome": outcome}[rec["follow"]["mode"]](box, rec, snap, now)


def trade(box, rec, snap, now):
    f, st = rec["follow"], rec["setup"]
    tr, g, acts = f["trade"], geo(st), []
    s, title = g.s, name(st)
    for b in [b for b in snap["m1"] if b[0] > f["seen"]]:
        f["seen"] = b[0]
        fb = flip(b, s)
        if b[0] <= tr["entry"]["t"] < b[0] + MIN:  # the entry minute: its best price may have come before the entry
            fb = (fb[0], fb[1], max(fb[4], tr["entry"]["px"] * s), fb[3], fb[4], fb[5])
        tr["best"] = max(tr["best"] * s, fb[2]) * s
        risk = abs(tr["entry"]["px"] - tr["entry"]["sl"])
        if risk > 0:  # the excursions in R: how far it went against the entry, and how far with it
            first = b[0] == tr["entry"]["t"] // MIN * MIN  # the entry minute's low may predate the entry
            tr["mae"] = min(tr.get("mae", 0.0), 0.0 if first else (fb[3] - tr["entry"]["px"] * s) / risk)
            tr["mfe"] = max(tr.get("mfe", 0.0), (fb[2] - tr["entry"]["px"] * s) / risk)
        for e in trade_bar(tr, fb, s):
            acts.append(("send", trade_text(tr, e, title, stamp(tr["at"] or now))))
            if e in ("tp1", "sl"):
                pay(box, rec, e == "tp1", tr["at"] or now)
        if tr["status"] != "open":
            break
    if tr["status"] != "open":  # closed: SL, BE, the rest at TP1 (locked) or every TP (won)
        accountant.close_trade(box, result(tr), tr["at"] or now)
        accountant.excursion(box, tr.get("mae", 0.0), tr.get("mfe", 0.0), tr.get("entryMode") or "-")
        if acts:  # the owner's answer: what the entry really took, and what it gave back before the target
            acts[-1] = ("send", acts[-1][1] + f"\n📉 Ky trade: MAE {tr.get('mae', 0.0):+.2f}R (kundër hyrjes), "
                                              f"MFE {tr.get('mfe', 0.0):+.2f}R (më së miri).")
    if tr["status"] == "sl" and not st["setupId"].endswith(DERIVED):
        acts[-1] = ("send", acts[-1][1] + "\n👁 Agjentët ndjekin 60 min nëse ishte stop hunt: me prova nga tregu live "
                                          "vjen setup i ri, pa to vjen 'nuk ia vlen më të ndiqet'.")
        rec["follow"] = {"mode": "hunt", "from": tr["entry"]["t"], "until": now + HUNT_MS, "seen": 0,
                         "why": f"the SL {fmt(st['stopLoss'], st['digits'])} was taken after the entry"}
        return acts
    if tr["status"] != "open":
        rec["follow"] = None
        return acts
    if now >= f["until"]:
        rec["follow"] = None
        return acts + [("send", trade_text(tr, "timeout", title, stamp(now)))]
    m5 = snap["m5"]
    if m5 and m5[-1][0] > f["m5"] and m5[-1][0] + 5 * MIN > tr["entry"]["t"]:  # a new M5 closed since the entry
        f["m5"] = m5[-1][0]
        cut = tr["entry"]["t"] - 70 * MIN  # 10+ candles of context for ATR / displacement
        data = {"setup": st, "geo": g, "trade": tr, "now": now, "bid": snap["bid"], "ask": snap["ask"],
                "m1": [flip(b, s) for b in snap["m1"] if b[0] >= cut], "m5": [flip(b, s) for b in m5 if b[0] >= cut]}
        if not f["fcDone"]:
            fc = first30.run(View(data, first30.SPEC.inputs))
            if fc["falseConfirmation"]:
                acts.append(("send", "\n".join([f"❌ {title} · KONFIRMIMI DOLI I RREMË",
                                                *[f"• {x}" for x in fc["proofs"]],
                                                "Konfirmimi i hyrjes u rrëzua në 30 minutat e para: ideja e setup-it "
                                                "nuk vlen më. Nëse s'ke hyrë, mos hyr; nëse ke hyrë, mbyll me dorë "
                                                "ose mbaje vetëm me SL në BE — mos prit TP-në.", MANUAL])))
            f["fcDone"] = fc["falseConfirmation"] or now - tr["entry"]["t"] >= first30.AFTER_MS
        acts += notes(f, manager.run(View(data, manager.SPEC.inputs)), title, now)
    return acts


def notes(f, rep, title, now):
    """The Trade Health Manager's verdict -> the notes worth sending (new signals, recovery, the half-way mark)."""
    out, new = [], [x for x in rep["signals"] if x[0] not in f["flags"]]
    danger = new and rep["health"] == "DANGER"  # at once; a CAUTION waits for the cooldown
    best = f["trade"]["best"] * (1 if f["trade"]["side"] == "BUY" else -1)
    if new and f["notes"] < NOTES and (danger or now - f["noteAt"] >= COOLDOWN):
        out.append(("send", "\n".join(
            [f"{'🔴' if danger else '⚠️'} {title} · MENAXHERI: {'RREZIK' if danger else 'KUJDES'}",
             f"Trade-i tani {rep['rNow']:+.2f}R (më së miri {rep['bestR']:+.2f}R), {rep['progressPct']}% drejt "
             f"{rep['nextTarget']}.", "Prova nga tregu live:", *[f"• {x[1]}" for x in rep["signals"]],
             f"Këshilla: {rep['advice']}.", MANUAL])))
        f.update(flags=sorted({x[0] for x in rep["signals"]} | set(f["flags"])), notes=f["notes"] + 1, noteAt=now,
                 warned=best)
    elif rep["health"] == "HEALTHY" and f["warned"] is not False and best > f["warned"] and f["notes"] < NOTES:
        # recovered = no signal left AND a new best price since the warning (a held low alone can break again)
        out.append(("send", "\n".join([f"💚 {title} · MENAXHERI: TRADE-I U SHËRUA", *[f"• {x}" for x in rep["healthy"]],
                                       f"Plani: {rep['advice']}."])))
        f.update(flags=[], warned=False, notes=f["notes"] + 1, noteAt=now)
    leg = f["trade"]["hit"]
    if rep["health"] == "HEALTHY" and rep["progressPct"] >= 50 and leg not in f["legs"] and f["notes"] < NOTES:
        f["legs"].append(leg)
        f["notes"] += 1
        out.append(("send", "\n".join([f"📈 {title} · GJYSMA E RRUGËS", f"{rep['progressPct']}% drejt "
                                       f"{rep['nextTarget']}, trade-i i shëndetshëm ({rep['rNow']:+.2f}R):",
                                       *[f"• {x}" for x in rep["healthy"]]])))
    return out


def hunt(box, rec, snap, now):
    f, st = rec["follow"], rec["setup"]
    m1 = snap["m1"]
    if not (m1 and m1[-1][0] > f["seen"]) and now < f["until"]:
        return []  # nothing new closed
    f["seen"] = m1[-1][0] if m1 else f["seen"]
    g, d, title = geo(st), st["digits"], name(st)
    data = {"setup": st, "geo": g, "now": now, "hunt": {"from": f["from"], "until": f["until"]},
            "m1": [flip(b, g.s) for b in m1 if b[0] >= f["from"] - 40 * MIN],
            "m5": [flip(b, g.s) for b in snap["m5"] if b[0] >= f["from"] - 70 * MIN]}
    rep = hunter.run(View(data, hunter.SPEC.inputs))
    sl_taken = any(flip(b, g.s)[3] <= g.sl for b in m1 if b[0] >= f["from"])
    if sl_taken and (rep["trapDetected"] or rep["dead"]):
        pay(box, rec, False, now)
    if rep["trapDetected"]:
        new = rep["newSetup"]  # the original setup still gets the market's answer (its TP1 or SL), without a message
        rec["follow"] = None if sl_taken else {"mode": "outcome", "since": now, "until": now + OUTCOME_MS,
                                               "seen": f["seen"], "quiet": True, "silent": True}
        raw = dict(st, setupId=st["setupId"] + "-SH", source="STOP_HUNT", zoneLow=new["zoneLow"],
                   zoneHigh=new["zoneHigh"], entry=new["entry"], stopLoss=new["stopLoss"], invalidation=new["stopLoss"],
                   momentumTrigger=None, timestamp=rep["sweepStart"], timeframe="M5", name="Stop hunt reclaim")
        tps = " · ".join(f"TP{i} {fmt(t, d)}" for i, t in enumerate(st["takeProfits"], 1))
        return [("derive", raw, "\n".join(
            [f"⚡ {title} · STOP HUNT I KAPUR", f"Çmimi fshiu {'SL-në' if sl_taken else 'zonën'} deri te "
             f"{fmt(rep['extreme'], d)} dhe u mbyll përsëri {'mbi' if g.s > 0 else 'nën'} {fmt(rep['level'], d)}. "
             "Provat nga tregu live:",
             *[f"✅ {x}" for x in rep["proofs"]], "",
             f"Setup i ri {raw['setupId']}: zona {fmt(new['zoneLow'], d)}–{fmt(new['zoneHigh'], d)} · hyrja "
             f"{fmt(new['entry'], d)} · SL {fmt(new['stopLoss'], d)} · {tps}",
             "Agjentët e gjykojnë nga zero: ENTER NOW vjen vetëm nëse e konfirmojnë. Hyrja është manuale në MT5 "
             "(bot-i nuk hap trade)."]))]
    if not rep["dead"]:
        return []
    rec["follow"] = None if sl_taken else {"mode": "outcome", "since": now, "until": now + OUTCOME_MS,
                                           "seen": f["seen"], "quiet": True}
    return [("send", "\n".join([f"⛔ {title} · KY SETUP NUK IA VLEN MË TË NDIQET", f"Pse: {rep['deadReason']}.",
                                *([f"Më parë: {f['why']}."] if f["why"] else []),
                                "Gjithçka u invalidua: agjentët e mbyllën ndjekjen e tij. Mos hyr në të."]))]


def outcome(box, rec, snap, now):
    f, st = rec["follow"], rec["setup"]
    g, d = geo(st), st["digits"]
    got = None
    for b in [b for b in snap["m1"] if b[0] > f["seen"]]:
        f["seen"] = b[0]
        fb = flip(b, g.s)
        if fb[3] <= g.sl:  # within one candle the SL counts first
            got = ("SL", b[0])
            break
        if g.tps and fb[2] >= g.tps[0]:
            got = ("TP1", b[0])
            break
    if got is None:
        if now >= f["until"]:
            rec["follow"] = None
        return []
    rec["follow"] = None
    pay(box, rec, got[0] == "TP1", got[1])
    if f.get("silent") or f["quiet"] and got[0] == "SL":
        return []  # the agents called it dead and the market agreed, or the -SH setup speaks for it
    tp1, sl = fmt(st["takeProfits"][0], d), fmt(st["stopLoss"], d)
    what = f"TP1 {tp1} u arrit {stamp(got[1])}, para SL-së {sl}." if got[0] == "TP1" else \
        f"SL {sl} u prek {stamp(got[1])}, para TP1 {tp1}."
    verdict = ("Agjentët e kishin quajtur 'nuk ia vlen më': gabim, i shënuar në llogarinë e agjentëve."
               if f["quiet"] else "Setup-i funksionoi pa hyrjen e agjentëve: i shënuar në llogarinë e tyre (kush tha "
               "AVOID e gaboi)." if got[0] == "TP1" else "Mirë që nuk u hy: kush tha WAIT / AVOID e kishte drejt.")
    return [("send", "\n".join([f"📊 {name(st)} · ÇFARË NDODHI PAS VENDIMIT",
                                f"Vendimi: {rec['decision']} ({rec['state']}) · {stamp(f['since'])}", what, verdict]))]
