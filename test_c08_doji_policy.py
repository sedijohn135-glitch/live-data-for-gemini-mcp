"""Task 16: C08 shadow_delta_requirement.doji_policy = "REJECT" (operator Shadow Delta policy).

Semantics under doji_policy="REJECT":
  - zero-body/doji candles (exact zero real body, open == close — NO invented epsilon) NEVER
    satisfy Shadow Delta, even with an enormous wick;
  - normal nonzero-body candles still require the directional rejection wick
    (upper wick for SHORT/BSL sweep, lower wick for LONG/SSL sweep)
    >= min_wick_to_body_ratio * body;
  - doji_body_epsilon / doji_min_wick_size / doji_min_wick_range_share are not required and
    not used (no arbitrary dollar-denominated values needed).
Legacy contracts without doji_policy keep their explicit-numeric-doji behavior unchanged.
Interpreter: local CPython 3.11.2 (Python 3.13 runs in CI).
"""
from decimal import Decimal

from zf_v6.collection import _check_sweep, _shadow_delta_config_error, evaluate_shadow_delta
from zf_v6.conflicts import APPROVED_LIVE_POLICIES
from zf_v6.contract import parse_and_validate_contract
from zf_v6.market_feed import Bar

import test_unified_v6 as tu

T0 = tu.T0
MIN = 60_000

# Operator policy encoding: NO doji numbers required.
REJECT_SD_M5 = {
    "required": True,
    "timeframe": "M5",
    "min_wick_to_body_ratio": "3.0",
    "doji_policy": "REJECT",
}
# Legacy explicit-numeric form (engineering values allowed here — tests only).
LEGACY_SD = {
    "required": True,
    "timeframe": "M5",
    "min_wick_to_body_ratio": "3.0",
    "doji_body_epsilon": "1.0",
    "doji_min_wick_size": "20.0",
    "doji_min_wick_range_share": "0.5",
}


def _bar(tf, o, c, h, lo):
    return Bar(tf=tf, open_ms=T0, close_ms=T0 + MIN,
               open=Decimal(o), high=Decimal(h), low=Decimal(lo), close=Decimal(c),
               volume=Decimal("1"), closed=True)


def check_reject_policy_validates_without_doji_numbers():
    # M5 + ratio 3.0 + doji_policy=REJECT validates with NO doji numbers at all.
    assert _shadow_delta_config_error(REJECT_SD_M5) is None, _shadow_delta_config_error(REJECT_SD_M5)
    # Legacy form without the policy still requires the explicit numeric doji fields (unchanged).
    err = _shadow_delta_config_error({"required": True, "timeframe": "M5", "min_wick_to_body_ratio": "3.0"})
    assert err and "explicit parameters required" in err and "doji_body_epsilon" in err, err
    # Invalid/missing policy values stay fail-closed (never silently disable Shadow Delta).
    err2 = _shadow_delta_config_error({**REJECT_SD_M5, "doji_policy": "ALLOW"})
    assert err2 and "invalid doji_policy" in err2, err2
    # A full contract with a REJECT requirement parses and validates.
    c = tu.scenario_a_short(setup_id="BTC-C08-PARSE")
    c["collection_requirements"]["shadow_delta_requirement"] = {
        "required": True,
        "timeframe": c["collection_requirements"]["sweep_timeframe"],
        "min_wick_to_body_ratio": "3.0",
        "doji_policy": "REJECT",
    }
    parse_and_validate_contract(c, tu.BTC_SPEC)
    print("PASS check_reject_policy_validates_without_doji_numbers")


def check_normal_candle_3x_passes():
    # SHORT/BSL sweep -> upper wick is the rejection wick. body=1, upper wick=3.0 -> ratio 3.0.
    b = _bar("M5", "100.0", "101.0", "104.0", "100.0")
    sd = evaluate_shadow_delta(b, "SHORT", REJECT_SD_M5)
    assert sd["status"] == "PASS" and sd["is_doji"] is False, sd
    assert sd["ratio"] == "3.00", sd
    # LONG/SSL sweep -> lower wick. body=1, lower wick=3.0.
    b2 = _bar("M5", "101.0", "100.0", "101.0", "97.0")
    sd2 = evaluate_shadow_delta(b2, "LONG", REJECT_SD_M5)
    assert sd2["status"] == "PASS" and sd2["ratio"] == "3.00", sd2
    print("PASS check_normal_candle_3x_passes")


def check_normal_candle_below_3x_fails():
    b = _bar("M5", "100.0", "101.0", "103.9", "100.0")  # upper wick 2.9 < 3.0 * body
    sd = evaluate_shadow_delta(b, "SHORT", REJECT_SD_M5)
    assert sd["status"] == "FAIL" and sd["is_doji"] is False, sd
    print("PASS check_normal_candle_below_3x_fails")


def check_zero_body_doji_never_passes():
    # Zero body (open == close) with an ENORMOUS wick: never passes under REJECT.
    b = _bar("M5", "100.0", "100.0", "200.0", "99.9")
    sd = evaluate_shadow_delta(b, "SHORT", REJECT_SD_M5)
    assert sd["status"] == "FAIL" and sd["ratio"] == "DOJI_REJECTED" and sd["is_doji"] is True, sd
    b2 = _bar("M5", "100.0", "100.0", "100.1", "10.0")  # LONG/SSL, huge lower wick
    sd2 = evaluate_shadow_delta(b2, "LONG", REJECT_SD_M5)
    assert sd2["status"] == "FAIL" and sd2["ratio"] == "DOJI_REJECTED", sd2
    print("PASS check_zero_body_doji_never_passes")


def check_legacy_numeric_doji_contracts_unchanged():
    # Doji candle that satisfies the legacy numeric thresholds -> still passes (old behavior).
    b = _bar("M5", "100.0", "100.5", "130.0", "100.0")  # body 0.5 <= eps 1.0, wick 29.5 >= 20
    sd = evaluate_shadow_delta(b, "SHORT", LEGACY_SD)
    assert sd["status"] == "PASS" and sd["is_doji"] is True and sd["ratio"] == "DOJI_INF", sd
    # Doji candle below the legacy wick threshold -> DOJI_FAIL (unchanged).
    b2 = _bar("M5", "100.0", "100.5", "110.0", "100.0")
    sd2 = evaluate_shadow_delta(b2, "SHORT", LEGACY_SD)
    assert sd2["status"] == "FAIL" and sd2["ratio"] == "DOJI_FAIL", sd2
    # Normal candles (body > eps): unchanged 3x ratio behavior.
    assert evaluate_shadow_delta(_bar("M5", "100.0", "102.0", "108.0", "100.0"), "SHORT", LEGACY_SD)["status"] == "PASS"
    assert evaluate_shadow_delta(_bar("M5", "100.0", "102.0", "107.9", "100.0"), "SHORT", LEGACY_SD)["status"] == "FAIL"
    print("PASS check_legacy_numeric_doji_contracts_unchanged")


def check_timeframe_must_match_sweep_timeframe():
    # C08 timeframe must match collection_requirements.sweep_timeframe (unchanged cross-check).
    res = _check_sweep([], "SHORT", [], 0, REJECT_SD_M5, {"require_close_back": True}, "M1")
    assert res["status"] == "CONFLICT_UNRESOLVED", res
    assert "must match sweep_timeframe" in res["detail"], res["detail"]
    # Matching M5/M5 runs the sweep + REJECT policy end to end.
    b = _bar("M5", "100.0", "101.0", "104.0", "100.0")  # wick 3.0 = 3x body
    ok = _check_sweep([b], "SHORT", [Decimal("102.0")], 0, REJECT_SD_M5,
                      {"require_close_back": True}, "M5")
    assert ok["status"] == "PASS" and ok["shadow_delta"]["status"] == "PASS", ok
    # A zero-body sweep candle can NOT complete the sweep under REJECT (never satisfies SD).
    doji_bar = _bar("M5", "100.0", "100.0", "104.0", "100.0")
    bad = _check_sweep([doji_bar], "SHORT", [Decimal("102.0")], 0, REJECT_SD_M5,
                       {"require_close_back": True}, "M5")
    assert bad["shadow_delta"]["status"] == "FAIL" and bad["shadow_delta"]["ratio"] == "DOJI_REJECTED", bad
    print("PASS check_timeframe_must_match_sweep_timeframe")


def check_c10_c14_and_collection_unchanged_with_reject_policy():
    # Same contract + same bars: swapping the legacy numeric sd for the REJECT form must not
    # change C14 (order_policy), collection status/grade or the sweep status.
    from zf_v6.collection import evaluate_collection

    bars = tu.synth_btc_short_bars()
    c_legacy = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-C08-A"), tu.BTC_SPEC)
    c_reject = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-C08-A"), tu.BTC_SPEC)
    c_reject["collection_requirements"]["shadow_delta_requirement"] = {
        "required": True,
        "timeframe": c_reject["collection_requirements"]["sweep_timeframe"],
        "min_wick_to_body_ratio": "3.0",
        "doji_policy": "REJECT",
    }
    r1 = evaluate_collection(c_legacy, bars, htf_aligned=True)
    r2 = evaluate_collection(c_reject, bars, htf_aligned=True)
    assert r1["order_policy"] == r2["order_policy"], (r1["order_policy"], r2["order_policy"])
    for key in ("status", "steps_met", "grade", "authorized", "order_ok"):
        assert r1[key] == r2[key], (key, r1[key], r2[key])
    assert r1["sweep"]["status"] == r2["sweep"]["status"], (r1["sweep"], r2["sweep"])
    # C10/C14 live policies untouched by this change.
    assert APPROVED_LIVE_POLICIES["C10_TRAP_SCORE_FORMULA"] == ("DEACTIVATE_NUMERIC_TRAP_SCORE_GATE",)
    assert APPROVED_LIVE_POLICIES["C14_MODULE_03_VS_05_ORDER"] == (
        "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",)
    print("PASS check_c10_c14_and_collection_unchanged_with_reject_policy")


if __name__ == "__main__":
    check_reject_policy_validates_without_doji_numbers()
    check_normal_candle_3x_passes()
    check_normal_candle_below_3x_fails()
    check_zero_body_doji_never_passes()
    check_legacy_numeric_doji_contracts_unchanged()
    check_timeframe_must_match_sweep_timeframe()
    check_c10_c14_and_collection_unchanged_with_reject_policy()
    print("ALL C08 DOJI_POLICY CHECKS PASSED (CPython 3.11.2 local)")
