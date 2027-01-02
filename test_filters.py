"""The 2 Jan BTCUSD case for the spread and LTF changes: python test_filters.py"""
from confirmation.agents import final, risk, spread
from confirmation.contract import geo, validate

setup = {"direction": "BUY", "zoneLow": 45624.84, "zoneHigh": 46056.79, "stopLoss": 45385.0, "entry": 45840.82,
         "invalidation": 45404.9, "takeProfits": [47044.25, 48763.31, 49641.30], "digits": 2, "requiredSweep": 46056.79}
g = geo(setup)
for s, bid, want in ((45.0, 46029.14, "PASS"), (22.5, 46505.42, "PASS"), (120.0, 46029.14, "BLOCK")):
    r = spread.run({"spread": s, "spreadBaseline": 5.0, "bid": bid, "geo": g})
    assert r["status"] == want and not validate(r, spread.SPEC), (s, r)

reports = {"liquidity": {"facts": {"requiredSweepConfirmed": True}}, "marketStructure": {"facts": {"chochConfirmed": True}},
           "priceAction": {"signals": ["displacement"]}, "ltf": {"timeframes": {"M1": "WITH"}}}
assert final.sweep_reversal(reports, setup)
assert not final.sweep_reversal(reports, {**setup, "requiredSweep": None})
assert not final.sweep_reversal({**reports, "ltf": {"timeframes": {"M1": "AGAINST"}}}, setup)
assert not final.sweep_reversal({**reports, "priceAction": {"signals": []}}, setup)
assert round((g.tps[0] + risk.MIN_TP1_R * g.sl) / (1 + risk.MIN_TP1_R), 2) == 46139.20
print("filter checks passed")

# entry A: its own short list, never past the price limit
ok = {"riskReward": {"maxEntry": 46139.2}, "priceAction": {"signals": ["reclaim", "rejection"]},
      "invalidation": {"status": "PASS"}, "ltf": {"timeframes": {"M1": "WITH"}}}
assert final.early_entry(ok, setup, ["requiredMss", "ltf", "score"], 46100.0, 46077.0)
assert not final.early_entry(ok, setup, [], 46527.92, 46505.42)
assert not final.early_entry(ok, setup, ["requiredSweep"], 46100.0, 46077.0)
assert not final.early_entry(ok, setup, ["hardBlock"], 46100.0, 46077.0)
print("entry A checks passed")

# each setup type is stopped only by its own gates
found = [(k, k) for k in ("ltf", "score", "institution", "coreSupporters", "requiredMss", "riskReward")]
block, advise = final.by_type(found, {"setupType": "sweep"}, {"majorRisks": []})
assert [k for k, _ in block] == ["requiredMss", "riskReward"] and len(advise) == 4
assert final.by_type(found, {}, {})[0] == found
assert final.by_type([("majorRisks", "x")], {"setupType": "sweep"}, {"majorRisks": ["STRONG_OPPOSITE_PATTERN"]})[0]

import v6
sc = dict(side="LONG", zone_low=45624.84, zone_high=46056.79, entry=45840.82, sl=45385.0, tps=[47044.25],
          invalidation=45404.9, name="t", bid=47000.0, digits=2)
assert v6.scenario("A", **sc, setup_type="sweep", required_sweep=46056.79)["setup_type"] == "sweep"
try:
    v6.scenario("A", **sc, setup_type="sweep")
    raise AssertionError("a sweep without a level was accepted")
except ValueError:
    pass
print("setup type checks passed")

from confirmation import state
rec = {"setup": {"direction": "BUY"}}
at = lambda price: {"reports": {"riskReward": {"entryPrice": price, "maxEntry": 46139.2}}}
assert state.in_time(rec, at(46100.0)) and not state.in_time(rec, at(46960.0))
print("post-mortem timing check passed")
