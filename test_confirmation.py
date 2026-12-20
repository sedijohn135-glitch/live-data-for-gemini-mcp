"""Multi-agent confirmation checks on real and made-up candles, no network: python test_confirmation.py"""
import ast
import asyncio
import calendar
import contextlib
import logging
import math
import os
from pathlib import Path
from types import SimpleNamespace

import confirmation
import v6
from confirmation import after, config, orchestrator, state
from confirmation.agents import (ALL, SPECS, accountant, consensus, false_confirm, feed, final, first30, historian,
                                 htf, hunter, inspector, institution, intake, invalidation, liquidity, ltf, manager,
                                 momentum, news, patterns, price_action, risk, session, spread)
from confirmation.config import Config
from confirmation.contract import CORE, DERIVED, MIN, NEVER, NY, geo, group, report, validate
from confirmation.orchestrator import View
from confirmation.simulate import DEMO, DEMO_CSV, load, replay
from old import flip

PKG = Path(__file__).parent / "confirmation"
CFG = Config(enabled=True, mode="simulation", live_acceptance=False, require_new_m1=False, hold_ms=2000, allow_legacy_v6=True)
DAY4 = lambda h, m: calendar.timegm((2026, 12, 4, h, m, 0)) * 1000  # noqa: E731  the recorded day (a Friday)
DAY2 = lambda h, m: calendar.timegm((2026, 12, 2, h, m, 0)) * 1000  # noqa: E731  the made-up day (a Wednesday)
BUY = dict(side="LONG", zone_low=2000, zone_high=2004, entry=2002, sl=1992, tps=[2025, 2045], invalidation=0, name="")
SELL = dict(side="SHORT", zone_low=1996, zone_high=2000, entry=1998, sl=2008, tps=[1975, 1955], invalidation=0, name="")
RAW = dict(setupId="X:H", source="MASTER_V6", pair="XAUUSD", direction="BUY", zoneLow=2000, zoneHigh=2004, entry=2002,
           stopLoss=1992, takeProfits=[2025, 2045], invalidation=1992, timeframe="H1", digits=2)
ENTER_LINES = ("🟢 REAL CONFIRMATION — ENTER NOW", "Pair: XAUUSD", "Direction: ", "Setup ID: ",
               "⚡ HYR TANI: ", " — MARKET ORDER", "SL: ", "(1R = ", "TP: TP1 ", "(1.0R)", "Çmimi tani: Bid ",
               "⏱ Konfirmimi: ", "Mos hyr ", "Zone: ", "Final score: ", "Final confidence: ",
               "Kontroll para se të hysh:", "Agent summary:", "Price Action: ", "Market Structure: ", "Liquidity: ",
               "Momentum: ", "Risk/RR: ", "Invalidation: ", "Why confirmed:", "✅ ",
               "🐋 Shenjat e institucionit (pesha ", "Risks:", "⚠️ ",
               "Final status: REAL CONFIRMATION — ENTER NOW · MANUAL MT5 ENTRY ONLY")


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


def bars(t, ohlc, span=MIN):
    return [(t + i * span, o, h, lo, c, 100.0) for i, (o, h, lo, c) in enumerate(ohlc)]


DRIFT = [(2012 - .3 * i, 2012.4 - .3 * i, 2011.2 - .3 * i, 2011.7 - .3 * i) for i in range(20)]  # M1 down to ~2006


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
    assert len(ALL) == 32 == len(SPECS) == len({m.SPEC.name for m in ALL})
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
    assert ok["setup"]["invalidation"] == 3695 and ok["setup"]["invalidationInput"] == 0
    assert ok["setup"]["invalidationSource"] == "SL_DEFAULT"
    missing_inv = intake.run({"raw": {k: v for k, v in raw.items() if k != "invalidation"},
                              "now": now, "maxAgeMin": 240})
    assert missing_inv["rejected"] and "invalidation" in missing_inv["missingFields"], missing_inv
    beyond_sl = intake.run({"raw": {**raw, "invalidation": 3680}, "now": now, "maxAgeMin": 240})
    assert not beyond_sl["rejected"] and beyond_sl["setup"]["invalidation"] == 3680, beyond_sl
    assert any("beyond the protective SL" in warning for warning in beyond_sl["warnings"]), beyond_sl
    for bad in (dict(invalidation=float("nan")), dict(invalidation=float("inf")), dict(invalidation=True),
                dict(invalidation=10**1000), dict(stopLoss=True), dict(zoneLow=10**1000),
                dict(takeProfits=[float("nan")]), dict(takeProfits=[True]), dict(takeProfits=[10**1000])):
        rep = intake.run({"raw": {**raw, **bad}, "now": now, "maxAgeMin": 240})
        assert rep["rejected"] and rep["status"] == "BLOCK", (bad, rep)
    sc = v6.scenario("A", digits=2, bid=3720, side="LONG", zone_low=3708, zone_high=3715, entry=3712,
                     sl=3695, tps=[3745], invalidation=3680, name="")
    v6_raw = confirmation.from_v6("XAUUSD", {"id": "XAUUSD-explicit", "created": now, "digits": 2}, sc)
    v6_rec, v6_rep = confirmation.register({"records": {}, "outbox": []}, v6_raw, now, CFG)
    assert v6_rec and v6_rec["setup"]["invalidation"] == 3680, (v6_rec, v6_rep)
    assert v6_rec["setup"]["invalidationInput"] == 3680 and v6_rec["setup"]["invalidationSource"] == "EXPLICIT"

    # The registration journal preserves the operator input, normalized stored level, and default/explicit source.
    saved_journal, intake_events = confirmation.JOURNAL, []
    try:
        confirmation.JOURNAL = SimpleNamespace(write=lambda event, **fields: intake_events.append((event, fields)))
        explicit_box, zero_box = {"records": {}, "outbox": []}, {"records": {}, "outbox": []}
        explicit_rec, _ = confirmation.register(explicit_box, dict(raw, setupId="X:PROV-EXPLICIT", invalidation=3680),
                                                 now, CFG)
        zero_rec, _ = confirmation.register(zero_box, dict(raw, setupId="X:PROV-ZERO", invalidation=0), now, CFG)
    finally:
        confirmation.JOURNAL = saved_journal
    provenance = {fields["setupId"]: fields for event, fields in intake_events if event == "intake"}
    assert explicit_rec and zero_rec
    assert (provenance["X:PROV-EXPLICIT"]["invalidationInput"],
            provenance["X:PROV-EXPLICIT"]["invalidationStored"],
            provenance["X:PROV-EXPLICIT"]["invalidationSource"]) == (3680, 3680.0, "EXPLICIT"), provenance
    assert (provenance["X:PROV-ZERO"]["invalidationInput"], provenance["X:PROV-ZERO"]["invalidationStored"],
            provenance["X:PROV-ZERO"]["invalidationSource"]) == (0, 3695.0, "SL_DEFAULT"), provenance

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


def check_invalidation_semantics():
    """Pre-entry SL and zone-edge observations are non-terminal; only a closed M5/M15 explicit breach invalidates."""
    t = DAY2(12, 0)
    buy_raw = dict(RAW, timestamp=t, invalidation=1992)
    buy = intake.run({"raw": buy_raw, "now": t, "maxAgeMin": 240})["setup"]
    touch = {"touched": True, "touchTime": t}

    def evaluate(setup, *, now, m1=(), m5=(), m15=(), bid=2004):
        return invalidation.run({"setup": setup, "geo": geo(setup), "touch": touch,
                                 "m1": list(m1), "m5": list(m5), "m15": list(m15),
                                 "bid": bid, "now": now, "maxAgeMin": 240})

    sl_touch = evaluate(buy, now=t + 5 * MIN,
                        m1=bars(t, [(2002, 2005, 1991, 1998)]),
                        m5=bars(t, [(2002, 2005, 1990, 1996)], 5 * MIN))
    assert sl_touch["status"] == "CAUTION" and not sl_touch["invalidated"], sl_touch
    assert sl_touch["preEntrySLTouched"] and sl_touch["preEntrySLTs"] == t + MIN, sl_touch
    assert not validate(sl_touch, invalidation.SPEC), validate(sl_touch, invalidation.SPEC)

    zone_edge = evaluate(buy, now=t + 5 * MIN, m5=bars(t, [(2002, 2005, 1990, 1996)], 5 * MIN))
    assert zone_edge["status"] == "CAUTION" and not zone_edge["invalidated"]
    assert not zone_edge["preEntrySLTouched"] and zone_edge["invalidationType"] is None, zone_edge

    forming_sl = evaluate(buy, now=t + 30_000, m1=bars(t, [(2002, 2005, 1991, 1998)]),
                          m5=bars(t, [(2002, 2005, 1990, 1991)], 5 * MIN))
    assert not forming_sl["invalidated"] and not forming_sl["preEntrySLTouched"], forming_sl
    forming_m5 = evaluate(buy, now=t + 4 * MIN, m5=bars(t, [(2002, 2005, 1990, 1991)], 5 * MIN))
    assert not forming_m5["invalidated"], forming_m5
    partial_pre_registration = evaluate(
        buy, now=t + MIN, m1=bars(t - MIN, [(2002, 2005, 1991, 1998)])
    )
    assert not partial_pre_registration["preEntrySLTouched"], partial_pre_registration

    m5_breach = evaluate(buy, now=t + 5 * MIN, m5=bars(t, [(1995, 1997, 1989, 1991)], 5 * MIN))
    assert m5_breach["invalidated"] and m5_breach["invalidationType"] == "CLOSE_BEYOND_INVALIDATION", m5_breach
    assert m5_breach["invalidationTs"] == t + 5 * MIN and m5_breach["invalidationTimeframe"] == "M5", m5_breach
    m15_breach = evaluate(buy, now=t + 15 * MIN, m15=bars(t, [(1995, 1997, 1989, 1991)], 15 * MIN))
    assert m15_breach["invalidated"] and m15_breach["invalidationType"] == "CLOSE_BEYOND_INVALIDATION", m15_breach
    assert m15_breach["invalidationTs"] == t + 15 * MIN and m15_breach["invalidationTimeframe"] == "M15", m15_breach

    sell_raw = dict(RAW, timestamp=t, direction="SELL", zoneLow=1996, zoneHigh=2000, entry=1998,
                    stopLoss=2008, takeProfits=[1975, 1955], invalidation=2008)
    sell = intake.run({"raw": sell_raw, "now": t, "maxAgeMin": 240})["setup"]
    sell_bar = bars(t, [(2000, 2010, 1998, 2009)], 5 * MIN)
    short_breach = evaluate(sell, now=t + 5 * MIN, m5=[flip(sell_bar[0], -1)])
    assert short_breach["invalidated"] and short_breach["invalidationTimeframe"] == "M5", short_breach


def check_btcusd_incident_regressions():
    """Reported BTCUSD SELL levels: zone-edge closes are only adverse evidence; one post-registration M5/M15
    body-close beyond the explicit level invalidates once, survives restart without a duplicate alert, and never
    manufactures an entry."""
    import json
    from confirmation.market import snapshot as market_snapshot

    t = DAY2(12, 0)
    raw = {"setupId": "BTC:INCIDENT", "source": "MASTER_V6", "pair": "BTCUSD", "direction": "SELL",
           "zoneLow": 46947.24, "zoneHigh": 47174.93, "entry": 47062.41, "stopLoss": 47480.00,
           "takeProfits": [46129.13, 45535.87, 45036.87], "invalidation": 47452.93,
           "timestamp": t, "timeframe": "M5", "digits": 2}

    def registered(setup_id):
        box = state.ensure_state({})
        rec, rep = confirmation.register(box, dict(raw, setupId=setup_id), t, CFG)
        assert rec and not rep["rejected"], rep
        return box, rec

    def m1_rows(start, count, ohlc):
        return [b for i in range(count) for b in bars(start + i * MIN, [ohlc])]

    def snap(now, bid, m1=(), m5=(), m15=()):
        return market_snapshot("BTCUSD", now, 2, bid, bid + 0.25, list(m1), list(m5), False, None,
                               [0.25] * 30, [], m15=list(m15))

    # Six fully closed M5 bodies settle above the zone's upper edge but remain below the explicit invalidation.
    box, rec = registered("BTC:EDGE-SIX")
    edge_m1, edge_m5 = [], []
    for i in range(6):
        opened = t + i * 5 * MIN
        edge_m1.extend(m1_rows(opened, 5, (47180, 47210, 47170, 47200)))
        edge_m5.extend(bars(opened, [(47180, 47220, 47170, 47200)], 5 * MIN))
    edge_close = t + 30 * MIN
    assert len(edge_m5) == 6 and all(47174.93 < b[4] < 47452.93 for b in edge_m5), edge_m5
    edge_snap = snap(edge_close, 47200, edge_m1, edge_m5)
    edge_ev = orchestrator.evaluate(rec, edge_snap, CFG, edge_close)
    edge_inv = edge_ev["reports"]["invalidation"]
    assert edge_inv["status"] == "CAUTION" and not edge_inv["invalidated"] \
        and edge_inv["invalidationType"] is None, edge_inv
    assert edge_ev["final"]["finalDecision"] == "WAIT" and not edge_ev["final"]["gatesPassed"], edge_ev["final"]
    confirmation.step(box, {"BTCUSD": edge_snap}, CFG, edge_close)
    assert rec["decision"] == "WAIT" and rec["state"] not in state.TERMINAL and not rec["enterSent"], rec

    # A later retracement is re-evaluated by the live decision path; it does not turn the earlier edge observations
    # into a permanent invalidation or an entry.
    recovery_m1 = edge_m1 + m1_rows(edge_close, 5, (47200, 47210, 47140, 47150))
    recovery_m5 = edge_m5 + bars(edge_close, [(47200, 47210, 47140, 47150)], 5 * MIN)
    recovery_close = edge_close + 5 * MIN
    recovery_snap = snap(recovery_close, 47150, recovery_m1, recovery_m5)
    recovery_ev = orchestrator.evaluate(rec, recovery_snap, CFG, recovery_close)
    assert not recovery_ev["reports"]["invalidation"]["invalidated"]
    assert recovery_ev["final"]["finalDecision"] == "WAIT", recovery_ev["final"]
    confirmation.step(box, {"BTCUSD": recovery_snap}, CFG, recovery_close)
    assert rec["state"] not in state.TERMINAL and rec["decision"] == "WAIT" and not rec["enterSent"], rec

    # Exactly one closed M5 body after registration crosses the explicit level (but stays below protective SL).
    breach_open = recovery_close
    breach_m1 = recovery_m1 + [b for i in range(5) for b in bars(
        breach_open + i * MIN, [(47150 if i == 0 else 47460, 47470, 47140 if i == 0 else 47450, 47460)])]
    breach_m5 = recovery_m5 + bars(breach_open, [(47150, 47470, 47140, 47460)], 5 * MIN)
    breach_close = breach_open + 5 * MIN
    breach_snap = snap(breach_close, 47460, breach_m1, breach_m5)
    breach_ev = orchestrator.evaluate(rec, breach_snap, CFG, breach_close)
    breach = breach_ev["reports"]["invalidation"]
    # A direct agent run must use the same normalized, fully-closed BUY-term inputs as the orchestrator. In
    # particular, raw SELL OHLC cannot be compared directly against the signed Geo invalidation level.
    direct_data = orchestrator.build_data(rec, breach_snap, CFG, breach_close)
    zone_touch = breach_ev["reports"]["zoneTouch"]
    direct_data["touch"] = {k: zone_touch.get(k) for k in
                             ("touched", "touchTime", "touchPrice", "visitStart", "touchCount", "touchQuality")}
    direct_invalidation = orchestrator.call(invalidation, direct_data)
    assert direct_invalidation == breach, (direct_invalidation, breach)
    assert breach["invalidated"] and breach["invalidationType"] == "CLOSE_BEYOND_INVALIDATION", breach
    assert (breach["invalidationTimeframe"], breach["invalidationTs"]) == ("M5", breach_close), breach
    assert not breach["preEntrySLTouched"] and breach_ev["final"]["finalDecision"] == "INVALIDATED", breach_ev["final"]
    confirmation.step(box, {"BTCUSD": breach_snap}, CFG, breach_close)
    assert rec["state"] == "INVALIDATED" and not rec["enterSent"], rec
    assert rec.get("follow") is None or rec["follow"]["mode"] in ("hunt", "outcome"), rec.get("follow")
    invalidation_alerts = [text for _, text in box["outbox"]
                           if text.startswith("🔴 MULTI-AGENT CONFIRMATION — INVALIDATED")]
    assert len(invalidation_alerts) == 1, invalidation_alerts

    # A persisted terminal record is not evaluated into a second invalidation message after restart.
    restored = confirmation.ensure_state({"confirm": json.loads(json.dumps(box))})
    restored_rec = restored["records"][rec["id"]]
    restart_now = breach_close + 1_000
    restart_snap = snap(restart_now, 47460, breach_m1, breach_m5)
    confirmation.step(restored, {"BTCUSD": restart_snap}, CFG, restart_now)
    duplicate_alerts = [text for _, text in restored["outbox"]
                        if text.startswith("🔴 MULTI-AGENT CONFIRMATION — INVALIDATED")]
    assert restored_rec["state"] == "INVALIDATED" and not restored_rec["enterSent"] and len(duplicate_alerts) == 1, \
        (restored_rec, duplicate_alerts)

    # The same exact level is honored by one closed M15 body; an M15 wick or a forming close is not enough.
    _, m15_rec = registered("BTC:M15-CLOSE")
    m15_m1 = m1_rows(t, 14, (47200, 47210, 47190, 47200)) \
        + bars(t + 14 * MIN, [(47200, 47470, 47190, 47460)])
    m15_close = t + 15 * MIN
    m15_snap = snap(m15_close, 47460, m15_m1, (), bars(t, [(47200, 47470, 47190, 47460)], 15 * MIN))
    m15_ev = orchestrator.evaluate(m15_rec, m15_snap, CFG, m15_close)
    m15_inv = m15_ev["reports"]["invalidation"]
    assert m15_inv["invalidated"] and m15_inv["invalidationTimeframe"] == "M15" \
        and m15_inv["invalidationTs"] == m15_close, m15_inv
    assert m15_ev["final"]["finalDecision"] == "INVALIDATED", m15_ev["final"]

    _, wick_rec = registered("BTC:WICK-ONLY")
    wick_m1 = m1_rows(t, 4, (47200, 47210, 47190, 47200)) \
        + bars(t + 4 * MIN, [(47200, 47470, 47190, 47210)])
    wick_m5 = bars(t, [(47200, 47470, 47190, 47210)], 5 * MIN)
    wick_ev = orchestrator.evaluate(wick_rec, snap(t + 5 * MIN, 47210, wick_m1, wick_m5), CFG, t + 5 * MIN)
    wick_inv = wick_ev["reports"]["invalidation"]
    assert wick_m5[0][2] > 47452.93 > wick_m5[0][4]
    assert not wick_inv["invalidated"] and wick_inv["invalidationType"] is None \
        and wick_ev["final"]["finalDecision"] != "INVALIDATED", (wick_inv, wick_ev["final"])

    # The still-forming M1 has already wicked through the protective SL and the M5/M15 close fields are beyond
    # invalidation; none are eligible until their candle actually closes.
    _, forming_rec = registered("BTC:FORMING")
    forming_now = t + 3 * MIN + 30_000
    forming_m1 = m1_rows(t, 3, (47200, 47210, 47190, 47200)) \
        + bars(t + 3 * MIN, [(47200, 47500, 47190, 47480)])
    forming_m5 = bars(t, [(47200, 47500, 47190, 47480)], 5 * MIN)
    forming_m15 = bars(t, [(47200, 47500, 47190, 47480)], 15 * MIN)
    forming_ev = orchestrator.evaluate(forming_rec, snap(forming_now, 47480, forming_m1, forming_m5, forming_m15),
                                       CFG, forming_now)
    forming_inv = forming_ev["reports"]["invalidation"]
    assert not forming_inv["invalidated"] and not forming_inv["preEntrySLTouched"] \
        and forming_inv["invalidationType"] is None, forming_inv

    # An M1 opened before registration and closing at registration cannot supply pre-entry SL evidence.
    _, partial_rec = registered("BTC:PRE-REGISTRATION-M1")
    partial = bars(t - MIN, [(47200, 47500, 47190, 47480)])
    partial_ev = orchestrator.evaluate(partial_rec, snap(t + 30_000, 47480, partial), CFG, t + 30_000)
    partial_inv = partial_ev["reports"]["invalidation"]
    assert not partial_inv["invalidated"] and not partial_inv["preEntrySLTouched"], partial_inv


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
    """Recorded price action: LTF vetoes entry; a stop-hunt setup needs post-invalidation reclaim evidence."""
    m1, seen, original = load(DEMO_CSV), [], orchestrator.evaluate

    def checked(rec, snap, cfg, now, staff=None, daily=0):
        ev = original(rec, snap, cfg, now, staff)
        for key, r in [*ev["reports"].items(), ("qc", ev["qc"]), ("consensus", ev["consensus"]),
                       ("final", ev["final"])]:
            assert not validate(r, SPECS[key]), (key, validate(r, SPECS[key]))
        bad = [i for i in ev["qc"]["issues"] if i.split(": ")[1] in ("schema", "hallucination", "unsupported_block",
                                                                     "agent_error")]
        assert not bad, bad
        if ev["reports"].get("ltf", {}).get("status") == "FAIL":
            assert ev["final"]["finalDecision"] != "ENTER NOW", (rec["id"], ev["final"])
        seen.append((rec["id"][-1], ev["final"]["finalDecision"], ev["reports"]["invalidation"]["invalidated"]))
        return ev

    orchestrator.evaluate = checked
    try:
        for trend in (True, False, None):
            box, timeline, _ = replay(m1, DEMO, DAY4(15, 11), m1[-1][0] + MIN, 10, trend, 0.25,
                                     cfg=Config(enabled=True, mode="simulation", max_age_min=600, allow_legacy_v6=True))
            ends = {k[-1]: r["state"] for k, r in box["records"].items() if not k.endswith(DERIVED)}
            assert ends == {"A": "MISSED_MOVE", "B": "INVALIDATED"}, (trend, ends)
            assert not [x for x in timeline if x[1].endswith(":A") and x[3] == "ENTER NOW"], timeline
            born = {k.split(":")[-1]: r for k, r in box["records"].items() if k.endswith(DERIVED)}
            assert "A-RT" in born and "B-SH" not in born, born
            b_rec = next(r for k, r in box["records"].items() if k.endswith(":B"))
            assert b_rec["state"] == "INVALIDATED" and b_rec["follow"]["mode"] == "hunt", b_rec
            # The sample ends at the invalidation close; without later reclaim candles, deriving -SH is unsupported.
            assert not any("STOP HUNT I KAPUR" in text for _, text in box["outbox"])
            texts = [text for _, text in box["outbox"]]
            assert any("MISSED MOVE" in text for text in texts), texts
    finally:
        orchestrator.evaluate = original
    assert any(x[1] == "FAIL" for x in [
        ("ltf", ev) for ev in ()]) is False  # reports were schema-checked; entry veto asserted at each tick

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
        sent = [t for t in texts if t.splitlines()[0].startswith(("🟡 MULTI-AGENT CONFIRMATION — WAIT",
                                                                  "🟢 REAL CONFIRMATION — ENTER NOW"))]
        assert len(sent) == 2 and sent[0].startswith("🟡 MULTI-AGENT CONFIRMATION — WAIT"), texts
        assert all(line in sent[1] for line in ENTER_LINES), sent[1]
        assert ("Direction: SELL" if mirror else "Direction: BUY") in sent[1] and "Do not chase" in sent[1]
        assert ("Mos hyr nën " if mirror else "Mos hyr mbi ") in sent[1], sent[1]
        assert "not a guarantee" in sent[1] and "News calendar unavailable" in sent[1], sent[1]
        heads = [t.splitlines()[0].split(" · ")[-1] for t in texts if t not in sent]  # the agents follow the trade
        assert "TP1 U ARRIT" in heads and "SL U PREK" not in heads, heads


def check_live_acceptance_and_new_m1():
    """Live acceptance is directional; all gates must remain true until a later closed M1 and the hold."""
    from dataclasses import replace
    g_buy = geo({**RAW, "symbol": "XAUUSD"})
    sell = {**RAW, "symbol": "XAUUSD", "direction": "SELL", "zoneLow": 1996, "zoneHigh": 2000,
            "entry": 1998, "stopLoss": 2008, "invalidation": 2008, "takeProfits": [1975, 1955]}
    g_sell = geo(sell)
    m5 = bars(DAY2(12, 0), [(2000, 2002, 1998, 2001)] * 15, 5 * MIN)
    for setup, g, bid, ask in (({**RAW, "symbol": "XAUUSD"}, g_buy, 2004, 2004.1),
                               (sell, g_sell, 1995.9, 1996)):
        assert final.live_acceptance(setup, g, bid, ask, m5)
        assert not final.live_acceptance(setup, g, setup["entry"], setup["entry"] + 0.1, m5)
        assert not final.live_acceptance(setup, g, bid, None, m5)
        assert not final.live_acceptance(setup, g, bid, ask, [])
        assert not final.live_acceptance(setup, replace(g, inv=g.entry), bid, ask, m5)

    cfg = Config(enabled=True, mode="simulation", allow_legacy_v6=True)
    for mirror in (False, True):
        calls, gate_contexts = [], []
        def spy(original, ctx):
            out = original(ctx)
            calls.append((ctx["now"], dict(ctx["memory"]), ctx["m1"][-1][0], out["finalDecision"], out["gatesPassed"]))
            if out["gatesPassed"]:
                gate_contexts.append(dict(ctx))
            # Acceptance must be an additional gate, never a new standalone entry.
            if out["gatesPassed"]:
                no_move = dict(ctx)
                no_move["bid"] = no_move["ask"] = ctx["setup"]["entry"]
                blocked = original(no_move)
                assert blocked["finalDecision"] == "WAIT" and "liveAcceptance" in blocked["failedKeys"]
            # Even after the time hold, a repeated M1 cannot satisfy the new-bar requirement.
            if out["gatesPassed"] and ctx["memory"].get("gateBar") is not None and out["finalDecision"] == "WAIT":
                frozen = dict(ctx)
                frozen["now"] = ctx["memory"]["gateSince"] + cfg.hold_ms + MIN
                frozen["m1"] = [b for b in ctx["m1"] if b[0] <= ctx["memory"]["gateBar"]]
                assert original(frozen)["finalDecision"] == "WAIT"
            return out
        data = textbook(mirror)
        with patched(final, spy):
            box, _, _ = replay(data, [("A", SELL if mirror else BUY)], DAY2(14, 45), data[-1][0] + MIN,
                               10, not mirror, 0.25, cfg=cfg)
        entries = [c for c in calls if c[3] == "ENTER NOW"]
        assert len(entries) == 1 and next(iter(box["records"].values()))["enterSent"]
        t, memory, last_bar, _, _ = entries[0]
        assert t - memory["gateSince"] >= cfg.hold_ms and last_bar > memory["gateBar"]
        assert gate_contexts, "a passing context is needed to exercise the pre-entry SL veto"
        candidate = gate_contexts[0]
        reports = dict(candidate["reports"])
        reports["invalidation"] = {**reports["invalidation"], "invalidated": False,
                                   "preEntrySLTouched": True, "preEntrySLTs": t}
        blocked = final.run({**candidate, "reports": reports})
        assert blocked["finalDecision"] == "WAIT" and "preEntrySL" in blocked["failedKeys"], blocked
        assert not reports["invalidation"]["invalidated"]  # no permanent invalidation transition

    # A failed condition resets both the timer and the candle marker, including for persisted records.
    box = state.ensure_state({})
    rec, _ = confirmation.register(box, {**RAW, "timestamp": DAY2(14, 45)}, DAY2(14, 45), cfg)
    t = DAY2(14, 46)
    zt = {"touched": False, "agentName": "ZoneTouchAgent"}
    inv = {"invalidated": False}
    def event(passed, bar):
        return {"final": {"agentName": final.SPEC.name, "finalDecision": "WAIT", "gatesPassed": passed,
                          "finalScore": 0, "finalConfidence": 0, "board": {}, "mainReasons": [],
                          "shouldNotifyTelegram": False},
                "reports": {"zoneTouch": zt, "invalidation": inv}, "latestClosedM1": bar, "message": ""}
    state.apply(box, rec, event(True, t - MIN), t, cfg)
    assert (rec["gateSince"], rec["gateBar"]) == (t, t - MIN)
    state.apply(box, rec, event(False, t), t + 1000, cfg)
    assert rec["gateSince"] is None and rec["gateBar"] is None
    state.apply(box, rec, event(True, t), t + 2000, cfg)
    assert (rec["gateSince"], rec["gateBar"]) == (t + 2000, t)
    e = event(True, t + MIN)
    e["holdReset"] = True  # an observation gap requires a fresh timer and candle
    state.apply(box, rec, e, t + MIN, cfg)
    assert (rec["gateSince"], rec["gateBar"]) == (t + MIN, t + MIN)
    confirmation.step(box, {}, cfg, t + MIN + 1000)  # missing snapshot resets immediately
    assert rec["gateSince"] is None and rec["gateBar"] is None and rec["gateLast"] is None


def check_institution():
    """The footprint reader: the institution's signs are named and weighed from closed candles and their tick volume,
    and without one the entry does not print. Absorption and a defended level count 2 each, distribution counts -2,
    a quiet band is nobody's fight, a push on no volume does not count and a climax is refused."""
    st = intake.run({"raw": dict(RAW, timestamp=DAY2(15, 0)), "now": DAY2(15, 1), "maxAgeMin": 240})["setup"]
    g, t0 = geo(st), DAY2(15, 0)

    def read(rows):
        m1 = bars(t0, rows)
        return institution.run({"setup": st, "geo": g, "m1": m1, "m5": m1,
                                "touch": {"touched": True, "visitStart": t0, "touchTime": t0, "touchPrice": 2003.0}})

    def names(r):
        return [x.split(":")[0] for x in r["footprints"]]

    gap = read([(2003.0, 2004.0, 2002.0, 2003.4), (2003.4, 2006.0, 2003.3, 2005.8),
                (2005.8, 2008.0, 2005.6, 2007.9), (2007.9, 2009.0, 2007.6, 2008.5)])
    assert names(gap) == ["IMBALANCE"] and gap["weight"] == 2 and gap["status"] == "PASS", gap["footprints"]
    fight = read([(2006.0, 2006.3, 2003.0, 2006.1), (2006.1, 2006.4, 2002.9, 2006.2), (2006.2, 2006.5, 2003.1, 2005.8),
                  (2005.8, 2006.0, 2003.2, 2005.9)])
    assert "ABSORPTION" in names(fight) and "DEFENDED_LEVEL" in names(fight) and fight["weight"] == 4, fight["footprints"]
    sold = read([(2002.0, 2005.0, 2001.8, 2001.9), (2001.9, 2005.2, 2001.7, 2001.8), (2001.8, 2005.1, 2001.5, 2002.0),
                 (2002.0, 2005.0, 2001.9, 2001.7)])
    assert names(sold) == ["DISTRIBUTION"] and sold["weight"] == -2 and sold["status"] == "FAIL", sold["footprints"]
    quiet = read([(2004.5, 2004.7, 2004.3, 2004.6)] * 5)  # a quiet line is not a fight at the level
    assert quiet["weight"] == 0 and not quiet["footprints"] and "no institutional footprint" in quiet["summary"], quiet

    # tick volume: the same geometry reads differently when the feed says who was there
    def read_vol(rows, vols):
        pre = [(t0 - 15 * MIN + i * MIN, 2004.5, 2004.7, 2004.3, 2004.6, 100.0) for i in range(15)]
        m1 = pre + [(t0 + i * MIN, o, h, lo, c, vols[i]) for i, (o, h, lo, c) in enumerate(rows)]
        return institution.run({"setup": st, "geo": g, "m1": m1, "m5": m1,
                                "touch": {"touched": True, "visitStart": t0, "touchTime": t0, "touchPrice": 2003.0}})

    fight = [(2006.0, 2006.3, 2003.0, 2006.1), (2006.1, 2006.4, 2002.9, 2006.2), (2006.2, 2006.5, 2003.1, 2005.8),
             (2005.8, 2006.0, 2003.2, 2005.9)]
    heavy = read_vol(fight, [400.0] * 4)  # the same band, on 4x the volume: somebody was there
    assert heavy["volumeAvailable"] and "ABSORPTION" in names(heavy) and "tick volume" in heavy["footprints"][0], heavy
    light = read_vol(fight, [40.0] * 4)  # the same band on quiet volume: nobody's fight, no absorption
    assert light["volumeAvailable"] and "ABSORPTION" not in names(light), light["footprints"]
    push = [(2002.0, 2002.4, 2001.6, 2002.1)] * 9 + [(2002.1, 2004.0, 2002.0, 2003.8)]
    weak = read_vol(push, [100.0] * 9 + [30.0])  # a push without volume: the displacement does not count alone
    assert "WEAK_VOLUME_PUSH" in names(weak) and weak["weight"] == 0, weak["footprints"]
    strong = read_vol(push, [100.0] * 9 + [300.0])
    assert "WEAK_VOLUME_PUSH" not in names(strong) and strong["weight"] == 2, strong["footprints"]
    climax = read_vol([(2002.0, 2002.4, 2001.6, 2002.1)] * 9 + [(2002.1, 2006.0, 2002.0, 2002.6)], [100.0] * 9 + [500.0])
    assert names(climax) == ["VOLUME_CLIMAX"] and climax["weight"] == -2, climax["footprints"]

    def silent(original, ctx):
        out = original(ctx)
        return out if out["status"] == "NOT_APPLICABLE" else {**out, "weight": 0, "major": 0, "minor": 0, "against": 0,
                                                            "footprints": [], "status": "FAIL",
                                                            "facts": {**(out.get("facts") or {}), "weight": 0}}

    calls = []

    def spy(original, ctx):
        out = original(ctx)
        calls.append(out)
        return out

    with patched(institution, silent), patched(final, spy):
        box, timeline, _ = textbook_run(step=10)
    assert not entered(box, timeline), timeline  # retail drift is not an entry
    assert any("institution" in c["failedKeys"] for c in calls), calls[-1]["failedKeys"]

    box, timeline, _ = textbook_run(step=10)  # the clean setup does leave a footprint, and the message names it
    text = [t for _, t in box["outbox"] if t.startswith("🟢")][-1]
    section = text.split("🐋 Shenjat e institucionit", 1)[1].split("\n\n", 1)[0]
    assert any(n in section for n in ("ABSORPTION", "DISPLACEMENT", "IMBALANCE", "STOP_RUN_RECLAIM",
                                      "DEFENDED_LEVEL")), section


MAGNET_TOUCH = {"touched": True, "touchTime": None, "touchPrice": 2004.0, "visitStart": None, "touchCount": 1,
                "touchQuality": "CLEAN_TOUCH"}


def magnet_day(shallow=True, resume_vol=100.0, broke=False):
    """Made-up M1 of a BUY whose zone 2000-2004 is touched at 15:00, then a 12-point push (2004 -> 2016), the pull-back
    and the second leg: the shape the Magnets agent has to read (how deep the pull-back came, whether it held, whether
    the second leg closed beyond it on volume)."""
    t = DAY2(15, 0)
    flat = [(2009.8, 2010.2, 2009.6, 2010.0)] * 40
    visit = [(2010.0, 2010.2, 2003.4, 2004.0)]
    push = [(2004 + 2 * i, 2006.2 + 2 * i, 2003.9 + 2 * i, 2006 + 2 * i) for i in range(6)]  # to 2016
    if shallow:
        back = [(2016.0, 2016.1, 2014.0, 2014.2), (2014.2, 2014.3, 2014.0, 2014.1)]  # 17% of the push: not consumed
    elif broke:
        back = [(2016.0, 2016.1, 2013.5, 2014.0), (2014.0, 2014.2, 2008.0, 1999.4)]  # through the far edge
    else:
        back = [(2016.0, 2016.1, 2013.5, 2014.0), (2014.0, 2014.2, 2010.0, 2010.4),
                (2010.4, 2010.6, 2008.0, 2008.3)]  # 64%: consumed, held
    last = [(2014.3, 2014.5, 2014.1, 2014.4)] if shallow else \
        [(2008.3, 2014.7, 2008.1, 2014.5)]  # the second leg closes beyond the pull-back's last two highs
    m1 = bars(t, flat + visit + push + back + last)
    m1 = [(*b[:5], resume_vol if b is m1[-1] else 100.0) for b in m1]
    return m1


def magnet_ctx(m1, touched=True):
    from dataclasses import replace as _replace
    st = {**RAW, "symbol": "XAUUSD", "zoneLow": 2000, "zoneHigh": 2004, "entry": 2002, "stopLoss": 1992,
          "invalidation": 1992, "takeProfits": [2025, 2045]}
    now = m1[-1][0] + MIN
    touch = dict(MAGNET_TOUCH, visitStart=m1[40][0], touchTime=m1[40][0], touched=touched)
    ctx = {"setup": st, "geo": geo(st), "touch": touch, "now": now,
           "m1": [flip(b, 1) for b in m1], "m5": [flip(b, 1) for b in group(m1, 5)],
           "h1": [flip(b, 1) for b in group(m1, 60)], "cfg": _replace(CFG, profile="hybrid")}
    return ctx, now


def check_magnets():
    """The magnet map: free way or a pull-back to consume, and the second leg with volume. The return to the origin is
    read before the entry, not after it."""
    from confirmation.agents import magnets
    ctx, _ = magnet_ctx(magnet_day())
    rep = magnets.run(View({**ctx, "touch": dict(MAGNET_TOUCH, touched=False, visitStart=None)}, magnets.SPEC.inputs))
    assert rep["status"] == "NOT_APPLICABLE" and rep["freePath"] is False, rep  # before the touch: nothing to map

    rep = magnets.run(View(ctx, magnets.SPEC.inputs))  # a shallow pull-back: not consumed
    assert not rep["consumed"] and rep["held"] and not rep["resumed"], rep
    assert "only 17% of the push" in rep["summary"], rep["summary"]
    assert all(x["side"] == "forward" for x in rep["forward"]), rep["forward"]
    assert all(x["side"] == "return" for x in rep["returnLevels"]), rep["returnLevels"]
    assert all(x["r"] > 0 for x in rep["forward"]) and all(x["r"] > 0 for x in rep["returnLevels"]), rep["magnets"]

    # The M5 level that stands in the way (the resistance a move stalls under) and the level a pull-back returns to.
    m5 = bars(DAY2(14, 0), [(2004, 2006, 2003, 2005)] * 5 + [(2005, 2010, 2004, 2009), (2009, 2016, 2008, 2014),
                                                            (2014, 2015, 2008, 2009), (2009, 2012, 2006, 2007)], 5 * MIN)
    assert magnets.ahead(geo({**RAW, "symbol": "XAUUSD"}), m5, 2010.0, 10.0) == (2016, "swing high", 0.6)
    assert magnets.ahead(geo({**RAW, "symbol": "XAUUSD"}), m5, 2017.0, 10.0) is None  # nothing above the price

    deep = magnets.run(View(magnet_ctx(magnet_day(shallow=False))[0], magnets.SPEC.inputs))
    assert deep["consumed"] and deep["held"], deep  # 64% given back and held: the pull-back is consumed
    assert not deep["resumed"] and "second leg" in deep["summary"], deep["summary"]
    assert deep["retestDepthPct"] >= 60 and deep["pullback"].count("%") == 1, deep

    done = magnets.run(View(magnet_ctx(magnet_day(shallow=False, resume_vol=300.0))[0], magnets.SPEC.inputs))
    assert done["resumed"] and done["resumptionVol"] >= 1.5 and done["recommendation"] == "SUPPORT_ENTRY", done
    quiet = magnets.run(View(magnet_ctx(magnet_day(shallow=False, resume_vol=100.0))[0], magnets.SPEC.inputs))
    assert not quiet["resumed"] and quiet["consumed"], quiet  # the close without volume is no second leg

    bad = magnets.run(View(magnet_ctx(magnet_day(shallow=False, broke=True))[0], magnets.SPEC.inputs))
    assert not bad["held"] and not bad["resumed"] and "lost the zone" in bad["summary"], bad

    # A price above every M5 resistance has a free way in: entry A and no wait for a pull-back.
    free = magnet_day(shallow=False, resume_vol=300.0)
    free[-1] = (free[-1][0], 2016.4, 2018.4, 2016.2, 2018.0, free[-1][5])
    rep = magnets.run(View(magnet_ctx(free)[0], magnets.SPEC.inputs))
    assert rep["freePath"] and rep["status"] == "PASS", rep
    assert "the way to the target is free" in rep["summary"], rep["summary"]


def check_hybrid_gates():
    """CONFIRMATION_PROFILE=hybrid: a free way enters at once (A); with magnets in the way the entry waits for the
    consumed, held pull-back and the second leg with volume (B). The zone profile is untouched by both gates."""
    from dataclasses import replace
    from confirmation.agents import magnets

    def stub(free, consumed, held, resumed, depth=None, vol=None):
        def make(original, ctx):
            g, st = ctx["geo"], ctx["setup"]
            px = st["takeProfits"][0]
            fwd = [] if free else [{"price": px, "kind": "FVG bearish", "tf": "M5", "strength": 2, "r": 0.8,
                                    "side": "forward"}]
            ret = [{"price": st["zoneLow"], "kind": "swing low", "tf": "M1", "strength": 1, "r": 0.3,
                    "side": "return"}]
            ok = free or (consumed and held and resumed)
            return report(magnets.SPEC, "PASS" if ok else "CAUTION", 75 if ok else 55, 70,
                          evidence_for=["the magnet map"], evidence_against=[],
                          summary="the way is free" if free else "magnets in the way",
                          recommendation="SUPPORT_ENTRY" if ok else "WAIT",
                          magnets=fwd + ret, forward=fwd, returnLevels=ret, freePath=free,
                          nearestForwardR=None if free else 0.8, targetR=2.3, consumed=consumed, held=held,
                          resumed=resumed, retestDepthPct=depth, resumptionVol=vol, profile="hybrid",
                          pullback="the pull-back", facts={"freePath": free, "forward": len(fwd)})
        return make

    data = textbook()
    base = dict(enabled=True, mode="simulation", live_acceptance=False, require_new_m1=False, hold_ms=2000,
                profile="hybrid", min_live_rr=1.0, min_footprints=1, allow_legacy_v6=True)
    cfg = Config(**base)

    def replay_with(stubber, cfg=cfg):
        keys = []

        def spy(original, ctx):
            out = original(ctx)
            keys.extend(out["failedKeys"])
            return out

        with patched(magnets, stubber), patched(final, spy):
            box, timeline, _ = replay(data, [("A", BUY)], DAY2(14, 45), data[-1][0] + MIN, 10, True, 0.25, cfg=cfg)
        return box, [x[3] for x in timeline], set(keys)

    box, seen, _ = replay_with(stub(True, False, False, False))
    text = "\n".join(t for _, t in box["outbox"] if t.startswith("🟢"))
    assert seen.count("ENTER NOW") == 1 and "🧲 Rruga deri TP1" in text and "⚡ Hyrje A" in text, (seen, text)
    assert "🎯 Profili hybrid: target TP2" in text, text  # the profile's target is named on the ticket

    box, seen, keys = replay_with(stub(False, False, True, False))
    assert "ENTER NOW" not in seen and "magnets" in keys, (seen, keys)  # in the way and not consumed: no entry

    box, seen, keys = replay_with(stub(False, True, True, False))
    assert "ENTER NOW" not in seen and "resumption" in keys, (seen, keys)  # consumed and held, no second leg yet

    box, seen, _ = replay_with(stub(False, True, True, True, depth=72, vol=1.9))
    text = "\n".join(t for _, t in box["outbox"] if t.startswith("🟢"))
    assert seen.count("ENTER NOW") == 1 and "🔁 Hyrje B" in text and "↩️ Rikthimi normal te" in text, (seen, text)

    # The zone profile never reads the two gates: the same moments pass or fail for the reasons they did before.
    zone = replay(data, [("A", BUY)], DAY2(14, 45), data[-1][0] + MIN, 10, True, 0.25,
                  cfg=replace(cfg, profile="zone", min_live_rr=1.5, min_footprints=2))[1]
    assert [x[3] for x in zone].count("ENTER NOW") == 1, zone


def check_excursion():
    """Modeled alert-quote MAE / MFE, never broker fills or actual P&L, in the books and on the message."""
    from confirmation.agents import accountant as acc
    box = {}
    for mae, mfe, mode in ((-0.1, 0.8, "A"), (-0.4, 1.2, "B"), (-0.2, 1.0, "B")):
        acc.excursion(box, mae, mfe, mode)
    assert acc.excursion_stats(box) == (3, -0.23, -0.4, 1.0), acc.excursion_stats(box)
    assert acc.excursion_stats(box, "B") == (2, -0.3, -0.4, 1.1)
    line = acc.excursion_line(box)
    assert "Rruga e modeluar pas alarmit ENTER NOW" in line and "jo mbushje brokeri/P&L real" in line
    assert "Hyrje A: -0.10R / +0.80R (1)" in line and "Hyrje B:" in line, line
    assert acc.excursion_line({}) == "" and acc.excursion_stats({}) is None
    assert "📉 Rruga e modeluar pas alarmit ENTER NOW" in acc.month_report(box, "2026-12")  # owner's monthly line

    # The followed trade records both excursions and prints them when it closes.
    t = DAY2(15, 0)
    box2 = {"records": {}, "outbox": [], "ledger": {}}
    rec, _ = confirmation.register(box2, dict(RAW, setupId="X:E", timestamp=t - 60 * MIN), t - 60 * MIN, CFG)
    tr = {"side": "BUY", "digits": 2, "tps": [2025, 2045], "stop": 1992, "hit": 0, "status": "open", "at": None,
          "best": 2002.0, "mae": 0.0, "mfe": 0.0, "entryMode": "B", "entry": {"px": 2002.0, "t": t - MIN, "sl": 1992}}
    rec["follow"] = {"mode": "trade", "until": t + after.FOLLOW, "seen": t - 2 * MIN, "m5": 0, "notes": 0, "noteAt": 0,
                     "flags": [], "warned": False, "legs": [], "fcDone": True, "trade": tr}
    m1 = bars(t, [(2002.0, 2002.4, 2000.4, 2000.6), (2000.6, 2010.0, 2000.5, 2009.5),
                  (2009.5, 2046.0, 2009.4, 2045.5)])
    acts = after.advance(box2, rec, {"m1": m1, "m5": [], "bid": 2045.5, "ask": 2045.7}, m1[-1][0] + MIN)
    assert tr["status"] == "won" and tr["mae"] < 0 and tr["mfe"] > 4, tr
    assert "📉 Ky trade: MAE" in acts[-1][1], acts[-1][1]
    assert acc.excursion_stats(box2, "B")[0] == 1, box2.get("mm")


def check_post_decision_candle_boundaries():
    """Ignore decision-minute/forming candles; classify only whole later M1 bars and resolve intra-bar ties conservatively."""
    from v6 import stamp

    t, decision = DAY2(15, 0), DAY2(15, 0) + 30_000
    st = intake.run({"raw": dict(RAW, setupId="X:O", timestamp=t - MIN),
                     "now": decision, "maxAgeMin": 240})["setup"]
    first_open = after._first_wholly_post_decision_m1_open(decision)
    assert first_open == t + MIN

    def outcome_record(setup_id="X:O"):
        setup = dict(st, setupId=setup_id)
        return {"setup": setup, "follow": {"mode": "outcome", "since": decision,
                                             "until": decision + after.OUTCOME_MS, "seen": first_open - MIN,
                                             "after_open_ms": first_open, "quiet": False},
                "decision": "WAIT", "state": "WAITING_FOR_CONFIRMATION", "updated": decision,
                "enterSent": False, "board": {"priceAction": "SUPPORT"}}

    crossed_before_decision = bars(t, [(2002, 2026, 1990, 2025)])  # TP1 and SL both touched in the decision minute
    safe = bars(first_open, [(2002, 2010, 2001, 2005)])
    no_entry_box, no_entry = {}, outcome_record()
    assert not after.outcome(no_entry_box, no_entry, {"m1": crossed_before_decision + safe}, t + 2 * MIN)
    forming = bars(t + 2 * MIN, [(2002, 2026, 2000, 2025)])
    assert not after.outcome(no_entry_box, no_entry, {"m1": crossed_before_decision + safe + forming},
                              t + 2 * MIN + 30_000)
    assert no_entry["follow"] is not None and not no_entry.get("paid")
    hypothetical = after.outcome(no_entry_box, no_entry, {"m1": crossed_before_decision + safe + forming},
                                 t + 3 * MIN)
    assert hypothetical and "REZULTAT HIPOTETIK" in hypothetical[0][1]
    wording = hypothetical[0][1]
    assert "nuk e bën WAIT gabim" in wording
    assert wording.splitlines()[-1] == (
        "Rezultat hipotetik pas vendimit: nuk provon se hyrja ishte e vlefshme, e dërguar apo e ekzekutuar. "
        "Nuk është trade/P&L real dhe, më vete, nuk e bën WAIT gabim."
    ), wording
    assert no_entry["decision"] == "WAIT" and not no_entry["enterSent"] and no_entry["paid"]
    for book in (no_entry_box["score"], no_entry_box["daily"][accountant.day_key(t + 3 * MIN)],
                 no_entry_box["monthly"][accountant.month_key(t + 3 * MIN)]):
        assert book["skipped"] == [1, 0] and book["entered"] == [0, 0]
        assert book["r"] == 0.0 and book["closed"] == 0, book
    no_entry_report = accountant.month_report(no_entry_box, accountant.month_key(t + 3 * MIN))
    assert "rrugë çmimi hipotetike; jo trade/P&L real" in no_entry_report
    assert "nuk provon se hyrja ishte e vlefshme ose se WAIT ishte gabim" in no_entry_report
    assert not no_entry_box.get("ledger") and not no_entry_box.get("gates") and not no_entry_box.get("mm"), no_entry_box

    ambiguous_box, ambiguous = {}, outcome_record("X:AMB")
    both_after = bars(first_open, [(2002, 2026, 1990, 2025)])
    message = after.outcome(ambiguous_box, ambiguous, {"m1": both_after}, t + 2 * MIN)
    assert "SL 1992.00 u prek" in message[0][1] and "para TP1 2025.00" in message[0][1], message
    assert ambiguous_box["score"]["skipped"] == [0, 1] and not ambiguous_box.get("ledger"), ambiguous_box

    trade_box = state.ensure_state({})
    trade_rec, _ = confirmation.register(trade_box, dict(RAW, setupId="X:T", timestamp=t - MIN), t - MIN, CFG)
    entry = {"px": 2002.0, "t": decision, "sl": 1992.0}
    trade_rec["enterSent"] = True
    trade_rec["follow"] = {"mode": "trade", "until": decision + after.FOLLOW,
                            "seen": first_open - MIN, "after_open_ms": first_open,
                            "m5": 0, "notes": 0, "noteAt": 0, "flags": [], "warned": False,
                            "legs": [], "fcDone": True,
                            "trade": {"side": "BUY", "digits": 2, "tps": [2025.0, 2045.0], "stop": 1992.0,
                                      "hit": 0, "status": "open", "at": None, "best": 2002.0,
                                      "mae": 0.0, "mfe": 0.0, "entryMode": "A",
                                      "entry": entry}}
    assert not after.trade(trade_box, trade_rec, {"m1": crossed_before_decision + safe, "m5": [],
                                                  "bid": 2005.0, "ask": 2005.1}, t + 2 * MIN)
    trade_forming = bars(t + 2 * MIN, [(2002, 2026, 1990, 2025)])
    assert not after.trade(trade_box, trade_rec, {"m1": crossed_before_decision + safe + trade_forming, "m5": [],
                                                  "bid": 2005.0, "ask": 2005.1}, t + 2 * MIN + 30_000)
    closed = after.trade(trade_box, trade_rec, {"m1": crossed_before_decision + safe + trade_forming, "m5": [],
                                                "bid": 2005.0, "ask": 2005.1}, t + 3 * MIN)
    assert trade_rec["follow"]["mode"] == "hunt" and trade_rec["follow"]["from"] == t + 2 * MIN
    assert stamp(t + 3 * MIN) in closed[0][1] and "SL U PREK" in closed[0][1], closed
    assert after.ALERT_PATH_NOTE in closed[0][1], closed

    # The M1 candle that proves the modeled SL event must remain in the hunt context and mark SL as taken.
    hunt_input = {}

    def end_hunt(_original, ctx):
        hunt_input["m1"] = list(ctx["m1"])
        return {"trapDetected": False, "dead": True, "deadReason": "test: stop path already closed"}

    with patched(hunter, end_hunt):
        hunt_message = after.hunt(trade_box, trade_rec,
                                  {"m1": crossed_before_decision + safe + trade_forming, "m5": []}, t + 4 * MIN)
    assert any(b[0] == t + 2 * MIN for b in hunt_input["m1"]), hunt_input
    assert after.ALERT_PATH_NOTE in hunt_message[0][1], hunt_message
    assert trade_rec["follow"] is None, trade_rec["follow"]

    unentered_hunt = outcome_record("X:NH")
    unentered_hunt["follow"] = {"mode": "hunt", "from": first_open, "until": t + after.HUNT_MS,
                                 "seen": 0, "why": "explicit invalidation"}
    with patched(hunter, end_hunt):
        hypothetical_hunt = after.hunt({}, unentered_hunt, {"m1": safe, "m5": []}, t + 2 * MIN)
    assert after.NO_ENTRY_PATH_NOTE in hypothetical_hunt[0][1], hypothetical_hunt


def check_quality_rules():
    """Each quality rule alone keeps the same clean setup from ENTER NOW."""
    touched = lambda ctx: ctx["touch"]["touched"]  # noqa: E731

    def boom(original, ctx):
        raise RuntimeError("test crash")

    cases = {
        "hard invalidation": (invalidation, lambda o, c: {
            **o(c), "status": "BLOCK", "score": 0, "confidence": 95, "hardBlock": True, "invalidated": True,
            "invalidationType": "CLOSE_BEYOND_INVALIDATION", "invalidationTs": c["now"],
            "invalidationTimeframe": "M5", "reason": "test: explicit M5 close",
            "evidenceAgainst": ["test: explicit M5 close"], "recommendation": "INVALIDATE"}
            if touched(c) else o(c)),
        "price action fails": (price_action, lambda o, c: {
            **o(c), "status": "FAIL", "score": 20, "recommendation": "AVOID",
            "evidenceAgainst": ["test: no reaction"]} if touched(c) else o(c)),
        "LTF timing veto": (ltf, lambda o, c: {
            **o(c), "status": "FAIL", "score": 35, "recommendation": "AVOID",
            "alignment": "MOSTLY_AGAINST", "evidenceAgainst": ["M15 and M5 against the setup"]}
            if touched(c) else o(c)),
        "risk too far": (risk, lambda o, c: {
            **o(c), "status": "FAIL", "score": 10, "recommendation": "AVOID", "riskFlags": ["PRICE_TOO_FAR_FROM_ZONE"],
            "evidenceAgainst": ["test: too far"]} if touched(c) else o(c)),
        "abnormal spread": (spread, lambda o, c: {
            **o(c), "status": "BLOCK", "score": 30, "hardBlock": True, "riskFlags": ["ABNORMAL_SPREAD"],
            "evidenceAgainst": ["test: spread 5x"], "recommendation": "WAIT"}),
        "agent crash": (liquidity, boom),
        "schema violation": (momentum, lambda o, c: {k: v for k, v in o(c).items() if k != "efficiency"}),
    }
    for name, (module, fn) in cases.items():
        logging.getLogger("confirmation").disabled = name == "agent crash"  # its traceback is expected
        with patched(module, fn):
            box, timeline, _ = textbook_run(step=10)
        logging.getLogger("confirmation").disabled = False
        assert not entered(box, timeline), (name, timeline)
        decisions = {x[3] for x in timeline if not x[1].endswith(DERIVED)}  # a retest setup starts undecided
        if name == "hard invalidation":
            assert next(iter(box["records"].values()))["state"] == "INVALIDATED", timeline
            inv = next(t for _, t in box["outbox"] if t.startswith("🔴 MULTI-AGENT CONFIRMATION — INVALIDATED"))
            assert "Invalidation reason:" in inv and inv.endswith("Final status: CANCELLED — DO NOT ENTER"), inv
            assert "Agjentët nuk ndalen: 60 min ndjekin nëse ishte stop hunt" in inv, inv  # what is followed next
        if name in ("abnormal spread", "agent crash", "schema violation"):
            assert decisions <= {"WAIT", "MISSED_MOVE"}, (name, decisions)  # temporary / data problems: WAIT
    m1 = textbook()
    box, timeline, _ = replay(m1, [("A", dict(BUY, required_ifvg_level=2050.0))], DAY2(14, 45),
                              m1[-1][0] + MIN, 10, True, 0.25, cfg=CFG)
    assert not entered(box, timeline)
    gated = [rec for rec in box["records"].values() if rec["id"].endswith(":A")]
    assert gated and any("requiredIfvg" in rec.get("why", {}).get("keys", []) for rec in gated), gated


def check_spread_wait_then_re_evaluation():
    """The real abnormal-spread gate waits, then the same unmodified setup is re-evaluated and may enter only after
    the spread normalizes and every other legitimate gate and hold condition passes."""
    import confirmation.simulate as simulator

    original_snapshot = simulator.snapshot
    recovery_at = DAY2(15, 18)
    observations = []

    def scheduled_snapshot(*args, **kwargs):
        snap = original_snapshot(*args, **kwargs)
        if snap["now"] < recovery_at:
            snap["ask"], snap["spread"] = snap["bid"] + 1.25, 1.25  # 5x the stable 0.25 baseline
        return snap

    def observe(original, ctx):
        out = original(ctx)
        sp = ctx["reports"]["spread"]
        observations.append((ctx["now"], sp["status"], tuple(sp["riskFlags"]),
                             ctx["reports"]["zoneTouch"]["touched"], out["finalDecision"],
                             tuple(out["failedKeys"])))
        return out

    simulator.snapshot = scheduled_snapshot
    try:
        m1 = textbook()
        with patched(final, observe):
            box, timeline, _ = replay(m1, [("A", BUY)], DAY2(14, 45), m1[-1][0] + MIN,
                                      step_s=1, trend=True, spread=0.25, cfg=CFG)
    finally:
        simulator.snapshot = original_snapshot

    abnormal = [x for x in observations if x[1] == "BLOCK"]
    touched_block = [x for x in abnormal if x[3]]
    assert abnormal and all("ABNORMAL_SPREAD" in x[2] and x[4] != "ENTER NOW" for x in abnormal), abnormal[:3]
    assert touched_block and any("hardBlock" in x[5] for x in touched_block), touched_block[:3]
    recovered = [x for x in observations if x[0] >= recovery_at and x[1] == "PASS"]
    entries = [x for x in observations if x[4] == "ENTER NOW"]
    rec = next(iter(box["records"].values()))
    assert recovered and len(entries) == 1 and entries[0][0] >= recovery_at, (recovered[:3], entries)
    assert rec["state"] == "CONFIRMED_ENTRY" and rec["enterSent"] and timeline, (rec, timeline)


FALSE_SELL = dict(side="SHORT", zone_low=45628.48, zone_high=45897.42, entry=45849.06, sl=46465.00,
                  tps=[44245.63, 43670.80, 42432.66], invalidation=0, name="OTE 0.705 + DO + H4 FVG/OB MT")
DAY18 = lambda h, m: calendar.timegm((2026, 12, 18, h, m, 0)) * 1000  # noqa: E731


def false_sell_day():
    """Made-up M1 candles of the 18 Dec 2026 BTCUSD SELL that gave the false ENTER NOW (12:0x NY): a quiet climb into
    the zone 45628.48-45897.42, the touch, a tight range at the zone and then ~280 points of chop lower without one
    impulse (momentum CHOP 55, efficiency 0.15) while the last M1 presses a new low. Price action, structure and RR
    all read PASS and the score reaches 84 - only the real-reaction gate keeps the entry out."""
    pre, p = [], 45500.0
    for i in range(120):
        c = p + 1.2
        w = 11.0 + 0.5 * (i % 3)
        pre.append((p, max(p, c) + w, min(p, c) - w, c))
        p = c
    push = []
    for _ in range(14):
        c = p + 2.2
        push.append((p, max(p, c) + 10.0, min(p, c) - 9.0, c))
        p = c
    hold = []
    for i in range(45):
        c = p + (6.0 if i % 2 == 0 else -6.0)
        hold.append((p, max(p, c) + 4.0, min(p, c) - 4.0, c))
        p = c
    chop = []
    for i in range(140):
        c = p + (-14.0 if i % 2 == 0 else 9.0)
        chop.append((p, max(p, c) + 5.0, min(p, c) - 5.0, c))
        p = c
    o = chop[-1][0]
    chop[-1] = (o, o + 3.0, o - 9.0, o - 5.0)
    return bars(DAY18(10, 0), pre + push + hold + chop)


def false_sell_setup():
    """The record and the snapshot of the false ENTER NOW's moment (the last closed M1 of false_sell_day)."""
    from confirmation.market import snapshot
    m1 = false_sell_day()
    root = {}
    v6.register(root, "BTCUSD", 2, m1[119][4], [("A", FALSE_SELL)], m1[119][0])
    watch = root["v6"]["watches"]["BTCUSD"]
    box = state.ensure_state({})
    rec, _ = confirmation.register(box, confirmation.from_v6("BTCUSD", watch, watch["scenarios"][0]), m1[119][0], CFG)
    now = m1[-1][0] + MIN
    closed = [b for b in m1 if b[0] + MIN <= now]
    m5 = [b for b in group(closed, 5) if b[0] + 5 * MIN <= now]
    h1 = [b for b in group(closed, 60) if b[0] + 60 * MIN <= now]
    return rec, snapshot("BTCUSD", now, 2, closed[-1][4], closed[-1][4] + 5, closed, m5, False, None, [5.0] * 30, h1), now


def check_real_confirmation():
    """18 Dec 2026 BTCUSD SELL, 12:0x NY: score 84, price action 100, structure 100, RR PASS - and the entry was false
    (an M5 closed back inside the zone 30 min later). At that exact moment the agents now say WAIT on the reaction
    gate; with that veto off the same moment passes every gate, so the veto (not the score) is the fix. And no ENTER
    NOW of the whole day ever prints into a chop: an entry is an impulse with the setup or a pullback at the zone."""
    from dataclasses import replace
    m1 = false_sell_day()
    rec, snap, now = false_sell_setup()
    ev = orchestrator.evaluate(rec, snap, CFG, now)
    fin, r = ev["final"], ev["reports"]
    # With the removed fixed +0.5R +10 bonus, the 18 Dec BTCUSD SELL chop now scores 45 (FAIL) instead of 55 (CAUTION).
    assert r["momentum"]["momentumBias"] == "CHOP" and r["momentum"]["status"] == "FAIL", r["momentum"]
    assert r["priceAction"]["status"] == "PASS" and r["marketStructure"]["status"] == "PASS", (r["priceAction"], r["marketStructure"])
    assert "reaction" in fin["failedKeys"] and "momentum" in fin["failedKeys"] and not fin["gatesPassed"], fin
    assert fin["finalDecision"] in ("WAIT", "AVOID"), fin
    off = orchestrator.evaluate(rec, snap, replace(CFG, no_chop_entry=False), now)["final"]
    assert "reaction" not in off["failedKeys"] and "momentum" in off["failedKeys"] and not off["gatesPassed"], off

    entries = []

    def spy(original, ctx):
        out = original(ctx)
        if out["finalDecision"] == "ENTER NOW":
            mo = ctx["reports"]["momentum"]
            entries.append((mo["momentumBias"], ctx["reports"]["riskReward"]["distanceR"],
                            bool((mo.get("facts") or {}).get("pullback"))))
        return out

    with patched(final, spy):
        box2, timeline, _ = replay(m1, [("A", FALSE_SELL)], m1[119][0], m1[-1][0] + MIN, 10, False, 5.0,
                                   cfg=CFG, symbol="BTCUSD")
    for bias, dist, pullback in entries:  # every entry of the day is a real reaction, never a chop
        assert bias != "CHOP" and (bias == "WITH_SETUP" or pullback or (dist is not None and dist <= final.AT_ZONE_R)), \
            (bias, dist, pullback)


def check_real_confirmation_vetoes():
    """Each new veto alone holds the clean setup back, with its own gate named: a major false-confirmation proof, a
    HTF obstacle inside the room to TP1, an entry at this price with less than 1.5R left to the last TP (the move
    ran), a
    history without an edge, and a losing day (the cool-down)."""
    def captor():
        calls = []

        def spy(original, ctx):
            out = original(ctx)
            calls.append(out)
            return out
        return calls, spy

    def fake_proof(original, ctx):
        out = original(ctx)
        if out["status"] == "NOT_APPLICABLE":
            return out
        return {**out, "status": "CAUTION", "score": 60, "recommendation": "WAIT", "hardBlock": False,
                "riskFlags": ["OPPOSITE_ENGULFING"], "summary": "opposite_engulfing (test)",
                "facts": {**(out.get("facts") or {}), "majorProofs": ["OPPOSITE_ENGULFING"]}}

    def wall(original, ctx):
        out = original(ctx)
        return out if out["status"] == "NOT_APPLICABLE" else {**out, "nearestObstacleR": 0.3}

    def ran_away(original, ctx):
        out = original(ctx)
        return out if out["status"] == "NOT_APPLICABLE" else {**out, "rrEstimate": {**(out.get("rrEstimate") or {}),
                                                                              "tp1": 0.4, "last": 0.8}}

    def coin_flip(original, ctx):
        out = original(ctx)
        return {**out, "analogs": 120, "hitRateTP1": 0.51, "randomBaseline": 0.49, "status": "CAUTION",
                "score": 52, "recommendation": "WAIT",
                "summary": "M5: TP1 before SL in 51% of 120 past turns (random 49%), median run 3.2 ATR"}

    for module, patch, key in ((false_confirm, fake_proof, "falseProof"), (htf, wall, "htfObstacle"),
                               (risk, ran_away, "liveRR"), (historian, coin_flip, "histEdge")):
        calls, spy = captor()
        with patched(module, patch), patched(final, spy):
            box, timeline, _ = textbook_run(step=10)
        assert not entered(box, timeline), (key, timeline)
        assert any(key in c["failedKeys"] for c in calls), (key, calls[-1]["failedKeys"])
        rec = next(iter(box["records"].values()))
        assert (rec.get("why") or {}).get("keys"), (key, rec["why"])  # the gate cost is booked for the monthly report

    # the cool-down: after 2 entries lost today the same 84-score moment needs 85+ and LOW conflict (the third loss of
    # 18 Dec happened the same way: a fresh 84 that repeated the day's two losses)
    from dataclasses import replace
    rec, snap, now = false_sell_setup()
    cfg = replace(CFG, no_chop_entry=False)  # reaction veto off; cool-down still triggers independently of CHOP
    plain = orchestrator.evaluate(rec, snap, cfg, now)["final"]
    assert "coolDown" not in plain["failedKeys"] and plain["finalScore"] < cfg.enter_score + cfg.cool_down_score, plain
    cooled = orchestrator.evaluate(rec, snap, cfg, now, None, 2)["final"]
    assert cooled["finalDecision"] == "WAIT" and "coolDown" in cooled["failedKeys"], cooled

    # a controlled pullback off the extreme is a real reaction; a candle still pressing the extreme is not
    st = intake.run({"raw": dict(RAW, timestamp=DAY2(15, 0)), "now": DAY2(15, 1), "maxAgeMin": 240})["setup"]
    g = geo(st)
    m5 = bars(DAY2(15, 40), [(2006, 2007, 2005, 2006)] * 20, 5 * MIN)
    lead = [(2009, 2010, 2008, 2009.4), (2009.5, 2011.5, 2009, 2011.4)]
    assert final.controlled_pullback(g, bars(DAY2(15, 55), lead + [(2011, 2012, 2009, 2009.5)]), m5)
    assert not final.controlled_pullback(g, bars(DAY2(15, 55), lead + [(2009, 2012, 2008.5, 2011.6)]), m5)
    assert not final.controlled_pullback(g, bars(DAY2(15, 55), lead + [(2003, 2004, 1999, 2000)]), m5)


def check_adverse_htf_veto():
    """A failed HTF read with counter-bias and adverse location is a hard entry veto, not one soft board vote."""
    def adverse_htf(original, ctx):
        out = original(ctx)
        location = "PREMIUM" if ctx["setup"]["direction"] == "BUY" else "DISCOUNT"
        return {**out, "status": "FAIL", "score": 39, "recommendation": "AVOID",
                "htfBias": "AGAINST_SETUP", "location": location,
                "summary": f"1 HTF confluence(s), bias against setup, {location.lower()}"}

    for mirror in (False, True):
        with patched(htf, adverse_htf):
            box, timeline, _ = textbook_run(mirror, step=10)
        assert not entered(box, timeline), (mirror, timeline)
        assert not any(x[3] == "ENTER NOW" for x in timeline), (mirror, timeline)
        why = [r.get("why", {}).get("keys", []) for r in box["records"].values()]
        assert any("adverseHTF" in keys for keys in why), (mirror, why)


def check_inspector():
    """The controller after production: a defective ENTER NOW is sent back and repaired as WAIT, never sent."""
    st = intake.run({"raw": dict(RAW, timestamp=DAY2(15, 0)), "now": DAY2(15, 1), "maxAgeMin": 240})["setup"]
    reps = {k: {"hardBlock": False, "status": "PASS", "riskFlags": [], "recommendation": "SUPPORT_ENTRY"} for k in CORE}
    reps["institution"] = {"hardBlock": False, "status": "PASS", "riskFlags": [], "recommendation": "SUPPORT_ENTRY",
                           "weight": 2, "footprints": ["IMBALANCE: M1 x left an unfilled imbalance"]}
    fin = {"finalDecision": "ENTER NOW", "finalScore": 80, "mainReasons": ["x"], "riskNotes": ["y"]}
    msg = "Setup ID: X:H\n⚡ HYR TANI: BUY XAUUSD — MARKET ORDER\nSL: 1992\nTP: 2025\n" \
          "🐋 Shenjat e institucionit (pesha 2):\n• IMBALANCE: x\n" \
          "Kontroll para se të hysh:\n• x\nFinal score: 80\nWhy confirmed:\n✅ x\nRisks:\n⚠️ y\n" \
          "Final status: REAL CONFIRMATION — ENTER NOW · MANUAL MT5 ENTRY ONLY"
    ok = inspector.run({"setup": st, "final": fin, "message": msg, "reports": reps, "bid": 2003.0, "ask": 2003.25,
                        "dataAgeMs": 20_000, "cfg": CFG})
    assert ok["approved"] and not validate(ok, inspector.SPEC), ok
    bad = inspector.run({"setup": st, "final": fin, "message": msg.replace("Why confirmed:\n", ""), "bid": 2026.0,
                         "reports": {**reps, "liquidity": {**reps["liquidity"], "hardBlock": True}}, "ask": 2026.25,
                         "dataAgeMs": 5 * MIN, "cfg": CFG})
    assert not bad["approved"] and bad["riskFlags"] == ["PRODUCT_DEFECT"] and len(bad["defects"]) == 4, bad["defects"]
    calls = []

    def reject(original, ctx):
        out = original(ctx)
        return out if ctx["final"]["finalDecision"] != "ENTER NOW" else {**out, "approved": False,
                                                                         "defects": ["test: defect"]}

    def spy(original, ctx):
        calls.append(original(ctx))
        return calls[-1]

    with patched(inspector, reject), patched(final, spy):
        box, timeline, _ = textbook_run(step=10)
    assert not entered(box, timeline), timeline
    assert "Final Inspector: test: defect" in {g for c in calls for g in c["failedGates"]}, calls[-1]


def check_board_agents():
    """Candlestick patterns (the arrival is no signal, a strong opposite pattern vetoes), the false confirmation and
    the Historian on made-up candles, BUY terms."""
    st = intake.run({"raw": dict(RAW, timestamp=DAY2(15, 0)), "now": DAY2(15, 1), "maxAgeMin": 240})["setup"]
    g, t, touch = geo(st), DAY2(15, 0), {"touched": True, "visitStart": DAY2(15, 1)}
    visit = [(2005.5, 2006.8, 2005.3, 2006.5), (2006.8, 2007.0, 2003.2, 2003.5),  # the arrival: a bearish engulfing
             (2003.5, 2003.8, 2001.0, 2001.6), (2001.4, 2005.0, 2001.2, 2004.8), (2004.8, 2006.0, 2004.5, 2005.8)]
    m1 = bars(t - 20 * MIN, DRIFT) + bars(t, visit)
    p = patterns.run({"geo": g, "touch": touch, "m1": m1, "m5": []})
    assert p["status"] == "PASS" and not p["patternsAgainst"] and not validate(p, patterns.SPEC), p
    assert any(x["name"] == "Bullish Engulfing" and x["atZone"] and x["confirmed"] for x in p["patternsWith"]), p
    m1 += bars(t + 5 * MIN, [(2005.8, 2007.1, 2005.6, 2007.0), (2007.2, 2007.4, 2003.8, 2004.0),
                             (2004.0, 2004.2, 2002.8, 2003.0)])  # a bearish engulfing after the low, confirmed
    p = patterns.run({"geo": g, "touch": touch, "m1": m1, "m5": []})
    assert p["status"] == "FAIL" and p["riskFlags"] == ["STRONG_OPPOSITE_PATTERN"], p
    push = [(2005.0, 2005.2, 2003.6, 2003.8), (2003.8, 2004.0, 2001.0, 2001.5), (2001.5, 2004.6, 2001.4, 2004.4),
            (2004.5, 2004.6, 2001.0, 2001.2)]  # the push is erased and engulfed by the next candle
    fc = false_confirm.run({"touch": {"touched": True, "visitStart": t}, "geo": g, "setup": st, "trade": None,
                            "m1": bars(t - 20 * MIN, DRIFT) + bars(t, push), "m5": [], "now": t + 5 * MIN})
    assert fc["falseConfirmation"] and fc["hardBlock"] and fc["status"] == "BLOCK", fc
    assert {"PUSH_ERASED", "OPPOSITE_ENGULFING"} <= set(fc["riskFlags"]) and not validate(fc, false_confirm.SPEC)
    hist = []  # 3000 M5 candles of 60-point swings: every past turn ran far beyond the TP1 distance
    for i in range(3000):
        o, c = 2000 + 30 * math.sin(i / 10), 2000 + 30 * math.sin((i + 1) / 10)
        hist.append((t - (3000 - i) * 5 * MIN, o, max(o, c) + 2 + i % 3 * .3, min(o, c) - 2 - i % 4 * .3, c, 1.0))
    h = historian.run({"setup": st, "geo": g, "m5h": hist, "h1": [], "bid": 2002.0, "ask": 2002.25, "now": t})
    assert h["status"] == "PASS" and h["analogs"] >= 20 and h["hitRateTP1"] > h["randomBaseline"], h
    assert "HOURS_UNKNOWN" in h["riskFlags"] and not validate(h, historian.SPEC), h


def check_follow_agents():
    """After the decision: a proven stop hunt becomes a new setup, a real break is 'not worth following', the Trade
    Health Manager warns (DANGER while the trade can still lose, CAUTION after TP1) once per new signal."""
    t, box = DAY2(15, 0), {"records": {}, "outbox": [], "ledger": {}}
    pre = bars(t - 40 * MIN, [(2006 - .07 * i, 2006.6 - .07 * i + 1.5 * (i == 30), 2005.4 - .07 * i,
                               2006 - .07 * (i + 1)) for i in range(40)])
    sweep = [(2003.2, 2003.4, 2000.8, 2001.0), (2001.0, 2001.2, 1997.6, 1998.0), (1998.0, 1998.3, 1995.2, 1995.4),
             (1995.4, 1995.6, 1990.0, 1994.6), (1994.6, 1996.8, 1994.4, 1996.6), (1996.6, 1999.2, 1996.4, 1999.0),
             (1999.0, 2003.2, 1998.8, 2003.0), (2003.0, 2006.2, 2002.8, 2006.0), (2006.0, 2007.2, 2005.6, 2007.0),
             (2007.0, 2007.6, 2006.4, 2007.4), (2007.4, 2008.0, 2007.0, 2007.8)]  # the SL 1992 swept, closed back
    for sid, path in (("X:H", sweep), ("X:D", [(2003 - 3 * i, 2003.3 - 3 * i, 2000 - 3 * i, 2000.2 - 3 * i)
                                               for i in range(10)])):  # X:D: a real break, 1.9R through the SL
        rec, _ = confirmation.register(box, dict(RAW, setupId=sid, timestamp=t - 60 * MIN), t - 60 * MIN, CFG)
        rec["follow"] = {"mode": "hunt", "from": t, "until": t + after.HUNT_MS, "seen": 0, "why": "the SL was taken"}
        m1 = pre + bars(t, path)
        now = m1[-1][0] + MIN
        acts = after.advance(box, rec, {"m1": m1, "m5": [b for b in group(m1, 5) if b[0] + 5 * MIN <= now]}, now)
        confirmation.act(box, rec, acts, now, CFG)
        assert rec["follow"] is None, rec["follow"]
    new, (_, hunt), (_, dead) = box["records"]["X:H-SH"], *box["outbox"]
    assert new["quietTouch"] and new["origin"] == "X:H" and new["state"] == "WAITING_FOR_ZONE_TOUCH", new
    assert (new["setup"]["zoneLow"], new["setup"]["zoneHigh"], new["setup"]["stopLoss"]) == (1990, 1992, 1989), new
    assert "STOP HUNT I KAPUR" in hunt and hunt.count("✅ ") >= 3 and "wicked to 1990.00" in hunt, hunt
    assert "X:D · KY SETUP NUK IA VLEN MË TË NDIQET" in dead and "1.9R beyond the SL 1992.00" in dead, dead
    st = new["setup"] | {"zoneLow": 2000, "zoneHigh": 2004, "entry": 2002, "stopLoss": 1992, "invalidation": 1992}
    m5 = bars(t - 50 * MIN, [(2002, 2002.5, 2001.5, 2002)] * 10, 5 * MIN) + bars(t, [
        (2002 + 2 * i, 2003 + 2 * i, 2001.6 + 2 * i, 2004 + 2 * i) for i in range(5)] + [
        (2012 - 1.5 * i, 2012.3 - 1.5 * i, 2010.3 - 1.5 * i, 2010.5 - 1.5 * i) for i in range(4)], 5 * MIN)
    tr = {"side": "BUY", "digits": 2, "tps": [2025, 2045], "stop": 1992, "hit": 0, "status": "open", "at": None,
          "best": 2012.4, "entry": {"px": 2002.0, "t": t, "sl": 1992}}  # +1R at best, +0.2R now
    ctx = {"setup": st, "geo": geo(st), "trade": tr, "m1": [], "m5": m5, "bid": 2004.0, "ask": 2004.25, "now": t}
    rep = manager.run(ctx)
    assert rep["health"] == "DANGER" and rep["riskFlags"] == ["PROFIT_FADING"] and not validate(rep, manager.SPEC)
    assert manager.run({**ctx, "trade": {**tr, "hit": 1, "stop": 2002.0}})["health"] == "CAUTION"  # SL at BE
    f = {"flags": [], "notes": 0, "noteAt": 0, "warned": False, "legs": [], "trade": tr}
    sent = after.notes(f, rep, "T", t)
    assert len(sent) == 1 and sent[0][1].startswith("🔴 T · MENAXHERI: RREZIK") and "+0.20R" in sent[0][1], sent
    assert not after.notes(f, rep, "T", t + MIN)  # the same proof is not sent twice

    # Short-side structure uses the last confirmed swing high and must prove a close above it.
    short_setup = st | {"direction": "SELL", "zoneLow": 2000, "zoneHigh": 2004, "entry": 2002,
                        "stopLoss": 2012, "invalidation": 2012, "takeProfits": [1980, 1960]}
    short_path = [(2005, 2006, 2004, 2005), (2005, 2007, 2003, 2004), (2004, 2008, 2003, 2005),
                  (2005, 2006, 2002, 2004), (2004, 2005, 2001, 2003), (2003, 2010, 2002, 2009)]
    short_m5 = bars(t, short_path, 5 * MIN)
    short_trade = {**tr, "side": "SELL", "stop": 2012, "best": 1990,
                   "entry": {"px": 2002.0, "t": t, "sl": 2012}}
    short_ctx = {**ctx, "setup": short_setup, "geo": geo(short_setup), "trade": short_trade,
                 "m5": short_m5, "bid": 2004.0, "ask": 2004.25}
    short_report = manager.run(short_ctx)
    assert any(flag == "STRUCTURE_BREAK" and "closed above 2008.00" in proof
               for flag, proof in short_report["signals"]), short_report

    # Required liquidity levels are directional, and require a later closed candle to reclaim.
    buy_sweep = bars(t, [(9.5, 10, 8.8, 9.1), (9.1, 9.8, 9.0, 9.6)])
    sell_sweep = bars(t, [(10.5, 11.2, 10.1, 10.9), (10.9, 11.0, 10.2, 10.4)])
    assert liquidity.required_sweep_confirmed(buy_sweep, 0, 9.0, "BUY")
    assert liquidity.required_sweep_confirmed(sell_sweep, 0, 11.0, "SELL")
    assert not liquidity.required_sweep_confirmed(buy_sweep[:1], 0, 9.0, "BUY")


def _old_session(ctx):
    """The original combined SessionNewsSpreadAgent report, to prove the 4 split workers rebuild it identically."""
    from datetime import datetime
    now, sym = ctx["now"], ctx["setup"]["symbol"]
    t = datetime.fromtimestamp(now / 1000, NY)
    score, ev_for, ev_against, flags, block, conf = 100, [], [], [], False, 80
    age = ctx["dataAgeMs"]
    if age is None or age > 3 * MIN:
        block = True
        ev_against.append("no closed M1 candle for 3+ minutes: market closed or feed lag" if age is not None
                          else "no candles at all")
        flags.append("MARKET_STALE")
    name = session.session_of(t)
    ev_for.append(f"{name} session ({t:%a %H:%M} NY): context only")
    minute = t.hour * 60 + t.minute
    for hit, pts, flag, text in ((16 * 60 + 55 <= minute < 18 * 60 + 5, 20, "ROLLOVER",
                                  "daily rollover: thin liquidity"),
                                 (t.weekday() == 4 and t.hour >= 16, 10, "FRIDAY_CLOSE", "Friday close approaching"),
                                 (t.weekday() == 6 and 18 <= t.hour < 19, 10, "WEEKLY_OPEN",
                                  "weekly open: thin market")):
        if hit:
            score -= pts
            ev_against.append(text)
            flags.append(flag)
    cal = ctx["news"]
    if not ("USD" in sym or sym.startswith(("XAU", "BTC"))):
        status = "NOT_APPLICABLE"
        ev_for.append("news: the calendar covers USD events only, not this symbol")
    elif cal is None:
        status = "NO_DATA"
        ev_against.append("news: no calendar data, not checked")
        flags.append("NEWS_DATA_UNAVAILABLE")
    else:
        conf += 10
        near = [e for e in cal if abs(e["ms"] - now) <= 30 * MIN]
        soon = [e for e in cal if 30 * MIN < e["ms"] - now <= 90 * MIN]
        if near:
            status, block = "BLOCKED", True
            ev_against.append(f"high-impact USD news within 30 min: {near[0]['title']}")
            flags.append("HIGH_IMPACT_NEWS")
        elif soon:
            status, score = "SOON", score - 25
            ev_against.append(f"high-impact USD news in {(soon[0]['ms'] - now) // MIN} min: {soon[0]['title']}")
            flags.append("NEWS_SOON")
        else:
            status = "CLEAR"
            ev_for.append("no high-impact USD news within 90 min")
    sp, base, ratio = ctx["spread"], ctx["spreadBaseline"], None
    if sp is None or not base:
        ev_against.append("spread: " + ("no quote" if sp is None else "baseline not ready yet, not judged"))
        flags.append("SPREAD_NOT_JUDGED")
    else:
        conf += 5
        ratio = sp / base
        if ratio >= 4:
            block = True
            ev_against.append(f"spread {ratio:.1f}x its baseline: abnormal")
            flags.append("ABNORMAL_SPREAD")
        elif ratio >= 2.5:
            score -= 20
            ev_against.append(f"spread {ratio:.1f}x its baseline: wide")
            flags.append("WIDE_SPREAD")
        else:
            ev_for.append(f"spread normal ({ratio:.1f}x baseline)")
    st = "BLOCK" if block else "PASS" if score >= 80 else "CAUTION"
    return report(consensus.SPEC_VOICE, st, score if not block else min(score, 30), conf, evidence_for=ev_for,
                  evidence_against=ev_against, flags=flags, hard_block=block,
                  summary=f"{name}; news {status.lower().replace('_', ' ')}"
                          + (f"; spread x{ratio:.1f}" if ratio else ""),
                  recommendation="NO_OPINION" if st == "PASS" else "WAIT", session=name, newsStatus=status,
                  spreadRatio=None if ratio is None else round(ratio, 2))


def check_session():
    base = {"setup": {"symbol": "XAUUSD"}, "now": DAY2(15, 0), "news": [], "spread": 0.25, "spreadBaseline": 0.25,
            "dataAgeMs": 20_000}
    for mod, kw, status, flag in (
            (session, dict(), "PASS", None),
            (session, dict(now=DAY2(22, 15)), "CAUTION", "ROLLOVER"),
            (session, dict(now=DAY4(21, 30)), "CAUTION", "FRIDAY_CLOSE"),
            (news, dict(), "PASS", None),
            (news, dict(news=[{"ms": DAY2(15, 20), "title": "CPI"}]), "BLOCK", "HIGH_IMPACT_NEWS"),
            (news, dict(news=[{"ms": DAY2(16, 0), "title": "CPI"}]), "CAUTION", "NEWS_SOON"),
            (news, dict(news=None), "PASS", "NEWS_DATA_UNAVAILABLE"),
            (news, dict(setup={"symbol": "EURGBP"}), "NOT_APPLICABLE", None),
            (spread, dict(spreadBaseline=None), "PASS", "SPREAD_NOT_JUDGED"),
            (spread, dict(spread=0.70), "CAUTION", "WIDE_SPREAD"),
            (spread, dict(spread=1.25), "BLOCK", "ABNORMAL_SPREAD"),
            (feed, dict(), "PASS", None),
            (feed, dict(dataAgeMs=None), "BLOCK", "MARKET_STALE")):
        r = mod.run({**base, **kw})
        assert r["status"] == status and (flag is None or flag in r["riskFlags"]), (mod.SPEC.key, kw, r)
        assert r["hardBlock"] == (status == "BLOCK") and not validate(r, mod.SPEC), (mod.SPEC.key, kw, r)
    # 1,200 combinations: the 4 single-process workers folded by consensus.voice equal the old session report exactly
    sun = calendar.timegm((2026, 12, 6, 23, 30, 0)) * 1000  # Sunday 18:30 NY
    times = (DAY2(15, 0), DAY2(22, 15), DAY4(21, 30), DAY4(22, 10), sun)
    for t in times:
        for sym in ("XAUUSD", "BTCUSD", "EURUSD", "EURGBP"):
            for cal in (None, [], [{"ms": t + 15 * MIN, "title": "CPI"}], [{"ms": t + 60 * MIN, "title": "NFP"}]):
                for sp, sb in ((None, 0.25), (0.25, None), (0.25, 0.25), (0.70, 0.25), (1.25, 0.25)):
                    for age in (20_000, 4 * MIN, None):
                        ctx = {"setup": {"symbol": sym}, "now": t, "news": cal, "spread": sp, "spreadBaseline": sb,
                               "dataAgeMs": age}
                        parts = {m.SPEC.key: m.run(View(ctx, m.SPEC.inputs)) for m in (session, news, spread, feed)}
                        assert consensus.voice(parts) == _old_session(ctx), (ctx, consensus.voice(parts))
    # Accountant: Tirana (UTC+1 in Dec) midnight splits 22:30 UTC (23:30 Tirana) and 23:30 UTC (00:30 next day)
    box = state.ensure_state({})
    t1, t2 = calendar.timegm((2026, 11, 30, 22, 30, 0)) * 1000, calendar.timegm((2026, 11, 30, 23, 30, 0)) * 1000
    r1 = {"setup": {"timestamp": t1}, "enterSent": True, "board": {"priceAction": "SUPPORT", "htf": "AGAINST"}}
    r2 = {"setup": {"timestamp": t2}, "enterSent": False, "board": {"priceAction": "AGAINST"}}
    accountant.pay(box, r1, True, t1)
    accountant.close_trade(box, 1.5, t1)
    accountant.pay(box, r2, False, t2)
    assert box["daily"]["2026-11-30"]["entered"] == [1, 0] and box["daily"]["2026-12-01"]["skipped"] == [0, 1], box
    assert box["monthly"]["2026-11"]["r"] == 1.5 and box["monthly"]["2026-12"]["skipped"] == [0, 1], box
    assert box["ledger"] == {"priceAction": [1, 0], "htf": [0, 1]}, box["ledger"]  # skipped outcomes do not score workers
    acc = accountant.run({"box": box, "now": t2})
    assert acc["month"] == "2026-12" and acc["winRatePct"] == 100 and not validate(acc, accountant.SPEC), acc
    # First 30 Min & Hunter validate against their own SPECs
    st = intake.run({"raw": dict(RAW, timestamp=t1), "now": t1 + MIN, "maxAgeMin": 240})["setup"]
    m5 = bars(t1 - 50 * MIN, [(2005, 2005.5, 2004.5, 2005.2)] * 10, 5 * MIN) + bars(
        t1, [(2004.2, 2006.0, 2004.0, 2005.8), (2005.9, 2006.0, 2001.5, 2001.8)], 5 * MIN)
    f30 = first30.run({"setup": st, "geo": geo(st), "trade": {"entry": {"px": 2002.0, "t": t1}}, "m5": m5})
    assert f30["falseConfirmation"] and not validate(f30, first30.SPEC), f30
    h_rep = hunter.run({"setup": st, "geo": geo(st), "m1": [], "m5": [], "hunt": {"from": t1, "until": t1 + MIN},
                        "now": t1 + MIN})
    assert h_rep["dead"] and not validate(h_rep, hunter.SPEC), h_rep


def check_config():
    logging.getLogger("confirmation").setLevel(logging.ERROR)  # the clamping warnings below are expected
    keys = ("CONFIRMATION_SYSTEM_ENABLED", "CONFIRMATION_MODE", "CONFIRMATION_ENTER_SCORE", "CONFIRMATION_WAIT_SCORE",
            "CONFIRMATION_MIN_CONFIDENCE", "CONFIRMATION_MIN_CORE_SUPPORTERS", "CONFIRMATION_MAX_CONFLICT_LEVEL",
            "CONFIRMATION_AGENT_INTERVAL_MS", "CONFIRMATION_NO_CHOP_ENTRY", "CONFIRMATION_MIN_OBSTACLE_R",
            "CONFIRMATION_MIN_LIVE_RR", "CONFIRMATION_MIN_FOOTPRINTS", "CONFIRMATION_PROFILE",
            "CONFIRMATION_MIN_RETEST_PCT", "CONFIRMATION_MIN_RESUMPTION_VOL",
            "CONFIRMATION_MIN_HIST_EDGE", "CONFIRMATION_COOL_DOWN_AFTER",
            "CONFIRMATION_MAX_SETUP_AGE_MINUTES")
    saved = {k: os.environ.pop(k, None) for k in keys}
    try:
        config.settings.cache_clear()
        assert config.settings() == Config(), config.settings()  # nothing set: off, with the documented defaults
        os.environ.update(CONFIRMATION_SYSTEM_ENABLED="true", CONFIRMATION_MODE="paper", CONFIRMATION_ENTER_SCORE="70",
                          CONFIRMATION_WAIT_SCORE="75", CONFIRMATION_MIN_CORE_SUPPORTERS="4",
                          CONFIRMATION_MAX_CONFLICT_LEVEL="HIGH", CONFIRMATION_AGENT_INTERVAL_MS="5",
                          CONFIRMATION_NO_CHOP_ENTRY="false", CONFIRMATION_MIN_OBSTACLE_R="0.4",
                          CONFIRMATION_MIN_LIVE_RR="2.0", CONFIRMATION_MIN_FOOTPRINTS="4",
                          CONFIRMATION_MIN_HIST_EDGE="0.1", CONFIRMATION_COOL_DOWN_AFTER="3",
                          CONFIRMATION_MAX_SETUP_AGE_MINUTES="abc")
        config.settings.cache_clear()
        c = config.settings()
        assert (c.enabled, c.mode, c.enter_score, c.wait_score, c.min_core_supporters, c.max_conflict, c.interval_ms,
                c.max_age_min) == (True, "simulation", 70, 60, 4, "MEDIUM", 250, 240), c
        assert (c.no_chop_entry, c.min_obstacle_r, c.min_live_rr, c.min_hist_edge, c.cool_down_after) == \
            (False, 0.4, 2.0, 0.1, 3), c
        assert c.min_footprints == 4, c
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})
        config.settings.cache_clear()
        logging.getLogger("confirmation").setLevel(logging.NOTSET)


def check_profile():
    """CONFIRMATION_PROFILE: zone is the bot as it is; hybrid adds the magnet map and relaxes the live RR and the
    footprint weight on ITS defaults only - an explicit value always wins, an unknown profile falls back to zone."""
    logging.getLogger("confirmation").setLevel(logging.ERROR)
    keys = ("CONFIRMATION_PROFILE", "CONFIRMATION_MIN_LIVE_RR", "CONFIRMATION_MIN_FOOTPRINTS",
            "CONFIRMATION_MIN_RETEST_PCT", "CONFIRMATION_MIN_RESUMPTION_VOL")
    saved = {k: os.environ.pop(k, None) for k in keys}
    try:
        config.settings.cache_clear()
        c = config.settings()
        assert (c.profile, c.min_live_rr, c.min_footprints, c.min_retest_pct, c.min_resumption_vol) == \
            ("zone", 1.5, 2, 0.6, 1.5), c
        os.environ["CONFIRMATION_PROFILE"] = "hybrid"
        config.settings.cache_clear()
        c = config.settings()
        assert (c.profile, c.min_live_rr, c.min_footprints) == ("hybrid", 1.0, 1), c  # TP2 with a smaller RR
        os.environ.update(CONFIRMATION_MIN_LIVE_RR="2.5", CONFIRMATION_MIN_FOOTPRINTS="3",
                          CONFIRMATION_MIN_RETEST_PCT="0.5", CONFIRMATION_MIN_RESUMPTION_VOL="2.0")
        config.settings.cache_clear()
        c = config.settings()
        assert (c.min_live_rr, c.min_footprints, c.min_retest_pct, c.min_resumption_vol) == (2.5, 3, 0.5, 2.0), c
        os.environ["CONFIRMATION_PROFILE"] = "lottery"
        config.settings.cache_clear()
        assert config.settings().profile == "zone"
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
        # Default Config matches LEGACY_COMPATIBILITY (PR #35 safe merge); allow_legacy_v6=False blocks legacy_v0!
        assert Config().allow_legacy_v6 is True
        confirmation.settings = lambda: Config(enabled=True, mode="live", allow_legacy_v6=False)
        blocked_txt = confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now)
        assert "LEGACY_V0 NON-EXECUTABLE" in blocked_txt, blocked_txt
        # Historical hook verification explicitly opts into allow_legacy_v6=True
        confirmation.settings = lambda: Config(enabled=True, mode="live", allow_legacy_v6=True)
        text = confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now)
        box = root["confirm"]
        assert "32 agents" in text and "bot places no order" in text and "follow notice is queued" in text, text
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
        old_id = next(iter(box["records"]))
        box["outbox"].append([now, f"🟡 MULTI-AGENT CONFIRMATION — WAIT\nSetup ID: {old_id}"])
        v6.register(root, "XAUUSD", 2, 3720.0, DEMO, now + MIN)  # a new analysis replaces the earlier setups
        confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now + MIN)
        assert sorted(r["state"] for r in box["records"].values()) == ["CANCELLED"] * 2 + ["WAITING_FOR_ZONE_TOUCH"] * 2
        # Old queued alerts and their cancellation messages are discarded; only the new analysis notice remains.
        assert len(box["outbox"]) == 1 and "Zëvendëson analizën e mëparshme të XAUUSD." in box["outbox"][0][1]
        assert old_id not in box["outbox"][0][1]
        # A setup registered before the notice existed gets the new analysis notice at the next start.
        for r in box["records"].values():
            r.pop("announced", None)
        assert confirmation.announce(box, now + 2 * MIN, Config()) and len(box["outbox"]) == 2
        assert "Zëvendëson" not in box["outbox"][1][1] and "Pair: XAUUSD" in box["outbox"][1][1]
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
        assert confirmation.muted(send) is send
        disabled = confirmation.status_text(root)
        assert "confirmation is OFF" in disabled and "CONFIRMATION_SYSTEM_ENABLED=true" in disabled
        reply = confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now)
        assert "confirmation is OFF" in reply and "watch_v6 again" in reply
    finally:
        confirmation.settings, confirmation.JOURNAL = original, journal


def check_no_execution():
    """The package can only read: no broker / network module, no order API anywhere in it."""
    allowed = {"argparse", "asyncio", "bisect", "collections", "csv", "dataclasses", "datetime", "functools", "json",
               "logging", "math", "os", "pathlib", "re", "statistics", "zoneinfo", "core", "old", "v6", "v13"}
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


def check_staff():
    """The staff sheet: earned weights after 30 cases, probation (half a vote) under 45%, the owner's bench, the walls
    never touched; each discipline note goes out once; benched core workers take their votes out of an ENTER NOW."""
    import dataclasses

    from confirmation.agents import supervisor as sv
    box = {"ledger": {"marketStructure": [10, 25], "priceAction": [5, 30], "momentum": [20, 5], "liquidity": [30, 6]}}
    files = sv.sheet(box, ("htf", "zoneTouch"))
    ms = files["marketStructure"]
    earned = 1 + 0.3 * (10 / 35 - 0.5) / 0.25  # 29% after 35 cases
    assert (ms["status"], ms["vote"], ms["weight"]) == ("PROBATION", 0.5, round(earned / 2, 2))
    assert (files["priceAction"]["status"], files["priceAction"]["weight"]) == ("ACTIVE", 0.7)  # a wall: no probation
    assert files["momentum"]["weight"] == 1.0 and files["liquidity"]["weight"] == 1.3  # under 30 cases / 83%
    assert (files["htf"]["status"], files["htf"]["vote"], files["zoneTouch"]["status"]) == ("BENCHED", 0, "ACTIVE")
    notes = sv.discipline(box, files)
    assert len(notes) == 1 and "marketStructure në PROVË" in notes[0] and not sv.discipline(box, files), notes
    box["ledger"]["marketStructure"] = [20, 45]  # 30 cases later, still 31%: a removal proposal, once
    files = sv.sheet(box)
    notes = sv.discipline(box, files)
    assert len(notes) == 1 and "CONFIRMATION_BENCH=marketStructure" in notes[0] and not sv.discipline(box, files)
    box["ledger"]["marketStructure"] = [60, 45]  # 57%: back from probation
    notes = sv.discipline(box, sv.sheet(box))
    assert len(notes) == 1 and "doli nga prova" in notes[0], notes
    m1 = textbook(False)  # the owner benches three core workers: the clean setup can still enter with the 2 required core votes
    cfg = dataclasses.replace(CFG, bench=("marketStructure", "liquidity", "momentum"))
    box, _, _ = replay(m1, [("A", BUY)], DAY2(14, 45), m1[-1][0] + MIN, 10, True, 0.25, cfg=cfg)
    rec = next(iter(box["records"].values()))
    assert rec["state"] == "CONFIRMED_ENTRY" and not rec["why"]["keys"], (rec["state"], rec.get("why"))


def check_smt():
    """The Intermarket Agent: a new extreme that a twin did not make is an SMT divergence in favour; never against."""
    from confirmation import simulate
    from confirmation.agents import intermarket as im
    t0 = DAY2(15, 0)
    bars = lambda lows: [(t0 + i * MIN, x + 1, x + 2, x, x + 1, 0) for i, x in enumerate(lows)]  # noqa: E731
    sym, touch = bars([100] * 60 + [99, 98.5, 99.5]), {"touched": True, "visitStart": t0 + 60 * MIN}
    held, broke = bars([50] * 60 + [50.5, 51, 50.2]), bars([20] * 60 + [19.8, 19.5, 20])

    def run(m1, partners, t=touch):
        out = im.run({"touch": t, "m1": m1, "partners": partners})
        assert not validate(out, im.SPEC) and final.stance(out) != "AGAINST", out
        return out
    out = run(sym, {"XAGUSD": held, "EURUSD": broke})
    assert (out["status"], out["recommendation"], out["divergences"]) == ("PASS", "SUPPORT_ENTRY", ["XAGUSD"]), out
    assert run(sym, {"EURUSD": broke})["smt"] == "NONE" == run(bars([100] * 63), {"XAGUSD": held})["smt"]
    gone = run(sym, {})
    assert gone["status"] == "NOT_APPLICABLE" and gone["needsMoreData"] and gone["smt"] == "NO_DATA", gone
    assert run(sym, {"XAGUSD": held}, {"touched": False})["status"] == "NOT_APPLICABLE"
    assert config.Config().smt_pairs == (("XAUUSD", "XAGUSD"), ("XAUUSD", "EURUSD"), ("BTCUSD", "ETHUSD"))
    # live: the twins' candles are mirrored like the setup's, so a SELL reads the same as a BUY
    real = simulate.snapshot
    for twin, stance in ((lambda m1: m1, "NEUTRAL"), (lambda m1: [(b[0], 50, 50, 50, 50, 0) for b in m1], "SUPPORT")):
        for mirror in (False, True):
            simulate.snapshot = lambda *a, twin=twin: {**real(*a), "partners": {"XAGUSD": twin(a[5])}}
            try:
                box, timeline, _ = textbook_run(mirror, step=10)
            finally:
                simulate.snapshot = real
            rec = next(iter(box["records"].values()))
            assert rec["state"] == "CONFIRMED_ENTRY" and rec["board"]["intermarket"] == stance, (mirror, rec["board"])


def check_daily_guard():
    """2+ modeled ENTER NOW alert paths hitting SL today (Tirana) add a caveat; the decision stays the same."""
    now, day = DAY2(15, 0), accountant.day_key(DAY2(15, 0))
    box = {"daily": {day: {"entered": [3, 1], "skipped": [0, 0], "r": 0.0, "closed": 0}}}
    assert accountant.daily_guard(box, now) == "" == accountant.daily_guard({}, now)
    box["daily"][day]["entered"][1] = 2
    assert "ROJA DITORE: rruga e modeluar e çmimit pas 2 alarmeve ENTER NOW arriti SL" in accountant.daily_guard(box, now)
    assert "nuk verifikon mbushje ose humbje reale" in accountant.daily_guard(box, now)
    assert accountant.daily_guard(box, now + 24 * 60 * MIN) == ""  # a new day starts clean
    real, state.daily_guard = state.daily_guard, lambda box, now: "\nGUARD"
    try:
        box, _, _ = textbook_run(step=10)
    finally:
        state.daily_guard = real
    rec = next(iter(box["records"].values()))
    noted = [t for _, t in box["outbox"] if t.endswith("\nGUARD")]
    assert rec["state"] == "CONFIRMED_ENTRY" and len(noted) == 1 and "ENTER NOW" in noted[0].splitlines()[0], noted


def check_month_report():
    """The accountant's monthly report: alert-path outcomes, modeled R/value, and one Tirana month-end report."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from confirmation.agents import accountant
    t = int(datetime(2026, 12, 31, 23, 30, tzinfo=ZoneInfo("Europe/Tirane")).timestamp() * 1000)
    box = {"ledger": {"priceAction": [8, 2], "liquidity": [3, 4], "momentum": [5, 5], "htf": [1, 1]}}
    for what in ("registered", "registered", "enter"):
        accountant.made(box, what, t)
    accountant.pay(box, {"enterSent": True, "board": {}}, True, t)
    accountant.close_trade(box, 1.5, t)
    cfg = Config(money_per_r=50, monthly_costs=40)
    assert accountant.month_end(box, t, cfg) is None  # the first look opens the book: no report
    text = accountant.month_end(box, t + 3_600_000, cfg)  # 1 January, 00:30 in Tirana
    for part in ("RAPORTI I MUAJIT 2026-12", "2 setupe", "1 alarme ENTER NOW", "TP1 para SL-së 1",
                 "hit-rate i modeluar 100%", "+1.50R", "jo P&L real", "+75.00", "diferenca orientuese +35.00",
                 "priceAction 8/10"):
        assert part in text, (part, text)
    assert "htf" not in text and accountant.month_end(box, t + 3_660_000, cfg) is None  # once; 2 cases: too few
    assert "Paratë" not in accountant.month_report(box, "2026-12")  # no money per R set: R only


def check_supervisor():
    """Përgjegjësi: the line stops after 30 s stuck (once) and starts again; a wrong decision gets its why."""
    from confirmation.agents import supervisor
    box = {}
    assert supervisor.line(box, {"liquidity": "boom"}, 0) is None and supervisor.line(box, {"x": "y"}, 20_000) is None
    text = supervisor.line(box, {"liquidity": "boom"}, 31_000)
    assert "LINJA U NDAL" in text and "liquidity: boom" in text, text
    assert supervisor.line(box, {"liquidity": "boom"}, 40_000) is None  # once
    assert "LINJA RINISI" in supervisor.line(box, {}, 41_000) and supervisor.line(box, {}, 42_000) is None
    ev = {"final": {"board": {"priceAction": "SUPPORT", "momentum": "AGAINST", "htf": "NEUTRAL"},
                    "failedGates": ["score 78 < 85"]},
          "reports": {"priceAction": {"summary": "rejection wick at the zone"}, "momentum": {"summary": "chop"},
                      "news": {"riskFlags": ["NEWS_SOON"]}}}
    rec = {"setup": {"symbol": "XAUUSD", "direction": "BUY", "setupId": "1-A"}, "decision": "WAIT",
           "enterSent": True, "why": supervisor.snapshot(ev)}
    text = supervisor.post_mortem(rec, False)  # ENTER NOW, then the SL first
    for part in ("pse doli gabim", "priceAction: rejection wick", "momentum: chop", "RRETHANË: NEWS_SOON",
                 "edhe MAKINË"):
        assert part in text, (part, text)
    assert "htf" not in text and supervisor.post_mortem(rec, True) is None  # a right call needs no explanation
    post_box, post_time = {"outbox": []}, DAY2(15, 0)
    after.pay(post_box, dict(rec, decision="ENTER NOW", paid=False), False, post_time)
    assert after.ALERT_PATH_NOTE in post_box["outbox"][-1][1], post_box
    rec["enterSent"] = False
    assert supervisor.post_mortem(rec, True) is None  # a later no-entry TP1 is not worker error
    assert supervisor.post_mortem(rec, False) is None
    ev["final"]["failedKeys"] = ["score", "coreSupporters"]  # a price path alone cannot price these gates
    rec["why"], box = supervisor.snapshot(ev), {}
    supervisor.gate_costs(box, rec, True)
    supervisor.gate_costs(box, rec, False)
    assert not box.get("gates")  # no contemporaneous dispatch-eligibility proof
    verified = dict(rec, dispatchEligibleAtDecision=True)
    supervisor.gate_costs(box, verified, True)
    supervisor.gate_costs(box, verified, False)
    supervisor.gate_costs(box, dict(verified, enterSent=True), True)  # an entry is not held back by a gate
    assert box["gates"] == {"score": [1, 1], "coreSupporters": [1, 1]}, box
    assert "score 1 fitues / 1 humbës" in accountant.month_report(box, "2026-12")
    assert len(set(final.GATE_KEYS)) == 33


def check_facts_and_manipulation():
    """Shared facts bus: only workers with 'facts' in SPEC.inputs read them; intermarket runs before manipulation;
    each shared proof (+5 HTF, +5 structure shift, +10 SMT, news +-15 min confidence -10) keeps the contract."""
    from confirmation.agents import SPECIALISTS, intermarket, manipulation
    from confirmation.market import snapshot
    assert SPECIALISTS.index(intermarket) < SPECIALISTS.index(manipulation)
    assert "facts" in manipulation.SPEC.inputs and not hasattr(manipulation, "pools")
    with contextlib.suppress(KeyError):
        View({"facts": {"x": 1}}, price_action.SPEC.inputs)["facts"]
        raise AssertionError("worker without 'facts' in SPEC.inputs read facts")
    t0 = DAY2(15, 0)
    st = intake.run({"raw": dict(RAW, timestamp=t0 - 30 * MIN), "now": t0, "maxAgeMin": 240})["setup"]
    g, touch = geo(st), {"touched": True, "visitStart": t0}
    # Slow reclaim after 12 M1 candles: base 55 + 10 = 65 (CAUTION) when liquidity facts report the 2003.5 pool
    seq = ([(2004.2, 2004.5, 2002.0, 2002.6)] + [(2002.6, 2003.0, 2002.4, 2002.8)] * 11
           + [(2002.8, 2004.8, 2002.7, 2004.5)])
    m1 = bars(t0 - 20 * MIN, DRIFT) + bars(t0, seq)
    pool_f = {"liquidity": {"pools": [{"price": 2003.5, "tf": "M1", "members": 1}]}}
    no_f = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [], "facts": {}})
    base = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [], "facts": pool_f})
    assert (no_f["score"], no_f["sweptLevel"]) == (55, None) and (base["score"], base["sweptLevel"]) == (65, 2003.5)
    assert not validate(base, manipulation.SPEC)
    # Proof 1: HTF level swept +5 (65 -> 70)
    with_htf = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                                 "facts": {**pool_f, "htf": {"levels": [{"price": 2003.0, "label": "PDL"}]}}})
    assert with_htf["score"] == 70 and any("HTF liquidity swept" in x for x in with_htf["evidenceFor"]), with_htf
    # Proof 2: Structure shift (CHoCH) after the sweep +5 (65 -> 70; before the sweep -> 65; with HTF -> 75 PASS)
    with_st = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                                "facts": {**pool_f, "marketStructure": {"chochConfirmed": True, "chochLevel": 2004.2,
                                                                        "chochTime": t0 + 12 * MIN}}})
    before_st = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                                  "facts": {**pool_f, "marketStructure": {"chochConfirmed": True, "chochLevel": 2004.2,
                                                                          "chochTime": t0 - 5 * MIN}}})
    assert with_st["score"] == 70 and before_st["score"] == 65, (with_st, before_st)
    both = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                             "facts": {**pool_f, "htf": {"sweptLevels": [2003.0]},
                                       "marketStructure": {"chochConfirmed": True, "chochLevel": 2004.2,
                                                           "chochTime": t0 + 12 * MIN}}})
    assert (both["score"], both["status"], both["recommendation"]) == (75, "PASS", "SUPPORT_ENTRY"), both
    # Proof 3: SMT divergence +10 (65 -> 75 PASS); and all 3 proofs without a local pool: 55 + 5 + 5 + 10 = 75 PASS
    with_smt = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                                 "facts": {**pool_f, "intermarket": {"smt": "IN_FAVOUR", "divergences": ["XAGUSD"]}}})
    assert (with_smt["score"], with_smt["status"]) == (75, "PASS") and "XAGUSD" in " ".join(with_smt["evidenceFor"])
    triple = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                               "facts": {"htf": {"sweptLevels": [2003.0]},
                                         "marketStructure": {"chochConfirmed": True, "chochLevel": 2004.2,
                                                             "chochTime": t0 + 12 * MIN},
                                         "intermarket": {"smt": "IN_FAVOUR", "divergences": ["XAGUSD"]}}})
    assert (triple["score"], triple["status"], triple["manipulation"]) == (75, "PASS", "IN_FAVOUR"), triple
    # Proof 4: News within +-15 min of the sweep -> NEWS_NEAR_SWEEP note and confidence -10 (75 -> 65)
    near_n = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                               "facts": {**pool_f, "news": {"events": [{"ms": t0 + 10 * MIN, "title": "CPI"}]}}})
    far_n = manipulation.run({"setup": st, "geo": g, "touch": touch, "m1": m1, "m5": [],
                              "facts": {**pool_f, "news": {"events": [{"ms": t0 + 25 * MIN, "title": "CPI"}]}}})
    assert near_n["confidence"] == 65 and "NEWS_NEAR_SWEEP" in near_n["riskFlags"] and far_n["confidence"] == 75
    assert any("CPI" in x for x in near_n["evidenceAgainst"]), near_n
    # End-to-end orchestrator facts bus (BUY and mirrored SELL, with SMT twin): real prices in facts
    for mirror in (False, True):
        tb = textbook(mirror)
        now = DAY2(15, 22)
        closed = [b for b in tb if b[0] + MIN <= now]
        m5 = [b for b in group(closed, 5) if b[0] + 5 * MIN <= now]
        h1 = [b for b in group(closed, 60) if b[0] + 60 * MIN <= now]
        twin = [(b[0], 50.0, 50.2, 50.0, 50.1, 10.0) for b in closed]
        box = {}
        state.ensure_state({"confirm": box})
        raw = dict(RAW, direction="SELL" if mirror else "BUY",
                   zoneLow=1996 if mirror else 2000, zoneHigh=2000 if mirror else 2004,
                   entry=1998 if mirror else 2002, stopLoss=2008 if mirror else 1992,
                   takeProfits=[1975, 1955] if mirror else [2025, 2045],
                   invalidation=2008 if mirror else 1992, timestamp=DAY2(14, 45))
        rec, _ = confirmation.register(box, raw, DAY2(14, 45), CFG)
        snap = snapshot("XAUUSD", now, 2, closed[-1][4], closed[-1][4] + 0.25, closed, m5, not mirror,
                        [{"ms": now + 90 * MIN, "title": "FOMC"}], [0.25] * 30, h1, {"XAGUSD": twin})
        ev = orchestrator.evaluate(rec, snap, CFG, now)
        f = ev["facts"]
        assert {"liquidity", "news", "momentum", "marketStructure", "intermarket", "manipulation"} <= set(f), f
        assert all(p["price"] > 0 for p in f["liquidity"]["pools"]), f["liquidity"]
        assert f["intermarket"] == {"smt": "IN_FAVOUR", "divergences": ["XAGUSD"]}, f["intermarket"]
        assert any("XAGUSD" in x for x in ev["reports"]["manipulation"]["evidenceFor"]), ev["reports"]["manipulation"]


def check_spot_checks():
    """Përgjegjësi's 5-min rotating spot checks: honest workers get 0 warnings; non-determinism, status/recommendation
    mismatch, out-of-range prices, and crooked zoneTouch / liquidity sweeps each write a silent warning to files."""
    from confirmation.agents import structure, supervisor, zone_touch
    from confirmation.market import snapshot
    tb = textbook(False)
    now = DAY2(15, 22)
    closed = [b for b in tb if b[0] + MIN <= now]
    m5 = [b for b in group(closed, 5) if b[0] + 5 * MIN <= now]
    h1 = [b for b in group(closed, 60) if b[0] + 60 * MIN <= now]
    snap = snapshot("XAUUSD", now, 2, closed[-1][4], closed[-1][4] + 0.25, closed, m5, True, [], [0.25] * 30, h1)
    box = state.ensure_state({})
    rec, _ = confirmation.register(box, dict(RAW, timestamp=DAY2(14, 45)), DAY2(14, 45), CFG)
    ev = orchestrator.evaluate(rec, snap, CFG, now)
    # Full rotation across all 20 production workers on honest data -> 0 warnings, spotIdx advances every 5 min
    for step_i in range(len(orchestrator.LINE)):
        t_i = DAY2(14, 45) + (step_i + 1) * supervisor.SPOT_MS
        got = supervisor.spot_check(box, rec, ev, snap, CFG, t_i, {}, orchestrator.LINE, orchestrator.rerun)
        assert not got, (step_i, got)
    assert rec["spotIdx"] == len(orchestrator.LINE) and not box["files"] and not box["outbox"]
    # Before 5 min have passed: no spot check runs
    assert not supervisor.spot_check(box, rec, ev, snap, CFG, t_i + 60_000, {}, orchestrator.LINE, orchestrator.rerun)
    # 1) Non-determinism: re-run gives a different score
    pa_rep = ev["reports"]["priceAction"]
    assert "different answer" in (supervisor.inspect_worker(
        price_action, pa_rep, {**pa_rep, "score": 12}, rec, snap, ev) or "")
    # 2) Status and recommendation disagree (PASS + AVOID)
    bad_rec = {**pa_rep, "status": "PASS", "recommendation": "AVOID"}
    assert "disagrees" in (supervisor.inspect_worker(price_action, bad_rec, bad_rec, rec, snap, ev) or "")
    # 3) Quoted price outside real candle range (structured field and text quote)
    ms_rep = ev["reports"]["marketStructure"]
    bad_px = {**ms_rep, "chochLevel": 2450.0}
    assert "outside candle range" in (supervisor.inspect_worker(structure, bad_px, bad_px, rec, snap, ev) or "")
    bad_txt = {**pa_rep, "summary": "wick to 2450.00 confirmed"}
    assert "outside candle range" in (supervisor.inspect_worker(price_action, bad_txt, bad_txt, rec, snap, ev) or "")
    # 4) Re-measuring zoneTouch and liquidity sweep catches crooked claims and files silent warnings (no Telegram)
    fake_ev = {**ev, "reports": {
        **ev["reports"],
        "zoneTouch": {**ev["reports"]["zoneTouch"], "touched": False},
        "liquidity": {**ev["reports"]["liquidity"], "liquidityEventDetected": True, "sweptLevel": 1995.50}}}
    found = supervisor.spot_check(box, rec, fake_ev, snap, CFG, t_i + supervisor.SPOT_MS, {}, orchestrator.LINE,
                                  orchestrator.rerun)
    assert "zoneTouch" in found and "liquidity" in found and not box["outbox"], (found, box["outbox"])
    files = supervisor.sheet(box, (), t_i + supervisor.SPOT_MS)
    assert files["zoneTouch"]["warnings"] == 1 and files["liquidity"]["recentWarnings"] == 1, files
    assert zone_touch.SPEC.key in rec["defects"] and "liquidity" in rec["defects"]


def check_phase5_discipline_and_blame():
    """Only dispatched-entry outcomes can blame workers; 3+ warnings in 7 days -> PROBATION and removal proposal;
    monthly report includes staff weights/warnings/statuses, verified gate costs and proposals."""
    from confirmation.agents import supervisor as sv
    box, t0 = state.ensure_state({}), DAY2(15, 0)
    # 1) A no-entry TP1 path stays hypothetical; it does not create worker blame or ledger credit.
    ev = {"final": {"board": {"priceAction": "SUPPORT", "momentum": "AGAINST"}, "failedGates": ["score 74 < 85"],
                    "failedKeys": ["score"]},
          "reports": {"priceAction": {"summary": "rejection wick"}, "momentum": {"summary": "chop"}}}
    rec = {"id": "1-A", "setup": {"symbol": "XAUUSD", "direction": "BUY", "setupId": "1-A", "timestamp": t0},
           "decision": "WAIT", "enterSent": False, "board": ev["final"]["board"],
           "defects": {"momentum": "status FAIL disagrees with SUPPORT_ENTRY"}}
    rec["why"] = sv.snapshot(ev, rec)
    after.pay(box, rec, True, t0)  # later TP1 is a hypothetical no-entry path
    assert not box["outbox"] and not box.get("ledger"), box
    assert box["score"]["skipped"] == [1, 0], box["score"]
    assert not box.get("files", {}).get("momentum", {}).get("blames", 0), box.get("files")
    assert not box.get("gates")  # no-entry price action is not gate-cost proof
    sv.gate_costs(box, {**rec, "dispatchEligibleAtDecision": True}, True)  # synthetic verified-gate report sample
    # 2) 3+ warnings in 7 days -> PROBATION (half vote & half weight), walls immune; 3 more -> proposal; >7d -> ACTIVE
    for i in range(3):
        sv.warn(box, "htf", t0 + i * MIN, f"S:{i}", "quoted price outside candle range")
        sv.warn(box, "priceAction", t0 + i * MIN, f"S:{i}", "test wall warning")
    files = sv.sheet(box, (), t0 + 10 * MIN)
    assert (files["htf"]["status"], files["htf"]["vote"], files["htf"]["weight"]) == ("PROBATION", 0.5, 0.5), files
    assert files["priceAction"]["status"] == "ACTIVE", files  # wall: never on probation
    notes = sv.discipline(box, files)
    assert len(notes) == 1 and "htf në PROVË" in notes[0] and "3 paralajmërime" in notes[0], notes
    for i in range(3, 6):
        sv.warn(box, "htf", t0 + i * MIN, f"S:{i}", "quoted price outside candle range")
    files = sv.sheet(box, (), t0 + 20 * MIN)
    notes = sv.discipline(box, files)
    assert len(notes) == 1 and "propozim: hiqe htf" in notes[0], notes
    # 3) Monthly report shows salaries (weight, warnings, status), gate costs, and active proposals
    box["ledger"]["liquidity"] = [30, 5]
    accountant.made(box, "registered", t0)
    accountant.made(box, "touched", t0)
    accountant.made(box, "other", t0)
    rep = accountant.month_report(box, accountant.month_key(t0), bench=("ltf",), now=t0 + 20 * MIN)
    for part in ("1 të prekura", "1 vendime të tjera", "Fleta e stafit", "liquidity 30/35 ×1.3 ACTIVE",
                 "htf 0/0 ×0.5 PROBATION (6 paralajmërime)", "ltf 0/0 ×0 BENCHED", "score 1 fitues / 0 humbës",
                 "Propozime për pronarin: shqyrto heqjen e htf"):
        assert part in rep, (part, rep)
    # 8 days later with no new warnings: htf leaves probation
    later = t0 + sv.WEEK_MS + 60 * MIN
    notes = sv.discipline(box, sv.sheet(box, (), later))
    assert len(notes) == 1 and "htf doli nga prova" in notes[0], notes


def check_v13_factory():
    """Phase 8: V13 Zero Float setups in the factory, replay_v13 simulator, v6/V13 source isolation, V13/V6 Telegram
    headers, and selective live muting (factory-tracked V13 muted, pre-merge V13 setups/trades unmuted)."""
    import v13
    from confirmation.simulate import DEMO_V13, replay_v13
    now, m1 = DAY4(15, 11), load(DEMO_CSV)
    # 1) Converter + intake: real V13 setups pass; kurthi_extreme is invalidation when it fits, else fallback
    root = {}
    v13.register(root, "XAUUSD", 2, 3720.0, now, **DEMO_V13)
    st = root["v13"]["setups"][-1]
    raw = confirmation.from_v13("XAUUSD", st)
    assert (raw["setupId"], raw["source"], raw["direction"], raw["entry"], raw["invalidation"]) == \
        (f"V13-XAUUSD-{now}", "V13", "BUY", 3715, 3706), raw
    inside = confirmation.from_v13("XAUUSD", {**st, "kurthi": 3710, "inv": 3705})  # kurthi inside zone -> inv fits
    assert inside["invalidation"] == 3705, inside
    beyond = confirmation.from_v13("XAUUSD", {**st, "kurthi": 3695, "inv": 3690})  # both beyond SL -> SL used
    assert beyond["invalidation"] == 3700, beyond
    # 2) Simulator V13 path on 4 Dec 2026: ENTER NOW with V13 header, followed to TP1..TP3
    box, timeline, wtext = replay_v13(m1, DEMO_V13, now, m1[-1][0] + MIN, 10, True, 0.25, cfg=CFG)
    assert "XAUUSD BUY Zero Float zone 3708.00-3715.00" in wtext, wtext
    rec = box["records"][f"V13-XAUUSD-{now}"]
    assert rec["state"] == "MISSED_MOVE" and not any(x[3] == "ENTER NOW" for x in timeline), timeline
    texts = [t for _, t in box["outbox"]]
    assert not any(t.startswith("🟢") for t in texts), texts
    # 3) Hooks, rejection reply, and source isolation (clear_v13 leaves v6 alone, clear_v6 leaves V13 alone)
    saved_cfg, saved_j, logged = confirmation.settings, confirmation.JOURNAL, []
    try:
        confirmation.JOURNAL = SimpleNamespace(write=lambda event, **f: logged.append((event, f)))
        confirmation.settings = lambda: Config(enabled=True, mode="live", allow_legacy_v6=True)
        root = {}
        v6.register(root, "XAUUSD", 2, 3720.0, DEMO, now)
        confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], now)
        v13.register(root, "XAUUSD", 2, 3720.0, now, **DEMO_V13)
        st1 = root["v13"]["setups"][-1]
        rep_txt = confirmation.on_register_v13(root, "XAUUSD", st1, now)
        assert st1.get("factory") is True and "- V13 BUY: WAITING_FOR_ZONE_TOUCH" in rep_txt, rep_txt
        assert not root["v13"]["outbox"] and any(e == "v13_muted" for e, _ in logged), logged
        cbox = root["confirm"]
        assert "AGJENTËT PO NDJEKIN TREGUN · V6" in cbox["outbox"][0][1]
        assert "AGJENTËT PO NDJEKIN TREGUN · V13" in cbox["outbox"][1][1]
        # New V13 analysis replaces only V13, leaving v6's A and B active
        v13.register(root, "XAUUSD", 2, 3720.0, now + MIN, **DEMO_V13)
        confirmation.on_register_v13(root, "XAUUSD", root["v13"]["setups"][-1], now + MIN)
        assert cbox["records"][f"V13-XAUUSD-{now}"]["state"] == "CANCELLED"
        assert cbox["records"][f"V13-XAUUSD-{now + MIN}"]["state"] == "WAITING_FOR_ZONE_TOUCH"
        assert all(cbox["records"][f"XAUUSD-{now}:{s}"]["state"] == "WAITING_FOR_ZONE_TOUCH" for s in "AB")
        # clear_v13 cancels only V13, leaving v6 untouched
        clr = confirmation.on_clear_v13(root, "XAUUSD", now + 2 * MIN)
        assert "1 V13 setup(s) cancelled" in clr, clr
        assert cbox["records"][f"V13-XAUUSD-{now + MIN}"]["state"] == "CANCELLED"
        assert all(cbox["records"][f"XAUUSD-{now}:{s}"]["state"] == "WAITING_FOR_ZONE_TOUCH" for s in "AB")
        # Re-register V13, then clear_v6 cancels only v6, leaving V13 untouched
        v13.register(root, "XAUUSD", 2, 3720.0, now + 3 * MIN, **DEMO_V13)
        confirmation.on_register_v13(root, "XAUUSD", root["v13"]["setups"][-1], now + 3 * MIN)
        assert "2 setup(s) cancelled" in confirmation.on_clear(root, "XAUUSD", now + 4 * MIN)
        assert cbox["records"][f"V13-XAUUSD-{now + 3 * MIN}"]["state"] == "WAITING_FOR_ZONE_TOUCH"
        # Rejected V13 setup explains why in the reply
        bad_st = {**root["v13"]["setups"][-1], "id": "XAUUSD-bad", "sl": 3712.0}
        bad_reply = confirmation.on_register_v13(root, "XAUUSD", bad_st, now + 4 * MIN)
        assert "REJECTED by the intake agent: rejected: BUY needs the stop loss below the zone" in bad_reply, bad_reply
        # 4) Selective live muting: pre-merge V13 setup/trade sends to Telegram, factory-tracked V13 is muted;
        # in simulation mode both send to Telegram
        live_root, tg_sent = {}, []
        # Pre-merge setup on BTCUSD (registered before factory: no st['factory'])
        btc_zf = dict(side="SHORT", kurthi_extreme=61050, entry_zone_low=60900, entry_zone_high=61000, sl=61150,
                      tps=[60500, 60200, 0], invalidation=61050, bsl_levels=[], ssl_levels=[])
        v13.register(live_root, "BTCUSD", 2, 60800.0, now, **btc_zf)
        assert not live_root["v13"]["setups"][0].get("factory") and len(live_root["v13"]["outbox"]) == 1
        # Post-merge setup on XAUUSD (tracked by live factory: st['factory'] = True)
        v13.register(live_root, "XAUUSD", 2, 3720.0, now, **DEMO_V13)
        confirmation.on_register_v13(live_root, "XAUUSD", live_root["v13"]["setups"][-1], now)
        # Pre-merge BTCUSD registration notice is still in outbox; XAUUSD's was muted
        assert len(live_root["v13"]["outbox"]) == 1 and "BTCUSD" in live_root["v13"]["outbox"][0][1]

        async def q_fn(sym):
            return (2, 60950.0, 60955.0) if sym == "BTCUSD" else (2, 3714.0, 3714.25)  # both inside their zones

        async def h_fn(sym, tf, count, bid, t):
            px = 60800.0 if sym == "BTCUSD" else 3720.0
            return [(now, px, px + 1, px - 1, px, 10.0)]

        async def send_tg(txt):
            tg_sent.append(txt)
            return True

        logged.clear()
        asyncio.run(v13.step(live_root, now + 10_000, q_fn, h_fn, send_tg, lambda: None,
                             confirmation.muted(send_tg, "v13")))
        # Telegram received ONLY pre-merge BTCUSD's registration + HYR TANI; factory-tracked XAUUSD's HYR TANI was muted
        assert len(tg_sent) == 2 and all("BTCUSD" in m for m in tg_sent) and "HYR TANI" in tg_sent[1], tg_sent
        muted_msgs = [f["text"] for e, f in logged if e == "v13_muted"]
        assert len(muted_msgs) == 1 and "XAUUSD BUY · ZONA U PREK → HYR TANI" in muted_msgs[0], muted_msgs
        # Simulation mode: V13 keeps sending even when factory-tracked
        confirmation.settings = lambda: Config(enabled=True, mode="simulation")
        sim_root, sim_sent = {}, []

        async def send_sim(txt):
            sim_sent.append(txt)
            return True

        v13.register(sim_root, "XAUUSD", 2, 3720.0, now, **DEMO_V13)
        confirmation.on_register_v13(sim_root, "XAUUSD", sim_root["v13"]["setups"][-1], now)
        asyncio.run(v13.step(sim_root, now + 10_000, q_fn, h_fn, send_sim, lambda: None,
                             confirmation.muted(send_sim, "v13")))
        assert len(sim_sent) == 2 and "HYR TANI" in sim_sent[1], sim_sent
    finally:
        confirmation.settings, confirmation.JOURNAL = saved_cfg, saved_j


def check_v6_ote_reversal():
    """14 Dec 2026 live regression (V6 XAUUSD Discount Deep OTE + H1 FVG Reversal, 3670.56-3682.06 -> TP1 3700.68):
    1) an inducement pool above the zone dipped/bounced before the touch is not a LIQUIDITY_TRAP_CONFIRMED on touch;
    2) a clean counter-H4 FVG/OTE reversal without a local pool sweep confirms ENTER NOW once CHoCH + PA + Momentum +
       Risk/RR align (BUY and mirrored SELL), and rides to TP1;
    3) if the initial M5-CHoCH spike is too extended for Risk/RR (3691.4), a shallow pullback holding >50% of the leg
       above the zone (3687.8) is not blocked by FalseConfirmation / Momentum and confirms ENTER NOW;
    4) counter-H4 without liquidity reclaim or CHoCH stays blocked by h4Trend."""
    from confirmation.market import snapshot
    ote_buy = dict(side="LONG", zone_low=3670.56, zone_high=3682.06, entry=3675.00, sl=3660.00,
                   tps=[3700.68, 3732.08, 3747.70], invalidation=0, name="Discount Deep OTE + H1 FVG Reversal")
    ote_sell = dict(side="SHORT", zone_low=7400 - 3682.06, zone_high=7400 - 3670.56, entry=7400 - 3675.00,
                    sl=7400 - 3660.00, tps=[7400 - 3700.68, 7400 - 3732.08, 7400 - 3747.70], invalidation=0,
                    name="Premium Deep OTE + H1 FVG Reversal")
    t0 = DAY2(9, 0)
    # 1) Pre-touch pool at 3686.20 above the zone, dipped to 3685.60 and bounced to 3687.40 8 min before the touch
    pre = [(3702.0 - 0.08 * i, 3702.5 - 0.08 * i, 3701.5 - 0.08 * i, 3701.9 - 0.08 * i) for i in range(130)]
    approach = [(3691.0, 3691.3, 3689.5, 3689.8), (3689.8, 3690.0, 3687.5, 3687.8),
                (3687.8, 3688.0, 3686.2, 3686.6), (3686.6, 3688.4, 3686.5, 3688.2),
                (3688.2, 3689.2, 3688.0, 3689.0)] + [(3689.0, 3689.3, 3688.5, 3688.8)] * 10 + [
                (3688.8, 3689.0, 3685.6, 3686.0), (3686.0, 3687.6, 3685.9, 3687.4),
                (3687.4, 3687.5, 3684.5, 3684.8), (3684.8, 3685.0, 3681.5, 3681.77)]
    m1_touch = bars(t0, pre + approach)
    reg_t, touch_now = m1_touch[120][0], m1_touch[-1][0] + MIN
    box = state.ensure_state({})
    root = {}
    v6.register(root, "XAUUSD", 2, 3692.0, [("B", ote_buy)], reg_t)
    w = root["v6"]["watches"]["XAUUSD"]
    rec, _ = confirmation.register(box, confirmation.from_v6("XAUUSD", w, w["scenarios"][0]), reg_t, CFG)
    m5_touch = [b for b in group(m1_touch, 5) if b[0] + 5 * MIN <= touch_now]
    snap_touch = snapshot("XAUUSD", touch_now, 2, 3681.77, 3681.87, m1_touch, m5_touch, False, [], [0.10] * 30, [])
    ev_touch = orchestrator.evaluate(rec, snap_touch, CFG, touch_now)
    assert not ev_touch["reports"]["manipulation"]["hardBlock"], ev_touch["reports"]["manipulation"]
    assert "LIQUIDITY_TRAP_CONFIRMED" not in ev_touch["reports"]["manipulation"]["riskFlags"]
    assert "LIQUIDITY_TRAP" not in ev_touch["reports"]["liquidity"]["riskFlags"], ev_touch["reports"]["liquidity"]
    assert ev_touch["final"]["finalDecision"] == "WAIT", ev_touch["final"]

    # 2) Counter-H4 OTE/FVG reversal with 0 swept local pools (reclaimConfirmed=False), BUY and mirrored SELL -> TP1
    def build_reversal(mirror=False):
        drift = [(3710.0 - 0.14 * i, 3710.5 - 0.14 * i, 3709.5 - 0.14 * i, 3709.9 - 0.14 * i) for i in range(105)]
        # M5 swing high at 3690.2 with two lower M5 bars (10 M1 bars) on each side, all lows > 3687
        m5_wave = ([(3694.5 - 0.5 * i, 3694.8 - 0.5 * i, 3693.8 - 0.5 * i, 3694.0 - 0.5 * i) for i in range(10)]
                   + [(3688.2, 3688.6, 3687.8, 3688.4)] * 10
                   + [(3688.5, 3690.2, 3688.3, 3689.8)] * 5
                   + [(3689.4, 3689.5, 3688.2, 3688.5)] * 10
                   + [(3688.4, 3688.6, 3687.6, 3687.9)] * 5)
        # 2-bar M1 swing high at 3685.60 right before entering the zone, no untaken swing lows in zone before cut
        leg_in = [(3687.9, 3688.0, 3686.0, 3686.2), (3686.2, 3686.4, 3684.8, 3685.0),
                  (3685.0, 3685.2, 3684.4, 3684.6), (3684.6, 3684.9, 3684.0, 3684.3),
                  (3684.3, 3685.0, 3684.1, 3684.8), (3684.8, 3685.6, 3684.6, 3685.1),
                  (3685.1, 3685.2, 3684.2, 3684.4), (3684.4, 3684.6, 3683.4, 3683.6)]
        react = [(3683.6, 3683.8, 3679.2, 3681.6),  # enters 3670.56-3682.06
                 (3681.6, 3682.2, 3678.6, 3681.9),  # rejection wick at the zone
                 (3681.9, 3682.0, 3680.8, 3681.0),  # pause inside zone
                 (3680.9, 3684.5, 3680.8, 3684.3),  # bullish engulfing + displacement + reclaim > 3682.06
                 (3684.3, 3687.7, 3684.1, 3687.5),  # M1 CHoCH > 3685.60 + failure to continue lower
                 (3687.5, 3687.9, 3687.2, 3687.6),
                 (3687.6, 3688.0, 3687.3, 3687.8)]
        rally = [(3687.8 + 0.55 * i, 3688.5 + 0.55 * i, 3687.6 + 0.55 * i, 3688.35 + 0.55 * i) for i in range(30)]
        seq = bars(t0, drift + m5_wave + leg_in + react + rally)
        if mirror:
            seq = [(t, 7400 - o, 7400 - lo, 7400 - h, 7400 - c, v) for t, o, h, lo, c, v in seq]
        return seq

    for mirror in (False, True):
        seq = build_reversal(mirror)
        seen_enter = []

        def spy_rev(original, ctx, seen_enter=seen_enter):
            out = original(ctx)
            if out["finalDecision"] == "ENTER NOW":
                seen_enter.append((ctx["reports"]["liquidity"]["reclaimConfirmed"],
                                   ctx["reports"]["marketStructure"]["h4Trend"], out["finalScore"]))
            return out

        with patched(final, spy_rev):
            b_box, tl, _ = replay(seq, [("B", ote_sell if mirror else ote_buy)], seq[130][0], seq[-1][0] + MIN, 1,
                                  trend=mirror, spread=0.11, cfg=CFG)
        r_rec = next(iter(b_box["records"].values()))
        assert r_rec["state"] == "CONFIRMED_ENTRY" and r_rec["enterSent"], (mirror, tl)
        assert seen_enter and seen_enter[0][0] is False and seen_enter[0][1] == "AGAINST", seen_enter
        msgs = [txt for _, txt in b_box["outbox"]]
        assert any("🟢 REAL CONFIRMATION — ENTER NOW · V6" in m for m in msgs), msgs
        assert any("TP1 U ARRIT" in m for m in msgs) and not any("SL U PREK" in m for m in msgs), msgs

    # 3) Fast spike to 3691.4 (closes an M5 CHoCH > 3690.2, too late for Risk/RR) -> pullback to 3687.8 -> ENTER NOW
    seq_base = build_reversal(False)[:145 + 8 + 5]  # ends at bar 157 (M5 closes at bars 159, 164)
    t_next = seq_base[-1][0] + MIN
    spike_and_pb = bars(t_next, [
        (3687.5, 3689.6, 3687.4, 3689.4),
        (3689.4, 3691.5, 3689.3, 3691.3),  # bar 159: M5 closes 3691.3 > 3690.2 (M5 CHoCH!); >0.6R beyond 3682.06
        (3691.3, 3691.6, 3690.8, 3691.4),  # bar 160: tiny bullish candle at the peak
        (3691.4, 3691.5, 3689.6, 3689.8),  # bar 161: M1 bearish engulfing starting the pullback
        (3689.8, 3690.0, 3688.8, 3689.0),  # bar 162
        (3689.0, 3689.2, 3688.2, 3688.4),  # bar 163
        (3688.4, 3688.6, 3687.6, 3687.8),  # bar 164: shallow pullback at 3687.8 (+5.74 above zone, >50% of leg held)
    ])
    full_pb = seq_base + spike_and_pb
    box_pb = state.ensure_state({})
    root_pb = {}
    v6.register(root_pb, "XAUUSD", 2, 3696.0, [("B", ote_buy)], full_pb[130][0])
    w_pb = root_pb["v6"]["watches"]["XAUUSD"]
    rec_pb, _ = confirmation.register(box_pb, confirmation.from_v6("XAUUSD", w_pb, w_pb["scenarios"][0]),
                                      full_pb[130][0], CFG)
    # At the 3691.4 peak: Risk/RR blocks chasing
    at_peak = full_pb[:len(seq_base) + 3]
    t_peak = at_peak[-1][0] + MIN
    ev_peak = orchestrator.evaluate(
        rec_pb, snapshot("XAUUSD", t_peak, 2, 3691.40, 3691.51, at_peak,
                         [b for b in group(at_peak, 5) if b[0] + 5 * MIN <= t_peak], False, [], [0.11] * 30, []),
        CFG, t_peak)
    assert "riskReward" in ev_peak["final"]["failedKeys"], ev_peak["final"]
    # On the pullback to 3687.8: Risk/RR passes, FalseConfirm does not hard-block, Momentum is NEUTRAL, all gates pass
    t_pb = full_pb[-1][0] + MIN
    ev_pb = orchestrator.evaluate(
        rec_pb, snapshot("XAUUSD", t_pb, 2, 3687.80, 3687.91, full_pb,
                         [b for b in group(full_pb, 5) if b[0] + 5 * MIN <= t_pb], False, [], [0.11] * 30, []),
        CFG, t_pb)
    assert not ev_pb["reports"]["falseConfirm"]["hardBlock"], ev_pb["reports"]["falseConfirm"]
    assert ev_pb["reports"]["momentum"]["momentumBias"] == "NEUTRAL", ev_pb["reports"]["momentum"]
    assert ev_pb["reports"]["riskReward"]["status"] == "PASS", ev_pb["reports"]["riskReward"]
    assert ev_pb["final"]["gatesPassed"], (ev_pb["final"]["failedGates"], ev_pb["final"]["finalScore"])

    # 4) Safety guard: counter-H4 without liquidity reclaim, manipulation IN_FAVOUR or CHoCH stays blocked by h4Trend
    def strip_choch(original, ctx):
        out = original(ctx)
        return {**out, "status": "CAUTION", "recommendation": "WAIT",
                "facts": {**(out.get("facts") or {}), "chochConfirmed": False}} if out["status"] != "NOT_APPLICABLE" \
            else out

    with patched(confirmation.agents.structure, strip_choch):
        ev_no_ch = orchestrator.evaluate(
            rec_pb, snapshot("XAUUSD", t_pb, 2, 3687.80, 3687.91, full_pb,
                             [b for b in group(full_pb, 5) if b[0] + 5 * MIN <= t_pb], False, [], [0.11] * 30, []),
            CFG, t_pb)
    assert "h4Trend" in ev_no_ch["final"]["failedKeys"], ev_no_ch["final"]


def main():
    check_specs()
    check_intake_and_view()
    check_state_machine()
    check_invalidation_semantics()
    check_btcusd_incident_regressions()
    check_dedup()
    check_session()
    check_config()
    check_profile()
    check_hooks()
    check_no_execution()
    check_real_day()
    check_textbook()
    check_live_acceptance_and_new_m1()
    check_real_confirmation()
    check_real_confirmation_vetoes()
    check_institution()
    check_magnets()
    check_hybrid_gates()
    check_excursion()
    check_post_decision_candle_boundaries()
    check_quality_rules()
    check_spread_wait_then_re_evaluation()
    check_adverse_htf_veto()
    check_inspector()
    check_board_agents()
    check_follow_agents()
    check_staff()
    check_smt()
    check_daily_guard()
    check_month_report()
    check_supervisor()
    check_facts_and_manipulation()
    check_spot_checks()
    check_phase5_discipline_and_blame()
    check_v13_factory()
    check_v6_ote_reversal()
    print("confirmation checks passed")


if __name__ == "__main__":
    main()
