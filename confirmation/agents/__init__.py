"""The 32 agents, in pipeline order (the factory line, one process per worker). Each module has SPEC (prompt, role,
allowed inputs, forbidden actions, scoring rules, output fields) and run(ctx) -> report.

intake -> zone touch -> the candle mathematician (numbers) -> the 10 core & external workers (price action, structure,
liquidity, momentum, risk, invalidation, session, news, spread, feed) and the 9 board specialists (patterns, HTF,
LTF, volatility, intermarket SMT, manipulation, false confirmation, historian, institutional footprints, magnets) ->
quality controller -> consensus ->
final decision (the supervisor's desk) -> final inspector -> reporter. After the decision: the trade health manager,
the first-30-minutes guard, the stop-hunt hunter and the accountant (confirmation/after.py)."""
from . import (accountant, consensus, false_confirm, feed, final, first30, historian, htf, hunter, inspector,
               institution, intake, intermarket, invalidation, liquidity, ltf, magnets, manager, manipulation, metrics,
               momentum, news, patterns, price_action, quality, reporter, risk, session, spread, structure, volatility,
               zone_touch)

CORE7 = (price_action, structure, liquidity, momentum, risk, invalidation, session, news, spread, feed)
BOARD = (patterns, htf, ltf, volatility, intermarket, manipulation, false_confirm, historian, institution,
         magnets)
SPECIALISTS = CORE7 + BOARD  # after zone_touch and metrics, each on its own inputs
AFTER = (manager, first30, hunter, accountant)
ALL = (intake, zone_touch, metrics, *SPECIALISTS, quality, consensus, final, inspector, reporter, *AFTER)
SPECS = {m.SPEC.key: m.SPEC for m in ALL}
