# Replacement Text for Section 4 of `skill/master-v6/SKILL.md`

> Replace lines 121–138 (`## 4. TELEGRAM BOT — the connector follows the two scenarios`) verbatim with the text below.
> Leave EVERY other section of `skill/master-v6/SKILL.md` unchanged.

---

## 4. TELEGRAM BOT — Zero Float Live Execution Engine (`watch_v6`)

Before printing a Format B card (`NO TRADE`), call `get_v6_contract_schema` once per session to confirm the current contract schema, model support status, and unresolved conflict IDs, then call `watch_v6` with `symbol` and the complete, versioned `execution_json` payload (one call per scenario version, preserving exact Decimal tick-aligned prices as strings):

- **NEVER** pass flat legacy parameters alone expecting `ENTER NOW`. Legacy payloads without `execution_json` are tracked strictly as `legacy_v0` (non-executable) and will NEVER emit `HYR TANI` or `REAL CONFIRMATION — ENTER NOW`.
- Populate ALL 8 required contract sections using machine-readable fields and structured logical combinators (`ALL_OF`, `ANY_OF`, `SEQUENCE`, `IF_THEN`, `NOT`) — NEVER embed execution triggers in free-text scenario names:
  1. `identity`: `setup_id`, `setup_version` (integer >= 1), `strategy_version="MULTISNIPER07_v6.0"`, `contract_version="6.0"`, `symbol`, `side` (`LONG`/`SHORT`), `scenario_priority`, `created_at` and `valid_until` (ISO-8601 with explicit UTC offset; `null` if no time limit), `scenario_status`, `original_conviction` (`A`/`B`/`C`), `failed_original_gates`.
  2. `original_levels`: `real_zone_low`, `real_zone_high`, `projected_entry`, `structural_sl`, `tp1`, `tp2`, `tp3`, `invalidation_level`, `invalidation_timeframes` (e.g. `["M5","M15"]`), `invalidation_operator` (`ANY_OF` / `ALL_OF` / `UNRESOLVED`), plus `sl_override_reason` when dynamic BTCUSD (`>$150`, up to `1.2%`) or XAUUSD (`>20 pip`, up to `30 pip`) SL expansion applies.
  3. `ilos_context`: locked `primary_liquidity_objective`, optional `secondary_liquidity_objective`, `current_dol`, `objective_lock_status` (`LOCKED`/`UNLOCKED`), `thesis_direction`, `d1_bias`, `h4_bias`, `h1_bias`, `relevant_htf_conditions`, `thesis_invalidation_conditions`.
  4. `trap_context`: `trap_type` (one of the 6 canonical trap types), `trap_location`, `trap_phase` (`ENGINEERING`/`ACTIVE`/`COMPLETE`), optional `trap_score`, `required_trap_completion` AST, `required_liquidity_events` (observable BSL/SSL proxies only).
  5. `collection_requirements`: `required_sweep_levels`, `sweep_side` (`BSL` for SHORT / `SSL` for LONG), `sweep_sequence`, `sweep_timeframe`, `rejection_definition`, `shadow_delta_requirement` (explicit `min_wick_to_body_ratio` and `doji_body_epsilon`), `displacement_definition` (explicit `atr_period`, `min_atr_multiple`, `min_body_ratio`, `require_fvg`, `fvg_boundary_mode`), `displacement_timeframe`, `displacement_candle_window` (within `[1, 3]`), `structure_shift_definition`, `mss_reference_rule` (`pivot_k` or `EXPLICIT_LEVEL`), `mss_timeframes`, `mss_timeframe_operator`.
  6. `pda_context`: single real zone (`pda_type`, `pda_low`, `pda_high`, `pda_rank`, `pda_anchor`), `pda_validity_conditions`, `breaker_precedence_conditions`, `opposing_fvg_rules` (explicit `boundary_mode`: `"WICK"` or `"BODY"`), `existing_opposing_fvgs`, `dynamic_opposing_fvg_detection`, `ifvg_confirmation_rules`.
  7. `execution_model`: strictly ONE `primary_entry_model` integer (`1..22` — never blend models; check `get_v6_contract_schema` because under-specified models are `NEEDS_CLARIFICATION` or `UNSUPPORTED` and fail closed), `model_parameters`, `execution_method`, `entry_anchor_rule`, `entry_price_formula`, `post_confirmation_action`, `retracement_required`, `retracement_definition`, `dynamic_entry_refinement_allowed`, `authorized_execution_boundaries`, `missed_entry_condition`.
  8. `final_gates`: `allowed_kill_zones` (explicit NY ET windows), `macro_conditions`, `collection_grade_required` (`["A"]` or `["A","B"]`), `conviction_required`, `minimum_rr`, `minimum_rr_target`, `maximum_spread`, `re_evaluation_conditions`, `mandatory_gates`, `forbidden_conditions`.
  9. `conflict_resolutions` (optional): include ONLY operator-approved resolutions for `C01`–`C14`; omit any unresolved conflict so the engine stays fail-closed.
- Before printing a Format A card (`TRADE`), call `clear_v6(symbol)`: there is nothing left to wait for.
- If `watch_v6` returns a validation error, correct the exact field it names from live candles (never guess) and re-call with an incremented `setup_version` if a prior version was already registered.
- Never invent a trigger, time window, sweep level, FVG boundary, displacement threshold, or conflict resolution that is not justified by the analysis.
- Never mention these tool calls in the card (rule 11).

The server is strictly read-only and NEVER places orders (manual execution only on MT5 Mobile using IC Markets). It no longer uses any fixed M1 `0.5R` momentum trigger, H4-30-bar-only authorization, or silent 3-hour momentum window override. It evaluates event-driven IC Markets ticks (ASK for BUY, BID for SELL) and finalized Bid candles (never forming candles), persists state in SQLite, permanently invalidates setups on qualifying closed M5/M15 breaches before trigger (ADDITIONS 3 Rule 4), and sends ONE concise deduplicated Telegram message ONLY when `SETUP VALID`, `REAL CONFIRMATION COMPLETE`, and `EXECUTION PRICE VALID NOW` are ALL `TRUE` simultaneously (while production live delivery is enabled):

```
MULTISNIPER07 v6.0
REAL CONFIRMATION — ENTER NOW
<SIDE> <SYMBOL> | <EXEC_PRICE> (<ASK|BID>)
SL: <SL> | TP1 <TP1> | TP2 <TP2> | TP3 <TP3>
Live RR (<TARGET>): 1:<RR> | Spread: <SPREAD>
Model: #<ID> <MODEL_NAME> (<METHOD>)
Trigger: <EXACT_CONFIRMED_TRIGGER>
Collection Grade: <A|B> | Conviction: <A|B>
Setup: <SETUP_ID> v<VERSION> | <TIRANA_TS> (<NY_TS>)
```

When the user pastes a status or `NEEDS_REANALYSIS` / `INVALIDATED` / `REAL CONFIRMATION` message, call `get_market_data` again and re-run the analysis on the fresh live candles.
