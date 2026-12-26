"""Small, dependency-free HTF tri-state primitives.

The public contract still declares biases as strings.  Per-TF runtime alignment
facts use ``True`` for aligned, ``False`` for affirmatively opposed, and ``None``
for non-directional or unavailable evidence.  Per-TF ``None`` is deliberately
not a False: the condition evaluator exposes it as UNKNOWN.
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


def legacy_bias_alignment(
    bias: object,
    setup_side: str,
    *,
    available: bool = True,
    declared: bool = False,
) -> Alignment:
    """Reproduce f7567db per-TF mapping for the neutral-only invalidation guard.

    This is not an entry signal.  It lets the evaluator distinguish a
    legacy invalidation caused by non-directional evidence from a missing-only
    UNKNOWN that already permitted the same entry decision before this change.
    """
    if not available or (declared and bias == "UNKNOWN"):
        return None
    wanted = "BULLISH" if str(setup_side).upper() == "LONG" else "BEARISH"
    return bias == wanted


def aggregate_alignment(d1: Alignment, h4: Alignment, h1: Alignment) -> Alignment:
    """Reproduce the legacy aggregate without adding entry restrictions.

    ``True`` requires D1 or H4 alignment and no affirmative H4 opposition.
    The raw ``and``/``or`` result is retained (including None); H1 remains a
    separate per-TF fact and does not participate in the aggregate.
    """
    del h1  # H1 was never part of the legacy aggregate.
    return (d1 or h4) and h4 is not False
