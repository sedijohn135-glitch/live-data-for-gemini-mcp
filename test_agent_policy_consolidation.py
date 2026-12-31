"""Agent Policy Consolidation — mandatory acceptance tests.

Covers (see docs/AGENT_POLICY_CONSOLIDATION.md and zf_v6/agent_policy_registry.py):
  * the 33-name policy registry (32 agents + supervisor), real file mapping, classifications,
    canonical consumer, tests and the single rollback flag;
  * the shared immutable feature snapshot computed ONCE per evaluation;
  * legacy hard block -> canonical gate mapping (unknown => UNEXPLAINED => fail closed WAIT);
  * measure-only / disabled / soft-watch voters can never change a decision or veto;
  * missing required dependency (model-required) is retained as a BLOCK, never an advisory veto;
  * manipulation veto only from the deterministic confirmed opposing trap; false_confirm hard
    only for direction/TF/levels/sequence contradictions;
  * shadow mode: champion decides, shadow row recorded, ZERO Telegram / ZERO extra outbox;
  * consolidated mode: never more permissive than the champion;
  * rollback flag ZF_V6_AGENT_POLICY restores legacy without losing state or regenerating signals;
  * migration 006 shadow table is isolated and enforces telegram_sends = 0.
"""
import dataclasses
import inspect
import json
import sqlite3
from pathlib import Path
from types import MappingProxyType

import pytest

import test_unified_v6 as tu
from zf_v6 import agent_policy
from zf_v6.agent_policy import (
    POLICY_VERSION,
    _thaw,
    build_shared_feature_snapshot,
    classify_legacy_block,
    consolidated_decision_or_fail_closed,
    evaluate_shadow,
    record_policy_shadow,
)
from zf_v6.agent_policy_registry import (
    AGENT_POLICY_BY_NAME,
    CONSOLIDATED_VALUE,
    CONSENSUS_CAN_VETO,
    DISABLED,
    EXPECTED_AGENT_NAMES,
    HARD_CANONICAL,
    LEGACY_VALUE,
    MEASURE_ONLY,
    MERGED,
    ROLLBACK_FLAG,
    SHADOW_VALUE,
    SOFT_WATCH,
    WEIGHTED_SCORING_ENABLED,
    by_class,
    export_policy_registry,
    get_agent_policy,
    resolve_policy_mode,
    validate_registry,
)
from zf_v6.config import ZFConfig, load_config
from zf_v6.db import ZFDatabase
from zf_v6.market_feed import Tick
from zf_v6.unified_authority import UnifiedV6Pipeline, unified_inspector

REPO = Path(__file__).resolve().parent
T0, MIN = tu.T0, tu.MIN_MS


def _cfg(mode: str) -> ZFConfig:
    return dataclasses.replace(tu.PAPER_CFG, agent_policy=mode)


def _shared(**over) -> dict:
    base = {"snapshot_id": "SNAP-TEST", "snapshot_ts_ms": T0}
    base.update(over)
    return base


def _agent_res(safety_blocks=(), missing_required=(), reconciled=None, advisory_score=0) -> dict:
    return {
        "safety_blocks": list(safety_blocks),
        "missing_required": list(missing_required),
        "reconciled": dict(reconciled or {}),
        "advisory_score": advisory_score,
        "total_modules_accounted": 33,
    }


ENTER_BID, ENTER_ASK = "47062.41", "47072.41"


def _enter_now_setup():
    """The canonical Scenario A ENTER NOW fixture (test_unified_v6 #8)."""
    contract = tu.scenario_a_short(dynamic_opp_fvg=True)
    bars = tu.synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True)
    return contract, bars, ENTER_BID, ENTER_ASK


def _eval_enter_now(cfg: ZFConfig):
    contract, bars, bid, ask = _enter_now_setup()
    return tu.eval_pipe(contract, bars, bid=bid, ask=ask, cfg=cfg)


def _run(cfg: ZFConfig, db: ZFDatabase, contract: dict, bars: dict, *, now_ms: int = T0 + 15 * MIN,
         bid: str = ENTER_BID, ask: str = ENTER_ASK, news_events=None, spread_baseline=10.0,
         connected: bool = True, external_facts=None):
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    tick = Tick.from_raw(contract["identity"]["symbol"], bid, ask, now_ms, now_ms, 1)
    return pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=connected, now_ms=now_ms,
        news_events=[] if news_events is None else news_events,
        spread_baseline=spread_baseline, external_facts=external_facts, persist=True,
    )


# ----------------------------------------------------------------------------------------
# 1. Registry: 33 names, real files, classifications, canonical consumers, tests, flag
# ----------------------------------------------------------------------------------------

def test_registry_covers_all_33_modules():
    assert validate_registry() == []
    assert len(EXPECTED_AGENT_NAMES) == 33
    assert len(AGENT_POLICY_BY_NAME) == 33
    assert set(AGENT_POLICY_BY_NAME) == set(EXPECTED_AGENT_NAMES)
    assert "supervisor" in AGENT_POLICY_BY_NAME
    exported = export_policy_registry()
    assert exported["count"] == 33
    assert exported["rollback_flag"] == ROLLBACK_FLAG
    assert exported["default_mode"] == LEGACY_VALUE
    assert exported["weighted_scoring_enabled"] is False
    assert exported["consensus_can_veto"] is False
    for p in AGENT_POLICY_BY_NAME.values():
        # logical name -> REAL file on disk (not every name is a separate runtime module)
        assert (REPO / p.legacy_module).is_file(), f"{p.name}: missing {p.legacy_module}"
        assert p.classification in (HARD_CANONICAL, SOFT_WATCH, MEASURE_ONLY, MERGED, DISABLED)
        assert p.canonical_consumer, f"{p.name}: canonical consumer required"
        assert p.rollback_flag == ROLLBACK_FLAG == "ZF_V6_AGENT_POLICY"
        assert p.tests, f"{p.name}: tests required"
        assert p.runtime_role and p.failure_behavior and p.narrative_classification
    with pytest.raises(KeyError):
        get_agent_policy("nonexistent-agent")


def test_registry_classifications_match_consolidation_spec():
    # hard canonical services
    for name in ("risk", "invalidation", "session", "news", "spread", "feed", "htf", "inspector", "supervisor"):
        p = AGENT_POLICY_BY_NAME[name]
        assert p.classification == HARD_CANONICAL, name
        assert p.can_veto is True, name
        assert p.failure_behavior == "BLOCK", name
    # merged into shared features / canonical gates
    for name in ("intake", "zone_touch", "metrics", "price_action", "structure", "liquidity", "ltf",
                 "hunter", "magnets", "final", "manager", "false_confirm"):
        assert AGENT_POLICY_BY_NAME[name].classification == MERGED, name
    # measure only advisory
    for name in ("momentum", "volatility", "patterns", "historian", "intermarket", "first30",
                 "reporter", "accountant", "manipulation"):
        p = AGENT_POLICY_BY_NAME[name]
        assert p.classification == MEASURE_ONLY, name
        assert p.can_veto is False, name
        assert p.failure_behavior == "IGNORED", name
    # disabled runtime voters
    for name in ("institution", "consensus"):
        p = AGENT_POLICY_BY_NAME[name]
        assert p.classification == DISABLED, name
        assert p.runtime_role == "DISABLED_RUNTIME_VOTER", name
        assert p.can_veto is False, name
    # quality = WATCH ranking only, never promotes B -> A
    q = AGENT_POLICY_BY_NAME["quality"]
    assert q.classification == SOFT_WATCH
    assert q.runtime_role == "WATCH_RANKER"
    assert q.can_veto is False and q.failure_behavior == "RANK_ONLY"
    assert "NEVER promotes" in q.veto_rule
    # weighted scoring / consensus veto OFF forever
    assert WEIGHTED_SCORING_ENABLED is False
    assert CONSENSUS_CAN_VETO is False
    assert len(by_class(DISABLED)) == 2
    # orchestrator roles
    assert AGENT_POLICY_BY_NAME["final"].runtime_role == "ORCHESTRATOR"
    assert AGENT_POLICY_BY_NAME["manager"].runtime_role == "ORCHESTRATOR_POST_SIGNAL"
    assert AGENT_POLICY_BY_NAME["reporter"].runtime_role == "OUTPUT_FORMATTER"
    assert AGENT_POLICY_BY_NAME["accountant"].runtime_role == "LEDGER"
    assert AGENT_POLICY_BY_NAME["supervisor"].runtime_role == "WATCHDOG"
    assert AGENT_POLICY_BY_NAME["inspector"].runtime_role == "OUTPUT_VALIDATOR"


def test_registry_bridge_keys_match_real_agent_bridge_output():
    contract, bars, bid, ask = _enter_now_setup()
    out, db, _ = tu.eval_pipe(contract, bars, bid=bid, ask=ask)
    reconciled_keys = set(out.agent_summary["reconciled"].keys())
    registered_bridge = {p.bridge_key for p in AGENT_POLICY_BY_NAME.values() if p.bridge_key}
    # every registered bridge key is a real reconciled key; every reconciled key is registered
    assert registered_bridge == reconciled_keys, (registered_bridge - reconciled_keys, reconciled_keys - registered_bridge)
    db.close()


# ----------------------------------------------------------------------------------------
# 2. Shared feature snapshot: computed once, deeply immutable, same object for all consumers
# ----------------------------------------------------------------------------------------

def test_shared_feature_snapshot_is_computed_once_and_immutable(monkeypatch):
    calls = []
    real = agent_policy.build_shared_feature_snapshot

    def counting(shared):
        calls.append(shared.get("snapshot_id"))
        return real(shared)

    import zf_v6.unified_authority as ua
    monkeypatch.setattr(ua, "build_shared_feature_snapshot", counting)

    out, db, _ = _eval_enter_now(_cfg("shadow"))
    db.close()
    assert len(calls) == 1  # computed exactly ONCE per evaluation (even in shadow mode)
    snap = out.evidence["agent_policy_shadow"]
    assert snap["feature_snapshot_id"] is not None

    # direct check of the snapshot object on a 20-bar synthetic history (ATR window available)
    wave = [(101, 99), (102, 98), (103, 97), (102, 98)]
    def _bars(tf):
        return [tu.mk_bar(tf, T0, i, 100, wave[i % 4][0], wave[i % 4][1], 100) for i in range(20)]
    bars = {"M1": _bars("M1"), "M5": _bars("M5"), "M15": _bars("M15")}
    snap_obj = build_shared_feature_snapshot({"snapshot_id": "S1", "snapshot_ts_ms": T0, "bars_by_tf": bars})
    assert isinstance(snap_obj, MappingProxyType)
    for key in ("atr", "swings", "sweep", "displacement", "fvg", "mss", "spread", "liquidity_distances"):
        assert key in snap_obj, key
    assert isinstance(snap_obj["atr"], MappingProxyType)
    assert isinstance(snap_obj["swings"], MappingProxyType)
    from zf_v6.structure import compute_atr
    assert snap_obj["atr"]["M1"] == str(compute_atr(bars["M1"], len(bars["M1"]) - 1, 14))
    assert snap_obj["atr"]["M5"] == snap_obj["atr"]["M1"]
    assert compute_atr(bars["M1"], len(bars["M1"]) - 1, 14) is not None
    assert snap_obj["atr"]["period"] == 14
    assert snap_obj["swings"]["M1"]["count"] >= 1
    with pytest.raises(TypeError):
        snap_obj["atr"] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        snap_obj["atr"]["M1"] = "0"  # type: ignore[index]
    # same snapshot build is deterministic for the same shared facts
    snap_obj2 = build_shared_feature_snapshot({"snapshot_id": "S1", "snapshot_ts_ms": T0, "bars_by_tf": bars})
    assert snap_obj == snap_obj2
    # JSON persistence round-trip via _thaw
    assert isinstance(_thaw(snap_obj), dict)
    assert json.loads(json.dumps(_thaw(snap_obj), sort_keys=True))["snapshot_id"] == "S1"


# ----------------------------------------------------------------------------------------
# 3. Legacy hard blocks -> canonical gates (zero safety gate lost, unknown => fail closed)
# ----------------------------------------------------------------------------------------

KNOWN_BLOCKS = [
    "FEED_UNRELIABLE: stale quote",
    "HIGH_IMPACT_NEWS: high-impact USD news within +-30m",
    "ABNORMAL_SPREAD: spread 120 > max 50",
    "TYPE_4_CHOCH_TRAP: break remained on wrong side of opposing FVG CE",
    "LIQUIDITY_TRAP_CONFIRMED(manipulation): engineered liquidity",
    "FALSE_CONFIRMATION_PROOF: PUSH_ERASED",
    "QC_AGENT_ERROR",
    "QC_CRITICAL_ISSUES: hallucinated level",
    "SUPERVISOR_CRITICAL_FAULT: dead worker",
    "AGENT_ERROR(structure): exception",
    "MODEL_REQUIRED_AGENT(ltf): missing LTF",
    "MODEL_REQUIRED_UNAVAILABLE(magnets)",
    "NEWS_CALENDAR_UNAVAILABLE",
    "SPREAD_BASELINE_PENDING",
    "HTF_BARS_UNAVAILABLE",
]


@pytest.mark.parametrize("block", KNOWN_BLOCKS)
def test_known_hard_blocks_map_to_canonical_gates_and_are_never_lost(block):
    c = classify_legacy_block(block)
    assert c["classification"] in ("RETAINED_HARD", "RETAINED_MODEL_REQUIRED"), c
    assert c["canonical_gate"], c
    assert c["owner"], c
    shadow = evaluate_shadow(_shared(), _agent_res(safety_blocks=[block]), "ENTER NOW")
    assert shadow["proposed_decision"] == "WAIT"  # legacy block still blocks
    assert shadow["hard_blocks_that_would_be_lost"] == []
    assert shadow["unexplained_differences"] == []
    assert shadow["proposed_hard_blocks"] == [block]


def test_unknown_legacy_block_is_unexplained_and_fails_closed():
    c = classify_legacy_block("BRAND_NEW_BLOCK: something")
    assert c["classification"] == "UNEXPLAINED" and c["canonical_gate"] is None
    shadow = evaluate_shadow(_shared(), _agent_res(missing_required=["BRAND_NEW_SAFETY_CHECK"]), "WAIT")
    assert shadow["unexplained_differences"] == ["BRAND_NEW_SAFETY_CHECK"]
    assert shadow["gate_differences"]
    # even with a permissive legacy decision, an unexplained difference forces WAIT
    shadow2 = evaluate_shadow(_shared(), _agent_res(safety_blocks=["BRAND_NEW_BLOCK: x"]), "ENTER NOW")
    assert shadow2["proposed_decision"] == "WAIT"
    assert shadow2["decision_changed"] is True
    assert consolidated_decision_or_fail_closed("ENTER NOW", shadow2) == "WAIT"
    assert consolidated_decision_or_fail_closed("ENTER NOW", shadow) == "WAIT"


# ----------------------------------------------------------------------------------------
# 4. Measure-only / disabled voters never change the decision; missing dependency blocks
# ----------------------------------------------------------------------------------------

def test_measure_only_failure_never_changes_baseline_decision():
    reconciled = {
        "momentum": {"effective_status": "FAIL", "blocking_effect": "ADVISORY_ONLY"},
        "patterns": {"effective_status": "BLOCK", "blocking_effect": "ADVISORY_ONLY"},
        "volatility": {"effective_status": "FAIL", "blocking_effect": "NONE"},
        "intermarket": {"effective_status": "FAIL", "blocking_effect": "NONE"},
        "historian": {"effective_status": "ADVISORY", "blocking_effect": "NONE"},
    }
    shadow_wait = evaluate_shadow(_shared(), _agent_res(reconciled=reconciled), "WAIT")
    assert shadow_wait["proposed_decision"] == "WAIT"
    assert shadow_wait["decision_changed"] is False
    assert shadow_wait["unexplained_differences"] == []
    assert shadow_wait["gate_differences"] == []
    shadow_enter = evaluate_shadow(_shared(), _agent_res(reconciled=reconciled), "ENTER NOW")
    assert shadow_enter["proposed_decision"] == "ENTER NOW"
    assert shadow_enter["decision_changed"] is False
    assert shadow_enter["telegram_sends"] == 0


def test_disabled_runtime_voters_have_no_effect():
    for name in ("institution", "consensus"):
        p = AGENT_POLICY_BY_NAME[name]
        assert p.classification == DISABLED and p.can_veto is False
    # an advisory-only signal from a disabled voter is ignored
    reconciled = {
        "institution": {"effective_status": "FAIL", "blocking_effect": "ADVISORY_ONLY"},
        "consensus": {"effective_status": "FAIL", "blocking_effect": "NONE"},
    }
    shadow = evaluate_shadow(_shared(), _agent_res(reconciled=reconciled, advisory_score=10), "WAIT")
    assert shadow["proposed_decision"] == "WAIT"
    assert shadow["decision_changed"] is False
    assert shadow["advisory_veto_removals"] == []
    # even a legacy "hard" block from a disabled voter without a safety block is flagged, never
    # silently dropped
    reconciled_hard = {"consensus": {"effective_status": "BLOCK", "blocking_effect": "HARD_BLOCK"}}
    shadow_hard = evaluate_shadow(_shared(), _agent_res(reconciled=reconciled_hard), "ENTER NOW")
    assert shadow_hard["proposed_decision"] == "WAIT"
    assert shadow_hard["unexplained_differences"]
    assert shadow_hard["hard_blocks_that_would_be_lost"] == []


def test_missing_required_dependency_blocks():
    # missing required model dependency = BLOCK, retained through canonical gate
    res_missing = _agent_res(missing_required=["MODEL_REQUIRED_UNAVAILABLE(ltf)"])
    shadow = evaluate_shadow(_shared(), res_missing, "ENTER NOW")
    assert shadow["proposed_decision"] == "WAIT"
    assert shadow["proposed_hard_blocks"] == ["MODEL_REQUIRED_UNAVAILABLE(ltf)"]
    assert shadow["hard_blocks_that_would_be_lost"] == []
    assert shadow["unexplained_differences"] == []

    # MODEL_REQUIRED_BLOCK from the bridge is NOT an advisory veto removal
    res = _agent_res(
        safety_blocks=["MODEL_REQUIRED_AGENT(ltf): missing LTF context"],
        reconciled={"ltf": {"effective_status": "BLOCK", "blocking_effect": "MODEL_REQUIRED_BLOCK"}},
    )
    shadow2 = evaluate_shadow(_shared(), res, "ENTER NOW")
    assert shadow2["advisory_veto_removals"] == []
    assert shadow2["proposed_decision"] == "WAIT"
    assert shadow2["hard_blocks_that_would_be_lost"] == []


# ----------------------------------------------------------------------------------------
# 5. manipulation / false_confirm / quality / inspector scope
# ----------------------------------------------------------------------------------------

def test_manipulation_veto_only_from_deterministic_confirmed_trap():
    p = AGENT_POLICY_BY_NAME["manipulation"]
    assert p.classification == MEASURE_ONLY
    assert p.narrative_classification == MEASURE_ONLY
    assert p.can_veto is False
    assert "U17_MANIPULATION_TRAPS" in p.canonical_consumer
    assert "deterministic" in p.veto_rule.lower()

    # narrative opinion (no deterministic trap) never changes the baseline decision
    reconciled = {"manipulation": {"effective_status": "FAIL", "blocking_effect": "ADVISORY_ONLY"}}
    shadow_narr = evaluate_shadow(_shared(), _agent_res(reconciled=reconciled), "ENTER NOW")
    assert shadow_narr["proposed_decision"] == "ENTER NOW"
    assert shadow_narr["decision_changed"] is False
    assert shadow_narr["unexplained_differences"] == []

    # deterministic confirmed opposing trap keeps its veto via canonical U17
    for trap_block in ("TYPE_4_CHOCH_TRAP: break remained on wrong side of opposing FVG CE",
                       "LIQUIDITY_TRAP_CONFIRMED(manipulation): confirmed opposing trap"):
        c = classify_legacy_block(trap_block)
        assert c["classification"] == "RETAINED_HARD"
        assert c["canonical_gate"] == "U17_MANIPULATION_TRAPS"
        shadow_trap = evaluate_shadow(_shared(), _agent_res(safety_blocks=[trap_block]), "ENTER NOW")
        assert shadow_trap["proposed_decision"] == "WAIT"
        assert shadow_trap["hard_blocks_that_would_be_lost"] == []


def test_false_confirm_hard_contradiction_retained_narrative_ignored():
    p = AGENT_POLICY_BY_NAME["false_confirm"]
    assert p.classification == MERGED
    assert p.failure_behavior == "MERGED_INTO_CANONICAL"
    assert "direction/TF/levels/sequence" in p.veto_rule
    assert p.narrative_classification == MEASURE_ONLY

    # deterministic contradiction (proof) keeps the hard veto
    block = "FALSE_CONFIRMATION_PROOF: PUSH_ERASED, BACK_INTO_ZONE"
    c = classify_legacy_block(block)
    assert c["classification"] == "RETAINED_HARD" and c["canonical_gate"] == "U19_FALSE_CONFIRM_PROOF"
    shadow = evaluate_shadow(_shared(), _agent_res(safety_blocks=[block]), "ENTER NOW")
    assert shadow["proposed_decision"] == "WAIT"
    assert shadow["hard_blocks_that_would_be_lost"] == []

    # narrative disobedience (advisory only) is ignored
    reconciled = {"falseConfirm": {"effective_status": "FAIL", "blocking_effect": "ADVISORY_ONLY"}}
    shadow_narr = evaluate_shadow(_shared(), _agent_res(reconciled=reconciled), "ENTER NOW")
    assert shadow_narr["proposed_decision"] == "ENTER NOW"
    assert shadow_narr["decision_changed"] is False
    assert shadow_narr["unexplained_differences"] == []


def test_quality_watch_ranking_never_promotes_b_to_a():
    p = AGENT_POLICY_BY_NAME["quality"]
    assert p.classification == SOFT_WATCH and p.can_veto is False
    assert p.failure_behavior == "RANK_ONLY"
    assert p.narrative_classification == SOFT_WATCH

    # A perfect-ranking quality opinion can never turn WAIT into ENTER NOW
    res = _agent_res(
        reconciled={"qc": {"effective_status": "PASS", "blocking_effect": "NONE"}},
        advisory_score=100,
    )
    shadow = evaluate_shadow(_shared(), res, "WAIT")
    assert shadow["proposed_decision"] == "WAIT"
    assert shadow["decision_changed"] is False

    # qc advisory failure never changes an ENTER NOW decision
    res_fail = _agent_res(reconciled={"qc": {"effective_status": "FAIL", "blocking_effect": "ADVISORY_ONLY"}})
    shadow2 = evaluate_shadow(_shared(), res_fail, "ENTER NOW")
    assert shadow2["proposed_decision"] == "ENTER NOW"
    assert shadow2["decision_changed"] is False

    # the conviction computation does not even accept quality/qc input (no B->A promotion path)
    sig = inspect.signature(agent_policy.build_shared_feature_snapshot)
    assert "qc" not in sig.parameters and "quality" not in sig.parameters
    from zf_v6 import unified_authority as ua
    conv_sig = inspect.signature(ua._compute_live_conviction)
    assert list(conv_sig.parameters) == ["orig", "col_grade", "pda_rank", "htf_aligned", "confirmed"]
    conv_src = inspect.getsource(ua._compute_live_conviction)
    assert "qc" not in conv_src and "quality" not in conv_src and "advisory_score" not in conv_src
    # B can never be upgraded to A by the conviction function, regardless of advisory input
    assert ua._compute_live_conviction("B", "B", 2, True, True) == "B"
    assert ua._compute_live_conviction("B", "A", 1, True, True) == "A"  # canonical grade only


def test_inspector_hard_scope_is_reduced_only_to_deterministic_defects():
    src = inspect.getsource(unified_inspector)
    # deterministic defect categories only: schema/arithmetic/units/direction/SL-TP/timestamps
    for token in ("live Bid/Ask quote", "feed unreliable", "safety blocks active", "supervisor stuck",
                  "risk/SL/RR failed", "predates technical confirmation", "duplicate signal",
                  "already at/beyond SL", "already reached TP1", "outside model valid_entry_range",
                  "Telegram ticket missing", "confused projected entry"):
        assert token in src, token
    # no narrative/opinion-based veto in the inspector (no score threshold, no advisor opinion)
    lowered = src.lower()
    for forbidden in ("advisory_score", "historian", "institution", "consensus", "manipulation"):
        assert forbidden not in lowered, forbidden
    p = AGENT_POLICY_BY_NAME["inspector"]
    assert p.classification == HARD_CANONICAL
    assert "U33_FINAL_INSPECTOR" in p.canonical_consumer


def test_hard_canonical_services_keep_veto():
    bars = tu.synth_btc_short_bars(stage="FULL")
    # feed hard gate
    out, db, _ = tu.eval_pipe(tu.scenario_a_short(), bars, connected=False, cfg=_cfg("shadow"))
    assert out.final_decision != "ENTER NOW"
    assert any("FEED_UNRELIABLE" in b for b in out.agent_summary["safety_blocks"])
    db.close()
    # news hard gate
    out, db, _ = tu.eval_pipe(tu.scenario_a_short(), bars,
                              news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}],
                              cfg=_cfg("shadow"))
    assert out.final_decision != "ENTER NOW"
    assert any("HIGH_IMPACT_NEWS" in b for b in out.agent_summary["safety_blocks"])
    db.close()
    # spread hard gate (abnormal spread)
    out, db, _ = tu.eval_pipe(tu.scenario_a_short(), bars, bid="46900.00", ask="47300.00", cfg=_cfg("shadow"))
    assert out.final_decision != "ENTER NOW"
    assert any("SPREAD" in b for b in out.agent_summary["safety_blocks"])
    db.close()
    # spread baseline missing when strict -> SPREAD_BASELINE_PENDING (missing is never NORMAL)
    strict_cfg = dataclasses.replace(_cfg("shadow"), require_spread_baseline=True)
    out, db, _ = tu.eval_pipe(tu.scenario_a_short(), bars, cfg=strict_cfg, spread_baseline=None)
    assert out.final_decision != "ENTER NOW"
    assert any("SPREAD_BASELINE_PENDING" in b for b in out.agent_summary["missing_required"])
    db.close()


# ----------------------------------------------------------------------------------------
# 6. Shadow mode (champion decides, zero Telegram), consolidated mode, legacy default
# ----------------------------------------------------------------------------------------

def test_legacy_mode_is_default_and_writes_zero_shadow_rows():
    out, db, _ = _eval_enter_now(_cfg("legacy"))
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    assert db.count_agent_policy_shadow() == 0
    assert out.evidence["agent_policy_mode"] == "legacy"
    assert out.evidence["agent_policy_shadow"] is None
    db.close()


def test_shadow_mode_records_row_with_zero_telegram_and_same_champion_decision():
    out_legacy, db_legacy, _ = _eval_enter_now(_cfg("legacy"))
    out_shadow, db_shadow, _ = _eval_enter_now(_cfg("shadow"))

    # champion decision identical
    assert out_legacy.final_decision == out_shadow.final_decision == "ENTER NOW", out_shadow.blocking_reasons
    assert out_shadow.should_enqueue_outbox == out_legacy.should_enqueue_outbox
    assert out_shadow.should_emit_live == out_legacy.should_emit_live is False
    assert out_shadow.telegram_text == out_legacy.telegram_text
    assert len(db_shadow.list_outbox()) == len(db_legacy.list_outbox())
    assert len(db_shadow.list_signals()) == len(db_legacy.list_signals())

    rows = db_shadow.list_agent_policy_shadow()
    assert len(rows) == 1
    row = rows[0]
    assert row["policy_mode"] == "shadow"
    assert row["policy_version"] == POLICY_VERSION
    assert row["legacy_decision"] == "ENTER NOW"
    assert row["proposed_decision"] == "ENTER NOW"
    assert row["decision_changed"] == 0
    assert row["telegram_sends"] == 0
    assert json.loads(row["hard_blocks_lost_json"]) == []
    assert json.loads(row["unexplained_json"]) == []
    assert json.loads(row["gate_differences_json"]) == []
    snap_json = json.loads(row["feature_snapshot_json"])
    assert snap_json["snapshot_id"]
    assert snap_json["atr"]["period"] == 14 and "M1" in snap_json["atr"] and "M5" in snap_json["atr"]
    for key in ("swings", "sweep", "displacement", "fvg", "mss", "spread", "liquidity_distances"):
        assert key in snap_json, key

    summary = db_shadow.agent_policy_shadow_summary()
    assert summary == {"evaluations": 1, "decision_changes": 0, "hard_blocks_lost": 0, "unexplained": 0,
                       "advisory_veto_removals": 0, "counterfactual_relaxations": 0, "telegram_sends": 0}
    # counterfactual diagnostics: identical to legacy here, emission permanently disabled
    assert row["counterfactual_decision"] == "ENTER NOW"
    assert row["counterfactual_would_relax"] == 0
    assert row["emission_allowed"] == 0
    assert json.loads(row["would_remove_vetoes_json"]) == []
    assert db_legacy.count_agent_policy_shadow() == 0
    # evidence block is read-only diagnostics and reports zero sends
    ev = out_shadow.evidence["agent_policy_shadow"]
    assert ev["telegram_sends"] == 0 and ev["proposed_decision"] == "ENTER NOW"
    db_legacy.close()
    db_shadow.close()


def test_shadow_mode_wait_case_has_zero_sends_and_zero_unexplained():
    bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    out, db, _ = tu.eval_pipe(tu.scenario_a_short(), bars, cfg=_cfg("shadow"))
    out_l, db_l, _ = tu.eval_pipe(tu.scenario_a_short(), bars, cfg=_cfg("legacy"))
    assert out.final_decision == "WAIT" and out_l.final_decision == "WAIT"
    # shadow adds ZERO outbox items / ZERO signals on top of the champion (they are identical)
    assert len(db.list_outbox()) == len(db_l.list_outbox())
    assert db.list_signals() == [] and db_l.list_signals() == []
    db_l.close()
    rows = db.list_agent_policy_shadow()
    assert len(rows) == 1
    row = rows[0]
    assert row["legacy_decision"] == "WAIT" and row["proposed_decision"] == "WAIT"
    assert row["decision_changed"] == 0
    assert row["telegram_sends"] == 0
    assert json.loads(row["unexplained_json"]) == []
    assert db.agent_policy_shadow_summary()["telegram_sends"] == 0
    db.close()


def test_shadow_mode_blocked_case_records_retained_hard_blocks():
    bars = tu.synth_btc_short_bars(stage="FULL")
    out, db, _ = tu.eval_pipe(tu.scenario_a_short(), bars,
                              news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}],
                              cfg=_cfg("shadow"))
    assert out.final_decision != "ENTER NOW"
    rows = db.list_agent_policy_shadow()
    assert len(rows) == 1
    row = rows[0]
    assert row["legacy_decision"] == out.final_decision
    assert row["proposed_decision"] == "WAIT"
    assert json.loads(row["hard_blocks_lost_json"]) == []
    assert json.loads(row["unexplained_json"]) == []
    classified = json.loads(row["blocks_classified_json"])
    assert any(c["block"].startswith("HIGH_IMPACT_NEWS") and c["classification"] == "RETAINED_HARD"
               and c["canonical_gate"] == "U06_HARD_SAFETY_BLOCKS" for c in classified)
    db.close()


def test_consolidated_mode_is_never_more_permissive_than_legacy():
    # unit: consolidated guard can only keep or tighten the champion decision
    assert consolidated_decision_or_fail_closed(
        "ENTER NOW", {"unexplained_differences": [], "proposed_decision": "ENTER NOW"}) == "ENTER NOW"
    assert consolidated_decision_or_fail_closed(
        "ENTER NOW", {"unexplained_differences": ["X"], "proposed_decision": "ENTER NOW"}) == "WAIT"
    assert consolidated_decision_or_fail_closed(
        "ENTER NOW", {"unexplained_differences": [], "proposed_decision": "WAIT"}) == "WAIT"
    # a WAIT can never be promoted to ENTER NOW by the proposed policy
    assert consolidated_decision_or_fail_closed(
        "WAIT", {"unexplained_differences": [], "proposed_decision": "ENTER NOW"}) == "WAIT"
    assert consolidated_decision_or_fail_closed(
        "WAIT", {"unexplained_differences": ["X"], "proposed_decision": "WAIT"}) == "WAIT"

    bars = tu.synth_btc_short_bars(stage="FULL")
    out_legacy, db_l, _ = _eval_enter_now(_cfg("legacy"))
    out_cons, db_c, _ = _eval_enter_now(_cfg("consolidated"))
    assert out_legacy.final_decision == "ENTER NOW"
    assert out_cons.final_decision == out_legacy.final_decision, out_cons.blocking_reasons
    rows = db_c.list_agent_policy_shadow()
    assert len(rows) == 1 and rows[0]["policy_mode"] == "consolidated" and rows[0]["telegram_sends"] == 0
    assert json.loads(rows[0]["unexplained_json"]) == []

    # consolidated on a blocked case keeps the block
    out_news, db_c2, _ = tu.eval_pipe(tu.scenario_a_short(), bars,
                                      news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}],
                                      cfg=_cfg("consolidated"))
    assert out_news.final_decision != "ENTER NOW"
    db_l.close(); db_c.close(); db_c2.close()


# ----------------------------------------------------------------------------------------
# 7. Rollback flag: env parsing + state/log preservation + no duplicate signals
# ----------------------------------------------------------------------------------------

def test_rollback_flag_env_parsing_defaults_to_legacy(monkeypatch):
    monkeypatch.delenv("ZF_V6_AGENT_POLICY", raising=False)
    assert load_config().agent_policy == "legacy"
    for raw, expected in (("legacy", "legacy"), ("shadow", "shadow"), ("consolidated", "consolidated"),
                          (" SHADOW ", "shadow"), ("Consolidated", "consolidated"),
                          ("", "legacy"), ("bogus", "legacy"), ("on", "legacy")):
        monkeypatch.setenv("ZF_V6_AGENT_POLICY", raw)
        assert load_config().agent_policy == expected, raw
    assert resolve_policy_mode(None) == "legacy"
    assert resolve_policy_mode("unknown-mode") == "legacy"
    assert ZFConfig().agent_policy == "legacy"


def test_rollback_flag_restores_legacy_without_losing_state_or_duplicate_signals(tmp_path):
    db_path = tmp_path / "rollback.db"
    contract, bars, bid, ask = _enter_now_setup()
    now_ms = T0 + 15 * MIN

    # 1) shadow run writes champion signal/outbox + one shadow row
    db = ZFDatabase(str(db_path))
    out_shadow = _run(_cfg("shadow"), db, contract, bars, now_ms=now_ms)
    assert out_shadow.final_decision == "ENTER NOW"
    outbox_after_shadow = len(db.list_outbox())
    signals_after_shadow = len(db.list_signals())
    assert outbox_after_shadow >= 1
    assert db.count_agent_policy_shadow() == 1
    db.close()

    # 2) rollback: same DB reopened in legacy mode -> state + shadow logs preserved
    db2 = ZFDatabase(str(db_path))
    assert db2.count_agent_policy_shadow() == 1
    assert len(db2.list_outbox()) == outbox_after_shadow
    assert len(db2.list_signals()) == signals_after_shadow
    # re-evaluating after restart/rollback never regenerates duplicate signals or outbox items
    pipe = UnifiedV6Pipeline(db2, _cfg("legacy"))
    tick = Tick.from_raw(contract["identity"]["symbol"], bid, ask, now_ms, now_ms, 1)
    out_legacy = pipe.evaluate(contract["identity"]["setup_id"], contract["identity"]["setup_version"],
                               tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now_ms,
                               news_events=[], spread_baseline=10.0, persist=True)
    assert out_legacy.final_decision in ("ENTER NOW", "WAIT")
    assert len(db2.list_outbox()) == outbox_after_shadow
    assert len(db2.list_signals()) == signals_after_shadow
    assert db2.count_agent_policy_shadow() == 1  # legacy mode writes no new shadow rows
    if "agent_policy_mode" in out_legacy.evidence:
        assert out_legacy.evidence["agent_policy_mode"] == "legacy"
        assert out_legacy.evidence.get("agent_policy_shadow") is None
    else:
        # the dedup guard short-circuits the re-evaluation: no second alert can ever be sent
        assert out_legacy.trace_event["decision"] == "DEDUPLICATED_ALREADY_ALERTED"
    # shadow evidence rows stay readable after rollback
    rows = db2.list_agent_policy_shadow(setup_id=contract["identity"]["setup_id"])
    assert len(rows) == 1 and rows[0]["policy_mode"] == "shadow"
    db2.close()

    # 3) re-entering shadow mode upserts the same shadow_id (no duplicate rows)
    db3 = ZFDatabase(str(db_path))
    out_shadow2 = _run(_cfg("shadow"), db3, contract, bars, now_ms=now_ms)
    assert out_shadow2.final_decision in ("ENTER NOW", "WAIT")
    assert db3.count_agent_policy_shadow() == 1
    db3.close()


# ----------------------------------------------------------------------------------------
# 8. Migration 006 + shadow table isolation / constraints
# ----------------------------------------------------------------------------------------

def test_migration_006_shadow_table_isolated_and_constrained(tmp_path):
    db = ZFDatabase(str(tmp_path / "m006.db"))
    assert db.migrate() == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    assert db.schema_version() == 12
    assert db.migrate() == []  # idempotent
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(zf_agent_policy_shadow)").fetchall()}
    for col in ("shadow_id", "setup_id", "setup_version", "legacy_decision", "proposed_decision",
                "decision_changed", "gate_differences_json", "reasons_json", "blocks_classified_json",
                "hard_blocks_lost_json", "unexplained_json", "advisory_veto_removals_json",
                "counterfactual_decision", "counterfactual_would_relax", "would_remove_vetoes_json",
                "emission_allowed", "feature_snapshot_json", "telegram_sends", "created_at_ms"):
        assert col in cols, col

    # telegram_sends = 0 is enforced at the storage level (shadow policy can NEVER send)
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            "INSERT INTO zf_agent_policy_shadow (shadow_id, setup_id, setup_version, policy_version, "
            "registry_version, rollback_flag, telegram_sends, created_at_ms) "
            "VALUES ('bad', 'S', 1, 'v', 'r', 'ZF_V6_AGENT_POLICY', 1, 1)"
        )
    # invalid policy_mode rejected
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            "INSERT INTO zf_agent_policy_shadow (shadow_id, setup_id, setup_version, policy_mode, "
            "policy_version, registry_version, rollback_flag, created_at_ms) "
            "VALUES ('bad2', 'S', 1, 'legacy', 'v', 'r', 'ZF_V6_AGENT_POLICY', 1)"
        )
    # counterfactual emission is structurally forbidden at the storage layer too (extra guard,
    # NOT the primary proof — the primary proof is the evaluator never returning an emission)
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            "INSERT INTO zf_agent_policy_shadow (shadow_id, setup_id, setup_version, "
            "policy_version, registry_version, rollback_flag, emission_allowed, created_at_ms) "
            "VALUES ('bad3', 'S', 1, 'v', 'r', 'ZF_V6_AGENT_POLICY', 1, 1)"
        )

    # record_policy_shadow writes ONLY the shadow table (outbox/signals untouched)
    contract = tu.scenario_a_short()
    shared = _shared()
    res = _agent_res(safety_blocks=["FEED_UNRELIABLE: stale"], reconciled={"momentum": {
        "effective_status": "FAIL", "blocking_effect": "ADVISORY_ONLY"}})
    shadow = record_policy_shadow(db, contract=contract, shared=shared, agent_res=res,
                                  decision="WAIT", engine_status="WATCHING", now_ms=T0, policy_mode="shadow")
    assert shadow["proposed_decision"] == "WAIT" and shadow["telegram_sends"] == 0
    assert db.count_agent_policy_shadow() == 1
    assert db.list_outbox() == [] and db.list_signals() == []
    row = db.list_agent_policy_shadow(symbol="BTCUSD", setup_id=contract["identity"]["setup_id"])[0]
    assert row["telegram_sends"] == 0
    assert json.loads(row["hard_blocks_lost_json"]) == []
    assert json.loads(row["unexplained_json"]) == []
    assert json.loads(row["blocks_classified_json"])[0]["canonical_gate"] == "U05_FEED_AND_DATA_HEALTH"
    # upsert same shadow_id keeps one row
    record_policy_shadow(db, contract=contract, shared=shared, agent_res=res,
                         decision="WAIT", engine_status="WATCHING", now_ms=T0 + 1, policy_mode="shadow")
    assert db.count_agent_policy_shadow() == 1
    summary = db.agent_policy_shadow_summary()
    assert summary["evaluations"] == 1 and summary["hard_blocks_lost"] == 0
    assert summary["unexplained"] == 0 and summary["telegram_sends"] == 0
    db.close()


# ----------------------------------------------------------------------------------------
# 9. Migration 006 justifies schema_version 5 -> 6 (fresh DB + in-place upgrade, additive only)
# ----------------------------------------------------------------------------------------

def _migrations_upto(tmp_path, upto: int) -> Path:
    import shutil
    src = REPO / "zf_v6" / "migrations"
    dst = tmp_path / f"migrations_{upto}"
    dst.mkdir()
    for p in sorted(src.glob("*.sql")):
        if int(p.name.split("_", 1)[0]) <= upto:
            shutil.copy(p, dst / p.name)
    return dst


def test_schema_v5_to_v6_upgrade_is_additive_and_non_destructive(tmp_path, monkeypatch):
    import zf_v6.db as dbmod
    from zf_v6.db import _split_sql

    real_dir = REPO / "zf_v6" / "migrations"

    # --- migration 006 itself is strictly additive (CREATE TABLE IF NOT EXISTS / CREATE INDEX) ---
    sql_006 = (real_dir / "006_agent_policy_shadow.sql").read_text(encoding="utf-8")
    stmts_006 = _split_sql(sql_006)
    assert stmts_006
    for stmt in stmts_006:
        upper = stmt.upper()
        assert upper.startswith("CREATE TABLE IF NOT EXISTS ZF_AGENT_POLICY_SHADOW") or \
            upper.startswith("CREATE INDEX IF NOT EXISTS"), stmt
    for destructive in ("DROP ", "DELETE ", "ALTER ", "UPDATE ", "RENAME ", "TRUNCATE "):
        assert destructive not in sql_006.upper(), destructive

    # --- build a v5 database the way production would have it (migrations 1..5 applied) ---
    path = tmp_path / "upgrade.db"
    monkeypatch.setattr(dbmod, "MIGRATIONS_DIR", _migrations_upto(tmp_path, 5))
    db = ZFDatabase(str(path))
    assert db.migrate() == [1, 2, 3, 4, 5]
    assert db.schema_version() == 5
    # pre-existing user data that MUST survive the upgrade untouched
    db.conn.execute("CREATE TABLE upgrade_probe_v5 (k TEXT PRIMARY KEY, v TEXT)")
    db.conn.execute("INSERT INTO upgrade_probe_v5 (k, v) VALUES ('alpha', 'kept')")
    db.conn.execute("INSERT INTO upgrade_probe_v5 (k, v) VALUES ('beta', 'also kept')")
    tables_v5 = {r["name"] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'").fetchall()}
    schema_v5 = {r["name"]: r["sql"] for r in db.conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'").fetchall()}
    indexes_v5 = {r["name"] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    probe_before = [dict(r) for r in db.conn.execute("SELECT * FROM upgrade_probe_v5").fetchall()]
    assert "zf_agent_policy_shadow" not in tables_v5
    assert len(tables_v5) >= 10  # a real v5 schema was built, not an empty database

    # --- upgrade v5 -> v6 in place; cap this historical test at migration 006 ---
    monkeypatch.setattr(dbmod, "MIGRATIONS_DIR", _migrations_upto(tmp_path, 6))
    assert db.migrate() == [6]
    assert db.schema_version() == 6
    assert db.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    tables_v6 = {r["name"] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'").fetchall()}
    schema_v6 = {r["name"]: r["sql"] for r in db.conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'").fetchall()}
    indexes_v6 = {r["name"] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    # ONLY one new table added; every v5 table definition and index is byte-identical
    assert tables_v6 - tables_v5 == {"zf_agent_policy_shadow"}
    assert tables_v5 <= tables_v6
    for name in tables_v5:
        assert schema_v6[name] == schema_v5[name], name
    assert indexes_v5 <= indexes_v6
    assert {"idx_agent_policy_shadow_setup", "idx_agent_policy_shadow_created"} <= indexes_v6
    # pre-existing rows untouched
    assert [dict(r) for r in db.conn.execute("SELECT * FROM upgrade_probe_v5").fetchall()] == probe_before

    # idempotence: already-applied versions are skipped, nothing re-runs
    assert db.migrate() == []
    assert db.schema_version() == 6

    # the upgraded database accepts shadow rows like a fresh one
    record_policy_shadow(db, contract=tu.scenario_a_short(), shared=_shared(),
                         agent_res=_agent_res(), decision="WAIT", engine_status="WATCHING",
                         now_ms=T0, policy_mode="shadow")
    assert db.count_agent_policy_shadow() == 1
    assert db.list_outbox() == [] and db.list_signals() == []
    db.close()

    # restart on the upgraded file: still v6, no pending migration
    db_re = ZFDatabase(str(path))
    assert db_re.schema_version() == 6
    assert db_re.migrate() == []
    assert [dict(r) for r in db_re.conn.execute("SELECT * FROM upgrade_probe_v5").fetchall()] == probe_before
    db_re.close()

    # fresh DB gets the exact same schema version + identical shadow table definition
    fresh_path = tmp_path / "fresh.db"
    db_f = ZFDatabase(str(fresh_path))
    assert db_f.migrate() == [1, 2, 3, 4, 5, 6]
    assert db_f.schema_version() == 6
    sql_upgraded = db.conn.execute(
        "SELECT sql FROM sqlite_master WHERE name='zf_agent_policy_shadow'").fetchone()[0] if False else None
    fresh_sql = db_f.conn.execute(
        "SELECT sql FROM sqlite_master WHERE name='zf_agent_policy_shadow'").fetchone()[0]
    assert "counterfactual_decision" in fresh_sql and "emission_allowed" in fresh_sql
    # fresh and upgraded databases end up with the exact same shadow table definition
    assert fresh_sql == schema_v6["zf_agent_policy_shadow"]
    assert db_f.migrate() == []
    db_f.close()


# ----------------------------------------------------------------------------------------
# 10. Decision parity (legacy == baseline) and safety invariants across ALL policy modes
# ----------------------------------------------------------------------------------------

def _eval_custom(cfg: ZFConfig, contract: dict, bars: dict, *, bid: str = ENTER_BID, ask: str = ENTER_ASK,
                 now_ms: int = T0 + 15 * MIN, tick_ts: int | None = None, connected: bool = True,
                 news_events=None, spread_baseline=10.0, queue_fault: str | None = None,
                 reconnect_uncertain: bool = False):
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    ts = tick_ts if tick_ts is not None else now_ms
    tick = Tick.from_raw(contract["identity"]["symbol"], bid, ask, ts, now_ms, 1)
    out = pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=connected, now_ms=now_ms,
        news_events=news_events, spread_baseline=spread_baseline, queue_fault=queue_fault,
        reconnect_uncertain=reconnect_uncertain, persist=True,
    )
    return out, db


def test_legacy_default_decision_parity_with_baseline():
    """The default mode (agent_policy='legacy', ZFConfig default too) is decision-identical to the
    pre-consolidation baseline config (no agent_policy kwarg at all)."""
    assert ZFConfig().agent_policy == "legacy"
    cases = [
        ("enter_now", dict(contract=_enter_now_setup()[0], bars=_enter_now_setup()[1],
                           bid=ENTER_BID, ask=ENTER_ASK)),
        ("touch_only", dict(contract=tu.scenario_a_short(), bars=tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                            bid="46990.00", ask="47000.00")),
        ("news_block", dict(contract=_enter_now_setup()[0], bars=_enter_now_setup()[1],
                            bid=ENTER_BID, ask=ENTER_ASK,
                            news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}])),
        ("disconnected", dict(contract=_enter_now_setup()[0], bars=_enter_now_setup()[1],
                              bid=ENTER_BID, ask=ENTER_ASK, connected=False)),
    ]
    for name, kw in cases:
        base_cfg = dataclasses.replace(tu.PAPER_CFG, agent_policy="legacy")
        plain_cfg = dataclasses.replace(tu.PAPER_CFG)
        out_a, db_a = _eval_custom(base_cfg, **kw)
        out_b, db_b = _eval_custom(plain_cfg, **kw)
        assert out_a.final_decision == out_b.final_decision, name
        assert out_a.engine_status == out_b.engine_status, name
        assert out_a.blocking_reasons == out_b.blocking_reasons, name
        assert out_a.zero_float_status == out_b.zero_float_status, name
        assert out_a.should_emit_live is False and out_b.should_emit_live is False, name
        assert {k: v["status"] for k, v in out_a.gate_matrix.items()} == \
               {k: v["status"] for k, v in out_b.gate_matrix.items()}, name
        assert out_a.trace_event == out_b.trace_event, name
        assert db_a.count_agent_policy_shadow() == 0 and db_b.count_agent_policy_shadow() == 0
        db_a.close(); db_b.close()


def test_core_safety_invariants_never_lost_in_any_policy_mode():
    contract_en, bars_en, bid, ask = _enter_now_setup()
    full_bars = tu.synth_btc_short_bars(stage="FULL")

    def blocked_case(name, mode, cfg_extra=None):
        cfg = dataclasses.replace(_cfg(mode), **(cfg_extra or {}))
        # news calendar present + empty everywhere except the dedicated missing-calendar case
        ev = None if name == "news_calendar_unavailable" else []
        if name == "disconnected":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask, connected=False, news_events=ev)
        if name == "stale_feed":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask, tick_ts=T0 - 60_000, news_events=ev)
        if name == "news_high_impact":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask,
                                news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}])
        if name == "news_calendar_unavailable":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask, news_events=None)
        if name == "abnormal_spread":
            return _eval_custom(cfg, contract_en, bars_en, bid="46900.00", ask="47300.00", news_events=ev)
        if name == "spread_baseline_missing":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask, spread_baseline=None, news_events=ev)
        if name == "queue_overflow":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask, queue_fault="QUEUE_OVERFLOW", news_events=ev)
        if name == "reconnect_uncertain":
            return _eval_custom(cfg, contract_en, bars_en, bid=bid, ask=ask, reconnect_uncertain=True, news_events=ev)
        if name == "risk_rr_fail":
            return _eval_custom(cfg, tu.scenario_a_short(), full_bars, bid="46990.00", ask="47000.00", news_events=ev)
        if name == "invalidated_m5":
            return _eval_custom(cfg, tu.scenario_a_short(), tu.synth_btc_short_bars(m5_real_inv=True),
                                bid="46990.00", ask="47000.00", news_events=ev)
        if name == "no_confirmation_touch_only":
            return _eval_custom(cfg, tu.scenario_a_short(), tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                                bid="46990.00", ask="47000.00", news_events=ev)
        raise AssertionError(name)

    names = ["disconnected", "stale_feed", "news_high_impact", "news_calendar_unavailable",
             "abnormal_spread", "spread_baseline_missing", "queue_overflow", "reconnect_uncertain",
             "risk_rr_fail", "invalidated_m5", "no_confirmation_touch_only"]
    for mode in ("legacy", "shadow", "consolidated"):
        for name in names:
            extra = {"require_spread_baseline": True} if name == "spread_baseline_missing" else None
            out, db = blocked_case(name, mode, extra)
            assert out.final_decision != "ENTER NOW", (mode, name)
            assert out.should_emit_live is False, (mode, name)
            if name == "invalidated_m5":
                assert out.final_decision == "INVALIDATED", mode
            if name == "risk_rr_fail":
                assert out.gate_matrix["U21_SL_AND_LIVE_RR"]["status"] == "FAIL", mode
            if name == "stale_feed" or name == "disconnected":
                assert out.gate_matrix["U05_FEED_AND_DATA_HEALTH"]["status"] == "FAIL", (mode, name)
            if name == "news_high_impact":
                assert any("HIGH_IMPACT_NEWS" in b for b in out.agent_summary["safety_blocks"]), mode
            if mode == "shadow":
                rows = db.list_agent_policy_shadow()
                assert len(rows) == 1, (mode, name)
                row = rows[0]
                assert row["telegram_sends"] == 0 and row["emission_allowed"] == 0, (mode, name)
                assert json.loads(row["hard_blocks_lost_json"]) == [], (mode, name)
                assert json.loads(row["unexplained_json"]) == [], (mode, name)
                assert row["proposed_decision"] != "ENTER NOW", (mode, name)
            if mode == "consolidated":
                rows = db.list_agent_policy_shadow()
                assert len(rows) == 1 and json.loads(rows[0]["unexplained_json"]) == [], (mode, name)
            db.close()

    # baseline ENTER NOW fixture: all three modes still authorize exactly the same decision
    for mode in ("legacy", "shadow", "consolidated"):
        out, db = _eval_custom(_cfg(mode), contract_en, bars_en, bid=bid, ask=ask, news_events=[])
        assert out.final_decision == "ENTER NOW", (mode, out.blocking_reasons)
        assert out.should_emit_live is False  # paper mode: never live-emitted
        if mode != "legacy":
            row = db.list_agent_policy_shadow()[0]
            assert row["legacy_decision"] == "ENTER NOW" and row["proposed_decision"] == "ENTER NOW"
            assert row["decision_changed"] == 0 and row["telegram_sends"] == 0
            assert json.loads(row["hard_blocks_lost_json"]) == []
            assert json.loads(row["unexplained_json"]) == []
        db.close()


# ----------------------------------------------------------------------------------------
# 11. Shadow counterfactual (hypothetical, may be more permissive) — emission DISABLED
# ----------------------------------------------------------------------------------------

def test_shadow_counterfactual_would_relax_advisory_veto_but_zero_emission():
    shared = _shared()
    res = _agent_res(
        safety_blocks=["CONSENSUS_VETO(consensus): weighted vote below threshold",
                       "ADVISORY_VETO(momentum): advisory score too low"],
        reconciled={"consensus": {"effective_status": "BLOCK", "blocking_effect": "HARD_BLOCK"},
                    "momentum": {"effective_status": "FAIL", "blocking_effect": "HARD_BLOCK"}},
    )
    shadow = evaluate_shadow(shared, res, "WAIT")
    # authorization view (proposed_decision) stays conservative: never more permissive
    assert shadow["proposed_decision"] == "WAIT"
    assert shadow["decision_changed"] is False
    assert shadow["unexplained_differences"] == []
    assert shadow["hard_blocks_that_would_be_lost"] == []
    # counterfactual view: hypothetical only, emission structurally disabled
    assert shadow["counterfactual_decision"] == "ENTER NOW"
    assert shadow["counterfactual_would_be_more_permissive"] is True
    assert shadow["counterfactual_emission"] == "DISABLED"
    assert shadow["emission_allowed"] is False
    assert shadow["telegram_sends"] == 0
    removed_owners = {v["owner"] for v in shadow["would_remove_vetoes"]}
    assert {"consensus", "momentum"} <= removed_owners
    # the cutover guard can NEVER promote WAIT -> ENTER NOW from a counterfactual
    assert consolidated_decision_or_fail_closed("WAIT", shadow) == "WAIT"

    # unknown, model-required and safety hard blocks are NOT relaxable
    for extra in ("FEED_UNRELIABLE: stale quote", "MODEL_REQUIRED_AGENT(ltf): missing LTF",
                  "QC_CRITICAL_ISSUES: schema defect", "BRAND_NEW_UNMAPPED_BLOCK"):
        res2 = _agent_res(safety_blocks=res["safety_blocks"] + [extra], reconciled=res["reconciled"])
        s2 = evaluate_shadow(shared, res2, "WAIT")
        assert s2["counterfactual_decision"] == "WAIT", extra
        assert s2["counterfactual_would_be_more_permissive"] is False, extra
        assert s2["would_remove_vetoes"], extra  # advisory vetoes still documented as removed
        assert s2["hard_blocks_that_would_be_lost"] == [], extra
        assert s2["emission_allowed"] is False and s2["telegram_sends"] == 0, extra

    # persistence: counterfactual row stored, zero outbox/signals, emission_allowed = 0
    db = ZFDatabase(":memory:")
    assert db.migrate() == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    record_policy_shadow(db, contract=tu.scenario_a_short(), shared=shared, agent_res=res,
                         decision="WAIT", engine_status="WATCHING", now_ms=T0, policy_mode="shadow")
    row = db.list_agent_policy_shadow()[0]
    assert row["legacy_decision"] == "WAIT" and row["proposed_decision"] == "WAIT"
    assert row["counterfactual_decision"] == "ENTER NOW" and row["counterfactual_would_relax"] == 1
    assert row["emission_allowed"] == 0 and row["telegram_sends"] == 0
    assert json.loads(row["would_remove_vetoes_json"])  # vetoes the proposed policy would remove
    assert db.list_outbox() == [] and db.list_signals() == []
    summary = db.agent_policy_shadow_summary()
    assert summary["counterfactual_relaxations"] == 1 and summary["telegram_sends"] == 0
    assert summary["hard_blocks_lost"] == 0 and summary["unexplained"] == 0
    db.close()

    # pipeline-level: a blocked legacy run in shadow mode records counterfactual but champion stays
    contract_en, bars_en, bid, ask = _enter_now_setup()
    out_s, db_s = _eval_custom(_cfg("shadow"), contract_en, bars_en, bid=bid, ask=ask,
                               news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}])
    out_l, db_l = _eval_custom(_cfg("legacy"), contract_en, bars_en, bid=bid, ask=ask,
                               news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}])
    assert out_s.final_decision == out_l.final_decision != "ENTER NOW"
    assert db_s.list_outbox() == db_l.list_outbox() and db_s.list_signals() == db_l.list_signals()
    row = db_s.list_agent_policy_shadow()[0]
    # hard news block is RETAINED: counterfactual cannot turn it into ENTER NOW
    assert row["counterfactual_decision"] != "ENTER NOW"
    assert row["emission_allowed"] == 0 and row["telegram_sends"] == 0
    db_s.close(); db_l.close()


# ----------------------------------------------------------------------------------------
# 12. Notifier / outbox / state isolation + deep immutability
# ----------------------------------------------------------------------------------------

def _assert_deep_immutable(obj, path="root"):
    if isinstance(obj, (MappingProxyType, dict)):
        assert isinstance(obj, MappingProxyType), f"{path}: plain dict in snapshot"
        for k, v in obj.items():
            _assert_deep_immutable(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        assert isinstance(obj, tuple), f"{path}: mutable list in snapshot"
        for i, v in enumerate(obj):
            _assert_deep_immutable(v, f"{path}[{i}]")
    else:
        assert obj is None or isinstance(obj, (str, int, float, bool)), f"{path}: unexpected {type(obj)}"


def test_shadow_and_consolidated_never_call_notifier_or_alter_champion_state(monkeypatch):
    import zf_v6.outbox as outbox_mod

    async def _forbidden(*a, **k):
        raise AssertionError("Telegram/outbox dispatch must never be called during policy evaluation")

    for name in ("dispatch_pending", "dispatch_registration_acks", "dispatch_lifecycle_notifications"):
        monkeypatch.setattr(outbox_mod.OutboxDispatcher, name, _forbidden)

    contract, bars, bid, ask = _enter_now_setup()
    results = {}
    for mode in ("legacy", "shadow", "consolidated"):
        out, db = _eval_custom(_cfg(mode), contract, bars, bid=bid, ask=ask, news_events=[])
        setup_row = db.get_setup(contract["identity"]["setup_id"], contract["identity"]["setup_version"])
        results[mode] = (out, db, setup_row)

    base_out, base_db, base_state = results["legacy"]
    assert base_out.final_decision == "ENTER NOW"
    for mode in ("shadow", "consolidated"):
        out, db, state = results[mode]
        assert out.final_decision == base_out.final_decision == "ENTER NOW", mode
        # All champion/authoritative state remains identical. Only the explicit shadow-write
        # bookkeeping is additional; it is not an input to gates, decisions or emission.
        champion_state = json.loads(state["state_json"])
        baseline_state = json.loads(base_state["state_json"])
        for key in ("agent_policy_shadow_sig", "agent_policy_shadow_ts_ms",
                    "agent_policy_shadow_writes"):
            champion_state.pop(key, None)
        assert champion_state == baseline_state, mode
        assert state["updated_at_ms"] == base_state["updated_at_ms"], mode
        # outbox / signals / post-signal rows identical to the champion baseline (no extra writes)
        assert db.list_outbox() == base_db.list_outbox(), mode
        assert db.list_signals() == base_db.list_signals(), mode
        assert db.list_post_signals() == base_db.list_post_signals(), mode
        # zero live emission in paper; the shadow table is the ONLY extra write
        assert out.should_emit_live is False, mode
        assert out.telegram_text == base_out.telegram_text, mode
        db.close()
    base_db.close()

    # the shadow policy writes ONLY to zf_agent_policy_shadow: compare only the extra rows
    out_s, db_s = _eval_custom(_cfg("shadow"), contract, bars, bid=bid, ask=ask, news_events=[])
    assert db_s.count_agent_policy_shadow() == 1
    assert db_s.agent_policy_shadow_summary()["telegram_sends"] == 0
    db_s.close()


def test_shared_feature_snapshot_is_deeply_immutable():
    wave = [(101, 99), (102, 98), (103, 97), (102, 98)]

    def _bars(tf):
        return [tu.mk_bar(tf, T0, i, 100, wave[i % 4][0], wave[i % 4][1], 100) for i in range(20)]

    bars = {"M1": _bars("M1"), "M5": _bars("M5"), "M15": _bars("M15")}
    shared = {"snapshot_id": "S-DEEP", "snapshot_ts_ms": T0, "bars_by_tf": bars,
              "risk": {"executable_price": "100.5", "spread": "0.1", "spread_ok": True}}
    snap = build_shared_feature_snapshot(shared)
    _assert_deep_immutable(snap)  # no plain dict / list anywhere, at any nesting depth
    last = snap["swings"]["M1"]["last"]
    assert last is not None and isinstance(last, MappingProxyType)
    with pytest.raises(TypeError):
        last["level"] = "0"  # type: ignore[index]
    with pytest.raises(TypeError):
        snap["swings"]["M1"]["last"] = None  # type: ignore[index]
    with pytest.raises(TypeError):
        snap["swings"]["M1"]["count"] = 99  # type: ignore[index]
    assert isinstance(snap["feature_keys"], tuple)
    assert isinstance(snap["swings"]["M1"], MappingProxyType)
    assert isinstance(snap["liquidity_distances"], MappingProxyType)

    # _freeze unit: nested dicts/lists become deeply frozen and detached from the source object
    src = {"a": [{"b": [1, {"c": "x"}]}], "d": {"e": (1, 2)}}
    frozen = agent_policy._freeze(src)
    _assert_deep_immutable(frozen)
    src["a"][0]["b"].append("mutated-after-freeze")
    assert "mutated-after-freeze" not in str(frozen["a"][0]["b"])
    with pytest.raises(TypeError):
        frozen["a"][0]["b"][1]["c"] = "y"  # type: ignore[index]
    with pytest.raises(TypeError):
        frozen["d"]["e"] = ()  # type: ignore[index]
    with pytest.raises(AttributeError):
        frozen["a"][0]["b"].append(9)  # tuple has no append
    # _thaw round-trips back to plain JSON-able containers
    assert json.loads(json.dumps(_thaw(frozen), sort_keys=True)) == \
        {"a": [{"b": [1, {"c": "x"}]}], "d": {"e": [1, 2]}}
