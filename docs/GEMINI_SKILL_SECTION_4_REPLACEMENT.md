# DRAFT Replacement Text for Section 4 of `skill/master-v6/SKILL.md`

> **STATUS: DRAFT — NOT READY FOR INSTALLATION**
> Do **NOT** install this draft into the live Gemini Custom Gem or overwrite `skill/master-v6/SKILL.md` until all `C01`–`C14` production policy approvals, live IC Markets `tickSize` verification, Railway Volume provisioning, and live `paper` soak testing are signed off.

> Once approved, replace lines 121–138 (`## 4. TELEGRAM BOT — the connector follows the two scenarios`) with the text below. Leave EVERY other section of `skill/master-v6/SKILL.md` unchanged.

---

## 4. TELEGRAM BOT — Unified v6.1 Execution Engine (`watch_v6`)

Before printing a Format B card (`NO TRADE`), call `get_v6_contract_schema` once per session to confirm the current `contract_version` (`"6.1"`), canonical 22-model registry (`SKILL.md` §07.B), `policy_matrix` (`unified_v6_1.0`), and unresolved conflict IDs (`C01`–`C14`). Then call `watch_v6` with `symbol` and the complete `execution_json` payload **alone** (one call per scenario version, preserving exact Decimal tick-aligned prices as strings):

- **NEVER** mix flat legacy `a_*`/`b_*` parameters with `execution_json` — mixed calls are rejected immediately.
- **NEVER** pass flat legacy parameters alone expecting `ENTER NOW` — legacy payloads without `execution_json` are tracked strictly as `legacy_v0` (non-executable) and NEVER emit `HYR TANI` or `REAL CONFIRMATION — ENTER NOW`.
- **NEVER** send deprecated `contract_version: "6.0"` — v6.1 rejects `"6.0"` explicitly because model numbering changed to canonical `SKILL.md` §07.B (`#1`–`#22`).
- Populate ALL 8 required contract sections using machine-readable fields and structured AST combinators (`ALL_OF`, `ANY_OF`, `SEQUENCE`, `IF_THEN`, `NOT`) — NEVER embed execution triggers in free-text scenario names:
  1. `identity`: `setup_id`, `setup_version` (int >= 1), `strategy_version="MULTISNIPER07_v6.0"`, `contract_version="6.1"`, `symbol`, `side` (`LONG`/`SHORT`), `scenario_priority`, `created_at` and `valid_until` (ISO-8601 with UTC offset; `null` if none), `scenario_status`, `original_conviction` (`A`/`B`/`C`), `failed_original_gates`.
  2. `original_levels`: `real_zone_low`, `real_zone_high`, `projected_entry`, `structural_sl`, `tp1`, `tp2`, `tp3`, `invalidation_level`, `invalidation_timeframes` (e.g. `["M5","M15"]`), `invalidation_operator` (`ANY_OF`/`ALL_OF`/`UNRESOLVED`), plus `sl_override_reason` when dynamic BTCUSD (`>$150`, up to `1.2%`) or XAUUSD (`>20 pip`, up to `30 pip`) SL expansion applies.
  3. `ilos_context`: `original_primary_objective` (locked), `scenario_objective` (for Scenario B), optional `objective_collection_required`, optional `objective_transition_conditions` AST (never silently flip an objective!), `current_dol`, `objective_lock_status`, `thesis_direction`, `d1_bias`, `h4_bias`, `h1_bias`, `relevant_htf_conditions`, `thesis_invalidation_conditions`.
  4. `trap_context`: `trap_type` (one of the 6 canonical types), `trap_location`, `trap_phase` (`ENGINEERING`/`ACTIVE`/`COMPLETE`), optional `trap_score`, `required_trap_completion` AST, `required_liquidity_events`.
  5. `collection_requirements`: `required_sweep_levels`, `sweep_side` (`BSL`/`SSL`), `sweep_sequence`, `sweep_timeframe`, `rejection_definition`, `shadow_delta_requirement`, `displacement_definition` (`atr_period`, `min_atr_multiple`, `min_body_ratio`, `require_fvg`, `fvg_boundary_mode`), `displacement_timeframe`, `displacement_candle_window` (within `[1, 3]`), `structure_shift_definition`, `mss_reference_rule` (`pivot_k` or `EXPLICIT_LEVEL`), `mss_timeframes`, `mss_timeframe_operator`.
  6. `pda_context`: single real zone (`pda_type`, `pda_low`, `pda_high`, `pda_rank`, `pda_anchor`), cross-checked against `original_levels.real_zone_low/high` (`nested_subzone_authorized: true` + `nested_subzone_reason` required for intentional nested sub-zone), `pda_validity_conditions`, `breaker_precedence_conditions`, `opposing_fvg_rules` (explicit `boundary_mode`: `"WICK"`/`"BODY"`), `existing_opposing_fvgs`, `dynamic_opposing_fvg_detection`, `ifvg_confirmation_rules`.
  7. `execution_model`: strictly ONE `primary_entry_model` integer (`1..22`, canonical `SKILL.md` §07.B — implemented models in v6.1: `1, 4, 5, 6, 7, 8, 9, 19, 20, 22`; `15, 16` are filters only; unimplemented models fail closed), `model_parameters`, `execution_method`, `entry_anchor_rule`, `entry_price_formula`, `post_confirmation_action`, `retracement_required`, `retracement_definition`, `dynamic_entry_refinement_allowed`, `authorized_execution_boundaries`, `missed_entry_condition`.
  8. `final_gates`: `allowed_kill_zones` (explicit NY ET windows), `macro_conditions`, `collection_grade_required`, `conviction_required`, `minimum_rr`, `minimum_rr_target`, optional `dual_target_rr` (`tp1_min_rr`, `dol_min_rr`), `maximum_spread`, `re_evaluation_conditions`, `mandatory_gates`, `forbidden_conditions`.
  9. `conflict_resolutions` (optional): include ONLY operator-approved resolutions for `C01`–`C14`; omit any unresolved conflict so the engine stays fail-closed in production.
- Before printing a Format A card (`TRADE`), call `clear_v6(symbol)`.
- Note: Gemini CANNOT relax server-controlled hard safety, data integrity, or mandatory technical gates (`policy_version="unified_v6_1.0"`).

The server is strictly read-only and NEVER places broker orders (manual execution only on MT5 Mobile using IC Markets). It uses a single unified v6.1 pipeline integrating all 32 confirmation agents + `supervisor.py`, event-driven IC Markets ticks (ASK for BUY, BID for SELL) in a chronological FIFO queue, finalized Bid candles (never forming candles), transactional SQLite outbox with pre-dispatch revalidation, and ONE concise deduplicated Telegram message ONLY when all unified gates pass simultaneously (production live delivery currently disabled):

```
MULTISNIPER07 v6.0
REAL CONFIRMATION — ENTER NOW
<SIDE> <SYMBOL> | LIVE ENTRY <ASK|BID>: <EXEC_PRICE>
Valid Range: <LOW> – <HIGH> | SL: <SL>
TP1: <TP1> (1:<RR1>) | TP2: <TP2> (1:<RR2>) | TP3: <TP3> (1:<RR3>)
Model: #<ID> <MODEL_NAME> (<METHOD>)
Trigger: <EXACT_CONFIRMED_TRIGGER>
Collection: <GRADE> | Conviction: <CONV> | Trap: <PHASE> (<SCORE>/9) | Spread: <SPREAD>
Conf TS: <CONF_TS> | First Eligible: <ELIG_TS> | Dispatch: <DISP_TS>
Setup: <SETUP_ID> v<VERSION> | <TIRANA_TS> (<NY_TS>)
MANUAL EXECUTION ONLY — DO NOT CHASE OUTSIDE VALID ENTRY RANGE
```
