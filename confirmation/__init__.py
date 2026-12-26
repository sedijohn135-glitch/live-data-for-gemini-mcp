"""Multi-Agent Confirmation (quality first) for MULTISNIPER07 v6.0 and V13 Zero Float setups.

30 deterministic agents (confirmation/agents/) judge each Master V6 or V13 setup on live IC Markets data every
CONFIRMATION_AGENT_INTERVAL_MS, the Final Decision Agent alone decides (ENTER NOW, WAIT, AVOID, INVALIDATED,
CANCELLED, EXPIRED or MISSED_MOVE) and the Final Inspector checks the product before it is sent. After the decision the
agents keep following (confirmation/after.py): the trade to TP / SL / BE with the Trade Health Manager and the First 30
Minutes Guard, the stop hunt that turns into a new setup or a dead one (Stop Hunt Agent), what the market did after a
'no entry', and the Accountant's books. Telegram is the bridge: the human reads the message and, only if they decide
to, enters manually in MT5 Mobile. The system never trades: no order, no execution, no position change, no MT5 / cTrader
execution (there is no broker code in this package at all).

main.py calls ensure_state at start, on_register / on_register_v13 after watch_v6 / watch_v13, on_clear / on_clear_v13
after clear_v6 / clear_v13, muted() around v6 and factory-tracked v13 messages, run(deps) as a background task, and
status_text / health for the read-only views."""
import asyncio
import logging

from old import flush, is_v6_enter_now_text
from v6 import stamp

from . import after, orchestrator, state
from .agents import ALL, accountant, intake, supervisor
from .config import settings
from .contract import MIN, is_v13, source_tag
from .market import Market
from .orchestrator import View

log = logging.getLogger("confirmation")
LAST = {}  # setupId -> the latest evaluation's verdicts, in memory, for the status view
JOURNAL = state.Journal(None)  # run() points it at DATA_DIR/confirmation.jsonl
AGENT_KEYS = ("zoneTouch", "priceAction", "marketStructure", "liquidity", "momentum", "riskReward", "invalidation",
              "session", "news", "spread", "feed", "intermarket", "manipulation", "patterns", "htf", "historian",
              "ltf", "falseConfirm", "volatility")


def ensure_state(root):
    return state.ensure_state(root)


def from_v6(symbol, watch, sc):
    """A v6 scenario (as v6.register stores it) -> the raw setup the Setup Intake Agent checks.

    Fixed 0.5R momentum triggers are permanently removed: momentumTrigger is always None.
    Legacy v0 scenarios lacking a structured v6.0 execution contract are tagged legacyContract=True
    and blocked from emitting ENTER NOW unless CONFIRMATION_ALLOW_LEGACY_V6 is explicitly enabled
    for historical unit tests.
    """
    return {"setupId": f"{watch['id']}:{sc['slot']}", "source": "MASTER_V6", "pair": symbol, "direction": sc["side"],
            "zoneLow": sc["zone"][0], "zoneHigh": sc["zone"][1], "entry": sc["entry"], "stopLoss": sc["sl"],
            "takeProfits": list(sc["tps"]), "invalidation": sc["inv"], "momentumTrigger": None,
            "invalidationInput": sc.get("invalidation_input"),
            "invalidationSource": sc.get("invalidation_source"),
            "legacyContract": bool(sc.get("contract_version") == "legacy_v0" or sc.get("non_executable")),
            "notBefore": sc.get("not_before"), "notAfter": sc.get("not_after"), "requireMss": sc.get("require_mss", False),
            "requiredSweep": sc.get("required_sweep"), "requiredIfvgLevel": sc.get("required_ifvg_level"),
            "timestamp": watch["created"], "timeframe": "H1", "digits": watch["digits"], "name": sc.get("name", "")}


def from_v13(symbol, watch, sc=None):
    """A V13 Zero Float setup (as v13.register stores it) -> the raw setup the Setup Intake Agent checks."""
    st = sc or watch
    raw_side = str(st.get("side") or st.get("direction") or "").strip().upper()
    buy = raw_side in ("BUY", "LONG")
    direction = "BUY" if buy else ("SELL" if raw_side in ("SELL", "SHORT") else raw_side)
    s = 1 if buy else -1
    lo, hi = (st["zone"][0], st["zone"][1]) if "zone" in st else (st["entry_zone_low"], st["entry_zone_high"])
    far = min(lo * s, hi * s)
    sl = float(st["sl"])
    kurthi = st.get("kurthi", st.get("kurthi_extreme"))
    raw_inv = st.get("inv", st.get("invalidation"))
    fits = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and sl * s <= x * s <= far  # noqa: E731
    inv = kurthi if fits(kurthi) else raw_inv if fits(raw_inv) else sl
    sid = str(st.get("id") or watch.get("id") or f"{symbol}-{st.get('created') or watch.get('created')}")
    setup_id = sid if sid.startswith("V13-") else f"V13-{sid}"
    return {"setupId": setup_id, "source": "V13", "pair": symbol, "direction": direction,
            "zoneLow": lo, "zoneHigh": hi, "entry": hi if buy else lo, "stopLoss": sl,
            "takeProfits": [t for t in st.get("tps") or [] if t], "invalidation": inv, "momentumTrigger": None,
            "timestamp": st.get("created", watch.get("created")), "timeframe": "M5",
            "digits": st.get("digits", watch.get("digits", 2)), "name": st.get("name", "Zero Float")}


def register(box, raw, now, cfg):
    """The Setup Intake Agent's check; a valid setup becomes a record waiting for its zone.
    -> (record or None, report)."""
    rep = intake.run(View({"raw": raw, "now": now, "maxAgeMin": cfg.max_age_min}, intake.SPEC.inputs))
    normalized = rep.get("setup") or {}
    invalidation_input = normalized.get("invalidationInput")
    if invalidation_input is None:
        invalidation_input = raw.get("invalidationInput")
    if invalidation_input is None:
        invalidation_input = raw.get("invalidation")
    JOURNAL.write(
        "intake", setupId=raw.get("setupId"), status=rep["status"], summary=rep["summary"],
        invalidationInput=invalidation_input, invalidationStored=normalized.get("invalidation"),
        invalidationSource=normalized.get("invalidationSource") or raw.get("invalidationSource"),
    )
    if rep["rejected"]:
        return None, rep
    rec = state.new_record(rep, now)
    box["records"][rec["id"]] = rec
    accountant.made(box, "registered", now)
    return rec, rep


def _drop_pending_for(box, records):
    """Discard unsent confirmation alerts belonging to analyses replaced by a fresh one; retain other symbols/sources."""
    records = list(records)
    ids = {str(value) for rec in records for value in (rec.get("id"), rec.get("setup", {}).get("setupId")) if value}
    announcements = {(rec["setup"]["symbol"], source_tag(rec)) for rec in records}

    def obsolete(item):
        text = str(item[1])
        if any(identifier in text for identifier in ids):
            return True
        first = text.splitlines()[0] if text else ""
        return any(f"Pair: {symbol}" in text and first.startswith("👁 MULTI-AGENT CONFIRMATION")
                   and f"· {source}" in first for symbol, source in announcements)

    keys = ("outbox", state.CONSOLIDATED_V13_OUTBOX)
    before = sum(len(box.get(key) or []) for key in keys)
    for key in keys:
        if key in box:
            box[key][:] = [item for item in box[key] if not obsolete(item)]
    return before - sum(len(box.get(key) or []) for key in keys)


def _cancel(box, rec, reason, now, notify=True):
    fin, text = orchestrator.cancel_message(rec, reason)
    if state.cancel(box, rec, reason, now, fin, text, notify=notify):
        JOURNAL.write("cancelled", setupId=rec["id"], reason=reason)
        return True
    return False


def announce(box, now, cfg, note=""):
    """Telegram: the agents now follow these setups, one message per analysis with the time it was sent. Records
    registered before this message existed get it at the next start. -> True when a message was queued."""
    groups = {}
    for rec in box["records"].values():
        if rec["state"] not in state.TERMINAL and not rec.get("announced"):
            if rec.get("shadowCorrelationId"):
                # A correlated legacy record tracks a Unified contract (shadowComparisonId):
                # Unified owns the single authoritative registration acknowledgement for it
                # ("SETUP REGISTERED — WATCHING"). The legacy follow notice must not send a
                # second monitoring acknowledgement or label this pipeline as the analysis
                # source; monitoring/state evaluation of the record itself is unchanged.
                rec["announced"] = True
                continue
            groups.setdefault(rec["id"].rsplit(":", 1)[0], []).append(rec)
    for recs in groups.values():
        st, src = recs[0]["setup"], source_tag(recs[0])
        lines = [f"👁 MULTI-AGENT CONFIRMATION — AGJENTËT PO NDJEKIN TREGUN · {src}", "", f"Pair: {st['symbol']}",
                 f"Setup-i i analizës ({st['source']}) u dërgua: {stamp(st['timestamp'], day=True)}"]
        for rec in recs:
            s, d = rec["setup"], rec["setup"]["digits"]
            tps = " · ".join(f"TP{i} {t:.{d}f}" for i, t in enumerate(s["takeProfits"], 1))
            slot = rec["id"].rsplit(":", 1)[1] if ":" in rec["id"] else "V13"
            lines.append(f"{slot} {s['direction']} · zona {s['zoneLow']:.{d}f}–"
                         f"{s['zoneHigh']:.{d}f} · SL {s['stopLoss']:.{d}f} · {tps} · Setup ID: {rec['id']}")
            rec["announced"] = True
        lines += [note] if note else []
        lines += [f"Ndiqen deri: {stamp(st['timestamp'] + cfg.max_age_min * MIN, day=True)}", "",
                  ("Mesazhi tjetër vjen kur çmimi prek një zonë. ENTER NOW vjen vetëm kur agjentët e konfirmojnë; "
                   "hyrja është manuale në MT5 (bot-i nuk hap trade).")]
        box["outbox"].append([now, "\n".join(lines)])
        JOURNAL.write("announced", setupIds=[r["id"] for r in recs])
    del box["outbox"][:-state.OUTBOX]
    return bool(groups)


def on_register(root, symbol, watch, now):
    """After watch_v6: the symbol's v6 scenarios replace its earlier v6 ones in the confirmation, and Telegram hears
    that the agents follow the new ones. -> text for the AI."""
    cfg = settings()
    box = ensure_state(root)
    old_records = [r for r in box["records"].values() if r["setup"]["pair"] == symbol and not is_v13(r)
                   and (r["state"] not in state.TERMINAL or
                        (r.get("follow") and r["follow"].get("mode") != "trade"))]
    _drop_pending_for(box, old_records)
    replaced = sum(_cancel(box, rec, "replaced by a new Master V6 analysis", now, notify=False)
                   for rec in old_records if rec["state"] not in state.TERMINAL)
    unfollow(box, symbol, v13=False)
    if not cfg.enabled:
        return ("\nMulti-agent confirmation is OFF; no confirmation alerts will be generated. "
                "Enable CONFIRMATION_SYSTEM_ENABLED=true in Railway Variables, set CONFIRMATION_MODE=live, "
                "and redeploy. The analysis tool must then call watch_v6 again to register scenarios.")
    lines = [f"\nMulti-agent confirmation ({cfg.mode}): {len(ALL)} agents confirm each scenario on live data; "
             "Telegram says ENTER NOW only when the Final Decision Agent confirms (manual MT5 entry: the bot places "
             "no order)."
             + (" v6's own Telegram messages are off while it runs live." if cfg.mode == "live" else "")]
    for sc in watch["scenarios"]:
        raw = from_v6(symbol, watch, sc)
        if raw.get("legacyContract") and not getattr(cfg, "allow_legacy_v6", False):
            lines.append(
                f"- {sc['slot']} {sc['side']}: LEGACY_V0 NON-EXECUTABLE (missing structured execution_json contract; "
                "cannot emit REAL CONFIRMATION — ENTER NOW)"
            )
            continue
        rec, rep = register(box, raw, now, cfg)
        lines.append(f"- {sc['slot']} {sc['side']}: " + (f"{rec['state']} (intake {rep['summary']})" if rec
                                                         else f"REJECTED by the intake agent: {rep['summary']}"))
    if announce(box, now, cfg, f"Zëvendëson analizën e mëparshme të {symbol}." if replaced else ""):
        lines.append("Telegram: the agents' follow notice is queued.")
    return "\n".join(lines)


def on_register_v13(root, symbol, st, now):
    """After watch_v13: the symbol's V13 setup replaces its earlier V13 ones in the confirmation (leaving v6 alone),
    marks st as factory-tracked, and mutes V13's own registration message while live. -> text for the AI."""
    cfg = settings()
    box = ensure_state(root)
    old_records = [r for r in box["records"].values() if r["setup"]["pair"] == symbol and is_v13(r)
                   and (r["state"] not in state.TERMINAL or
                        (r.get("follow") and r["follow"].get("mode") != "trade"))]
    _drop_pending_for(box, old_records)
    replaced = sum(_cancel(box, rec, "replaced by a new V13 analysis", now, notify=False)
                   for rec in old_records if rec["state"] not in state.TERMINAL)
    unfollow(box, symbol, v13=True)
    if not cfg.enabled:
        return ("\nMulti-agent confirmation is OFF; no confirmation alerts will be generated. "
                "Enable CONFIRMATION_SYSTEM_ENABLED=true in Railway Variables, set CONFIRMATION_MODE=live, "
                "and redeploy. The analysis tool must then call watch_v13 again to register setups.")
    rec, rep = register(box, from_v13(symbol, st), now, cfg)
    st["factory"] = True
    if cfg.mode == "live":
        outbox = (root.get("v13") or {}).get("outbox") or []
        head = f"V13 · {st['symbol']} {st['side']} · Zero Float u regjistrua"
        for i in range(len(outbox) - 1, -1, -1):
            if outbox[i][0] == st.get("created") and head in outbox[i][1]:
                _, text = outbox.pop(i)
                log.info("v13 message kept off Telegram (multi-agent confirmation is live): %s", text.splitlines()[0])
                JOURNAL.write("v13_muted", text=text)
                break
    lines = [f"\nMulti-agent confirmation ({cfg.mode}): {len(ALL)} agents confirm the V13 setup on live data; "
             "Telegram says ENTER NOW only when the Final Decision Agent confirms (manual MT5 entry: the bot places "
             "no order)."
             + (" V13's own Telegram messages for this setup are off while it runs live."
                if cfg.mode == "live" else ""),
             f"- V13 {st['side']}: " + (f"{rec['state']} (intake {rep['summary']})" if rec
                                        else f"REJECTED by the intake agent: {rep['summary']}")]
    if announce(box, now, cfg, f"Zëvendëson analizën e mëparshme V13 të {symbol}." if replaced else ""):
        lines.append("Telegram: the agents' follow notice is queued.")
    return "\n".join(lines)


def on_clear(root, symbol, now):
    """After clear_v6: only the symbol's v6 setups are cancelled (V13 stays untouched). -> text for the AI."""
    if not settings().enabled:
        return ""
    box = ensure_state(root)
    pending = [r for r in box["records"].values() if r["setup"]["pair"] == symbol and not is_v13(r)
               and r["state"] not in state.TERMINAL]
    _drop_pending_for(box, pending)
    n = sum(_cancel(box, r, "cleared with clear_v6", now) for r in pending)
    unfollow(box, symbol, v13=False)
    return f" Multi-agent confirmation: {n} setup(s) cancelled." if n else ""


def on_clear_v13(root, symbol, now):
    """After clear_v13: only the symbol's V13 setups are cancelled (v6 stays untouched). -> text for the AI."""
    if not settings().enabled:
        return ""
    box = ensure_state(root)
    pending = [r for r in box["records"].values() if r["setup"]["pair"] == symbol and is_v13(r)
               and r["state"] not in state.TERMINAL]
    _drop_pending_for(box, pending)
    n = sum(_cancel(box, r, "cleared with clear_v13", now) for r in pending)
    unfollow(box, symbol, v13=True)
    return f" Multi-agent confirmation: {n} V13 setup(s) cancelled." if n else ""


def unfollow(box, symbol, v13=False):
    """A new analysis (or clear) ends that source's stop-hunt / outcome watches; a trade is followed to its end."""
    for r in box["records"].values():
        if r["setup"]["pair"] == symbol and is_v13(r) == v13 and r.get("follow") and r["follow"]["mode"] != "trade":
            r["follow"] = None


def _queue_trusted_v13(box, text, now):
    outbox = box.setdefault(state.CONSOLIDATED_V13_OUTBOX, [])
    outbox.append([now, text])
    del outbox[:-state.OUTBOX]


def act(box, rec, actions, now, cfg):
    """The follow-up's actions: a message to queue, or a new setup born from it (a stop hunt, a retest)."""
    correlated = state.is_unified_correlated(box, rec)
    consolidated = getattr(cfg, "consolidated_single_authority", False)
    consolidated_v6 = consolidated and not is_v13(rec)
    consolidated_v13 = consolidated and is_v13(rec)
    for a in actions:
        if a[0] == "send":
            if correlated or (consolidated_v6 and is_v6_enter_now_text(a[1])):
                # Task 21: follow-up/after messages (trade health, stop hunt, outcome, retest)
                # for a Unified-correlated record stay internal - Unified owns every
                # user-facing lifecycle notification. Evaluation/persistence is unchanged.
                # Consolidated mode additionally suppresses independent V6 entry tickets.
                JOURNAL.write("follow_suppressed", setupId=rec["id"], text=a[1])
                continue
            if consolidated_v13 and is_v6_enter_now_text(a[1]):
                _queue_trusted_v13(box, a[1], now)
            else:
                box["outbox"].append([now, a[1]])
            JOURNAL.write("follow", setupId=rec["id"], text=a[1])
            continue
        raw, text = a[1], a[2]
        new, rep = register(box, raw, now, cfg)
        if new:
            new.update(announced=True, quietTouch=raw["source"] == "STOP_HUNT", origin=rec["id"])
        elif text:
            text += f"\n(Setup-i i ri u refuzua nga agjenti i hyrjes: {rep['summary']})"
        if text and not correlated:
            # The derived setup dict copies shadowCorrelationId, so the derived record itself
            # is correlated too - Unified owns its notifications as well (Task 21).
            if consolidated_v6 and is_v6_enter_now_text(text):
                JOURNAL.write("follow_suppressed", setupId=rec["id"], text=text)
            elif consolidated_v13 and is_v6_enter_now_text(text):
                _queue_trusted_v13(box, text, now)
            else:
                box["outbox"].append([now, text])
        JOURNAL.write("derived", setupId=raw["setupId"], origin=rec["id"], accepted=bool(new), text=text)
    del box["outbox"][:-state.OUTBOX]


def muted(send, source="v6"):
    """A bot's own Telegram while this system runs live: its single-rule HYR TANI would bypass the multi-agent decision
    (no single agent may decide an entry). In simulation mode the bot keeps sending, as before."""
    cfg = settings()
    if not (cfg.enabled and cfg.mode == "live"):
        return send

    async def off(text):
        log.info("%s message kept off Telegram (multi-agent confirmation is live): %s", source, text.splitlines()[0])
        JOURNAL.write(f"{source}_muted", text=text)  # kept whole, to compare with the agents later
        return True
    return off


def step(box, snaps, cfg, now):
    """One evaluation of every active setup whose symbol has a snapshot (the live loop and the simulation).
    -> True when the stored state changed."""
    changed, stuck = False, {}
    report = accountant.month_end(box, now, cfg)
    if report:  # the month changed in Tirana: the closed month's report, once
        box["outbox"].append([now, report])
        del box["outbox"][:-state.OUTBOX]
        changed = True
    staff = supervisor.sheet(box, cfg.bench, now)
    daily = accountant.losses_today(box, now)  # a losing day tightens the next entry (the cool-down gate)
    for note in supervisor.discipline(box, staff):  # probation, a removal proposal, back from probation
        box["outbox"].append([now, note])
        del box["outbox"][:-state.OUTBOX]
        changed = True
    for rec in [r for r in box["records"].values() if r["state"] not in state.TERMINAL]:
        snap = snaps.get(rec["setup"]["pair"])
        if snap is None:
            if rec.get("gateSince") is not None:
                rec.update(gateSince=None, gateBar=None, gateLast=None)
                changed = True
            continue
        try:
            ev = orchestrator.evaluate(rec, snap, cfg, now, staff, daily)
            stuck.update(supervisor.stuck(ev))
            defects = supervisor.spot_check(box, rec, ev, snap, cfg, now, staff, orchestrator.LINE, orchestrator.rerun)
            if defects:
                changed = True
                JOURNAL.write("spot_check", setupId=rec["id"], defects=defects)
            out = state.apply(box, rec, ev, now, cfg)
            if out and rec["state"] in state.TERMINAL:  # the decision ended the setup: what the agents follow now
                act(box, rec, after.begin(box, rec, ev, snap, now), now, cfg)
        except Exception:
            if rec.get("gateSince") is not None:
                rec.update(gateSince=None, gateBar=None, gateLast=None)
                changed = True
            log.exception("confirmation %s", rec["id"])
            stuck[rec["id"]] = "vlerësimi u rrëzua (shih log-un)"
            continue
        fin = ev["final"]
        LAST[rec["id"]] = {"t": now, "verdicts": state.verdicts(ev), "failed": fin["failedGates"]}
        if out:
            changed = True
            inv = ev["reports"]["invalidation"]
            JOURNAL.write(
                "decision", setupId=rec["id"], **out, reasons=fin["mainReasons"], failed=fin["failedGates"],
                agents=state.verdicts(ev), inspector=ev["inspection"]["summary"],
                invalidationInput=rec["setup"].get("invalidationInput"),
                invalidationStored=rec["setup"].get("invalidation"),
                invalidationSource=rec["setup"].get("invalidationSource"),
                invalidationEvent={k: inv.get(k) for k in
                                   ("invalidated", "invalidationType", "invalidationTs", "invalidationTimeframe", "reason",
                                    "preEntrySLTouched", "preEntrySLTs")},
                message=ev["message"] if out["notified"] else None,
            )
    for rec in [r for r in box["records"].values() if r.get("follow")]:
        snap = snaps.get(rec["setup"]["pair"])
        if snap is None:
            continue
        mark = (rec["follow"].get("seen"), rec["follow"].get("m5"))
        try:
            acts = after.advance(box, rec, snap, now)
        except Exception:
            log.exception("confirmation follow-up %s", rec["id"])
            stuck[rec["id"]] = "ndjekja pas vendimit u rrëzua (shih log-un)"
            continue
        act(box, rec, acts, now, cfg)
        changed = changed or bool(acts) or not rec.get("follow") \
            or mark != (rec["follow"].get("seen"), rec["follow"].get("m5"))
    halt = supervisor.line(box, stuck, now)
    if halt:  # the Përgjegjësi stops the line, or starts it again
        box["outbox"].append([now, halt])
        del box["outbox"][:-state.OUTBOX]
        changed = True
    return state.prune(box, now) or changed


async def send_loop(deps, cfg, box):
    """The outbox, oldest first, every 2 s; Telegram failures are retried and a late message says how late
    (old.flush). Simulation mode: messages only go to the log."""
    async def logged(text):
        log.info("[simulation mode] not sent to Telegram:\n%s", text)
        JOURNAL.write("message", mode="simulation", text=text)
        return True
    send = deps.telegram if cfg.mode == "live" else logged
    v13_send = getattr(deps, "telegram_v13", send) if cfg.mode == "live" else send
    while True:
        await asyncio.sleep(2)
        if box["outbox"] or box.get(state.CONSOLIDATED_V13_OUTBOX):
            try:
                if box["outbox"]:
                    await flush(box, deps.now(), send, deps.save,
                                consolidated_single_authority=getattr(cfg, "consolidated_single_authority", False))
                if box.get(state.CONSOLIDATED_V13_OUTBOX):
                    # This queue is writable only by trusted V13 record paths.  Its explicit
                    # sender is not a title/source-label exemption in generic transport.
                    await flush(box, deps.now(), v13_send, deps.save,
                                outbox_key=state.CONSOLIDATED_V13_OUTBOX)
            except Exception:
                log.exception("confirmation telegram")


async def run(deps):
    """The background task: every CONFIRMATION_AGENT_INTERVAL_MS, a snapshot per symbol and an evaluation per active
    setup. deps: state, save, quote, history, trend, news, telegram, ready, now, log_path."""
    global JOURNAL
    cfg = settings()
    if not cfg.enabled:
        log.info("multi-agent confirmation off (CONFIRMATION_SYSTEM_ENABLED is not true)")
        return
    JOURNAL = state.Journal(deps.log_path)
    box = ensure_state(deps.state)
    market = Market(deps, cfg.max_age_min, cfg.smt_pairs)
    log.info("multi-agent confirmation on: %s mode, ENTER >= %d, WAIT >= %d, confidence >= %d, core >= %d/5, "
             "conflict <= %s, every %d ms, setups expire after %d min", cfg.mode, cfg.enter_score, cfg.wait_score,
             cfg.min_confidence, cfg.min_core_supporters, cfg.max_conflict, cfg.interval_ms, cfg.max_age_min)
    if announce(box, deps.now(), cfg):
        deps.save()
    sender = asyncio.create_task(send_loop(deps, cfg, box))
    try:
        while True:
            await asyncio.sleep(cfg.interval_ms / 1000)
            if not deps.ready():
                continue
            try:
                now = deps.now()
                active = {r["setup"]["pair"] for r in box["records"].values()
                          if r["state"] not in state.TERMINAL or r.get("follow")}
                snaps = {s: await market.snapshot(s, now) for s in sorted(active)}
                if step(box, snaps, cfg, now):
                    deps.save()
            except Exception:
                log.exception("confirmation tick")
    finally:
        sender.cancel()


def status_text(root):
    """Read-only: every setup, its state and decision, and each agent's verdict now."""
    cfg = settings()
    if not cfg.enabled:
        return ("Multi-agent confirmation is OFF. No setups are being evaluated and no confirmation alerts can be sent. "
                "Set CONFIRMATION_SYSTEM_ENABLED=true and CONFIRMATION_MODE=live in Railway, redeploy, then call "
                "watch_v6 or watch_v13 again.")
    box = ensure_state(root)
    lines = [f"Multi-agent confirmation ({cfg.mode}; ENTER >= {cfg.enter_score} or >= {cfg.enter_score - 10} with "
             f"critical confluence + LOW conflict, WAIT >= {cfg.wait_score}, confidence >= {cfg.min_confidence}, "
             f"core support >= {cfg.min_core_supporters}/5; real confirmation: chop veto "
             f"{'on' if cfg.no_chop_entry else 'off'}, false-proof veto {'on' if cfg.no_false_proof else 'off'}, "
             f"HTF room >= {cfg.min_obstacle_r:g}R, live RR >= {cfg.min_live_rr:g}R to the last TP, "
             f"institutional weight >= {cfg.min_footprints}, "
             f"history edge +{cfg.min_hist_edge:.0%} on {cfg.min_analogs}+ turns, "
             f"cool-down after {cfg.cool_down_after} modeled alert paths hit SL today):"]
    for rec in box["records"].values():
        st, d = rec["setup"], rec["setup"]["digits"]
        line = f"- {rec['id']} {st['direction']} zone {st['zoneLow']:.{d}f}-{st['zoneHigh']:.{d}f}: {rec['state']}"
        if rec["decision"]:
            line += f" · {rec['decision']} · score {rec['score']} · confidence {rec['confidence']}"
        last = LAST.get(rec["id"])
        if last and rec["state"] not in state.TERMINAL:
            line += " · " + ", ".join(f"{k} {v[0]} {v[1]}" for k, v in last["verdicts"].items() if k in AGENT_KEYS)
            if last["failed"]:
                line += " · missing: " + "; ".join(last["failed"][:3])
        fol = rec.get("follow")
        if fol:
            tr = fol.get("trade") or {}
            line += " · following: " + {"trade": f"modeled alert-price path ({tr.get('status')}, {tr.get('hit')} TP hit, "
                                                 f"stop {tr.get('stop')}; broker fill unknown)",
                                        "hunt": f"stop-hunt watch until {stamp(fol['until'])}",
                                        "outcome": "hypothetical post-decision price path (TP1/SL; not trade/P&L)"}[fol["mode"]]
        lines.append(line)
    sc = box["score"]
    (won, lost), (missed, avoided) = sc["entered"], sc["skipped"]
    if won + lost + missed + avoided:
        lines.append("Results (closed-candle price paths from alert quotes; broker fills/real P&L unknown): "
                     f"ENTER NOW alerts {won + lost}: modeled TP1-before-SL {won}, SL-first {lost}"
                     + (f" ({won / (won + lost):.0%} modeled hit-rate)" if won + lost else "")
                     + f"; {sc['closed']} alert paths closed, modeled {sc['r']:+.2f}R. "
                     + f"No-entry paths {missed + avoided}: hypothetical TP1 {missed}, SL {avoided}; "
                     "these do not prove entry eligibility or make WAIT wrong.")
    if box["ledger"]:
        lines.append("Agent record (only dispatched ENTER NOW alerts vs modeled price paths, right/total): " + ", ".join(
            f"{k} {r}/{r + w}" for k, (r, w) in sorted(box["ledger"].items())))
    if box.get("gates"):
        lines.append("Verified gates' counterfactual costs against modeled paths (winners/losers blocked): " + ", ".join(
            f"{k} {w}/{lo}" for k, (w, lo) in sorted(box["gates"].items(), key=lambda x: -x[1][0])))
    odd = {k: f for k, f in supervisor.sheet(box, cfg.bench).items()
           if f["status"] != "ACTIVE" or f["weight"] != 1 or f["warnings"]}
    if odd:
        def _fmt_staff(k, f):
            acc = f" {f['accuracy']}%" if f["accuracy"] is not None else ""
            warn = f" ({f['warnings']} warn)" if f["warnings"] else ""
            return f"{k} ×{f['weight']:g} {f['status']}{acc}{warn}"

        lines.append("Staff sheet (earned weight, status, accuracy): " + ", ".join(
            _fmt_staff(k, f) for k, f in sorted(odd.items())))
    month = max({**box["monthly"], **box.get("made", {})}, default=None)
    if month:
        lines.append("Monthly report so far:\n" + accountant.month_report(box, month, cfg.money_per_r,
                                                                          cfg.monthly_costs, cfg.bench))
    return "\n".join(lines if len(lines) > 1 else lines + ["- no setups"])


def health(root):
    cfg = settings()
    box = ensure_state(root)
    return {"enabled": cfg.enabled, "mode": cfg.mode,
            "outbox": len(box["outbox"]) + len(box.get(state.CONSOLIDATED_V13_OUTBOX) or []),
            "active": sum(r["state"] not in state.TERMINAL for r in box["records"].values()),
            "finished": sum(r["state"] in state.TERMINAL for r in box["records"].values()),
            "following": sum(bool(r.get("follow")) for r in box["records"].values()),
            "ledger": {k: f"{r}/{r + w}" for k, (r, w) in sorted(box["ledger"].items())}, "score": box["score"],
            "daily": box["daily"], "monthly": box["monthly"], "made": box.get("made", {}),
            "gates": box.get("gates", {}),
            "warnings": {k: len(v.get("warnings") or []) for k, v in sorted(box["files"].items())
                         if v.get("warnings")},
            "proposals": sorted(k for k, n in (box.get("staffNotes") or {}).items()
                                if isinstance(n, dict) and n.get("proposed") and k not in cfg.bench)}
