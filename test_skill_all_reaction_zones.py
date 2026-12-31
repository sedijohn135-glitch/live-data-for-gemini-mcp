"""The skill registers ONE Real Zone per side (🅰️ and 🅱️), chosen from every reaction zone.

Owner decision (reversed on request, so Gemini stops producing many zones): one Real Zone per
side, the strongest one (best rank, then higher timeframe). Zones are still scanned on every
timeframe; the others are not registered. The depth audit stays informational only.
"""

SKILL = "skill/master-v6-lir/SKILL.md"


def _text():
    with open(SKILL, encoding="utf-8") as handle:
        return handle.read()


def test_one_real_zone_per_side_cap_is_restored():
    text = _text()
    assert "Register **one Real Zone per side**" in text
    assert "at most one for 🅱️" in text
    assert "Do not register the other zones" in text
    # the old "every zone, no cap" wording must be gone
    assert "Register **every reaction zone**" not in text
    assert "There is no cap per side" not in text


def test_no_remaining_register_every_zone_wording():
    text = _text()
    for phrase in (
        "none is dropped for count",
        "is registered as its own contract",
        "is registered; the rank sets the order",
        "register it as its own zone too",
        "Register both:",
        "never reduces the number of registered zones",
    ):
        assert phrase not in text, phrase


def test_zones_are_scanned_on_every_timeframe_but_only_the_strongest_is_kept():
    text = _text()
    assert "MN, W1, D1, H4, H1, M30, M15, M5, M1" in text
    assert "keep only the strongest one" in text
    assert "share the same `created_at`" in text


def test_tactical_zone_rule_unchanged():
    text = _text()
    assert "Tactical (optional, third)" in text
    assert "It never replaces or weakens 🅰️ or 🅱️." in text


def test_depth_audit_is_recorded_not_a_gate():
    text = _text()
    assert "A zone is never dropped because of depth." in text
    assert "declare no valid zone" not in text
