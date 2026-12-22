import os
from unittest import mock

from broker_precision import TickSizeVerifier
from zf_v6.config import check_unified_live_readiness, load_config
from zf_v6.conflicts import (
    APPROVED_LIVE_POLICIES,
    STRATEGY_CONFLICTS,
    is_approved_for_live,
)


def _spec():
    return {
        "tick_size": "0.01",
        "tick_size_verified": False,
    }


def _verifier(raw=1000, digits=2, pip=1, from_broker=True):
    spec = _spec()
    verifier = TickSizeVerifier(
        spec,
        digits=digits,
        raw_tick_size=raw,
        pip_position=pip,
        pip_position_from_broker=from_broker,
    )
    return verifier, spec


def test_integer_broker_tick_units_require_real_quote_gcd():
    verifier, spec = _verifier()
    for price in ("47062.41", "47062.42", "47062.44"):
        verifier.observe(price, price)
        assert spec["tick_size_verified"] is False
    verifier.observe("47062.45", "47062.46")
    assert spec["tick_size"] == "0.01"
    assert spec["tick_size_verified"] is True
    assert spec["tick_size_observed_gcd"] == "0.01"
    assert spec["tick_size_quote_samples"] >= 4


def test_decimal_broker_tick_size_payload_is_supported():
    verifier, spec = _verifier(raw="0.01")
    for price in ("3657.84", "3657.85", "3657.87", "3657.88"):
        verifier.observe(price, price)
    assert spec["tick_size_verified"] is True


def test_missing_or_inconsistent_metadata_never_verifies():
    for kwargs in (
        {"raw": None},
        {"raw": 1000, "from_broker": False},
        {"raw": 1000, "digits": 3},
        {"raw": 0},
    ):
        _verifier_result, spec = _verifier(**kwargs)
        assert spec["tick_size_verified"] is False
        assert spec["tick_size_verification_status"] == "METADATA_REJECTED"


def test_misaligned_quote_fails_closed():
    verifier, spec = _verifier()
    verifier.observe("47062.415", "47062.425")
    assert spec["tick_size_verified"] is False
    assert "QUOTE_NOT_ALIGNED" in spec["tick_size_verification_reason"]


def test_operator_policy_registry_is_complete_and_exact():
    assert set(APPROVED_LIVE_POLICIES) == set(STRATEGY_CONFLICTS)
    for conflict_id, choices in APPROVED_LIVE_POLICIES.items():
        assert choices
        for choice in choices:
            assert choice in STRATEGY_CONFLICTS[conflict_id].allowed_resolutions
            assert is_approved_for_live(conflict_id, choice)
    assert not is_approved_for_live("C03_MSS_TIMEFRAME_OP", "INVENTED_RULE")


def test_live_config_and_readiness_require_real_broker_specs():
    env = {
        "OPERATING_MODE": "UNIFIED_LIVE",
        "ZF_V6_MODE": "live",
        "ZF_V6_LIVE_ENTER_NOW": "true",
    }
    with mock.patch.dict(os.environ, env, clear=False):
        cfg = load_config()
        assert cfg.mode == "live"
        assert cfg.live_enter_now_enabled is True
        blocked = check_unified_live_readiness(cfg, {})
        assert blocked["ready"] is False
        assert any("tick_size_verified=False" in item for item in blocked["blockers"])

        verified_specs = {
            symbol: {"tick_size_verified": True}
            for symbol in ("XAUUSD", "BTCUSD")
        }
        ready = check_unified_live_readiness(cfg, verified_specs)
        assert ready == {"ready": True, "blockers": []}


def test_missing_policy_still_downgrades_live_configuration():
    env = {
        "OPERATING_MODE": "UNIFIED_LIVE",
        "ZF_V6_MODE": "live",
        "ZF_V6_LIVE_ENTER_NOW": "true",
    }
    with mock.patch.dict(os.environ, env, clear=False):
        with mock.patch.dict(APPROVED_LIVE_POLICIES, {}, clear=True):
            cfg = load_config()
            assert cfg.mode == "paper"
            assert cfg.live_enter_now_enabled is False
