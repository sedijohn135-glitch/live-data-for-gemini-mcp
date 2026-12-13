"""The 23 agents, in pipeline order (the factory line). Each module has SPEC (prompt, role, allowed inputs, forbidden
actions, scoring rules, output fields) and run(ctx) -> report.

intake -> zone touch -> the candle mathematician (numbers) -> the 7 core specialists (the consensus weighs them) and
the 7 board specialists (patterns, HTF, LTF, volatility, manipulation, false confirmation, historian: they act by proof
and as the supervisor's board) -> quality controller -> consensus -> final decision (the supervisor) -> final
inspector (checks the product, sends it back for repair) -> reporter. After the decision the trade manager, the false
confirmation agent and the manipulation detector keep following (confirmation/after.py)."""
from . import (consensus, false_confirm, final, historian, htf, inspector, intake, invalidation, liquidity, ltf,
               manager, manipulation, metrics, momentum, patterns, price_action, quality, reporter, risk, session,
               structure, volatility, zone_touch)

CORE7 = (price_action, structure, liquidity, momentum, risk, invalidation, session)
BOARD = (patterns, htf, ltf, volatility, manipulation, false_confirm, historian)
SPECIALISTS = CORE7 + BOARD  # after zone_touch and metrics, each on its own inputs
ALL = (intake, zone_touch, metrics, *SPECIALISTS, quality, consensus, final, inspector, reporter, manager)
SPECS = {m.SPEC.key: m.SPEC for m in ALL}
