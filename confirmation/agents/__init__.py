"""The 13 agents, in pipeline order. Each module has SPEC (prompt, role, allowed inputs, forbidden actions, scoring
rules, output fields) and run(ctx) -> report."""
from . import (consensus, final, intake, invalidation, liquidity, momentum, price_action, quality, reporter, risk,
               session, structure, zone_touch)

SPECIALISTS = (price_action, structure, liquidity, momentum, risk, invalidation, session)  # after zone_touch
ALL = (intake, zone_touch, *SPECIALISTS, quality, consensus, final, reporter)
SPECS = {m.SPEC.key: m.SPEC for m in ALL}
