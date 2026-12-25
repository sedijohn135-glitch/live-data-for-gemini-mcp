"""Agent Policy Consolidation — static policy registry for all 32 agents + Supervisor (33 modules).

This module is the single machine-readable answer to:
"for each of the 33 logical agent names, what is its runtime role, its policy classification,
who consumes its output canonically, which tests cover it, and which flag rolls it back?"

Constitution (must never be relaxed by code or by an LLM):
  * Canonical deterministic code owns every HARD gate. Advisory agents have NO veto.
  * Weighted scoring and committee consensus stay OFF forever (WEIGHTED_SCORING_ENABLED = False).
    `advisory_score` is diagnostic only and can never block or delay ENTER NOW.
  * Soft-watch output may only RANK WATCH candidates; it can never promote grade B to A and
    can never create ENTER NOW.
  * Missing required dependency = BLOCK (fail closed).
  * Legacy confirmation/agents/* modules stay on disk for one release after the cutover flag;
    they are removed only after logs confirm they are no longer used as runtime voters.
  * One rollback flag restores the legacy agent policy: ZF_V6_AGENT_POLICY=legacy.

Classifications:
  HARD_CANONICAL : deterministic canonical gate/service; failure BLOCKS ENTER NOW.
  SOFT_WATCH     : ranking/informational during WATCH only; never vetoes, never promotes B -> A.
  MEASURE_ONLY   : narrative/measurement only; failure NEVER changes the baseline decision.
  MERGED         : output folded into shared features / canonical gates; no separate runtime voter.
  DISABLED       : registered name with runtime voting disabled; no effect on any decision.

The logical names are NOT assumed to be standalone decision-makers: `legacy_module` and
`bridge_key` map each name to the real file and the real key used by zf_v6/agent_bridge.py.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

HARD_CANONICAL = "HARD_CANONICAL"
SOFT_WATCH = "SOFT_WATCH"
MEASURE_ONLY = "MEASURE_ONLY"
MERGED = "MERGED"
DISABLED = "DISABLED"
VALID_CLASSIFICATIONS = frozenset({HARD_CANONICAL, SOFT_WATCH, MEASURE_ONLY, MERGED, DISABLED})

REGISTRY_VERSION = "agent_policy_registry.v1"
ROLLBACK_FLAG = "ZF_V6_AGENT_POLICY"
LEGACY_VALUE = "legacy"
SHADOW_VALUE = "shadow"
CONSOLIDATED_VALUE = "consolidated"
VALID_MODES = (LEGACY_VALUE, SHADOW_VALUE, CONSOLIDATED_VALUE)

# Weighted scoring / committee consensus are permanently OFF as decision inputs.
WEIGHTED_SCORING_ENABLED = False
CONSENSUS_CAN_VETO = False

TESTS_CORE = "test_agent_policy_consolidation.py"


@dataclass(frozen=True)
class AgentPolicy:
    name: str                      # logical name (as used in docs / confirmation/agents)
    bridge_key: str | None         # key in agent_res["reconciled"] when the bridge reconciles it
    legacy_module: str             # real file on disk (kept one release after cutover)
    classification: str            # HARD_CANONICAL | SOFT_WATCH | MEASURE_ONLY | MERGED | DISABLED
    runtime_role: str              # CANONICAL_GATE_SERVICE | SHARED_FEATURE | WATCH_RANKER | ...
    canonical_consumer: str        # canonical module / gate that consumes the output
    can_veto: bool                 # can this name's OWN output block ENTER NOW?
    veto_rule: str                 # exact rule under which a block is possible (or "none")
    failure_behavior: str          # BLOCK | IGNORED | RANK_ONLY | MERGED_INTO_CANONICAL
    narrative_classification: str  # classification of narrative/opinion output
    tests: tuple[str, ...] = (TESTS_CORE,)
    rollback_flag: str = ROLLBACK_FLAG
    notes: str = ""


def _p(*args, **kw) -> AgentPolicy:
    return AgentPolicy(*args, **kw)


# 33 logical names = 32 confirmation.agents.ALL + supervisor.
AGENT_POLICY_REGISTRY: tuple[AgentPolicy, ...] = (
    _p("intake", "intake", "confirmation/agents/intake.py", MERGED, "CONTRACT_INTAKE",
       "zf_v6/contract.py::parse_and_validate_contract -> U01_CONTRACT_AND_REGISTRY_VALID",
       True, "Canonical contract validation rejects mixed/flat/mismatched/deprecated contracts (fail closed).",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules", "test_unified_v6.py"),
       notes="Bridge replaces the agent report with canonical contract validation; raw report is audit-only."),
    _p("zone_touch", "zoneTouch", "confirmation/agents/zone_touch.py", MERGED, "SHARED_FEATURE",
       "shared_facts.zone_touched -> U18_PDA_AND_ZONE_VALID",
       True, "Canonical zone touch only; never kills a setup at the outer zone edge while invalidation_level is intact.",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules", "test_unified_v6.py")),
    _p("metrics", "metrics", "confirmation/agents/metrics.py", MERGED, "SHARED_FEATURE",
       "zf_v6/agent_policy.py::build_shared_feature_snapshot (ATR/swings/spread/liquidity distances)",
       False, "none (measurement only; folded into the shared feature snapshot)",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_shared_feature_snapshot_is_computed_once_and_immutable",)),
    _p("price_action", "priceAction", "confirmation/agents/price_action.py", MERGED, "SHARED_FEATURE",
       "shared features: collection.py displacement + fvg.py FVG/IFVG -> U13_COLLECTION_DISPLACEMENT_FVG",
       True, "Canonical displacement/FVG/rejection collection gate only.",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules", "test_unified_v6.py")),
    _p("structure", "marketStructure", "confirmation/agents/structure.py", MERGED, "SHARED_FEATURE",
       "shared features: structure.py swings/MSS -> collection.py structure_shift -> U14_COLLECTION_MSS",
       True, "Canonical non-repainting post-sweep MSS only (C03/C06/C14).",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules", "test_c06_protected_swing.py")),
    _p("liquidity", "liquidity", "confirmation/agents/liquidity.py", MERGED, "SHARED_FEATURE",
       "shared features: collection.py sweep + shadow delta + liquidity distances -> U11/U12",
       True, "Canonical sweep + shadow-delta gate only.",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules", "test_unified_v6.py")),
    _p("momentum", "momentum", "confirmation/agents/momentum.py", MEASURE_ONLY, "ADVISORY_CONTEXT",
       "diagnostics / model-required dependency via canonical gate U25_MOMENTUM_CONTEXT only",
       False, "none as an opinion; only a contract-declared required dependency blocks (missing required dependency = BLOCK).",
       "IGNORED", MEASURE_ONLY, (f"{TESTS_CORE}::test_measure_only_failure_never_changes_baseline_decision",)),
    _p("risk", "riskReward", "confirmation/agents/risk.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "zf_v6/risk.py::evaluate_risk_and_rr -> U21_SL_AND_LIVE_RR",
       True, "Canonical Decimal SL/TP/live RR/spread-buffer gate (BUY ASK / SELL BID).",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_unified_v6.py")),
    _p("invalidation", "invalidation", "confirmation/agents/invalidation.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "shared_facts.evaluate_invalidation_v2 -> U07_PERMANENT_INVALIDATION",
       True, "Explicit invalidation_level M5/M15 body-close only; same-timestamp race loses.",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_unified_v6.py")),
    _p("session", "session", "confirmation/agents/session.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "zf_v6/session.py::session_state -> U08_SESSION_KILL_ZONE",
       True, "DST-aware NY Kill Zone / lunch / weekend gate.",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_unified_v6.py")),
    _p("news", "news", "confirmation/agents/news.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "shared_facts news window -> U06_HARD_SAFETY_BLOCKS",
       True, "High-impact USD news +/-30m veto; missing/stale calendar is UNAVAILABLE (never PASS).",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_unified_v6.py")),
    _p("spread", "spread", "confirmation/agents/spread.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "zf_v6/risk.py spread check -> U06_HARD_SAFETY_BLOCKS",
       True, "Static max_spread + relative >=4x median anomaly; missing baseline is BASELINE_PENDING (never NORMAL).",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_unified_v6.py")),
    _p("feed", "feed", "confirmation/agents/feed.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "zf_v6/market_feed.py::check_data_health -> U04/U05_FEED_AND_DATA_HEALTH",
       True, "Freshness, gaps, clock skew, queue overflow, reconnect uncertainty, stale/crossed quotes.",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_unified_v6.py")),
    _p("patterns", "patterns", "confirmation/agents/patterns.py", MEASURE_ONLY, "ADVISORY_CONTEXT",
       "diagnostics only; no gate consumer",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_measure_only_failure_never_changes_baseline_decision",)),
    _p("htf", "htf", "confirmation/agents/htf.py", HARD_CANONICAL, "CANONICAL_GATE_SERVICE",
       "shared_facts.compute_live_htf_context -> U28_HTF_LIVE_CONTEXT + U09_ILOS_THESIS_AND_OBJECTIVE",
       True, "Live D1/H4/H1 structure from broker cache; missing HTF is UNAVAILABLE and never ALIGNED.",
       "BLOCK", HARD_CANONICAL, (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_htf_fact_tristate.py")),
    _p("ltf", "ltf", "confirmation/agents/ltf.py", MERGED, "SHARED_FEATURE",
       "shared features (M1/M5 alignment) + U24_MODEL_LTF_CONTEXT (model-required only)",
       False, "Only through a contract-declared model-required dependency (missing required dependency = BLOCK).",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_missing_required_dependency_blocks",)),
    _p("volatility", "volatility", "confirmation/agents/volatility.py", MEASURE_ONLY, "ADVISORY_CONTEXT",
       "diagnostics only; no gate consumer",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_measure_only_failure_never_changes_baseline_decision",)),
    _p("intermarket", "intermarket", "confirmation/agents/intermarket.py", MEASURE_ONLY, "ADVISORY_CONTEXT",
       "diagnostics only; no gate consumer",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_measure_only_failure_never_changes_baseline_decision",)),
    _p("manipulation", "manipulation", "confirmation/agents/manipulation.py", MEASURE_ONLY, "NARRATIVE_ONLY",
       "canonical deterministic trap only: shared_facts ifvg.type4_trap_detected + trap.py -> U17_MANIPULATION_TRAPS",
       False, "Narrative has NO veto; veto only from the canonical deterministic confirmed opposing trap.",
       "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_manipulation_veto_only_from_deterministic_confirmed_trap",)),
    _p("false_confirm", "falseConfirm", "confirmation/agents/false_confirm.py", MERGED, "CANONICAL_CONTRADICTION",
       "canonical contradiction gates: U13 displacement/sequence, U14 MSS order, U16 level inversion, "
       "U21 SL/TP levels, U23 direction/TF/price + U19 deterministic price-action proof",
       True, "HARD only for deterministic direction/TF/levels/sequence contradictions (PUSH_ERASED / "
             "OPPOSITE_ENGULFING / non-retracement BACK_INTO_ZONE); narrative disobedience is MEASURE_ONLY.",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_false_confirm_hard_contradiction_retained_narrative_ignored", "test_phase6_production_readiness.py")),
    _p("historian", "historian", "confirmation/agents/historian.py", MEASURE_ONLY, "ADVISORY_CONTEXT",
       "diagnostics only; no gate consumer",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_measure_only_failure_never_changes_baseline_decision",)),
    _p("institution", "institution", "confirmation/agents/institution.py", DISABLED, "DISABLED_RUNTIME_VOTER",
       "none (runtime voting disabled; legacy module kept on disk until logs confirm unused)",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_disabled_runtime_voters_have_no_effect",)),
    _p("magnets", "magnets", "confirmation/agents/magnets.py", MERGED, "SHARED_FEATURE",
       "shared features (liquidity distances / forward magnets) + U27_MAGNETS_HYBRID_CONTEXT (model-required only)",
       False, "Only through a contract-declared model-required dependency (missing required dependency = BLOCK).",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_missing_required_dependency_blocks",)),
    _p("quality", "qc", "confirmation/agents/quality.py", SOFT_WATCH, "WATCH_RANKER",
       "WATCH ranking only; deterministic schema/contradiction/agent-error safety stays hard via "
       "U20_QC_AND_SUPERVISOR_OK (canonical, separate from ranking)",
       False, "Opinion/ranking has NO veto and NEVER promotes grade B to A; "
              "only the canonical U20 deterministic issue check can block.",
       "RANK_ONLY", SOFT_WATCH,
       (f"{TESTS_CORE}::test_quality_watch_ranking_never_promotes_b_to_a",)),
    _p("consensus", "consensus", "confirmation/agents/consensus.py", DISABLED, "DISABLED_RUNTIME_VOTER",
       "none (diagnostic advisory_score only via non-hard U30_ADVISORY_CONSENSUS_SCORE); weighted scoring OFF forever",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_disabled_runtime_voters_have_no_effect",)),
    _p("final", "final", "confirmation/agents/final.py", MERGED, "ORCHESTRATOR",
       "zf_v6/unified_authority.py (U01..U33 single final authority) + inspector veto",
       True, "Only the deterministic Unified authority may emit ENTER NOW.",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules", "test_single_authority.py")),
    _p("inspector", "inspector", "confirmation/agents/inspector.py", HARD_CANONICAL, "OUTPUT_VALIDATOR",
       "zf_v6/unified_authority.py::unified_inspector -> U33_FINAL_INSPECTOR",
       True, "HARD only for schema/arithmetic/units/direction/SL-TP/timestamps defects.",
       "BLOCK", HARD_CANONICAL,
       (f"{TESTS_CORE}::test_inspector_hard_scope_is_reduced_only_to_deterministic_defects", "test_single_authority.py")),
    _p("reporter", "reporter", "confirmation/agents/reporter.py", MEASURE_ONLY, "OUTPUT_FORMATTER",
       "none (not a gate; formats the Telegram ticket only)",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules",)),
    _p("manager", "manager", "confirmation/agents/manager.py", MERGED, "ORCHESTRATOR_POST_SIGNAL",
       "zf_v6/post_signal.py (post-signal orchestrator; never a pre-entry gate)",
       False, "none pre-entry", "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules",)),
    _p("first30", "first30", "confirmation/agents/first30.py", MEASURE_ONLY, "POST_SIGNAL_MONITOR",
       "post-signal diagnostics only (first-30m alert on hypothetical/confirmed entries)",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_measure_only_failure_never_changes_baseline_decision",)),
    _p("hunter", "hunter", "confirmation/agents/hunter.py", MERGED, "POST_SIGNAL_DERIVED_SETUP",
       "shared features / post-SL derived candidate generator (ADVISORY_CANDIDATE; cannot auto-authorize)",
       False, "none (derived candidates can never auto-authorize a real entry)",
       "MERGED_INTO_CANONICAL", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules",)),
    _p("accountant", "accountant", "confirmation/agents/accountant.py", MEASURE_ONLY, "LEDGER",
       "zf_v6/post_signal.py ledger/outcomes/costs (SIGNAL_SENT / PAPER_POSITION / USER_CONFIRMED_ENTRY / "
       "ACTUAL_CONFIRMED_EXIT / HYPOTHETICAL_OUTCOME)",
       False, "none", "IGNORED", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_registry_covers_all_33_modules",)),
    _p("supervisor", "supervisor", "confirmation/agents/supervisor.py", HARD_CANONICAL, "WATCHDOG",
       "supervisor.stuck()/line() -> U20_QC_AND_SUPERVISOR_OK",
       True, "Errors (AGENT_ERROR / stuck / critical fault) = HARD fail-closed; opinions and spot-check "
             "narrative = MEASURE_ONLY.",
       "BLOCK", MEASURE_ONLY,
       (f"{TESTS_CORE}::test_hard_canonical_services_keep_veto", "test_storage_bounded_agent_reports.py")),
)

AGENT_POLICY_BY_NAME: dict[str, AgentPolicy] = {p.name: p for p in AGENT_POLICY_REGISTRY}

EXPECTED_AGENT_NAMES: tuple[str, ...] = (
    "intake", "zone_touch", "metrics", "price_action", "structure", "liquidity", "momentum",
    "risk", "invalidation", "session", "news", "spread", "feed", "patterns", "htf", "ltf",
    "volatility", "intermarket", "manipulation", "false_confirm", "historian", "institution",
    "magnets", "quality", "consensus", "final", "inspector", "reporter", "manager", "first30",
    "hunter", "accountant", "supervisor",
)


def get_agent_policy(name: str) -> AgentPolicy:
    try:
        return AGENT_POLICY_BY_NAME[name]
    except KeyError:
        raise KeyError(f"unknown agent policy name: {name!r}") from None


def by_class(classification: str) -> tuple[AgentPolicy, ...]:
    if classification not in VALID_CLASSIFICATIONS:
        raise ValueError(f"invalid classification: {classification!r}")
    return tuple(p for p in AGENT_POLICY_REGISTRY if p.classification == classification)


def validate_registry() -> list[str]:
    """Return a list of problems; empty list means the registry is internally consistent."""
    problems: list[str] = []
    names = [p.name for p in AGENT_POLICY_REGISTRY]
    if len(names) != 33:
        problems.append(f"expected 33 registry entries, found {len(names)}")
    if len(set(names)) != len(names):
        problems.append("duplicate names in registry")
    if set(names) != set(EXPECTED_AGENT_NAMES):
        problems.append(
            f"registry names mismatch: missing={sorted(set(EXPECTED_AGENT_NAMES) - set(names))} "
            f"extra={sorted(set(names) - set(EXPECTED_AGENT_NAMES))}"
        )
    for p in AGENT_POLICY_REGISTRY:
        if p.classification not in VALID_CLASSIFICATIONS:
            problems.append(f"{p.name}: invalid classification {p.classification!r}")
        if not p.runtime_role:
            problems.append(f"{p.name}: missing runtime_role")
        if not p.canonical_consumer:
            problems.append(f"{p.name}: missing canonical_consumer")
        if not p.tests:
            problems.append(f"{p.name}: no tests registered")
        if p.rollback_flag != ROLLBACK_FLAG:
            problems.append(f"{p.name}: rollback flag must be {ROLLBACK_FLAG}")
        if p.can_veto and p.classification in (SOFT_WATCH, MEASURE_ONLY, DISABLED):
            problems.append(f"{p.name}: {p.classification} cannot have veto")
        if p.classification == HARD_CANONICAL and not p.can_veto:
            problems.append(f"{p.name}: HARD_CANONICAL must be able to block")
        if not p.legacy_module.startswith("confirmation/agents/"):
            problems.append(f"{p.name}: legacy_module must map to confirmation/agents/*")
    if WEIGHTED_SCORING_ENABLED or CONSENSUS_CAN_VETO:
        problems.append("weighted scoring / consensus veto must stay OFF forever")
    return problems


def resolve_policy_mode(raw: str | None) -> str:
    """Normalize the single rollback/cutover flag. Unknown/empty values fail SAFE to legacy."""
    value = (raw or "").strip().lower()
    return value if value in VALID_MODES else LEGACY_VALUE


def export_policy_registry() -> dict:
    return {
        "registry_version": REGISTRY_VERSION,
        "rollback_flag": ROLLBACK_FLAG,
        "modes": list(VALID_MODES),
        "default_mode": LEGACY_VALUE,
        "weighted_scoring_enabled": WEIGHTED_SCORING_ENABLED,
        "consensus_can_veto": CONSENSUS_CAN_VETO,
        "count": len(AGENT_POLICY_REGISTRY),
        "agents": [
            {
                "name": p.name,
                "bridge_key": p.bridge_key,
                "legacy_module": p.legacy_module,
                "classification": p.classification,
                "runtime_role": p.runtime_role,
                "canonical_consumer": p.canonical_consumer,
                "can_veto": p.can_veto,
                "veto_rule": p.veto_rule,
                "failure_behavior": p.failure_behavior,
                "narrative_classification": p.narrative_classification,
                "tests": list(p.tests),
                "rollback_flag": p.rollback_flag,
                "notes": p.notes,
            }
            for p in AGENT_POLICY_REGISTRY
        ],
    }
