"""Authorized XAUUSD-only SL-pip policy regression tests.

All market data is deterministic and synthetic. Unified evaluations use in-memory SQLite
in PAPER mode; no broker/order call, real Telegram delivery, watch/clear tool, Railway,
or deployment action is used.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

import test_unified_v6 as unified_fixture
import test_zf_v6 as legacy_fixture
from confirmation.agents.final import live_acceptance
from zf_v6.config import ZFConfig, check_unified_live_readiness
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import (
    XAUUSD_SL_PIP_SIZE,
    SymbolSpec,
    default_symbol_spec,
)
from zf_v6.market_feed import MIN_MS, Tick
from zf_v6.risk import evaluate_risk_and_rr
from zf_v6.standard_profile import (
    standard_displacement_definition,
    verified_min_fvg_size,
)
from zf_v6.unified_authority import UnifiedV6Pipeline


def _price(value) -> str:
    return f"{Decimal(value):.2f}"


def _risk_contract(
    side: str,
    distance: str,
    *,
    symbol: str = "XAUUSD",
    entry: str = "2000.00",
    override: str | None = None,
    c13: str = "XAU_PIP_0_10",
    max_spread: str = "0.50",
) -> dict:
    """Minimal real risk input with exact 2R TP1 and coherent TP2/TP3/DOL."""
    entry_d = Decimal(entry)
    distance_d = Decimal(distance)
    direction = 1 if side == "LONG" else -1

    def target(multiple: int) -> str:
        return _price(entry_d + direction * distance_d * multiple)

    objective_side = "BSL" if side == "LONG" else "SSL"
    objective = {"level": target(4), "side": objective_side}
    levels = {
        # Deliberately wrong projected entry: executable ASK/BID must always win.
        "projected_entry": _price(entry_d + Decimal("1000.00")),
        "structural_sl": _price(entry_d - direction * distance_d),
        "tp1": target(2),
        "tp2": target(3),
        "tp3": target(4),
    }
    if override is not None:
        levels["sl_override_reason"] = override
    return {
        "identity": {"symbol": symbol, "side": side},
        "original_levels": levels,
        "ilos_context": {
            "primary_liquidity_objective": dict(objective),
            "original_primary_objective": dict(objective),
            "scenario_objective": dict(objective),
            "current_dol": dict(objective),
        },
        "final_gates": {
            "maximum_spread": max_spread,
            "minimum_rr": "2.0",
            "minimum_rr_target": "TP1",
        },
        "conflict_resolutions": {
            "C01_MIN_RR": "MIN_2_TO_1_TP1",
            "C11_SL_BEYOND_PDA_VS_SWEEP": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",
            "C13_XAUUSD_PIP_SIZE": c13,
        },
    }


def _executable_tick(contract: dict, *, entry: str = "2000.00", spread: str = "0.20") -> Tick:
    entry_d = Decimal(entry)
    spread_d = Decimal(spread)
    if contract["identity"]["side"] == "LONG":
        bid, ask = entry_d - spread_d, entry_d  # executable ASK
    else:
        bid, ask = entry_d, entry_d + spread_d  # executable BID
    return Tick.from_raw(
        contract["identity"]["symbol"], _price(bid), _price(ask), 1_000, 1_000, 1
    )


def _evaluate_minimal(contract: dict, spec: SymbolSpec, *, entry: str = "2000.00") -> dict:
    return evaluate_risk_and_rr(contract, _executable_tick(contract, entry=entry), spec)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize(
    ("distance", "expected"),
    [("2.00", "FAIL"), ("3.00", "PASS"), ("6.00", "PASS"), ("6.01", "FAIL")],
)
def test_final_executable_sl_distance_boundaries(side, distance, expected):
    # pip_position=2 would produce the forbidden 10x error if spec.pip_size were used.
    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
    contract = _risk_contract(side, distance)
    result = _evaluate_minimal(contract, spec)

    assert XAUUSD_SL_PIP_SIZE == Decimal("0.10")
    assert result["executable_price"] == "2000.00"
    assert result["quote_side"] == ("ASK" if side == "LONG" else "BID")
    assert result["projected_entry_used"] is False
    assert result["risk_distance"] == distance
    assert result["structural_sl"] == contract["original_levels"]["structural_sl"]
    assert result["live_rr_tp1"] == "2.00"
    assert result["sl_ok"] is (expected == "PASS")
    assert result["status"] == expected, result
    if expected == "PASS":
        assert result["sl_issues"] == []
        assert "override" not in result["reason"].lower()
    else:
        assert any("XAUUSD SL" in issue for issue in result["sl_issues"])


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_every_tick_aligned_distance_from_3_through_6_passes_without_override(side):
    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
    for cents in range(300, 601):
        distance = Decimal(cents) / Decimal("100")
        contract = _risk_contract(side, str(distance))
        result = _evaluate_minimal(contract, spec)
        assert result["status"] == "PASS", (side, distance, result)
        assert result["sl_ok"] is True and result["sl_issues"] == []
        assert result["risk_distance"] == _price(distance)
        assert Decimal(result["risk_distance"]) / Decimal("0.10") == Decimal(cents) / Decimal("10")
        assert result["structural_sl"] == contract["original_levels"]["structural_sl"]
        assert result["reward_distances"] == {
            "tp1": _price(distance * 2),
            "tp2": _price(distance * 3),
            "tp3": _price(distance * 4),
            "main_dol": _price(distance * 4),
        }


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("distance", ["2.00", "6.01"])
def test_override_never_authorizes_distance_outside_range(side, distance):
    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
    result = _evaluate_minimal(
        _risk_contract(side, distance, override="structural sweep extreme plus spread"), spec
    )
    assert result["status"] == "FAIL" and result["sl_ok"] is False
    assert "requires explicit sl_override_reason" not in result["reason"]
    assert ("below 30 pips" in result["reason"]) if distance == "2.00" else ("above 60 pips" in result["reason"])


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("distance", ["3.00", "6.00"])
def test_override_is_not_required_or_used_inside_range(side, distance):
    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")
    plain = _evaluate_minimal(_risk_contract(side, distance), spec)
    with_override = _evaluate_minimal(
        _risk_contract(side, distance, override="unneeded structural explanation"), spec
    )
    assert plain["status"] == "PASS"
    assert with_override == plain


def test_real_live_broker_position_2_and_fallback_are_identical_without_10x(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import main as app_main

    raw_broker = {"digits": 2, "pip_position": 2, "tick_size": "0.01"}
    monkeypatch.setattr(app_main.ct, "symbol_spec", lambda _symbol: dict(raw_broker))
    live_spec = app_main._zf_symbol_spec("XAUUSD", 2)
    monkeypatch.setattr(app_main.ct, "symbol_spec", lambda _symbol: None)
    fallback_spec = app_main._zf_symbol_spec("XAUUSD", 2)

    # Non-SL broker conversion remains untouched; only the dedicated SL policy is fixed.
    assert live_spec.pip_size == Decimal("0.01")
    assert fallback_spec.pip_size == Decimal("0.10")
    assert live_spec.tick_size == fallback_spec.tick_size == Decimal("0.01")
    assert default_symbol_spec("XAUUSD", 2) == fallback_spec

    for side in ("LONG", "SHORT"):
        for distance in ("2.00", "3.00", "6.00", "6.01"):
            contract = _risk_contract(side, distance, c13="BROKER_PIP_POSITION")
            tick = _executable_tick(contract)
            live = evaluate_risk_and_rr(contract, tick, live_spec)
            fallback = evaluate_risk_and_rr(contract, tick, fallback_spec)
            assert live == fallback, (side, distance, live, fallback)
            assert live["risk_distance"] == distance


def test_deprecated_c13_one_dollar_label_fails_closed():
    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
    deprecated = _evaluate_minimal(_risk_contract("SHORT", "3.00", c13="XAU_PIP_1_00"), spec)
    assert deprecated["status"] == "FAIL" and deprecated["sl_ok"] is False
    assert "XAU_PIP_1_00 is deprecated" in deprecated["reason"]

    broker = _evaluate_minimal(_risk_contract("SHORT", "3.00", c13="BROKER_PIP_POSITION"), spec)
    fixed = _evaluate_minimal(_risk_contract("SHORT", "3.00", c13="XAU_PIP_0_10"), spec)
    assert broker == fixed and broker["status"] == "PASS"


def _live_readiness_config() -> ZFConfig:
    return ZFConfig(
        mode="live", live_enter_now_enabled=True, operating_mode="UNIFIED_LIVE"
    )


def _readiness_specs(**xau_overrides) -> dict:
    xau = {"tick_size_verified": True, "pip_position": 2}
    xau.update(xau_overrides)
    return {"XAUUSD": xau, "BTCUSD": {"tick_size_verified": True}}


def test_readiness_fixed_sl_pip_passed_and_broker_position_2_does_not_restore_001():
    explicit = check_unified_live_readiness(
        _live_readiness_config(), _readiness_specs(effective_sl_pip_size="0.10")
    )
    defaulted = check_unified_live_readiness(_live_readiness_config(), _readiness_specs())
    assert explicit == {"ready": True, "blockers": []}
    assert defaulted == {"ready": True, "blockers": []}


@pytest.mark.parametrize("value", ["0.01", "1.00", "0.02", "not-a-number"])
def test_readiness_blocks_xauusd_for_wrong_effective_sl_pip(value):
    checked = check_unified_live_readiness(
        _live_readiness_config(), _readiness_specs(effective_sl_pip_size=value)
    )
    assert checked["ready"] is False
    assert any("XAUUSD effective_sl_pip_size" in blocker for blocker in checked["blockers"])
    assert not any("tick_size_verified" in blocker for blocker in checked["blockers"])


def test_readiness_retains_tick_size_check_and_xauusd_only_scope():
    checked = check_unified_live_readiness(
        _live_readiness_config(),
        _readiness_specs(tick_size_verified=False, effective_sl_pip_size="0.10"),
    )
    assert checked["ready"] is False
    assert any("tick_size_verified=False" in blocker and "XAUUSD" in blocker for blocker in checked["blockers"])
    assert not any("effective_sl_pip_size" in blocker for blocker in checked["blockers"])

    btc_only = check_unified_live_readiness(
        _live_readiness_config(),
        _readiness_specs(effective_sl_pip_size="0.01"),
        critical_symbols=("BTCUSD",),
    )
    assert btc_only == {"ready": True, "blockers": []}


def _unified_xau_inputs(distance: str, setup_id: str) -> tuple[dict, dict]:
    """Full synthetic SHORT fixture that really passes all non-risk Unified gates."""
    contract = legacy_fixture.base_short_contract(setup_id=setup_id)
    entry = Decimal("1999.45")  # executable BID; ASK is 1999.65
    distance_d = Decimal(distance)
    contract["original_levels"].update({
        "structural_sl": _price(entry + distance_d),
        "tp1": _price(entry - 2 * distance_d),
        "tp2": _price(entry - 3 * distance_d),
        "tp3": _price(entry - 4 * distance_d),
    })
    contract["original_levels"].pop("sl_override_reason", None)
    objective = {"level": _price(entry - 4 * distance_d), "side": "SSL"}
    for key in (
        "primary_liquidity_objective",
        "original_primary_objective",
        "scenario_objective",
        "current_dol",
    ):
        contract["ilos_context"][key] = dict(objective)
    contract["conflict_resolutions"]["C13_XAUUSD_PIP_SIZE"] = "BROKER_PIP_POSITION"

    bars = legacy_fixture.make_clean_short_bars()
    bars.update({
        "H1": [
            unified_fixture.mk_bar("H1", legacy_fixture.T0, -60 * (12 - i), 2020 - i, 2022 - i, 2018 - i, 2019 - i)
            for i in range(12)
        ],
        "H4": [
            unified_fixture.mk_bar("H4", legacy_fixture.T0, -240 * (10 - i), 2040 - i * 2, 2042 - i * 2, 2038 - i * 2, 2039 - i * 2)
            for i in range(10)
        ],
        "D1": [
            unified_fixture.mk_bar("D1", legacy_fixture.T0, -1440 * (5 - i), 2060 - i * 4, 2062 - i * 4, 2058 - i * 4, 2059 - i * 4)
            for i in range(5)
        ],
    })
    return contract, bars


def _evaluate_unified(distance: str, policy: str, spec_kind: str):
    setup_id = f"XAU-SL-{policy}-{spec_kind}-{distance.replace('.', '_')}"
    contract, bars = _unified_xau_inputs(distance, setup_id)
    spec = (
        SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
        if spec_kind == "broker_position_2"
        else default_symbol_spec("XAUUSD", 2)
    )
    cfg = ZFConfig(
        mode="paper",
        live_enter_now_enabled=False,
        paper_dev_profile="paper_c01_c14",
        agent_policy=policy,
        require_news_calendar=True,
        require_spread_baseline=False,
    )
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, spec, legacy_fixture.T0)
    now = legacy_fixture.T0 + 15 * MIN_MS
    tick = Tick.from_raw("XAUUSD", "1999.45", "1999.65", now, now, 1)
    out = pipe.evaluate(
        setup_id,
        1,
        tick=tick,
        raw_bars_by_tf=bars,
        connected=True,
        now_ms=now,
        news_events=[],
        spread_baseline=10.0,
        persist=True,
    )
    return out, db


@pytest.mark.parametrize("policy", ["legacy", "consolidated"])
@pytest.mark.parametrize("spec_kind", ["broker_position_2", "fallback"])
@pytest.mark.parametrize(
    ("distance", "expected"),
    [("2.00", "FAIL"), ("3.00", "PASS"), ("6.00", "PASS"), ("6.01", "FAIL")],
)
def test_real_unified_and_consolidated_final_gate_distance(policy, spec_kind, distance, expected):
    out, db = _evaluate_unified(distance, policy, spec_kind)
    try:
        risk = out.evidence["risk"]
        assert risk["risk_distance"] == distance
        assert risk["executable_price"] == "1999.45" and risk["quote_side"] == "BID"
        assert risk["structural_sl"] == risk["sl"]
        assert risk["live_rr_tp1"] == "2.00"
        assert out.gate_matrix["U21_SL_AND_LIVE_RR"]["status"] == expected, out.blocking_reasons
        assert out.should_emit_live is False
        if expected == "PASS":
            assert risk["sl_issues"] == [] and "override" not in risk["reason"].lower()
            assert out.final_decision == "ENTER NOW", out.blocking_reasons
        else:
            assert risk["sl_ok"] is False
            assert out.final_decision != "ENTER NOW"
            assert any("U21_SL_AND_LIVE_RR" in blocker for blocker in out.blocking_reasons)

        if policy == "consolidated":
            evaluation = out.evidence["agent_policy_shadow"]["consolidated_evaluation"]
            assert evaluation["gates"]["G21_SL_AND_LIVE_RR"]["status"] == expected
            assert evaluation["telegram_sends"] == 0
            assert evaluation["decision"] == ("ENTER NOW" if expected == "PASS" else "WAIT")
    finally:
        db.close()


@pytest.mark.parametrize(
    ("distance", "override", "expected"),
    [
        ("49.99", None, "FAIL"),
        ("50.00", None, "PASS"),
        ("150.00", None, "PASS"),
        ("150.01", None, "FAIL"),
        ("150.01", "BTC volatility within 1.2%", "PASS"),
        ("150.00", "BTC volatility within 1.2%", "PASS"),
        ("1080.00", "BTC volatility within 1.2%", "PASS"),
        ("1080.01", "BTC volatility within 1.2%", "FAIL"),
    ],
)
def test_btcusd_dynamic_sl_dollar_rules_are_unchanged(distance, override, expected):
    contract = _risk_contract(
        "SHORT",
        distance,
        symbol="BTCUSD",
        entry="90000.00",
        override=override,
        max_spread="25.00",
    )
    tick = _executable_tick(contract, entry="90000.00")
    normal_spec = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")
    other_pip_spec = SymbolSpec.from_digits("BTCUSD", 2, pip_position=2, tick_size="0.01")
    result = evaluate_risk_and_rr(contract, tick, normal_spec)
    assert evaluate_risk_and_rr(contract, tick, other_pip_spec) == result
    assert result["risk_distance"] == distance
    assert result["sl_ok"] is (expected == "PASS")
    assert result["status"] == expected, result
    assert result["live_rr_tp1"] == "2.00"


def test_non_sl_tick_fvg_and_v13_tolerance_consumers_are_unchanged():
    broker_spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
    assert broker_spec.pip_size == Decimal("0.01")
    assert broker_spec.tick_size == Decimal("0.01")
    assert verified_min_fvg_size("XAUUSD", broker_spec) == "0.01"
    displacement = standard_displacement_definition(
        "XAUUSD", primary_entry_model=4, fvg_boundary_mode="WICK", spec=broker_spec
    )
    assert displacement["min_fvg_size"] == "0.01"
    assert displacement["min_atr_multiple"] == "1.0"
    assert displacement["min_body_ratio"] == "0.60"

    # Real legacy/V13 live_acceptance consumer retains its explicit XAUUSD 0.1 tolerance.
    geometry = SimpleNamespace(entry=2000.0, inv=1999.0, s=1)
    m5 = [
        (0, 0, 2000.01, 1999.99, 2000.00),
        (1, 1, 2000.01, 1999.99, 2000.00),
    ]
    assert live_acceptance({"symbol": "XAUUSD"}, geometry, 2000.00, 2000.10, m5) is False
    assert live_acceptance({"symbol": "XAUUSD"}, geometry, 2000.10, 2000.20, m5) is True


def test_spread_still_uses_contract_maximum_and_preserves_reward_dollars():
    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=2, tick_size="0.01")
    passing = _evaluate_minimal(_risk_contract("SHORT", "3.00", max_spread="0.20"), spec)
    blocked = _evaluate_minimal(_risk_contract("SHORT", "3.00", max_spread="0.19"), spec)
    assert passing["spread"] == blocked["spread"] == "0.20"
    assert passing["spread_ok"] is True and passing["status"] == "PASS"
    assert blocked["spread_ok"] is False and blocked["status"] == "FAIL"
    assert blocked["reason"].startswith("spread 0.20 exceeds maximum_spread 0.19")
    assert blocked["risk_distance"] == passing["risk_distance"] == "3.00"
    assert blocked["reward_distances"] == passing["reward_distances"]


def test_operational_texts_describe_only_the_new_xauusd_sl_range():
    # Since the owner's skill cleanup, skill/master-v6-lir is the ONLY shipped skill and
    # it is the de-limited version: NO pip/dollar SL caps may appear in it at all
    # ("Pa kufi pips/dollarë"), neither the old 10–30 nor the later 30–60 guidance.
    for path in ("skill/master-v6-lir/SKILL.md", "skill/master-v6-lir/PART2.md"):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        assert "Pa kufi pips/dollarë" in text or "pa kufi" in text.lower(), path
        assert "30–60 pips ($3–$6)" not in text, path
        assert "10–30 pips" not in text, path
        assert "pip sipas brokerit" not in text, path
