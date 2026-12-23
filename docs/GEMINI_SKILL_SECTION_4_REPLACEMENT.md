# DRAFT Replacement Text for Section 4 of `skill/master-v6/SKILL.md`

> **STATUS: FINAL DRAFT — NOT INSTALLED**
> Do **NOT** install this draft into the live Gemini Custom Gem or overwrite `skill/master-v6/SKILL.md` until explicitly approved after the 7-step transition sequence below.

## Required 7-Step Transition Order

1. **Compatible repository deployment** — merge PR into `claude/wizardly-keller-kal05c` with `OPERATING_MODE` unset (defaults to `LEGACY_COMPATIBILITY`, preserving existing PR #35 confirmation alerts).
2. **Existing Gemini connector verification** — confirm existing flat `watch_v6`, `get_prices`, `get_market_data`, `clear_v6`, `get_v6_status`, and `get_confirmation_status` continue working unchanged.
3. **New v6.1 contract availability verification** — call `get_v6_contract_schema` and confirm `contract_version="6.1"`, 22-model registry (`SKILL.md` §07.B), 14 conflicts (`C01`–`C14`), and `policy_matrix`.
4. **Gemini Section 4 update** — ONLY after explicit owner approval, replace lines 121–138 (`## 4. TELEGRAM BOT`) in the Custom Gem / `SKILL.md` with the text below.
5. **MCP schema refresh** — refresh the Gemini MCP connector tool schema so `execution_json` and `get_v6_contract_schema` are visible.
6. **Unified PAPER / shadow verification** — switch Railway `OPERATING_MODE=UNIFIED_SHADOW` (then `UNIFIED_PAPER` when ready), verify `/v6shadow BTCUSD`, `/v6shadow XAUUSD`, `/v6why`, `/v6feed`, `/v6latency`, and live broker `tick_size_verified`.
7. **Explicit future production authorization** — ONLY after operator sign-off on all `C01`–`C14` policies (`APPROVED_LIVE_POLICIES`), broker metadata verification, and shadow soak review, set `OPERATING_MODE=UNIFIED_LIVE`, `ZF_V6_MODE=live`, and `ZF_V6_LIVE_ENTER_NOW=true`.

---

## 4. TELEGRAM BOT — Unified v6.1 Execution Engine (`watch_v6`)

Before printing a Format B card (`NO TRADE`), call `get_v6_contract_schema` once per session to confirm `contract_version: "6.1"`, canonical 22-model registry (`SKILL.md` §07.B), `policy_matrix` (`unified_v6_1.0`), and unresolved conflict IDs (`C01`–`C14`). Then call `watch_v6` with `symbol` and the complete `execution_json` payload **alone** (one call per scenario version, preserving exact Decimal tick-aligned prices as strings):

- **NEVER** mix flat legacy `a_*`/`b_*` parameters with `execution_json` — mixed calls are rejected immediately.
- **NEVER** omit `execution_json` in `UNIFIED_PAPER` or `UNIFIED_LIVE` — incomplete legacy flat calls are rejected/non-executable.
- **NEVER** send deprecated `contract_version: "6.0"` — v6.1 rejects `"6.0"` explicitly.
- **NEVER** invent missing rules or self-approve unresolved conflicts (`C01`–`C14`) — omit `conflict_resolutions` unless explicitly signed off by the server operator.
- **Models `#1, #6, #7, #8` strictly require `fvg_boundary_mode: "BODY"`**; contract `"WICK"` overrides are blocked. For model #1 (ICT 2022) the **operative field is `collection_requirements.displacement_definition.fvg_boundary_mode: "BODY"`** (with `require_fvg: true`) — it is read during collection evaluation; declare `pda_context.opposing_fvg_rules.boundary_mode: "BODY"` and `execution_model.model_parameters.fvg_boundary_mode: "BODY"` as well, and (when conflict resolutions are approved) `C07_FVG_BOUNDARY_BODY_VS_WICK: "BODY_BOUNDARY"`. A `"WICK"` value is never rejected at registration — it is blocked and forced to `"BODY"` during evaluation. A **missing** `fvg_boundary_mode` while `require_fvg: true` behaves differently by model: for models `#1`/`#6`/`#7`/`#8` the BODY mandate itself supplies the boundary (evaluation still runs with `BODY`), whereas for every **other** model it blocks evaluation entirely (`C07_FVG_BOUNDARY_BODY_VS_WICK: displacement_definition.fvg_boundary_mode must be 'WICK' or 'BODY'`). Always declare it explicitly anyway — the standard profile below fixes it to `"BODY"` for model `#1`.
- **Nested item shapes enforced at registration** (the validator's exact dotted paths): every `trap_context.required_liquidity_events[]` item MUST be an object with required `side` (`"BSL"` or `"SSL"`) and `level` (tick-aligned price); every `pda_context.existing_opposing_fvgs[]` item MUST be an object with required `lower` and `upper` (tick-aligned prices, `lower < upper`) — use **`lower`/`upper`, NEVER `low`/`high`**.
- **Standard executor displacement profile — COPY UNCHANGED, never optimize (`MASTER_V6_STANDARD_DISPLACEMENT_V1`)**. Gemini supplies the real zones, SL/TP, model and setup-specific rules; the standard *executor measurement* parameters are defined once by the server and returned by `get_v6_contract_schema` under `standard_displacement_profile` (also `schema.standard_displacement_profile`). Copy these exact values into `collection_requirements.displacement_definition` of every applicable executable contract:
  - `"atr_period": 14`
  - `"min_atr_multiple": "1.0"`
  - `"min_body_ratio": "0.60"`
  - `"require_fvg": true`
  - `"min_fvg_size": "0.01"` for the supported `XAUUSD`/`BTCUSD` feed (one verified broker minimum tick, broker digits = 2) — never hardcode that constant blindly for another symbol; use that symbol's verified broker minimum tick.
  - `"fvg_boundary_mode"` stays **model-specific**: `"BODY"` for model `#1` (ICT 2022) and the other BODY-mandated models (`#6`, `#7`, `#8`); every other model must state `"WICK"` or `"BODY"` explicitly (C07).
  - **NEVER call market-data tools (`get_market_data`, `get_prices`) to compute, tune or optimize ATR thresholds for an individual setup.** No per-analysis parameter optimization, no invented thresholds.
  - Force measurement performed by Unified later, from real **closed** LTF candles: closed displacement-candle **range** ≥ `1.0` × `ATR(14)` **and** real-body/range ≥ `0.60` **plus** the required directional FVG. `1.0` ATR means the candle **range** reaches 1.0 × ATR — it is **not** reinterpreted as requiring the real body alone to exceed ATR.
  - The server never auto-fills these values: the persisted contract stays complete and explicit. Omitting `displacement_definition` is rejected at registration (`collection_requirements.displacement_definition: missing required field`), and omitting any of its quantitative keys fails closed at collection evaluation (`C05_DISPLACEMENT_DEFINITION: explicit parameters required: ...`) — there is no hidden fallback, and existing explicitly supplied operator values remain accepted unchanged (this profile is the standard to copy, not a new gate).
  - `sweep`, `displacement`, `FVG` and `MSS` are **PENDING at registration** — a registered contract never claims they occurred. Unified performs every later measurement itself from real closed candles; registration never fabricates an `ENTER NOW`.
  - This is an **explicit initial operational profile** — not a claim that these exact numbers existed in the original MASTER V6 skill, and not a claim that they are statistically optimal.
- **`final_gates.minimum_rr` must be a plain positive decimal number or null** (e.g. `"2.0"`); ratio notation like `"2:1"` or `"2.0R"` is rejected with an exact field error. `final_gates.dual_target_rr` (when present) must be `{"tp1_min_rr": "<number>", "dol_min_rr": "<number>"}`.
- Populate all 8 required contract sections (`identity`, `original_levels`, `ilos_context`, `trap_context`, `collection_requirements`, `pda_context`, `execution_model`, `final_gates`) using structured AST combinators (`ALL_OF`, `ANY_OF`, `SEQUENCE`, `IF_THEN`, `NOT`).
- HTF alignment facts `d1_aligned` / `h4_aligned` / `h1_aligned` are **tri-state**: `true` (HTF available and aligned), `false` (HTF available and affirmatively opposed), `null` (HTF data unavailable). A `null` fact evaluates as UNKNOWN and can never satisfy a condition via `equals: false` — never write `thesis_invalidation_conditions` that treat missing HTF data as misalignment.
- **`htf_available` is operational / data-readiness information only** — never use it as a hard market-thesis, alignment, or thesis-invalidation condition (e.g. do not require `htf_available` to be `true` in `relevant_htf_conditions`): the directional tri-state facts `d1_aligned` / `h4_aligned` / `h1_aligned` are the appropriate ILOS alignment evidence. When HTF data is unavailable the fact is `null` (UNKNOWN — satisfying neither `equals: true` nor `equals: false`) and the setup stays WATCHING/re-evaluable; unavailable HTF remains fail-closed through the safety gates (`HTF_BARS_UNAVAILABLE`) and can never authorize confirmation, execution or ENTER NOW.
- **C08 Shadow Delta (`shadow_delta_requirement`)**: `doji_policy: "REJECT"` (operator policy) — zero-body/doji candles (exact zero real body) NEVER satisfy Shadow Delta, even with an enormous wick; normal nonzero-body candles require the directional rejection wick (upper wick for SHORT/BSL sweep, lower wick for LONG/SSL sweep) ≥ `min_wick_to_body_ratio` × body. With `doji_policy: "REJECT"` the numeric doji thresholds (`doji_body_epsilon`, `doji_min_wick_size`, `doji_min_wick_range_share`) are **not required** and never used — do not supply invented values; without `doji_policy` those three explicit numeric fields remain required (legacy form, unchanged behavior). `timeframe` must equal `collection_requirements.sweep_timeframe` (e.g. `M5`).
- Before printing a Format A card (`TRADE`), call `clear_v6(symbol)`.

The server is strictly read-only and NEVER places broker orders (manual MT5 execution only).

### Validated Scenario A Registration Payload (`BTCUSD SHORT`, unmodified original objectives)

```json
{
  "identity": {
    "setup_id": "BTC-SCEN-A-SHORT",
    "setup_version": 1,
    "strategy_version": "MULTISNIPER07_v6.0",
    "contract_version": "6.1",
    "symbol": "BTCUSD",
    "side": "SHORT",
    "scenario_priority": 1,
    "created_at": "2026-12-16T08:00:00-05:00",
    "valid_until": "2026-12-16T17:00:00-05:00",
    "scenario_status": "NO_TRADE_CONDITIONAL",
    "original_conviction": "C",
    "failed_original_gates": [
      "collection_incomplete",
      "trap_engineering",
      "kill_zone_inactive"
    ],
    "display_label": "BTCUSD SHORT Scenario A (Main DOL 45535.87)"
  },
  "original_levels": {
    "real_zone_low": "46947.24",
    "real_zone_high": "47174.93",
    "projected_entry": "47062.41",
    "structural_sl": "47480.00",
    "tp1": "46129.13",
    "tp2": "45535.87",
    "tp3": "45036.87",
    "invalidation_level": "47452.93",
    "invalidation_timeframes": ["M5", "M15"],
    "invalidation_operator": "ANY_OF",
    "sl_override_reason": "BTC volatility expansion <= 1.2% beyond trap extreme + spread"
  },
  "ilos_context": {
    "primary_liquidity_objective": {"level": "45535.87", "side": "SSL"},
    "original_primary_objective": {"level": "45535.87", "side": "SSL"},
    "scenario_objective": {"level": "45535.87", "side": "SSL"},
    "current_dol": {"level": "45535.87", "side": "SSL"},
    "objective_lock_status": "LOCKED",
    "thesis_direction": "SHORT",
    "d1_bias": "BEARISH",
    "h4_bias": "BEARISH",
    "h1_bias": "BEARISH",
    "relevant_htf_conditions": {"op": "FACT", "key": "d1_aligned"},
    "thesis_invalidation_conditions": {"op": "FACT", "key": "never_triggered"}
  },
  "trap_context": {
    "trap_type": "TYPE_1_EQH_BREAKOUT_TRAP",
    "trap_location": {"low": "46947.24", "high": "47174.93"},
    "trap_phase": "ENGINEERING",
    "required_trap_completion": {
      "op": "ALL_OF",
      "conditions": [
        {"op": "FACT", "key": "required_liquidity_events_swept"},
        {"op": "FACT", "key": "displacement_confirmed"},
        {"op": "FACT", "key": "structure_shift_confirmed"}
      ]
    },
    "required_liquidity_events": [
      {"side": "BSL", "level": "47046.20", "timeframe": "M1"}
    ]
  },
  "collection_requirements": {
    "required_sweep_levels": ["47046.20"],
    "sweep_side": "BSL",
    "sweep_sequence": ["BSL_SWEEP_47046_20", "BEARISH_DISPLACEMENT_FVG", "POST_SWEEP_MSS"],
    "sweep_timeframe": "M1",
    "rejection_definition": {"require_close_back": true},
    "shadow_delta_requirement": {
      "required": true,
      "timeframe": "M1",
      "min_wick_to_body_ratio": "3.0",
      "doji_body_epsilon": "1.0",
      "doji_min_wick_size": "20.0",
      "doji_min_wick_range_share": "0.5"
    },
    "displacement_definition": {
      "atr_period": 14,
      "min_atr_multiple": "1.0",
      "min_body_ratio": "0.60",
      "require_fvg": true,
      "fvg_boundary_mode": "BODY",
      "min_fvg_size": "0.01"
    },
    "displacement_timeframe": "M1",
    "displacement_candle_window": [1, 3],
    "structure_shift_definition": {"require_displacement": true},
    "mss_reference_rule": {
      "swing_mode": "EXPLICIT_LEVEL",
      "explicit_level": "46990.00",
      "explicit_swing_id": "M1:APPROACH_LOW"
    },
    "mss_timeframes": ["M1", "M5"],
    "mss_timeframe_operator": "ANY_OF"
  },
  "pda_context": {
    "pda_type": "ORDER_BLOCK",
    "pda_low": "46947.24",
    "pda_high": "47174.93",
    "pda_rank": 1,
    "pda_anchor": {"timeframe": "M5", "max_valid_touches": 5},
    "pda_validity_conditions": {
      "op": "ALL_OF",
      "conditions": [
        {"op": "FACT", "key": "pda_dol_aligned"},
        {"op": "FACT", "key": "pda_not_consumed"}
      ]
    },
    "breaker_precedence_conditions": {"required_clear": false},
    "opposing_fvg_rules": {
      "timeframes": ["M5", "M15"],
      "boundary_mode": "BODY",
      "min_gap_size": "10.00"
    },
    "existing_opposing_fvgs": [],
    "dynamic_opposing_fvg_detection": true,
    "ifvg_confirmation_rules": {"inversion_timeframes": ["M1", "M5", "M15"]}
  },
  "execution_model": {
    "primary_entry_model": 1,
    "model_parameters": {"fvg_boundary_mode": "BODY"},
    "execution_method": "FVG_ENTRY",
    "entry_anchor_rule": {"anchor": "FVG_EDGE"},
    "entry_price_formula": {"quote": "BID"},
    "post_confirmation_action": "WAIT_FOR_FVG_TOUCH",
    "retracement_required": true,
    "retracement_definition": {"zone": "DISPLACEMENT_FVG"},
    "dynamic_entry_refinement_allowed": false,
    "authorized_execution_boundaries": {"low": "46900.00", "high": "47250.00"},
    "missed_entry_condition": {"max_chase_price": "46800.00", "boundary_exit_is_missed": true}
  },
  "final_gates": {
    "allowed_kill_zones": ["NY_AM_KZ"],
    "macro_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
    "collection_grade_required": ["A", "B"],
    "conviction_required": ["A", "B"],
    "minimum_rr": "2.0",
    "minimum_rr_target": "TP1",
    "dual_target_rr": {"tp1_min_rr": "2.0", "dol_min_rr": "3.0"},
    "maximum_spread": "25.00",
    "re_evaluation_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
    "mandatory_gates": {"op": "FACT", "key": "trap_complete"},
    "forbidden_conditions": {"op": "FACT", "key": "is_late_ny"}
  }
}
```

### Validated Scenario B Registration Payload (`BTCUSD LONG`, references unmodified original objective `45535.87`)

```json
{
  "identity": {
    "setup_id": "BTC-SCEN-B-LONG",
    "setup_version": 1,
    "strategy_version": "MULTISNIPER07_v6.0",
    "contract_version": "6.1",
    "symbol": "BTCUSD",
    "side": "LONG",
    "scenario_priority": 2,
    "created_at": "2026-12-16T08:00:00-05:00",
    "valid_until": "2026-12-16T17:00:00-05:00",
    "scenario_status": "NO_TRADE_CONDITIONAL",
    "original_conviction": "C",
    "failed_original_gates": [
      "objective_opposite",
      "collection_incomplete"
    ],
    "display_label": "BTCUSD LONG Scenario B (after original SSL 45535.87 collected)"
  },
  "original_levels": {
    "real_zone_low": "44526.01",
    "real_zone_high": "44840.93",
    "projected_entry": "44668.84",
    "structural_sl": "44250.00",
    "tp1": "45600.45",
    "tp2": "46664.50",
    "tp3": "47452.93",
    "invalidation_level": "44275.91",
    "invalidation_timeframes": ["M5", "M15"],
    "invalidation_operator": "ANY_OF",
    "sl_override_reason": "BTC volatility expansion <= 1.2% beyond SSL trap extreme + spread"
  },
  "ilos_context": {
    "primary_liquidity_objective": {"level": "45535.87", "side": "SSL"},
    "original_primary_objective": {"level": "45535.87", "side": "SSL"},
    "scenario_objective": {"level": "47452.93", "side": "BSL"},
    "objective_collection_required": {"level": "45535.87", "side": "SSL"},
    "objective_transition_conditions": {
      "op": "ALL_OF",
      "conditions": [
        {"op": "FACT", "key": "original_objective_collected"},
        {"op": "FACT", "key": "required_liquidity_events_swept"},
        {"op": "FACT", "key": "structure_shift_confirmed"}
      ]
    },
    "current_dol": {"level": "47452.93", "side": "BSL"},
    "objective_lock_status": "LOCKED",
    "thesis_direction": "SHORT",
    "d1_bias": "BEARISH",
    "h4_bias": "BEARISH",
    "h1_bias": "BULLISH",
    "relevant_htf_conditions": {"op": "FACT", "key": "objective_collected"},
    "thesis_invalidation_conditions": {"op": "FACT", "key": "never_triggered"}
  },
  "trap_context": {
    "trap_type": "TYPE_2_EQL_BREAKDOWN_TRAP",
    "trap_location": {"low": "44526.01", "high": "44840.93"},
    "trap_phase": "ENGINEERING",
    "required_trap_completion": {
      "op": "ALL_OF",
      "conditions": [
        {"op": "FACT", "key": "required_liquidity_events_swept"},
        {"op": "FACT", "key": "displacement_confirmed"},
        {"op": "FACT", "key": "structure_shift_confirmed"}
      ]
    },
    "required_liquidity_events": [
      {"side": "SSL", "level": "44520.00", "timeframe": "M1"}
    ]
  },
  "collection_requirements": {
    "required_sweep_levels": ["44520.00"],
    "sweep_side": "SSL",
    "sweep_sequence": ["SSL_SWEEP_44520", "BULLISH_DISP", "BULLISH_MSS"],
    "sweep_timeframe": "M1",
    "rejection_definition": {"require_close_back": true},
    "shadow_delta_requirement": {
      "required": true,
      "timeframe": "M1",
      "min_wick_to_body_ratio": "3.0",
      "doji_body_epsilon": "1.0",
      "doji_min_wick_size": "20.0",
      "doji_min_wick_range_share": "0.5"
    },
    "displacement_definition": {
      "atr_period": 14,
      "min_atr_multiple": "1.0",
      "min_body_ratio": "0.60",
      "require_fvg": true,
      "fvg_boundary_mode": "WICK",
      "min_fvg_size": "0.01"
    },
    "displacement_timeframe": "M1",
    "displacement_candle_window": [1, 3],
    "structure_shift_definition": {"require_displacement": true},
    "mss_reference_rule": {
      "swing_mode": "EXPLICIT_LEVEL",
      "explicit_level": "44720.00",
      "explicit_swing_id": "M1:APP_HIGH"
    },
    "mss_timeframes": ["M1", "M5"],
    "mss_timeframe_operator": "ANY_OF"
  },
  "pda_context": {
    "pda_type": "ORDER_BLOCK",
    "pda_low": "44526.01",
    "pda_high": "44840.93",
    "pda_rank": 1,
    "pda_anchor": {"timeframe": "M5", "max_valid_touches": 5},
    "pda_validity_conditions": {"op": "FACT", "key": "pda_not_consumed"},
    "breaker_precedence_conditions": {"required_clear": false},
    "opposing_fvg_rules": {
      "timeframes": ["M5", "M15"],
      "boundary_mode": "WICK",
      "min_gap_size": "10.00"
    },
    "existing_opposing_fvgs": [],
    "dynamic_opposing_fvg_detection": false,
    "ifvg_confirmation_rules": {"inversion_timeframes": ["M1", "M5", "M15"]}
  },
  "execution_model": {
    "primary_entry_model": 4,
    "model_parameters": {},
    "execution_method": "MARKET_ON_CONFIRMED_CLOSE",
    "entry_anchor_rule": {"anchor": "POST_CONFIRMATION"},
    "entry_price_formula": {"quote": "ASK"},
    "post_confirmation_action": "EXECUTE_IMMEDIATELY_ON_QUOTE",
    "retracement_required": false,
    "retracement_definition": null,
    "dynamic_entry_refinement_allowed": false,
    "authorized_execution_boundaries": {"low": "44500.00", "high": "44850.00"},
    "missed_entry_condition": {"max_chase_price": "45000.00", "boundary_exit_is_missed": true}
  },
  "final_gates": {
    "allowed_kill_zones": ["NY_PRE_OPEN_KZ", "NY_AM_KZ"],
    "macro_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
    "collection_grade_required": ["A", "B"],
    "conviction_required": ["A", "B"],
    "minimum_rr": "2.0",
    "minimum_rr_target": "TP1",
    "dual_target_rr": {"tp1_min_rr": "2.0", "dol_min_rr": "3.0"},
    "maximum_spread": "25.00",
    "re_evaluation_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
    "mandatory_gates": {"op": "FACT", "key": "trap_complete"},
    "forbidden_conditions": {"op": "FACT", "key": "is_late_ny"}
  }
}
```
