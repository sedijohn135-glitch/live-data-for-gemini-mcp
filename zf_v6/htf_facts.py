"""Small, dependency-free HTF tri-state primitives.

The public contract still declares biases as strings.  Runtime alignment facts use
``True`` for aligned, ``False`` for affirmatively opposed, and ``None`` for
non-directional or unavailable evidence.  ``None`` is deliberately not a False:
the condition evaluator exposes it as UNKNOWN.
"""
from __future__ import annotations

from typing import Optional

Alignment = Optional[bool]
NON_DIRECTIONAL_BIASES = frozenset({"NEUTRAL", "UNCLEAR", "UNKNOWN", "UNAVAILABLE"})
DIRECTIONAL_BIASES = frozenset({"BULLISH", "BEARISH"})


def bias_alignment(bias: object, setup_side: str, *, available: bool = True) -> Alignment:
    """Convert one declared/live bias to an alignment fact without inventing evidence.

    Missing bars, UNKNOWN/UNAVAILABLE, NEUTRAL and UNCLEAR all produce None.  Only
    the opposite directional bias produces False; malformed values also fail closed
    as None rather than becoming affirmative opposition.
    """
    if not available or bias is None:
        return None
    value = str(bias).upper()
    if value in NON_DIRECTIONAL_BIASES:
        return None
    if value not in DIRECTIONAL_BIASES:
        return None
    wanted = "BULLISH" if str(setup_side).upper() == "LONG" else "BEARISH"
    return value == wanted


def aggregate_alignment(d1: Alignment, h4: Alignment, h1: Alignment) -> Alignment:
    """Aggregate D1/H4/H1 while preserving the legacy boolean D1/H4 rule.

    Historically the producer used ``(d1 or h4) and not h4_opposes``; H1 was
    published as a separate fact, not an additional directional veto.  For three
    known boolean inputs this function retains that exact rule (with False now
    meaning genuine H4 opposition).  Any unknown D1/H4/H1 prevents a True aggregate
    so an aligned timeframe cannot mask missing/neutral context.  A genuine H4
    opposition remains False even when another timeframe is unknown; other mixed
    cases remain None unless the legacy rule is decisively false.

    H1 therefore remains a per-timeframe fact and an unknown-blocker for entry;
    this helper does not silently turn the old D1/H4 rule into a new all-TF rule.
    """
    values = (d1, h4, h1)
    if any(value is not None and not isinstance(value, bool) for value in values):
        return None
    # H4 opposition was an explicit veto in the legacy producer.  It is genuine
    # evidence, unlike a missing/neutral H4, and must not be erased by a None elsewhere.
    if h4 is False:
        return False
    if any(value is None for value in values):
        return None
    # All values are known booleans here.  Keep the old D1-or-H4 support rule;
    # h4=False already returned above, so this is exactly the old boolean table.
    return bool(d1 or h4)
