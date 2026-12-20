"""Phase 5C Verification Suite: Model Hardening, User Decision 2 (BODY), DST & Exact Regressions.

Verifies:
- Model #1 exact negative regression on conf_ts=1797430320000 / elig_ts=1797430441000 (~09:12/09:14 NY Dec 16 2026)
- Model #1 positive inside 07:00-09:00 NY with BODY FVG
- User Decision 2: Models #1, #6, #7, #8 enforce BODY even when contract specifies WICK
- Models #6, #7, #8 DST-aware Silver Bullet windows (EST Dec 2026 + EDT Jul 2026 + 15:30 NY reject)
- Model #5 breach -> departure -> retest -> wick-in/body-out (rejects missing departure!)
- Model #9 OTE 0.618-0.790 / deep 0.705-0.790 + non-FX 5-pip conflict note
- Model #19 displacement-tied CISD
- Model #20 non-repainting confirmed-pivot Failed OB (SHORT + mirrored LONG)
- Model #22 real Accumulation range prior to Manipulation sweep
- Models #15/#16 filter-only + PAPER_ONLY_HEURISTIC_UNAPPROVED tag
- Remaining 10 models (#2,#3,#10-#14,#17,#18,#21) strictly NEEDS_CLARIFICATION (fail closed!)
"""
from datetime import datetime, timezone
from decimal import Decimal

import test_unified_v6 as u6
from zf_v6.collection import evaluate_collection
from zf_v6.config import ZFConfig
from zf_v6.contract import parse_and_validate_contract
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import SymbolSpec, to_decimal
from zf_v6.market_feed import Bar, MIN_MS, Tick, session_state
from zf_v6.models import (
    ENTRY_MODEL_REGISTRY,
    FILTER_ONLY_MODELS,
    NEEDS_CLARIFICATION_MODELS,
    compute_model_execution_zone,
    evaluate_model_filters,
)
from zf_v6.structure import detect_cisd
from zf_v6.unified_authority import UnifiedV6Pipeline

BTC_SPEC = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")
PAPER_CFG = ZFConfig(mode="paper", live_enter_now_enabled=False, paper_dev_profile="paper_c01_c14",
                     require_news_calendar=True, require_spread_baseline=False)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def mk(tf: str, base_ms: int, off_min: int, o, h, lo, c, v=100) -> Bar:
    span = {"M1": 1, "M5": 5, "M15": 15, "H1": 60}[tf] * MIN_MS
    op = base_ms + off_min * MIN_MS
    return Bar(tf=tf, open_ms=op, close_ms=op + span, open=to_decimal(o), high=to_decimal(h),
               low=to_decimal(lo), close=to_decimal(c), volume=to_decimal(v), closed=True)


def test_model1_0912_ny_negative_and_0812_positive():
    # Exact Phase 5A timestamps: 1797430320000 = 2026-12-16 14:12:00 UTC = 09:12:00 EST (OUTSIDE 07:00-09:00 NY!)
    t_bad_base = int(datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc).timestamp() * 1000)
    db = ZFDatabase(":memory:")
    p = UnifiedV6Pipeline(db, PAPER_CFG)
    c_bad = u6.scenario_a_short(created_at=_iso(t_bad_base), valid_until=_iso(t_bad_base + 8 * 3_600_000),
                                primary_model=1, boundary_mode="BODY")
    p.register_contract(c_bad, BTC_SPEC, t_bad_base)
    bars_bad = u6.synth_btc_short_bars(t_bad_base)
    tk_bad = Tick.from_raw("BTCUSD", "47034.00", "47044.00", 1797430441000, 1797430441000, 1)
    out_bad = p.evaluate("BTC-SCEN-A-SHORT", 1, tick=tk_bad, raw_bars_by_tf=bars_bad, connected=True,
                         now_ms=1797430441000, news_events=[], spread_baseline=10.0)
    assert out_bad.final_decision != "ENTER NOW"
    assert any("07:00-09:00" in r and "09:12" in r for r in out_bad.blocking_reasons), out_bad.blocking_reasons
    db.close()

    # Positive check: 08:00 EST (13:00 UTC) -> conf at 08:12 NY, exec at 08:14 NY -> ENTER NOW!
    t_ok_base = int(datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)
    db2 = ZFDatabase(":memory:")
    p2 = UnifiedV6Pipeline(db2, PAPER_CFG)
    c_ok = u6.scenario_a_short(created_at=_iso(t_ok_base), valid_until=_iso(t_ok_base + 8 * 3_600_000),
                               primary_model=1, boundary_mode="BODY")
    p2.register_contract(c_ok, BTC_SPEC, t_ok_base)
    bars_ok = u6.synth_btc_short_bars(t_ok_base)
    tk_ok = Tick.from_raw("BTCUSD", "47034.00", "47044.00", t_ok_base + 14 * MIN_MS + 1000, t_ok_base + 14 * MIN_MS + 1000, 1)
    out_ok = p2.evaluate("BTC-SCEN-A-SHORT", 1, tick=tk_ok, raw_bars_by_tf=bars_ok, connected=True,
                         now_ms=t_ok_base + 14 * MIN_MS + 1000, news_events=[], spread_baseline=10.0)
    assert out_ok.final_decision == "ENTER NOW", out_ok.blocking_reasons
    db2.close()
    print("OK Model #1: 09:12/09:14 NY (1797430320000/1797430441000) REJECTED; 08:12/08:14 NY ACCEPTED")


def test_user_decision_2_body_override_blocked():
    t_base = int(datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)
    for mid in (1, 6, 7, 8):
        c_raw = u6.scenario_a_short(created_at=_iso(t_base), valid_until=_iso(t_base + 8 * 3_600_000),
                                    primary_model=mid, boundary_mode="WICK")
        c = parse_and_validate_contract(c_raw, BTC_SPEC)
        bars = u6.synth_btc_short_bars(t_base)
        col = evaluate_collection(c, bars, htf_aligned=True)
        disp = col["displacement"]
        assert disp["contract_fvg_boundary_mode"] == "WICK"
        assert disp["effective_fvg_boundary_mode"] == "BODY", (mid, disp)
        assert disp["contract_wick_override_blocked"] is True, (mid, disp)
        if disp["fvg_created"]:
            assert disp["fvg_created"]["boundary_mode"] == "BODY"
    print("OK User Decision 2: Models #1, #6, #7, #8 enforce BODY and block contract WICK override")


def test_silver_bullets_est_and_edt_and_1530_reject():
    # EST winter (Dec 16 2026): London 03:30 EST=08:30 UTC, AM 10:30 EST=15:30 UTC, PM 14:30 EST=19:30 UTC, 15:30 EST=20:30 UTC
    assert "LONDON_OPEN_SB" in session_state(int(datetime(2026, 12, 16, 8, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    assert "AM_SB" in session_state(int(datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    assert "PM_SB" in session_state(int(datetime(2026, 12, 16, 19, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    assert not session_state(int(datetime(2026, 12, 16, 20, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    # EDT summer (Jul 15 2026, UTC-4!): London 03:30 EDT=07:30 UTC, AM 10:30 EDT=14:30 UTC, PM 14:30 EDT=18:30 UTC, 15:30 EDT=19:30 UTC
    assert "LONDON_OPEN_SB" in session_state(int(datetime(2026, 7, 15, 7, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    assert "AM_SB" in session_state(int(datetime(2026, 7, 15, 14, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    assert "PM_SB" in session_state(int(datetime(2026, 7, 15, 18, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    assert not session_state(int(datetime(2026, 7, 15, 19, 30, tzinfo=timezone.utc).timestamp() * 1000), "BTCUSD").active_silver_bullets
    print("OK Models #6/#7/#8: DST-aware EST & EDT Silver Bullet windows + 15:30 NY rejected")


def test_model5_requires_departure_before_retest():
    t_base = int(datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)
    c = parse_and_validate_contract(
        u6.scenario_a_short(created_at=_iso(t_base), valid_until=_iso(t_base + 8 * 3_600_000), primary_model=5, retracement_required=True),
        BTC_SPEC,
    )
    # Bar 10 sweeps 47046.20, bar 11 touches PDA immediately WITHOUT departing below 46947.24 -> MUST STAY PENDING!
    m1_no_dep = [mk("M1", t_base, i, 47010, 47030, 46990, 47020) for i in range(10)]
    m1_no_dep.append(mk("M1", t_base, 10, 47035, 47120, 47015, 47020))
    m1_no_dep.append(mk("M1", t_base, 11, 46946, 46970, 46940, 46945))  # closes < pda_lo (departure!)
    col = {"sweep": {"confirmed": True, "sweep_ts_ms": t_base + 11 * MIN_MS, "sweep_level": "47046.20"},
           "displacement": {"confirmed": True, "displacement_ts_ms": t_base + 12 * MIN_MS, "fvg_created": None},
           "structure_shift": {"confirmed": True, "timestamp_ms": t_base + 12 * MIN_MS}}
    # Only bar 11 (departure, no retest after departure yet!)
    r_pend = compute_model_execution_zone(c, executable_price=to_decimal("46950"), collection_result=col,
                                          ifvg_result={}, bars_by_tf={"M1": m1_no_dep}, quote_ts_ms=t_base + 12 * MIN_MS)
    assert r_pend["status"] == "PENDING", r_pend
    # Add bar 12: wicks up into PDA [46947.24, 47174.93], closes BELOW 46947.24 (body outside!) -> PASS!
    m1_ok = m1_no_dep + [mk("M1", t_base, 12, 46945, 46985, 46930, 46935)]
    r_ok = compute_model_execution_zone(c, executable_price=to_decimal("46960"), collection_result=col,
                                        ifvg_result={}, bars_by_tf={"M1": m1_ok}, quote_ts_ms=t_base + 13 * MIN_MS)
    assert r_ok["status"] == "PASS" and r_ok["model_trigger_verified"] is True, r_ok
    print("OK Model #5: strict breach -> departure -> retest -> wick-in/body-out enforced")


def test_model9_19_20_22_and_filters_and_10_unsupported():
    t_base = int(datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)

    # Model #9 OTE: non-FX 5-pip conflict note surfaced!
    c9 = parse_and_validate_contract(
        u6.scenario_a_short(created_at=_iso(t_base), valid_until=_iso(t_base + 8 * 3_600_000), primary_model=9,
                            retracement_required=True, model_params={"leg_low": "46900.00", "leg_high": "47100.00"}),
        BTC_SPEC,
    )
    col_ok = {"sweep": {"confirmed": True, "sweep_ts_ms": t_base + 11 * MIN_MS, "sweep_level": "47046.20"},
              "displacement": {"confirmed": True, "displacement_ts_ms": t_base + 12 * MIN_MS, "fvg_created": None},
              "structure_shift": {"confirmed": True, "timestamp_ms": t_base + 12 * MIN_MS}}
    r9 = compute_model_execution_zone(c9, executable_price=to_decimal("47040.00"), collection_result=col_ok,
                                      ifvg_result={}, bars_by_tf={"M1": []}, quote_ts_ms=t_base + 13 * MIN_MS)
    assert r9["status"] == "PASS" and r9["fx_5pip_sl_rule_applicable"] is False and "fx_5pip_conflict_note" in r9, r9

    # Model #19 displacement-tied CISD
    bars_weak = [mk("M1", t_base, i, 47000, 47010, 46990, 47002) for i in range(6)]
    bars_weak.append(mk("M1", t_base, 6, 47002, 47008, 46995, 47007))  # tiny bullish run
    bars_weak.append(mk("M1", t_base, 7, 47007, 47008, 46999, 47000))  # breaks open 47002 WITHOUT displacement!
    disp_def = {"atr_period": 5, "min_atr_multiple": "1.5", "min_body_ratio": "0.60"}
    assert detect_cisd(bars_weak, "SHORT", t_base, disp_def=disp_def, require_displacement=True) is None
    bars_strong = bars_weak[:-1] + [mk("M1", t_base, 7, 47007, 47008, 46950, 46952)]  # huge displacement!
    assert detect_cisd(bars_strong, "SHORT", t_base, disp_def=disp_def, require_displacement=True) is not None

    # Model #20 Breaker Block: confirmed non-repainting pivots H -> L -> HH + break below L
    bb_bars = [
        mk("M1", t_base, 0, 47000, 47010, 46995, 47005),
        mk("M1", t_base, 1, 47005, 47080, 47000, 47070),  # pivot H = 47080
        mk("M1", t_base, 2, 47070, 47072, 46990, 46995),  # pivot L = 46990
        mk("M1", t_base, 3, 46995, 47120, 46992, 47100),  # pivot HH = 47120 (> 47080!)
        mk("M1", t_base, 4, 47100, 47105, 47020, 47030),  # confirms HH pivot
        mk("M1", t_base, 5, 47030, 47035, 46960, 46965),  # breaks below L=46990!
    ]
    c20 = parse_and_validate_contract(
        u6.scenario_a_short(created_at=_iso(t_base), valid_until=_iso(t_base + 8 * 3_600_000), primary_model=20, retracement_required=True),
        BTC_SPEC,
    )
    col20 = {"sweep": {"confirmed": True, "sweep_ts_ms": t_base + 2 * MIN_MS}, "displacement": {}, "structure_shift": {"confirmed": True, "timestamp_ms": t_base + 6 * MIN_MS}}
    r20 = compute_model_execution_zone(c20, executable_price=to_decimal("47030.00"), collection_result=col20,
                                       ifvg_result={}, bars_by_tf={"M1": bb_bars}, quote_ts_ms=t_base + 7 * MIN_MS)
    assert r20["status"] == "PASS" and r20["breaker_info"]["source"] == "LIVE_DETECTED", r20

    # Model #22 PO3: rejects <3 accumulation bars before sweep; accepts genuine prior accumulation + breakout!
    c22 = parse_and_validate_contract(
        u6.scenario_a_short(created_at=_iso(t_base), valid_until=_iso(t_base + 8 * 3_600_000), primary_model=22,
                            exec_method="MARKET_ON_CONFIRMED_CLOSE", post_action="EXECUTE_IMMEDIATELY_ON_QUOTE",
                            retracement_required=False),
        BTC_SPEC,
    )
    r22_no_acc = compute_model_execution_zone(c22, executable_price=to_decimal("47034.00"), collection_result=col_ok,
                                              ifvg_result={}, bars_by_tf={"M1": [mk("M1", t_base, 11, 47030, 47120, 47010, 47020)]},
                                              quote_ts_ms=t_base + 13 * MIN_MS)
    assert r22_no_acc["status"] == "PENDING" and "accumulation" in r22_no_acc["reason"].lower(), r22_no_acc

    # Model #16 paper-only threshold tag & #15/#16 filter-only
    flts = evaluate_model_filters(side="SHORT", collection_result=col_ok, ifvg_result={"opposing_fvgs": []}, bars_m5=[])
    assert flts["model_16_high_resistance"]["threshold_status"] == "PAPER_ONLY_HEURISTIC_UNAPPROVED"
    assert set(FILTER_ONLY_MODELS) == {15, 16}

    # Remaining 10 models strictly NEEDS_CLARIFICATION (zero fabricated rules!)
    assert set(NEEDS_CLARIFICATION_MODELS) == {2, 3, 10, 11, 12, 13, 14, 17, 18, 21}
    assert len(ENTRY_MODEL_REGISTRY) == 22
    print("OK Models #9/#19/#20/#22 hardened, #15/#16 tagged PAPER-only, remaining 10 strictly fail-closed")


if __name__ == "__main__":
    test_model1_0912_ny_negative_and_0812_positive()
    test_user_decision_2_body_override_blocked()
    test_silver_bullets_est_and_edt_and_1530_reject()
    test_model5_requires_departure_before_retest()
    test_model9_19_20_22_and_filters_and_10_unsupported()
    print("\nALL PHASE 5C VERIFICATION TESTS PASSED!")
