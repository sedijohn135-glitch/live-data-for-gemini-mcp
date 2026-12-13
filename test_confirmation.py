"""Multi-agent confirmation checks on real and made-up candles, no network: python test_confirmation.py"""
import ast
import asyncio
import calendar
import contextlib
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import confirmation
import v6
from confirmation import config, orchestrator, state
from confirmation.agents import (ALL, SPECS, final, intake, invalidation, liquidity, momentum, price_action, risk,
                                 session)
from confirmation.config import Config
from confirmation.contract import MIN, NEVER, validate
from confirmation.orchestrator import View
from confirmation.simulate import DEMO, DEMO_CSV, load, replay

PKG = Path(__file__).parent / "confirmation"
CFG = Config(enabled=True, mode="simulation")
DAY4 = lambda h, m: calendar.timegm((2026, 12, 4, h, m, 0)) * 1000  # noqa: E731  the recorded day (a Friday)
DAY2 = lambda h, m: calendar.timegm((2026, 12, 2, h, m, 0)) * 1000  # noqa: E731  the made-up day (a Wednesday)
BUY = dict(side="LONG", zone_low=2000, zone_high=2004, entry=2002, sl=1992, tps=[2025, 2045], invalidation=0, name="")
SELL = dict(side="SHORT", zone_low=1996, zone_high=2000, entry=1998, sl=2008, tps=[1975, 1955], invalidation=0, name="")
ENTER_LINES = ("🟢 MULTI-AGENT CONFIRMATION — ENTER NOW", "Pair: XAUUSD", "Direction: ", "Setup ID: ",
               "Current price: ", "Zone: ", "SL: ", "TP: ", "Final score: ", "Final confidence: ", "Agent summary:",
               "Price Action: ", "Market Structure: ", "Liquidity: ", "Momentum: ", "Risk/RR: ", "Invalidation: ",
               "Why confirmed:", "✅ ", "Risks:", "⚠️ ", "Final status: ENTER NOW — MANUAL MT5 ENTRY ONLY")


def textbook(mirror=False):
    """Made-up M1 candles of a clean BUY setup (a SELL when mirrored around 2000): equal lows rest at ~2005, price
    sweeps them into the zone 2000-2004 at 15:14 UTC, rejects, displaces back above the pool breaking the last lower
    high, holds a higher low and drifts up."""
    pts = [(0, 2013), (15, 2015.5), (30, 2011.5), (45, 2015), (60, 2012), (75, 2015.5), (90, 2011.5), (105, 2014.5),
           (120, 2012), (140, 2005.6), (150, 2008.5), (160, 2005.7), (175, 2010.0), (185, 2006.9), (194, 2006.4)]
    tail = [(2006.4, 2006.5, 2003.0, 2003.8), (2003.8, 2004.0, 2002.8, 2004.6), (2004.6, 2008.1, 2004.5, 2007.9),
            (2007.9, 2008.4, 2007.5, 2008.2), (2008.2, 2008.3, 2007.2, 2007.5), (2007.5, 2008.4, 2007.4, 2008.3),
            (2008.3, 2008.9, 2008.1, 2008.7), (2008.7, 2009.1, 2008.4, 2008.9), (2008.9, 2009.6, 2008.7, 2009.4)]
    tail += [(2009.4 + i * .3, 2009.9 + i * .3, 2009.2 + i * .3, 2009.7 + i * .3) for i in range(60)]
    bars, prev, t = [], pts[0][1], DAY2(12, 0)
    for (m0, c0), (m1, c1) in zip(pts, pts[1:]):
        for k in range(m1 - m0):
            c = c0 + (c1 - c0) * (k + 1) / (m1 - m0)
            wick = 0.35 + 0.25 * (t // MIN % 3)
            bars.append((t, prev, max(prev, c) + wick, min(prev, c) - wick, c, 100.0))
            prev, t = c, t + MIN
    for o, h, lo, c in tail:
        bars.append((t, o, h, lo, c, 100.0))
        t += MIN
    if mirror:
        bars = [(t, 4000 - o, 4000 - lo, 4000 - h, 4000 - c, v) for t, o, h, lo, c, v in bars]
    return bars


def textbook_run(mirror=False, step=10):
    m1 = textbook(mirror)
    return replay(m1, [("A", SELL if mirror else BUY)], DAY2(14, 45), m1[-1][0] + MIN, step, not mirror, 0.25, cfg=CFG)


@contextlib.contextmanager
def patched(module, fn):
    """One agent's run() replaced for a replay: fn(original_run, ctx) -> report."""
    original = module.run
    module.run = lambda ctx: fn(original, ctx)
    try:
        yield
    finally:
        module.run = original


def entered(box, timeline):
    return [x for x in timeline if x[3] == "ENTER NOW"] or [r for r in box["records"].values() if r["enterSent"]]


def check_specs():
    assert len(ALL) == 13 == len(SPECS) == len({m.SPEC.name for m in ALL})
    for m in ALL:
        s = m.SPEC
        assert s.name and s.role and len(s.prompt) > 150 and s.inputs and s.scoring and s.output, s.name
        own = {"final": NEVER[2], "reporter": NEVER[3]}.get(s.key)  # the decider decides; the reporter writes
        assert all(x in s.forbidden for x in NEVER if x != own), s.name
    assert [m.SPEC.key for m in ALL if "finalDecision" in m.SPEC.output] == ["final"]
    assert [m.SPEC.key for m in ALL if "invalidated" in m.SPEC.output] == ["invalidation"]


def check_intake_and_view():
    now = DAY4(15, 11)
    raw = dict(setupId="X:A", source="MASTER_V6", pair="gold", direction="buy", zoneLow=3708, zoneHigh=3715, entry=3712,
               stopLoss=3695, takeProfits=[3745, 3779], invalidation=0, timestamp=now - MIN, timeframe="H1", digits=2)
    ok = intake.run({"raw": raw, "now": now, "maxAgeMin": 240})
    assert not ok["rejected"] and not validate(ok, intake.SPEC), ok
    assert ok["setup"]["symbol"] == "XAUUSD" and ok["setup"]["direction"] == "BUY", ok["setup"]
    for bad in (dict(stopLoss=3710), dict(zoneLow=3716), dict(direction="up"), dict(timestamp=now + 5 * MIN),
                dict(timestamp=now - 300 * MIN), dict(takeProfits=[3700]), dict(stopLoss=None)):
        rep = intake.run({"raw": {**raw, **bad}, "now": now, "maxAgeMin": 240})
        assert rep["rejected"] and rep["status"] == "BLOCK" and rep["setup"] is None, (bad, rep["summary"])
        assert not validate(rep, intake.SPEC), validate(rep, intake.SPEC)
    box = {"records": {}, "outbox": []}
    rec, rep = confirmation.register(box, {**raw, "stopLoss": 3710}, now, CFG)
    assert rec is None and not box["records"]  # a rejected setup never reaches live confirmation
    assert intake.normalize_symbol("btc/usd.r") == "BTCUSD" and intake.normalize_symbol("XAUUSD") == "XAUUSD"
    view = View({"m1": [1], "news": "secret"}, ("m1",))
    assert view["m1"] == [1] and view.get("news") is None and view.used == {"m1"}
    with contextlib.suppress(KeyError):
        view["news"]
        raise AssertionError("an agent read an input outside its SPEC")


def check_state_machine():
    now = DAY4(15, 11)
    raw = confirmation.from_v6("XAUUSD", {"id": "XAUUSD-1", "created": now, "digits": 2},
                               v6.scenario("A", digits=2, bid=3720.0, **DEMO[0][1]))
    rec, _ = confirmation.register({"records": {}, "outbox": []}, raw, now, CFG)
    assert rec["state"] == "WAITING_FOR_ZONE_TOUCH" and rec["history"][-1][2] == "SetupIntakeAgent"
    for to, by in (("CONFIRMED_ENTRY", final.SPEC.name), ("ZONE_TOUCHED", final.SPEC.name),
                   ("ZONE_TOUCHED", "PriceActionAgent"), ("INVALIDATED", "InvalidationAgent")):
        try:
            state.transition(rec, to, by)
            raise AssertionError(f"{by} moved a setup to {to}")
        except state.IllegalTransition:
            pass
    state.transition(rec, "ZONE_TOUCHED", "ZoneTouchAgent")  # only the Zone Touch Agent may
    zt, inv = {"touched": True, "agentName": "ZoneTouchAgent"}, {"invalidated": False}
    for fin in ({"agentName": "PriceActionAgent", "finalDecision": "ENTER NOW"},
                {"agentName": final.SPEC.name, "finalDecision": "INVALIDATED"}):
        try:
            state.apply({"outbox": []}, rec, {"final": fin, "reports": {"zoneTouch": zt, "invalidation": inv}},
                        now, CFG)
            raise AssertionError(fin)
        except state.IllegalTransition:
            pass


def check_dedup():
    t0, fin = DAY4(15, 24), lambda d, s: {"finalDecision": d, "finalScore": s}  # noqa: E731
    rec = {"touch": {"t": t0}, "lastKey": "WAIT/low", "pending": None, "lastSent": t0, "sent": 1}
    assert not state.notify(rec, fin("AVOID", 30), "AVOID", False, t0 + 30_000, CFG)  # the debounce starts
    assert not state.notify(rec, fin("AVOID", 30), "AVOID", False, t0 + 100_000, CFG)  # held, still in the cooldown
    assert not state.notify(rec, fin("WAIT", 45), "WAITING_FOR_CONFIRMATION", False, t0 + 200_000, CFG)
    assert rec["pending"] is None  # back to what was last sent: nothing to say
    assert not state.notify(rec, fin("AVOID", 30), "AVOID", False, t0 + 11 * MIN, CFG)
    assert state.notify(rec, fin("AVOID", 30), "AVOID", False, t0 + 12 * MIN, CFG)  # held 60 s, cooldown over
    assert state.notify(rec, fin("INVALIDATED", 0), "INVALIDATED", False, t0 + 12 * MIN, CFG)  # endings: at once
    assert not state.notify({**rec, "sent": 0}, fin("CANCELLED", 0), "CANCELLED", False, t0, CFG)  # silent setup


def check_real_day():
    """4 Dec 2026: A (LONG) worked and never reached its SL; B (SHORT) was run through its SL. Every report of every
    evaluation must keep the contract and stay honest; B must never get ENTER NOW, A must never be invalidated, and
    A, a real setup that met every ENTER NOW condition with the H4 trend up (as it was that day), must not be blocked:
    one ENTER NOW, before its move to TP1. Against the H4 trend or with the trend unknown it waits (no ENTER)."""
    m1, seen, original = load(DEMO_CSV), [], orchestrator.evaluate

    def checked(rec, snap, cfg, now):
        ev = original(rec, snap, cfg, now)
        for key, r in [*ev["reports"].items(), ("qc", ev["qc"]), ("consensus", ev["consensus"]),
                       ("final", ev["final"])]:
            assert not validate(r, SPECS[key]), (key, validate(r, SPECS[key]))
        bad = [i for i in ev["qc"]["issues"] if i.split(": ")[1] in ("schema", "hallucination", "unsupported_block",
                                                                     "agent_error")]
        assert not bad, bad
        seen.append((rec["id"][-1], ev["final"]["finalDecision"], ev["reports"]["invalidation"]["invalidated"]))
        return ev

    orchestrator.evaluate = checked
    try:
        for trend, a_end in ((True, "CONFIRMED_ENTRY"), (False, "MISSED_MOVE"), (None, "MISSED_MOVE")):
            box, _, _ = replay(m1, DEMO, DAY4(15, 11), m1[-1][0] + MIN, 10, trend, 0.25,
                               cfg=Config(enabled=True, mode="simulation", max_age_min=600))
            ends = {k[-1]: r["state"] for k, r in box["records"].items()}
            assert ends == {"A": a_end, "B": "INVALIDATED"}, (trend, ends)
        box, timeline, _ = replay(m1, DEMO, DAY4(15, 11), m1[-1][0] + MIN, 10, True, 0.25, cfg=CFG)
    finally:
        orchestrator.evaluate = original
    assert {k[-1]: r["state"] for k, r in box["records"].items()} == {"A": "CONFIRMED_ENTRY", "B": "EXPIRED"}
    assert not [x for x in seen if x[0] == "B" and x[1] == "ENTER NOW"]
    assert not [x for x in seen if x[0] == "A" and (x[1] == "INVALIDATED" or x[2])]
    enter = [x for x in timeline if x[3] == "ENTER NOW"]
    assert len(enter) == 1 and enter[0][1].endswith(":A"), timeline
    after = [b for b in m1 if b[0] >= enter[0][0]]  # from the ENTER NOW on: TP1 3745 before the SL 3695
    tp1 = next(i for i, b in enumerate(after) if b[2] >= 3745)
    assert all(b[3] > 3695 for b in after[:tp1 + 1]), "ENTER NOW before a stop-out"
    texts = [text for _, text in box["outbox"]]
    assert texts[0].startswith("🟡 MULTI-AGENT CONFIRMATION — WAIT") and "Zone touched at 3714.33" in texts[0] \
        and "Conflicts / Missing confirmation:" in texts[0] \
        and texts[0].endswith("WAIT — NO MANUAL ENTRY YET"), texts[0]
    sent = [t for t in texts if t.startswith("🟢")]
    assert len(sent) == 1 and all(line in sent[0] for line in ENTER_LINES) and "Direction: BUY" in sent[0], texts
    assert len(texts) <= 8, texts  # the dedup keeps a whole day to a handful of messages


def check_textbook():
    """A clean setup must be able to pass: ENTER NOW once, after the gates held 2 s, with plan, agents and risks."""
    for mirror in (False, True):
        calls = []

        def spy(original, ctx, calls=calls):
            out = original(ctx)
            calls.append((ctx["now"], out["gatesPassed"], out["finalDecision"]))
            return out

        with patched(final, spy):
            box, timeline, _ = textbook_run(mirror, step=1)
        rec = next(iter(box["records"].values()))
        assert rec["state"] == "CONFIRMED_ENTRY" and rec["enterSent"], (mirror, timeline)
        assert [x[3] for x in timeline].count("ENTER NOW") == 1, timeline
        enter = [c for c in calls if c[2] == "ENTER NOW"]
        first_pass = next(c[0] for c in calls if c[1])
        assert len(enter) == 1 and enter[0][0] - first_pass >= final.HOLD_MS and calls[-1] == enter[0], \
            (enter, calls[-3:])
        texts = [text for _, text in box["outbox"]]
        assert len(texts) == 2 and texts[0].startswith("🟡 MULTI-AGENT CONFIRMATION — WAIT"), texts
        assert all(line in texts[1] for line in ENTER_LINES), texts[1]
        assert ("Direction: SELL" if mirror else "Direction: BUY") in texts[1] and "Do not chase" in texts[1]
        assert "not a guarantee" in texts[1] and "News calendar unavailable" in texts[1], texts[1]


def check_quality_rules():
    """Each quality rule alone keeps the same clean setup from ENTER NOW."""
    touched = lambda ctx: ctx["touch"]["touched"]  # noqa: E731

    def boom(original, ctx):
        raise RuntimeError("test crash")

    cases = {
        "hard invalidation": (invalidation, lambda o, c: {
            **o(c), "status": "BLOCK", "score": 0, "confidence": 95, "hardBlock": True, "invalidated": True,
            "invalidationType": "SL_TOUCHED", "reason": "test: SL touched", "evidenceAgainst": ["test: SL touched"],
            "recommendation": "INVALIDATE"} if touched(c) else o(c)),
        "price action fails": (price_action, lambda o, c: {
            **o(c), "status": "FAIL", "score": 20, "recommendation": "AVOID",
            "evidenceAgainst": ["test: no reaction"]} if touched(c) else o(c)),
        "risk too far": (risk, lambda o, c: {
            **o(c), "status": "FAIL", "score": 10, "recommendation": "AVOID", "riskFlags": ["PRICE_TOO_FAR_FROM_ZONE"],
            "evidenceAgainst": ["test: too far"]} if touched(c) else o(c)),
        "abnormal spread": (session, lambda o, c: {
            **o(c), "status": "BLOCK", "score": 30, "hardBlock": True, "riskFlags": ["ABNORMAL_SPREAD"],
            "evidenceAgainst": ["test: spread 5x"], "recommendation": "WAIT"} if c["now"] > DAY2(15, 14) else o(c)),
        "agent crash": (liquidity, boom),
        "schema violation": (momentum, lambda o, c: {k: v for k, v in o(c).items() if k != "efficiency"}),
    }
    for name, (module, fn) in cases.items():
        logging.getLogger("confirmation").disabled = name == "agent crash"  # its traceback is expected
        with patched(module, fn):
            box, timeline, _ = textbook_run(step=10)
        logging.getLogger("confirmation").disabled = False
        assert not entered(box, timeline), (name, timeline)
        decisions = {x[3] for x in timeline}
        if name == "hard invalidation":
            assert next(iter(box["records"].values()))["state"] == "INVALIDATED", timeline
            assert box["outbox"][-1][1].startswith("🔴 MULTI-AGENT CONFIRMATION — INVALIDATED") \
                and "Invalidation reason:" in box["outbox"][-1][1] \
                and box["outbox"][-1][1].endswith("Final status: CANCELLED — DO NOT ENTER"), box["outbox"][-1][1]
        if name in ("abnormal spread", "agent crash", "schema violation"):
            assert decisions <= {"WAIT", "MISSED_MOVE"}, (name, decisions)  # temporary / data problems: WAIT


def check_session():
    base = {"setup": {"symbol": "XAUUSD"}, "now": DAY2(15, 0), "news": [], "spread": 0.25, "spreadBaseline": 0.25,
            "dataAgeMs": 20_000}
    for kw, status, flag in ((dict(), "PASS", None),
                             (dict(news=[{"ms": DAY2(15, 20), "title": "CPI"}]), "BLOCK", "HIGH_IMPACT_NEWS"),
                             (dict(news=[{"ms": DAY2(16, 0), "title": "CPI"}]), "CAUTION", "NEWS_SOON"),
                             (dict(news=None), "PASS", "NEWS_DATA_UNAVAILABLE"),
                             (dict(spreadBaseline=None), "PASS", "SPREAD_NOT_JUDGED"),
                             (dict(spread=1.25), "BLOCK", "ABNORMAL_SPREAD"),
                             (dict(dataAgeMs=None), "BLOCK", "MARKET_STALE")):
        r = session.run({**base, **kw})
        assert r["status"] == status and (flag is None or flag in r["riskFlags"]), (kw, r)
        assert r["hardBlock"] == (status == "BLOCK") and not validate(r, session.SPEC), (kw, r)


def check_config():
    logging.getLogger("confirmation").setLevel(logging.ERROR)  # the clamping warnings below are expected
    keys = ("CONFIRMATION_SYSTEM_ENABLED", "CONFIRMATION_MODE", "CONFIRMATION_ENTER_SCORE", "CONFIRMATION_WAIT_SCORE",
            "CONFIRMATION_MIN_CONFIDENCE", "CONFIRMATION_MAX_CONFLICT_LEVEL", "CONFIRMATION_AGENT_INTERVAL_MS",
            "CONFIRMATION_MAX_SETUP_AGE_MINUTES")
    saved = {k: os.environ.pop(k, None) for k in keys}
    try:
        config.settings.cache_clear()
        assert config.settings() == Config(), config.settings()  # nothing set: off, with the documented defaults
        os.environ.update(CONFIRMATION_SYSTEM_ENABLED="true", CONFIRMATION_MODE="paper", CONFIRMATION_ENTER_SCORE="70",
                          CONFIRMATION_WAIT_SCORE="75", CONFIRMATION_MAX_CONFLICT_LEVEL="HIGH",
                          CONFIRMATION_AGENT_INTERVAL_MS="5", CONFIRMATION_MAX_SETUP_AGE_MINUTES="abc")
        config.settings.cache_clear()
        c = config.settings()
        assert (c.enabled, c.mode, c.enter_score, c.wait_score, c.max_conflict, c.interval_ms, c.max_age_min) == \
            (True, "simulation", 70, 60, "MEDIUM", 250, 240), c
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})
        config.settings.cache_clear()
        logging.getLogger("confirmation").setLevel(logging.NOTSET)


def check_hooks():
    root, now, original, journal = {}, DAY4(15, 11), confirmation.settings, confirmation.JOURNAL
    logged = []
    v6.register(root, "XAUUSD", 2, 3720.0, DEMO, now)
    try:
        confirmation.JOURNAL = SimpleNamespace(write=lambda event, **f: logged.append((event, f)))
        confirmation.settings = lambda: Config(enabled=True, mode="live")
        text = confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now)
        box = root["confirm"]
        assert "13 agents" in text and "bot places no order" in text and "follow notice is queued" in text, text
        assert [r["state"] for r in box["records"].values()] == ["WAITING_FOR_ZONE_TOUCH"] * 2
        # Telegram hears at once that the agents follow the analysis, with the time it was sent
        assert len(box["outbox"]) == 1, box["outbox"]
        note = box["outbox"][0][1]
        for line in ("👁 MULTI-AGENT CONFIRMATION — AGJENTËT PO NDJEKIN TREGUN", "Pair: XAUUSD",
                     "Setup-i i analizës (MASTER_V6) u dërgua: 04.12 16:11 Tiranë / 10:11 NY",
                     "A BUY · zona 3708.00–3715.00 · SL 3695.00 · TP1 3745.00 · TP2 3779.00",
                     "B SELL · zona 3779.00–3787.00 · SL 3792.00 · TP1 3745.00 · TP2 3712.00",
                     "Ndiqen deri: 04.12 20:11 Tiranë / 14:11 NY", "bot-i nuk hap trade"):
            assert line in note, (line, note)
        assert not confirmation.announce(box, now, Config())  # once per setup
        v6.register(root, "XAUUSD", 2, 3720.0, DEMO, now + MIN)  # a new analysis replaces the earlier setups
        confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now + MIN)
        assert sorted(r["state"] for r in box["records"].values()) == ["CANCELLED"] * 2 + ["WAITING_FOR_ZONE_TOUCH"] * 2
        # the new notice says it replaces the old one; cancelling setups never touched sends nothing more
        assert len(box["outbox"]) == 2 and "Zëvendëson analizën e mëparshme të XAUUSD." in box["outbox"][1][1]
        # a setup registered before the notice existed gets it at the next start
        for r in box["records"].values():
            r.pop("announced", None)
        assert confirmation.announce(box, now + 2 * MIN, Config()) and len(box["outbox"]) == 3
        assert "Zëvendëson" not in box["outbox"][2][1] and "Pair: XAUUSD" in box["outbox"][2][1]
        box["outbox"].clear()
        assert "2 setup(s) cancelled" in confirmation.on_clear(root, "XAUUSD", now + 2 * MIN)
        assert "XAUUSD-" in confirmation.status_text(root) and confirmation.health(root)["finished"] == 4
        sent = []

        async def send(text):
            sent.append(text)
            return True

        assert asyncio.run(confirmation.muted(send)("v6 HYR TANI\nSL 3695")) and not sent  # live: no single-rule entry
        assert ("v6_muted", {"text": "v6 HYR TANI\nSL 3695"}) in logged  # but kept whole for the later comparison
        confirmation.settings = lambda: Config(enabled=True, mode="simulation")
        assert confirmation.muted(send) is send
        confirmation.settings = lambda: Config()
        assert confirmation.muted(send) is send and confirmation.status_text(root) == ""
        assert confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now) == ""
    finally:
        confirmation.settings, confirmation.JOURNAL = original, journal


def check_no_execution():
    """The package can only read: no broker / network module, no order API anywhere in it."""
    allowed = {"argparse", "asyncio", "bisect", "collections", "csv", "dataclasses", "datetime", "functools", "json",
               "logging", "os", "pathlib", "re", "statistics", "zoneinfo", "core", "old", "v6"}
    for path in PKG.rglob("*.py"):
        text = path.read_text()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                names = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = {node.module.split(".")[0]}
            else:
                continue
            assert names <= allowed, (path.name, names)
        for token in ("ProtoOA", "NewOrder", "order_send", "MetaTrader5", "ClosePosition", "AmendPosition"):
            assert token not in text, (path.name, token)


def main():
    check_specs()
    check_intake_and_view()
    check_state_machine()
    check_dedup()
    check_session()
    check_config()
    check_hooks()
    check_no_execution()
    check_real_day()
    check_textbook()
    check_quality_rules()
    print("confirmation checks passed")


if __name__ == "__main__":
    main()
