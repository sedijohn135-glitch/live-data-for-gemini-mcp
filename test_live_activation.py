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


def test_overflow_requires_successful_symbol_resync():
    from zf_v6.event_stream import OrderedEventQueue

    queue = OrderedEventQueue(maxsize=1)
    queue.push_tick(
        "BTCUSD", "47000.00", "47001.00", None, 1, 1,
        event_id="first",
    )
    accepted, reason = queue.push_tick(
        "BTCUSD", "47002.00", "47003.00", None, 2, 2,
        event_id="second",
    )
    assert not accepted and reason == "QUEUE_OVERFLOW"
    assert queue.fault_for("BTCUSD") == "QUEUE_OVERFLOW"
    assert queue.resync_required("BTCUSD") is True

    # Draining does not erase evidence of a lost market event.
    queue.drain_all()
    assert queue.fault_for("BTCUSD") == "QUEUE_OVERFLOW"

    queue.mark_resynced("BTCUSD")
    assert queue.fault_for("BTCUSD") is None
    assert queue.resync_required("BTCUSD") is False
    assert queue.metrics()["overflow_count"] == 1


def test_overflow_resync_is_scoped_to_affected_symbol():
    from zf_v6.event_stream import OrderedEventQueue

    queue = OrderedEventQueue(maxsize=1)
    accepted_btc, _ = queue.push_tick(
        "BTCUSD", "47000.00", "47001.00", None, 1, 1,
        event_id="btc-first",
    )
    assert accepted_btc

    accepted_xau, reason = queue.push_tick(
        "XAUUSD", "3600.00", "3600.10", None, 2, 2,
        event_id="xau-overflow",
    )
    assert not accepted_xau and reason == "QUEUE_OVERFLOW"

    assert queue.resync_required("BTCUSD") is False
    assert queue.resync_required("XAUUSD") is True
    assert queue.fault_for("XAUUSD") == "QUEUE_OVERFLOW"
    assert queue.fault_for("BTCUSD") is None

    # Unrelated resync cannot clear XAUUSD's unresolved overflow.
    queue.mark_resynced("BTCUSD")
    assert queue.fault_for("XAUUSD") == "QUEUE_OVERFLOW"

    queue.mark_resynced("XAUUSD")
    assert queue.fault_for("XAUUSD") is None
    assert queue.overflow_fault is False


def test_global_overflow_fault_waits_for_all_affected_symbols():
    from zf_v6.event_stream import OrderedEventQueue

    queue = OrderedEventQueue(maxsize=1)
    queue.push_tick(
        "BTCUSD", "47000.00", "47001.00", None, 1, 1,
        event_id="accepted",
    )
    queue.push_tick(
        "XAUUSD", "3600.00", "3600.10", None, 2, 2,
        event_id="overflow-xau",
    )
    queue.push_tick(
        "BTCUSD", "47002.00", "47003.00", None, 3, 3,
        event_id="overflow-btc",
    )

    assert queue.overflow_symbols == {"BTCUSD", "XAUUSD"}
    queue.mark_resynced("XAUUSD")
    assert queue.overflow_fault is True
    assert queue.fault_for("BTCUSD") == "QUEUE_OVERFLOW"
    queue.mark_resynced("BTCUSD")
    assert queue.overflow_fault is False


def test_missing_tick_size_can_verify_from_digits_and_quote_gcd():
    verifier, spec = _verifier(raw=None, digits=2, pip=2, from_broker=True)
    assert spec["tick_size_source"] == "DERIVED_FROM_BROKER_DIGITS"
    assert spec["tick_size_verified"] is False
    for price in ("3593.26", "3593.27", "3593.29", "3593.30"):
        verifier.observe(price, price)
    assert spec["tick_size"] == "0.01"
    assert spec["tick_size_verified"] is True
    assert spec["tick_size_observed_gcd"] == "0.01"


def test_missing_tick_size_still_requires_pip_position():
    _verifier_result, spec = _verifier(
        raw=None, digits=2, pip=2, from_broker=False
    )
    assert spec["tick_size_verified"] is False
    assert spec["tick_size_verification_reason"] == "BROKER_PIP_POSITION_MISSING"


def test_missing_tick_size_rejects_inconsistent_quotes():
    verifier, spec = _verifier(raw=None, digits=2, pip=2, from_broker=True)
    verifier.observe("3593.261", "3593.271")
    assert spec["tick_size_verified"] is False
    assert "QUOTE_NOT_ALIGNED" in spec["tick_size_verification_reason"]


def test_diag_feed_exposes_precision_failure_reason():
    import main
    from types import SimpleNamespace

    class Queue:
        def metrics(self):
            return {"depth": 0, "overflow_fault": False}

    spec = {
        "digits": 2,
        "pip_position": 1,
        "pip_position_from_broker": True,
        "raw_tick_size": "1000",
        "tick_size_verified": False,
        "tick_size_verification_status": "QUOTE_EVIDENCE_REJECTED",
        "tick_size_verification_reason": "QUOTE_NOT_ALIGNED_TO_BROKER_TICK_SIZE",
        "tick_size_quote_samples": 3,
        "tick_size_observed_gcd": None,
    }
    fake_ct = SimpleNamespace(
        ready=SimpleNamespace(is_set=lambda: True),
        connection_epoch=1,
        connected_at_ms=1,
        last_event_ms=2,
        symbols={"XAUUSD": 1, "BTCUSD": 2},
        latest_tick_meta=lambda _sym: None,
        symbol_spec=lambda _sym: spec,
    )
    old_ct = main.ct
    old_get_zf = main._get_zf
    old_runtime = dict(main._ZF_RUNTIME)
    try:
        main.ct = fake_ct
        main._get_zf = lambda: (None, None)
        main._ZF_RUNTIME["queue"] = Queue()
        diagnostics = main._build_v6_telegram_diagnostics()
        text = diagnostics["feed"]()
        assert "QUOTE_NOT_ALIGNED_TO_BROKER_TICK_SIZE" in text
        assert "raw_tick_size=1000" in text
        assert "digits=2" in text
    finally:
        main.ct = old_ct
        main._get_zf = old_get_zf
        main._ZF_RUNTIME.clear()
        main._ZF_RUNTIME.update(old_runtime)
