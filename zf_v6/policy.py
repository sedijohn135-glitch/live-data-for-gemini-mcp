"""Server-controlled, versioned Unified Policy, Agent Ownership Matrix & Gate Mapping.

Covers:
- ALL 32 registered agents in confirmation/agents/__init__.py:ALL
- Plus Supervisor (confirmation/agents/supervisor.py) = 33 modules total
- ALL 32 original confirmation/agents/final.py GATE_KEYS
- ALL 30 zf_v6/engine.py gates
- Additional runtime safety gates (liveAcceptance, inspector, outbox, chronology, manual boundary)

Gemini CANNOT override any server-controlled HARD_REQUIRED rule!
Daily loss cooldown is preserved as a separate server-configurable risk-policy decision.
"""
from dataclasses import dataclass

from . import POLICY_VERSION

# Allowed policy statuses
HARD_REQUIRED = "HARD_REQUIRED"
MODEL_REQUIRED = "MODEL_REQUIRED"
ADVISORY = "ADVISORY"
NOT_APPLICABLE = "NOT_APPLICABLE"
UNRESOLVED = "UNRESOLVED"

# Allowed gate migration statuses
RETAINED = "RETAINED"
MERGED = "MERGED"
MODEL_CONDITIONAL = "MODEL_CONDITIONAL"
REPLACED = "REPLACED"
REMOVED_WITH_JUSTIFICATION = "REMOVED_WITH_JUSTIFICATION"


@dataclass(frozen=True)
class AgentOwnership:
    index: int
    key: str
    module: str
    agent_name: str
    stage: str               # INTAKE | LINE | OVERSIGHT | OUTPUT | POST_SIGNAL | SUPERVISOR
    policy_status: str       # HARD_REQUIRED | MODEL_REQUIRED | ADVISORY | NOT_APPLICABLE | UNRESOLVED
    ownership: str           # SHARED_FACT_CONSUMER | SAFETY_GATE | LIVE_CONTEXT | ADVISORY_CONTEXT | OVERSIGHT | POST_SIGNAL | REPLACED_BY_UNIFIED_FINAL
    replaces_or_consumes: str
    missing_data_behavior: str
    can_block_enter_now: bool
    critical_safety_override: bool


# Complete 33-module inventory (32 in confirmation.agents.ALL + supervisor.py)
AGENT_OWNERSHIP_MATRIX: tuple[AgentOwnership, ...] = (
    AgentOwnership(1, "intake", "confirmation/agents/intake.py", "SetupIntakeAgent", "INTAKE",
                   HARD_REQUIRED, "SAFETY_GATE", "Consumes v6.1 contract validation (rejects mixed flat+JSON, mismatched real_zone vs pda, deprecated 6.0 IDs).",
                   "FAIL_CLOSED_REJECT", True, True),
    AgentOwnership(2, "zoneTouch", "confirmation/agents/zone_touch.py", "ZoneTouchAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes shared_facts zone touch + explicit invalidation_level (NEVER kills setup at outer zone edge while inside invalidation_level).",
                   "WAIT_MISSING_BARS", True, False),
    AgentOwnership(3, "metrics", "confirmation/agents/metrics.py", "MetricsAgent", "LINE",
                   ADVISORY, "SHARED_FACT_CONSUMER", "Consumes closed Bid candle cache for diagnostic stats only (no artificial min-candle delay).",
                   "ADVISORY_NO_DATA", False, False),
    AgentOwnership(4, "priceAction", "confirmation/agents/price_action.py", "PriceActionAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes canonical shared_facts displacement/FVG/IFVG/rejection (SELL comparison bug fixed + mirrored tests).",
                   "WAIT_MISSING_BARS", True, False),
    AgentOwnership(5, "marketStructure", "confirmation/agents/structure.py", "MarketStructureAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes canonical non-repainting structure/MSS/BOS/CISD from shared_facts (single definition; respects C03/C06/C14).",
                   "WAIT_MISSING_BARS", True, False),
    AgentOwnership(6, "liquidity", "confirmation/agents/liquidity.py", "LiquidityAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes canonical BSL/SSL sweep + Shadow Delta from shared_facts (SELL sweep bug fixed + mirrored tests).",
                   "WAIT_MISSING_BARS", True, False),
    AgentOwnership(7, "momentum", "confirmation/agents/momentum.py", "MomentumAgent", "LINE",
                   MODEL_REQUIRED, "SHARED_FACT_CONSUMER", "Directional/pullback check when model requires; NO 3-5 bar lag, NO 0.5R bonus, NO generic chop block for valid retracement.",
                   "MODEL_DEPENDENT_WAIT", False, False),
    AgentOwnership(8, "riskReward", "confirmation/agents/risk.py", "RiskRewardAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes exact Decimal BUY ASK / SELL BID SL, TP1-3, spread buffer, C01 dual-target RR from zf_v6/risk.py.",
                   "FAIL_CLOSED_NO_QUOTE", True, True),
    AgentOwnership(9, "invalidation", "confirmation/agents/invalidation.py", "InvalidationAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes canonical explicit invalidation_level M5/M15 body-close operator (C04); distinguishes zone degradation vs permanent invalidation.",
                   "WAIT_MISSING_BARS", True, True),
    AgentOwnership(10, "session", "confirmation/agents/session.py", "SessionTimingAgent", "LINE",
                   HARD_REQUIRED, "SHARED_FACT_CONSUMER", "Consumes DST-aware America/New_York Kill Zones, Silver Bullets, Macros, NY Lunch deadzone (C12).",
                   "FAIL_CLOSED_UNKNOWN_TIME", True, True),
    AgentOwnership(11, "news", "confirmation/agents/news.py", "NewsRiskAgent", "LINE",
                   HARD_REQUIRED, "SAFETY_GATE", "High-impact USD news window (±30m) protection; missing/stale calendar is explicit UNAVAILABLE (never PASS).",
                   "WAIT_NEWS_UNAVAILABLE", True, True),
    AgentOwnership(12, "spread", "confirmation/agents/spread.py", "SpreadRiskAgent", "LINE",
                   HARD_REQUIRED, "SAFETY_GATE", "Static max_spread + relative >=4x median anomaly check; missing baseline is BASELINE_PENDING (never proof spread is normal).",
                   "WAIT_BASELINE_PENDING_OR_POLICY", True, True),
    AgentOwnership(13, "feed", "confirmation/agents/feed.py", "FeedIntegrityAgent", "LINE",
                   HARD_REQUIRED, "SAFETY_GATE", "Consumes EventMarketCache + OrderedEventQueue health (freshness, gaps, out-of-order, clock skew, overflow, reconnect uncertainty).",
                   "FAIL_CLOSED_UNRELIABLE_FEED", True, True),
    AgentOwnership(14, "patterns", "confirmation/agents/patterns.py", "CandlestickPatternAgent", "LINE",
                   MODEL_REQUIRED, "ADVISORY_CONTEXT", "19 classic patterns are ADVISORY by default; STRONG_OPPOSITE_PATTERN retained as safety signal/context when model-relevant.",
                   "ADVISORY_NO_DATA", False, True),
    AgentOwnership(15, "htf", "confirmation/agents/htf.py", "HTFContextAgent", "LINE",
                   MODEL_REQUIRED, "LIVE_CONTEXT", "Live D1/H4/H1 structure, PDH/PDL, FVG/OB & obstacle R from broker cache (missing HTF != ALIGNED!).",
                   "WAIT_MISSING_HTF_WHEN_REQUIRED", False, True),
    AgentOwnership(16, "ltf", "confirmation/agents/ltf.py", "LTFAlignmentAgent", "LINE",
                   MODEL_REQUIRED, "SHARED_FACT_CONSUMER", "Model-relevant M1/M5 alignment without arbitrary extra closed M1 lag after confirmation.",
                   "ADVISORY_IF_NOT_REQUIRED", False, False),
    AgentOwnership(17, "volatility", "confirmation/agents/volatility.py", "VolatilityAgent", "LINE",
                   ADVISORY, "LIVE_CONTEXT", "ADR/compression/expansion context; extreme-volatility safety flag preserved.",
                   "ADVISORY_NO_DATA", False, True),
    AgentOwnership(18, "intermarket", "confirmation/agents/intermarket.py", "IntermarketSMTAgent", "LINE",
                   MODEL_REQUIRED, "ADVISORY_CONTEXT", "SMT twin divergence ADVISORY unless explicitly required by model/contract; never blocks when twin feed unused.",
                   "ADVISORY_NO_DATA", False, False),
    AgentOwnership(19, "manipulation", "confirmation/agents/manipulation.py", "ManipulationAgent", "LINE",
                   HARD_REQUIRED, "SAFETY_GATE", "Critical stop-run/Type 4/Type 6 manipulation proof merged with zf_v6/trap.py observable proxy checks.",
                   "WAIT_MISSING_BARS", True, True),
    AgentOwnership(20, "falseConfirm", "confirmation/agents/false_confirm.py", "FalseConfirmationAgent", "LINE",
                   HARD_REQUIRED, "SAFETY_GATE", "Devil's advocate major false-confirmation proof (erased push, opposite engulfing, close back inside) except valid model retracements.",
                   "ADVISORY_IF_NO_PROOF", True, True),
    AgentOwnership(21, "historian", "confirmation/agents/historian.py", "HistorianAgent", "LINE",
                   ADVISORY, "ADVISORY_CONTEXT", "Analog base rate & NY hour stats are strictly ADVISORY; insufficient analogs NEVER block a valid setup.",
                   "ADVISORY_NO_DATA", False, False),
    AgentOwnership(22, "institution", "confirmation/agents/institution.py", "InstitutionalFootprintAgent", "LINE",
                   MODEL_REQUIRED, "LIVE_CONTEXT", "Absorption/distribution/tick volume footprint context; required only when model/policy explicitly specifies.",
                   "ADVISORY_IF_NOT_REQUIRED", False, False),
    AgentOwnership(23, "magnets", "confirmation/agents/magnets.py", "MagnetsAgent", "LINE",
                   MODEL_REQUIRED, "LIVE_CONTEXT", "Forward M5+ obstacle/return magnets context; hybrid resumption waits only when explicitly authorized.",
                   "ADVISORY_IF_NOT_REQUIRED", False, False),
    AgentOwnership(24, "qc", "confirmation/agents/quality.py", "QualityControllerAgent", "OVERSIGHT",
                   HARD_REQUIRED, "SAFETY_GATE", "Audits agent contradictions, missing required inputs, unsupported claims, stale/corrupt snapshots.",
                   "FAIL_CLOSED_POOR_QUALITY", True, True),
    AgentOwnership(25, "consensus", "confirmation/agents/consensus.py", "ConsensusAgent", "OVERSIGHT",
                   ADVISORY, "ADVISORY_CONTEXT", "Legacy weighted 0-100 score kept strictly diagnostic/advisory; score=100 CANNOT bypass any mandatory gate!",
                   "ADVISORY_NO_DATA", False, False),
    AgentOwnership(26, "final", "confirmation/agents/final.py", "FinalDecisionAgent", "OVERSIGHT",
                   NOT_APPLICABLE, "REPLACED_BY_UNIFIED_FINAL", "Superseded for unified V6 by single zf_v6/unified_authority.py (preserved unchanged for V13/legacy).",
                   "DELEGATED_TO_UNIFIED", False, False),
    AgentOwnership(27, "inspector", "confirmation/agents/inspector.py", "FinalInspectorAgent", "OUTPUT",
                   HARD_REQUIRED, "SAFETY_GATE", "Unified FinalInspector checks raw live Bid/Ask, Decimal SL/TP/RR, canonical model, fresh non-dup alert & Telegram fields.",
                   "FAIL_CLOSED_PRODUCT_DEFECT", True, True),
    AgentOwnership(28, "reporter", "confirmation/agents/reporter.py", "TelegramReporterAgent", "OUTPUT",
                   HARD_REQUIRED, "POST_SIGNAL", "Unified concise §14 Telegram ticket formatter dispatched strictly via transactional zf_outbox.",
                   "SUPPRESS_NO_SEND", False, False),
    AgentOwnership(29, "manager", "confirmation/agents/manager.py", "TradeHealthManagerAgent", "POST_SIGNAL",
                   NOT_APPLICABLE, "POST_SIGNAL", "Preserved for post-signal monitoring (clearly labeled USER_CONFIRMED_ENTRY vs HYPOTHETICAL_OUTCOME).",
                   "NO_OP_PRE_SIGNAL", False, False),
    AgentOwnership(30, "first30", "confirmation/agents/first30.py", "First30MinAgent", "POST_SIGNAL",
                   NOT_APPLICABLE, "POST_SIGNAL", "Preserved for first-30m post-signal false-confirmation alert on hypothetical/confirmed entries.",
                   "NO_OP_PRE_SIGNAL", False, False),
    AgentOwnership(31, "hunter", "confirmation/agents/hunter.py", "StopHuntAgent", "POST_SIGNAL",
                   NOT_APPLICABLE, "POST_SIGNAL", "Preserved post-SL/invalidation; derived -SH / -RT setups tagged ADVISORY_CANDIDATE (cannot auto-authorize real entry).",
                   "NO_OP_PRE_SIGNAL", False, False),
    AgentOwnership(32, "accountant", "confirmation/agents/accountant.py", "AccountantAgent", "POST_SIGNAL",
                   NOT_APPLICABLE, "POST_SIGNAL", "Preserved with strict separation: SIGNAL_SENT / PAPER_POSITION / USER_CONFIRMED_ENTRY / ACTUAL_CONFIRMED_EXIT / HYPOTHETICAL_OUTCOME.",
                   "NO_OP_PRE_SIGNAL", False, False),
    AgentOwnership(33, "supervisor", "confirmation/agents/supervisor.py", "SupervisorAgent", "SUPERVISOR",
                   HARD_REQUIRED, "OVERSIGHT", "Spot checks, stuck-line, agent probation, critical error/health veto, and post-mortem diagnostics.",
                   "FAIL_CLOSED_CRITICAL_FAULT", True, True),
)


@dataclass(frozen=True)
class GateMapping:
    source: str       # "ORIGINAL_32" | "ZF_V6_30" | "RUNTIME"
    old_key: str
    unified_key: str
    migration: str    # RETAINED | MERGED | MODEL_CONDITIONAL | ADVISORY | REPLACED | REMOVED_WITH_JUSTIFICATION
    policy_status: str
    note: str


# ALL 32 original confirmation/agents/final.py GATE_KEYS
ORIGINAL_32_GATE_MAPPINGS: tuple[GateMapping, ...] = (
    GateMapping("ORIGINAL_32", "quality", "U05_FEED_AND_DATA_HEALTH", MERGED, HARD_REQUIRED, "Merged with qc + zf_v6 feed health."),
    GateMapping("ORIGINAL_32", "hardBlock", "U06_HARD_SAFETY_BLOCKS", MERGED, HARD_REQUIRED, "Aggregates feed/news/spread/invalidation/supervisor hard blocks."),
    GateMapping("ORIGINAL_32", "zoneTouch", "U18_PDA_AND_ZONE_VALID", MERGED, HARD_REQUIRED, "Consumes shared_facts zone touch; does NOT kill setup at outer zone edge."),
    GateMapping("ORIGINAL_32", "entryWindow", "U03_SETUP_NOT_EXPIRED", MERGED, HARD_REQUIRED, "Contract valid_until replaces silent 3h window."),
    GateMapping("ORIGINAL_32", "requiredSweep", "U11_COLLECTION_SWEEP", MERGED, HARD_REQUIRED, "SELL-side bug fixed; unified Decimal sweep check."),
    GateMapping("ORIGINAL_32", "requiredMss", "U14_COLLECTION_MSS", MERGED, HARD_REQUIRED, "Explicit C03/C06/C14 non-repainting shift."),
    GateMapping("ORIGINAL_32", "requiredIfvg", "U16_OPPOSING_FVG_IFVG", MERGED, HARD_REQUIRED, "SELL-side bug fixed; dynamic approach opposing FVG body-close."),
    GateMapping("ORIGINAL_32", "priceAction", "U13_COLLECTION_DISPLACEMENT_FVG", MERGED, HARD_REQUIRED, "Unified displacement/FVG/rejection."),
    GateMapping("ORIGINAL_32", "ltf", "U24_MODEL_LTF_CONTEXT", MODEL_CONDITIONAL, MODEL_REQUIRED, "Only blocks when model requires LTF alignment; no extra closed M1 wait."),
    GateMapping("ORIGINAL_32", "structure", "U14_COLLECTION_MSS", MERGED, HARD_REQUIRED, "Single non-repainting structure owner."),
    GateMapping("ORIGINAL_32", "liquidity", "U11_COLLECTION_SWEEP", MERGED, HARD_REQUIRED, "Single BSL/SSL sweep + Shadow Delta owner."),
    GateMapping("ORIGINAL_32", "momentum", "U25_MOMENTUM_CONTEXT", MODEL_CONDITIONAL, MODEL_REQUIRED, "No 3-5 bar lag, no 0.5R bonus, no arbitrary chop block."),
    GateMapping("ORIGINAL_32", "reaction", "U25_MOMENTUM_CONTEXT", MODEL_CONDITIONAL, MODEL_REQUIRED, "Folded into model-aware reaction check."),
    GateMapping("ORIGINAL_32", "institution", "U26_INSTITUTION_FOOTPRINT", MODEL_CONDITIONAL, MODEL_REQUIRED, "Model-conditional footprint check."),
    GateMapping("ORIGINAL_32", "magnets", "U27_MAGNETS_HYBRID_CONTEXT", MODEL_CONDITIONAL, MODEL_REQUIRED, "Model-conditional magnet obstacle check."),
    GateMapping("ORIGINAL_32", "resumption", "U27_MAGNETS_HYBRID_CONTEXT", MODEL_CONDITIONAL, MODEL_REQUIRED, "Only when hybrid resumption mode explicitly authorized."),
    GateMapping("ORIGINAL_32", "riskReward", "U21_SL_AND_LIVE_RR", MERGED, HARD_REQUIRED, "Exact Decimal BUY ASK / SELL BID SL/TP/RR."),
    GateMapping("ORIGINAL_32", "liveRR", "U21_SL_AND_LIVE_RR", MERGED, HARD_REQUIRED, "Unified live RR with C01 dual-target support."),
    GateMapping("ORIGINAL_32", "falseProof", "U19_FALSE_CONFIRM_PROOF", RETAINED, HARD_REQUIRED, "Critical devil's advocate veto retained (retracement-aware)."),
    GateMapping("ORIGINAL_32", "htfObstacle", "U28_HTF_LIVE_CONTEXT", MODEL_CONDITIONAL, MODEL_REQUIRED, "Live H1/H4/D1 obstacle check from broker cache."),
    GateMapping("ORIGINAL_32", "histEdge", "U29_ADVISORY_HISTORIAN", "ADVISORY", ADVISORY, "Insufficient analogs never block valid execution."),
    GateMapping("ORIGINAL_32", "coreSupporters", "U30_ADVISORY_CONSENSUS_SCORE", "ADVISORY", ADVISORY, "Replaced by model-specific mandatory gates; no board-vote waiting."),
    GateMapping("ORIGINAL_32", "conflict", "U20_QC_AND_SUPERVISOR_OK", MERGED, HARD_REQUIRED, "Contradictions checked by QC without generic board scoring."),
    GateMapping("ORIGINAL_32", "confidence", "U30_ADVISORY_CONSENSUS_SCORE", "ADVISORY", ADVISORY, "Diagnostic metric only; never overrides mandatory gates."),
    GateMapping("ORIGINAL_32", "majorRisks", "U06_HARD_SAFETY_BLOCKS", MERGED, HARD_REQUIRED, "News/spread/feed/manipulation/falseProof safety flags retained."),
    GateMapping("ORIGINAL_32", "adverseHTF", "U09_ILOS_THESIS_AND_OBJECTIVE", MERGED, HARD_REQUIRED, "Unified live HTF + locked objective + scenario transition check."),
    GateMapping("ORIGINAL_32", "h4Trend", "U28_HTF_LIVE_CONTEXT", REPLACED, MODEL_REQUIRED, "Replaced H4-only rule with full D1/H4/H1 live context."),
    GateMapping("ORIGINAL_32", "score", "U30_ADVISORY_CONSENSUS_SCORE", "ADVISORY", ADVISORY, "Score 100 cannot bypass mandatory gates; score cannot delay valid entry."),
    GateMapping("ORIGINAL_32", "weakEvidence", "U20_QC_AND_SUPERVISOR_OK", MERGED, HARD_REQUIRED, "Required inputs missing -> explicit WAIT/UNAVAILABLE, never PASS."),
    GateMapping("ORIGINAL_32", "board", "U30_ADVISORY_CONSENSUS_SCORE", "ADVISORY", ADVISORY, "No waiting for additional board votes after technical completion."),
    GateMapping("ORIGINAL_32", "coolDown", "U31_DAILY_LOSS_COOLDOWN_POLICY", RETAINED, MODEL_REQUIRED, "Preserved as separately configurable server risk-policy toggle."),
    GateMapping("ORIGINAL_32", "alreadySent", "U32_OUTBOX_DEDUP_FRESHNESS", MERGED, HARD_REQUIRED, "Transactional SQLite zf_outbox + dedup_key."),
)

# ALL 30 current zf_v6/engine.py gates
ZF_V6_30_GATE_MAPPINGS: tuple[GateMapping, ...] = (
    GateMapping("ZF_V6_30", "01_contract_version_valid", "U01_CONTRACT_AND_REGISTRY_VALID", RETAINED, HARD_REQUIRED, "Bumped to v6.1; rejects deprecated 6.0 IDs."),
    GateMapping("ZF_V6_30", "02_single_primary_model", "U02_SINGLE_PRIMARY_MODEL", RETAINED, HARD_REQUIRED, "Enforces strictly 1 model 1..22; rejects 15/16 standalone."),
    GateMapping("ZF_V6_30", "03_setup_not_expired", "U03_SETUP_NOT_EXPIRED", RETAINED, HARD_REQUIRED, "Contract valid_until check."),
    GateMapping("ZF_V6_30", "04_broker_connected", "U04_BROKER_CONNECTED", RETAINED, HARD_REQUIRED, "cTrader live connectivity."),
    GateMapping("ZF_V6_30", "05_feed_data_reliable", "U05_FEED_AND_DATA_HEALTH", MERGED, HARD_REQUIRED, "Adds queue overflow & reconnect uncertainty checks."),
    GateMapping("ZF_V6_30", "06_not_invalidated", "U07_PERMANENT_INVALIDATION", RETAINED, HARD_REQUIRED, "Explicit invalidation_level M5/M15 body close (C04)."),
    GateMapping("ZF_V6_30", "07_session_kill_zone", "U08_SESSION_KILL_ZONE", RETAINED, HARD_REQUIRED, "DST-aware NY Kill Zone + model window check."),
    GateMapping("ZF_V6_30", "08_not_ny_lunch_deadzone", "U08_SESSION_KILL_ZONE", MERGED, HARD_REQUIRED, "Absolute NY Lunch 12:00-13:00 NY block (post-lunch >=13:00 allowed)."),
    GateMapping("ZF_V6_30", "09_market_open", "U08_SESSION_KILL_ZONE", MERGED, HARD_REQUIRED, "Weekend/rollover market-open check."),
    GateMapping("ZF_V6_30", "10_ilos_objective_locked_unhit", "U09_ILOS_THESIS_AND_OBJECTIVE", RETAINED, HARD_REQUIRED, "Supports original locked obj + scenario obj + authorized transition."),
    GateMapping("ZF_V6_30", "11_ilos_htf_context_valid", "U28_HTF_LIVE_CONTEXT", MERGED, MODEL_REQUIRED, "Merged with live htf agent D1/H4/H1 context."),
    GateMapping("ZF_V6_30", "12_trap_phase_complete", "U10_TRAP_CYCLE_COMPLETE", RETAINED, HARD_REQUIRED, "Observable trap cycle + C10 proposed rubric guard."),
    GateMapping("ZF_V6_30", "13_collection_sweep", "U11_COLLECTION_SWEEP", RETAINED, HARD_REQUIRED, "Canonical sweep check."),
    GateMapping("ZF_V6_30", "14_shadow_delta_non_standalone", "U12_SHADOW_DELTA_CHECK", RETAINED, HARD_REQUIRED, "Directional >=3x body + explicit doji handling (C08)."),
    GateMapping("ZF_V6_30", "15_collection_displacement_fvg", "U13_COLLECTION_DISPLACEMENT_FVG", RETAINED, HARD_REQUIRED, "Explicit C05 displacement + FVG check."),
    GateMapping("ZF_V6_30", "16_collection_post_sweep_mss", "U14_COLLECTION_MSS", RETAINED, HARD_REQUIRED, "Explicit C03/C06/C14 non-repainting shift."),
    GateMapping("ZF_V6_30", "17_collection_grade_authorized", "U15_COLLECTION_GRADE", RETAINED, HARD_REQUIRED, "Separated from Conviction (C09)."),
    GateMapping("ZF_V6_30", "18_opposing_fvg_ifvg", "U16_OPPOSING_FVG_IFVG", RETAINED, HARD_REQUIRED, "Approach-created opposing FVG body-close inversion (C07)."),
    GateMapping("ZF_V6_30", "19_no_type4_choch_trap", "U17_MANIPULATION_TRAPS", MERGED, HARD_REQUIRED, "Merged with manipulation agent critical trap proofs."),
    GateMapping("ZF_V6_30", "20_no_type6_lure_as_disp", "U17_MANIPULATION_TRAPS", MERGED, HARD_REQUIRED, "Excludes lure bars from displacement evidence."),
    GateMapping("ZF_V6_30", "21_pda_valid", "U18_PDA_AND_ZONE_VALID", RETAINED, HARD_REQUIRED, "Single PDA validity + nested subzone cross-check + live breaker."),
    GateMapping("ZF_V6_30", "22_macro_conditions", "U22_CONTRACT_AST_GATES", MERGED, HARD_REQUIRED, "Structured macro AST."),
    GateMapping("ZF_V6_30", "23_failed_original_gates_reeval", "U22_CONTRACT_AST_GATES", MERGED, HARD_REQUIRED, "Re-evaluates NO TRADE initial failed gates dynamically."),
    GateMapping("ZF_V6_30", "24_mandatory_gates_ast", "U22_CONTRACT_AST_GATES", MERGED, HARD_REQUIRED, "Mandatory AST conditions."),
    GateMapping("ZF_V6_30", "25_no_forbidden_condition", "U22_CONTRACT_AST_GATES", MERGED, HARD_REQUIRED, "Forbidden AST conditions."),
    GateMapping("ZF_V6_30", "26_spread_within_limit", "U06_HARD_SAFETY_BLOCKS", MERGED, HARD_REQUIRED, "Static max_spread + relative >=4x baseline anomaly."),
    GateMapping("ZF_V6_30", "27_sl_and_live_rr", "U21_SL_AND_LIVE_RR", RETAINED, HARD_REQUIRED, "Structural SL + live RR (C01 dual-target + C11 + C13)."),
    GateMapping("ZF_V6_30", "28_execution_model_and_price", "U23_MODEL_TRIGGER_AND_PRICE", RETAINED, HARD_REQUIRED, "Per-model trigger + zero generic fallback + immediate vs retracement."),
    GateMapping("ZF_V6_30", "29_no_same_ts_invalidation_race", "U07_PERMANENT_INVALIDATION", MERGED, HARD_REQUIRED, "Same-timestamp invalidation beats confirmation."),
    GateMapping("ZF_V6_30", "30_grade_and_conviction_authorized", "U15_COLLECTION_GRADE", MERGED, HARD_REQUIRED, "Grade & Conviction evaluated separately (C09)."),
)

# Additional runtime checks mapped explicitly
ADDITIONAL_RUNTIME_MAPPINGS: tuple[GateMapping, ...] = (
    GateMapping("RUNTIME", "hold_ms_60s", "NONE", REMOVED_WITH_JUSTIFICATION, NOT_APPLICABLE,
                "Removed for unified V6 Zero Float profile (artificial delay, not in SKILL.md)."),
    GateMapping("RUNTIME", "min_hold_clamp_2s", "NONE", REMOVED_WITH_JUSTIFICATION, NOT_APPLICABLE,
                "Removed for unified V6 Zero Float profile (artificial delay)."),
    GateMapping("RUNTIME", "require_new_m1", "NONE", REMOVED_WITH_JUSTIFICATION, NOT_APPLICABLE,
                "Removed for unified V6 Zero Float profile (extra closed M1 after full confirmation)."),
    GateMapping("RUNTIME", "legacy_0.5R_trigger", "NONE", REMOVED_WITH_JUSTIFICATION, NOT_APPLICABLE,
                "Removed (not in Zero Float strategy modules; already removed in v6.py/momentum.py)."),
    GateMapping("RUNTIME", "liveAcceptance_0.5ATR", "NONE", REMOVED_WITH_JUSTIFICATION, NOT_APPLICABLE,
                "Removed for unified V6 Zero Float profile (artificial 0.5 ATR post-entry move)."),
    GateMapping("RUNTIME", "momentum_3_5_bar_lag", "NONE", REMOVED_WITH_JUSTIFICATION, NOT_APPLICABLE,
                "Removed for unified V6 Zero Float profile (score-accumulation lag)."),
    GateMapping("RUNTIME", "news_usd_30m", "U06_HARD_SAFETY_BLOCKS", RETAINED, HARD_REQUIRED,
                "High-impact USD news ±30m veto; unavailable calendar != PASS."),
    GateMapping("RUNTIME", "spread_4x_anomaly", "U06_HARD_SAFETY_BLOCKS", RETAINED, HARD_REQUIRED,
                "Relative >=4x median spread anomaly; missing baseline != NORMAL."),
    GateMapping("RUNTIME", "queue_overflow_reconnect", "U05_FEED_AND_DATA_HEALTH", RETAINED, HARD_REQUIRED,
                "Queue overflow & reconnect uncertainty fail closed until resync."),
    GateMapping("RUNTIME", "event_chronology_guard", "U23_MODEL_TRIGGER_AND_PRICE", RETAINED, HARD_REQUIRED,
                "Prevents retroactive pre-confirmation tick fill and out-of-order entries."),
    GateMapping("RUNTIME", "unified_final_inspector", "U33_FINAL_INSPECTOR", RETAINED, HARD_REQUIRED,
                "Single final veto checking raw quote, Decimal math, model, message & freshness."),
    GateMapping("RUNTIME", "supervisor_health_veto", "U20_QC_AND_SUPERVISOR_OK", RETAINED, HARD_REQUIRED,
                "Supervisor spot checks, stuck-line, probation & critical errors."),
    GateMapping("RUNTIME", "transactional_outbox_revalidate", "U32_OUTBOX_DEDUP_FRESHNESS", RETAINED, HARD_REQUIRED,
                "Pre-dispatch quote/safety revalidation; SENT only after ACK; no blind duplicate retry."),
)


def export_policy_matrix() -> dict:
    return {
        "policy_version": POLICY_VERSION,
        "server_controlled": True,
        "gemini_can_relax_hard_rules": False,
        "agent_count_registered": 32,
        "supervisor_included": True,
        "total_modules": len(AGENT_OWNERSHIP_MATRIX),
        "agents": [
            {
                "index": a.index,
                "key": a.key,
                "module": a.module,
                "agent_name": a.agent_name,
                "stage": a.stage,
                "policy_status": a.policy_status,
                "ownership": a.ownership,
                "replaces_or_consumes": a.replaces_or_consumes,
                "missing_data_behavior": a.missing_data_behavior,
                "can_block_enter_now": a.can_block_enter_now,
                "critical_safety_override": a.critical_safety_override,
            }
            for a in AGENT_OWNERSHIP_MATRIX
        ],
        "gate_mappings": [
            {
                "source": g.source,
                "old_key": g.old_key,
                "unified_key": g.unified_key,
                "migration": g.migration,
                "policy_status": g.policy_status,
                "note": g.note,
            }
            for g in (*ORIGINAL_32_GATE_MAPPINGS, *ZF_V6_30_GATE_MAPPINGS, *ADDITIONAL_RUNTIME_MAPPINGS)
        ],
    }
