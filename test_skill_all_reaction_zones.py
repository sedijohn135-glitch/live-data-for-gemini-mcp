"""The skill registers EVERY reaction zone (one contract each), not one per side.

Guards the owner's decision: no single-zone cap comes back, the de-limited rules stay out,
and the rank still orders the card instead of filtering what gets registered.
"""

SKILL = "skill/master-v6-lir/SKILL.md"


def _text():
    with open(SKILL, encoding="utf-8") as handle:
        return handle.read()


def test_no_single_zone_per_side_cap_remains():
    text = _text()
    assert "exactly one Real Zone per side" not in text
    assert "Exactly one Real Zone per side" not in text
    assert "One LONG and one SHORT" not in text
    assert "one LONG Real Zone and one SHORT Real Zone" not in text


def test_every_reaction_zone_is_registered_on_every_timeframe():
    text = _text()
    assert "Register **every reaction zone**" in text
    assert "MN, W1, D1, H4, H1, M30, M15, M5, M1" in text
    assert "one scenario and one `watch_v6` contract per zone" in text
    assert "share the same `created_at`" in text


def test_depth_audit_is_recorded_not_a_gate():
    text = _text()
    assert "A zone is never dropped because of depth." in text
    assert "declare no valid zone" not in text

