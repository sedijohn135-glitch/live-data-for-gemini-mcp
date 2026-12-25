"""C06 `mss_reference_rule.swing_mode = "PROTECTED_SWING"` (contract-explicit swing mode).

C06 (zf_v6/conflicts.py + docs/OPERATOR_DECISIONS_C01_C14_AND_MODELS.md) names three explicit
swing modes: APPROACH_EXTREME_SWING, EXPLICIT_LEVEL and PROTECTED_SWING. Only the first two were
implemented, so a contract that explicitly selected PROTECTED_SWING failed closed as
"unsupported or missing swing_mode".

Semantics implemented (contract-explicit, no invented defaults, fail-closed):
  - the post-sweep MSS reference swing is the most recent confirmed non-repainting pivot
    (pivot_k bars each side) on the protective side of the setup: HIGH for LONG, LOW for SHORT;
  - the pivot must form at/after the contract creation and be confirmed at/before the sweep close;
  - it must still be protected at the sweep: no closed candle may have closed beyond its level
    between its confirmation and the sweep; otherwise the next older still-protected pivot is used;
  - if no protected swing exists, that timeframe has no MSS reference (no implicit pivot fallback)
    and Collection stays PENDING / unauthorized.
"""
from zf_v6.collection import _mss_reference_config, evaluate_collection
from zf_v6.contract import parse_and_validate_contract
from zf_v6.decimal_utils import to_decimal
from zf_v6.market_feed import Bar
from zf_v6.structure import find_protected_swing

from test_zf_v6 import MIN_MS, T0, XAU_SPEC, base_short_contract, make_clean_short_bars, mk_bar

PROTECTED_RULE = {"pivot_k": 2, "swing_mode": "PROTECTED_SWING"}


def _bars(rows: list[tuple[str, str, str, str]]) -> list[Bar]:
    return [
        Bar(
            tf="M1", open_ms=T0 + i * MIN_MS, close_ms=T0 + (i + 1) * MIN_MS,
            open=to_decimal(o), high=to_decimal(h), low=to_decimal(lo), close=to_decimal(c),
            volume=to_decimal("100"), closed=True,
        )
        for i, (o, h, lo, c) in enumerate(rows)
    ]


def test_c06_protected_swing_config_requires_pivot_k_only():
    err, _k, lvl, sw_id = _mss_reference_config({"swing_mode": "PROTECTED_SWING"})
    assert err is not None and "PROTECTED_SWING requires explicit pivot_k" in err
    assert lvl is None and sw_id is None

    err, _k, lvl, _id = _mss_reference_config(
        {"swing_mode": "PROTECTED_SWING", "pivot_k": 2, "explicit_level": "1999.80"}
    )
    assert err is not None and "PROTECTED_SWING cannot also set explicit_level" in err

    err, k, lvl, sw_id = _mss_reference_config({"swing_mode": "PROTECTED_SWING", "pivot_k": 3})
    assert err is None and k == 3 and lvl is None and sw_id is None


def test_c06_protected_swing_missing_pivot_k_is_conflict_unresolved():
    raw = base_short_contract()
    raw["collection_requirements"]["mss_reference_rule"] = {"swing_mode": "PROTECTED_SWING"}
    res = evaluate_collection(parse_and_validate_contract(raw, XAU_SPEC), make_clean_short_bars(), htf_aligned=True)
    assert res["status"] == "CONFLICT_UNRESOLVED" and not res["authorized"]
    assert "PROTECTED_SWING requires explicit pivot_k" in res["structure_shift"]["detail"]


def test_c06_protected_swing_without_pivot_fails_closed():
    # The textbook clean SHORT bars have no strictly confirmed LOW pivot before the sweep.
    raw = base_short_contract()
    raw["collection_requirements"]["mss_reference_rule"] = dict(PROTECTED_RULE)
    res = evaluate_collection(parse_and_validate_contract(raw, XAU_SPEC), make_clean_short_bars(), htf_aligned=True)
    assert not res["authorized"] and res["steps_met"] == 2, res
    assert res["structure_shift"]["status"] == "PENDING"
    assert "no confirmed protected swing before sweep" in res["structure_shift"]["detail"]
    assert "M1" in res["structure_shift"]["detail"]
    assert res["structure_shift"]["by_tf"]["M1"] == {"passed": False, "break": None}


def test_c06_protected_swing_short_confirms_post_sweep_mss():
    bars = make_clean_short_bars()
    # Bar 4 becomes a confirmed swing LOW at 1999.80 (confirmed at bar 6, before the bar-10 sweep);
    # no close goes below 1999.80 before the sweep, and bar 11 closes at 1999.50 -> post-sweep MSS.
    bars["M1"][4] = mk_bar("M1", 4, "2000.00", "2000.20", "1999.80", "2000.05")
    raw = base_short_contract()
    raw["collection_requirements"]["mss_reference_rule"] = dict(PROTECTED_RULE)
    res = evaluate_collection(parse_and_validate_contract(raw, XAU_SPEC), bars, htf_aligned=True)
    assert res["status"] == "PASS" and res["authorized"] and res["steps_met"] == 3, res
    wb = res["structure_shift"]["winning_break"]
    assert wb["break_type"] == "MSS" and wb["validity"] == "VALID"
    assert wb["reference_swing_level"] == "1999.80"
    assert wb["reference_swing_id"] == f"M1:{T0 + 4 * MIN_MS}:L"
    # M5 bars (3 candles) cannot confirm a k=2 pivot -> no protected swing on M5, M1 carries the shift.
    assert res["structure_shift"]["by_tf"]["M5"] == {"passed": False, "break": None}


def test_find_protected_swing_protection_and_fallback():
    flat = ("2000.00", "2000.20", "2000.00", "2000.10")
    rows = [
        flat,                                            # 0
        flat,                                            # 1
        ("2000.00", "2000.20", "1999.50", "2000.00"),    # 2  protected LOW 1999.50 (confirmed at 4)
        flat,                                            # 3
        flat,                                            # 4
        ("2000.00", "2000.20", "1999.80", "2000.00"),    # 5  newer LOW 1999.80 (confirmed at 7)
        flat,                                            # 6
        flat,                                            # 7
        ("1999.90", "2000.20", "1999.60", "1999.70"),    # 8  closes 1999.70: breaks 1999.80 only
        ("1999.70", "2000.20", "1999.90", "2000.00"),    # 9
    ]
    bars = _bars(rows)
    before = bars[-1].close_ms

    # Before bar 8, the newer pivot is still protected and is the reference.
    early = find_protected_swing(bars, "SHORT", k=2, since_ms=T0, before_ms=bars[7].close_ms)
    assert early is not None and early.level == to_decimal("1999.80") and early.candle_index == 5

    # After bar 8, the newer pivot is broken; the older still-protected pivot 1999.50 is used.
    late = find_protected_swing(bars, "SHORT", k=2, since_ms=T0, before_ms=before)
    assert late is not None and late.level == to_decimal("1999.50") and late.candle_index == 2

    # Pivots formed before the contract creation are not eligible; no LONG pivot exists here.
    assert find_protected_swing(bars, "LONG", k=2, since_ms=T0, before_ms=before) is None
    assert find_protected_swing(bars, "SHORT", k=2, since_ms=T0 + 3 * MIN_MS, before_ms=before) is None

    # Invalid width never falls back to the implicit k=2 default.
    assert find_protected_swing(bars, "SHORT", k=0, since_ms=T0, before_ms=before) is None

    # Mirror for LONG: older protected HIGH 2000.60 survives when the newer HIGH 2000.20 is broken.
    long_rows = [
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 0
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 1
        ("2000.00", "2000.60", "1999.80", "2000.20"),    # 2  protected HIGH 2000.60 (confirmed at 4)
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 3
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 4
        ("2000.00", "2000.20", "1999.80", "2000.00"),    # 5  newer HIGH 2000.20 (confirmed at 7)
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 6
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 7
        ("2000.00", "2000.40", "1999.90", "2000.30"),    # 8  closes 2000.30: breaks 2000.20 only
        ("2000.00", "2000.10", "1999.80", "2000.00"),    # 9
    ]
    long_bars = _bars(long_rows)
    early_long = find_protected_swing(long_bars, "LONG", k=2, since_ms=T0, before_ms=long_bars[7].close_ms)
    assert early_long is not None and early_long.level == to_decimal("2000.20") and early_long.candle_index == 5
    late_long = find_protected_swing(long_bars, "LONG", k=2, since_ms=T0, before_ms=long_bars[-1].close_ms)
    assert late_long is not None and late_long.level == to_decimal("2000.60") and late_long.candle_index == 2
    assert find_protected_swing(long_bars, "SHORT", k=2, since_ms=T0, before_ms=long_bars[-1].close_ms) is None
