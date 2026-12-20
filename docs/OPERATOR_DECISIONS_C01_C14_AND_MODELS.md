# Operator Strategy & Policy Decisions — `C01–C14` and 10 Unsupported Models

> **STATUS: PENDING OPERATOR SIGN-OFF**
> `APPROVED_LIVE_POLICIES` in `zf_v6/conflicts.py` remains intentionally **empty (`{}`)**, and all 10 unquantified entry models remain **`NEEDS_CLARIFICATION` (fail-closed)**. Do **NOT** activate `UNIFIED_LIVE` or install the draft Gemini Section 4 update until each required item below is explicitly decided and committed.

---

## Part 1: Strategy Conflicts & Ambiguities (`C01–C14`)

Source of truth: `zf_v6/conflicts.py` (`STRATEGY_CONFLICTS`).

| ID | Severity | Master Reference | Exact Missing / Conflicting Definition | Allowed Options | Recommended Resolution |
|---|---|---|---|---|---|
| `C01_MIN_RR` | `HARD_GATE` | Module `07.A #5`, Module `07.D`, `ADDITIONS 3 Rule 5` | `07.A` requires `3:1` RR at the lowest valid target, while `07.D` and `ADDITIONS 3 Rule 5` cite `1:2` without consistently naming `TP1`, `TP2`, or `Main DOL`. | `MIN_3_TO_1_LOWEST_TARGET`, `MIN_2_TO_1_TP2_OR_DOL`, `MIN_2_TO_1_TP1`, `MIN_3_TO_1_DOL`, `DUAL_TP1_2_DOL_3` | Confirm **`DUAL_TP1_2_DOL_3`** (TP1 ≥ `2.0`, Main DOL ≥ `3.0`) or pure `MIN_3_TO_1_LOWEST_TARGET` (note BTCUSD Scenario A @ `46920.00` fails both; @ `47034.00` passes `DUAL_TP1_2_DOL_3`). |
| `C02_SINGLE_VS_MULTI_MODEL` | `HARD_GATE` | Module `07.B`, `ADDITIONS 2 Format B` | `07.B` forbids mixing models (*"Mos i përziej"*), while examples mention multiple concepts together. | `STRICT_SINGLE_PRIMARY_MODEL` | **`STRICT_SINGLE_PRIMARY_MODEL`** — exactly one `primary_entry_model` (`1..22`); log extra concepts as separate confluence notes. |
| `C03_MSS_TIMEFRAME_OP` | `HARD_GATE` | `ADDITIONS 2 Format B`, `ADDITIONS 3 Rule 3`, Module `03.A`, `07.A` | States *"M1/M5 MSS me displacement"* without specifying `AND` vs `OR`. | `M1_OR_M5`, `M1_AND_M5`, `M1_ONLY`, `M5_ONLY`, `M5_OR_M15` | **`M1_OR_M5`** (faster, contract-explicit) or **`M5_ONLY`** / **`M1_AND_M5`** (lower noise). |
| `C04_INVALIDATION_TIMEFRAME_OP` | `HARD_GATE` | `ADDITIONS 3 Rule 4`, `ADDITIONS 4` | Says *"mbyll qiri M5/M15 përtej kufirit Invalid"* without stating `OR` vs `AND`. | `ANY_OF_LISTED_TFS`, `ALL_OF_LISTED_TFS`, `M5_ONLY`, `M15_ONLY` | **`ANY_OF_LISTED_TFS`** (first finalized M5 or M15 body close breach kills the setup — safest fail-closed choice). |
| `C05_DISPLACEMENT_DEFINITION` | `DEFINITION` | Module `03.A`, Module `06.A`, `ADDITIONS 3 Rule 2` | Requires displacement-class candle (1–3 bars leaving an FVG) with no numeric ATR multiple, body/range ratio, or min FVG size. | `CONTRACT_EXPLICIT_PARAMS` | **`CONTRACT_EXPLICIT_PARAMS`** — require explicit `atr_period`, `min_atr_multiple`, `min_body_ratio`, `require_fvg`, `min_fvg_size` per contract (or approve fixed defaults per asset). |
| `C06_MSS_SWING_DEFINITION` | `DEFINITION` | Module `03.A #3`, Module `05.B` | Says MSS must be clear/non-internal without defining fractal width `k` or internal vs external pivot rule. | `CONTRACT_EXPLICIT_SWING_RULE` | **`CONTRACT_EXPLICIT_SWING_RULE`** — explicit `pivot_k` and `swing_mode` (`APPROACH_EXTREME_SWING` / `EXPLICIT_LEVEL` / `PROTECTED_SWING`). |
| `C07_FVG_BOUNDARY_BODY_VS_WICK` | `DEFINITION` | Module `06.A #4`, Module `07.B #1`, `core/__init__.py:fvg_at`, `main.py:tf_levels` | `06.A #4` and `#1` define body gaps; `core.py` and `main.py` measure wick gaps. | `WICK_BOUNDARY`, `BODY_BOUNDARY` | User Decision 2 already locks **`BODY_BOUNDARY`** for **Models `#1, #6, #7, #8`**. Approve explicit contract `boundary_mode` (or global `BODY_BOUNDARY` vs `WICK_BOUNDARY`) for other models. |
| `C08_SHADOW_DELTA_TIMEFRAME` | `DEFINITION` | Module `03.A`, Iron Rule `#16`, Section `6.4`, `ADDITIONS 3 Rule 3` | Mandates wick ≥ `3x` body without specifying timeframe, opposing-wick handling, or zero-body doji threshold. | `CONTRACT_EXPLICIT_SHADOW_DELTA` | **`CONTRACT_EXPLICIT_SHADOW_DELTA`** — explicit timeframe, directional wick only, and doji epsilon/min-wick rule. |
| `C09_CONVICTION_B_HTF_ALIGNMENT` | `HARD_GATE` | Module `03.B`, Module `07.E` | `03.B` allows Grade `B` without HTF alignment; `07.E` requires HTF alignment for Conviction `B`. | `REQUIRE_HTF_ALIGNMENT_FOR_B`, `ALLOW_CONFLICTED_HTF_WITH_GRADE_B` | **`REQUIRE_HTF_ALIGNMENT_FOR_B`** (stricter, matches Module `07.E`). |
| `C10_TRAP_SCORE_FORMULA` | `HARD_GATE` | Section `7.1`, Section `7.3`, `ADDITIONS 2` | References *"Trap Score: [7-9/9]"* without defining the 9 scoring components. | `USE_GEMINI_PROVIDED_SCORE_WITH_EVIDENCE`, `DEACTIVATE_NUMERIC_TRAP_SCORE_GATE`, `PROPOSED_9_COMPONENT_PAPER_ONLY` | **`DEACTIVATE_NUMERIC_TRAP_SCORE_GATE`** (rely on observable `required_trap_completion` AST) OR sign off a formal 9-component rubric (`PROPOSED_9_COMPONENT_PAPER_ONLY` is currently paper-only and unproven equivalent). |
| `C11_SL_BEYOND_PDA_VS_SWEEP` | `HARD_GATE` | Module `07.A #4`, `07.C`, `07.D`, `ADDITIONS 3 Rule 5`, Iron Rule `#11` | `07.A #4` says *"SL beyond PDA (jo beyond sweep-it)"*, contradicting `07.C/D`, Iron Rule `#11`, and `ADDITIONS 3 Rule 5` (*beyond trap/sweep extreme + spread*). | `BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD`, `BEYOND_PDA_ONLY` | **`BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD`** (matches supreme authority `ADDITIONS 3 Rule 5` and Iron Rule `#11`). |
| `C12_KILL_ZONE_WINDOWS` | `PARAMETER` | Module `00 §3.4`, `§3.10`, `§3.11`, `01.A`, `07.B #1`, `main.py:SESSIONS` | NY Pre-Open / AM / Macro boundaries differ across sections (`07:00–09:00` vs `08:00–09:30`, Macro discrete minutes ±10m). | `EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES` | **`EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES`** using DST-aware `America/New_York` windows (Model `#1` already locked to strict `07:00–09:00 NY`). |
| `C13_XAUUSD_PIP_SIZE` | `PARAMETER` | `ADDITIONS 3 Rule 5`, Module `07.D`, `ctrader.py:pipPosition` | *"XAUUSD 10–20 pip (zgjerim 25–30 pip)"* is ambiguous (`$0.10` vs `$0.01` vs `$1.00` per pip). | `BROKER_PIP_POSITION`, `XAU_PIP_0_10`, `XAU_PIP_1_00` | **`BROKER_PIP_POSITION`** verified directly from live IC Markets `SYMBOL_BY_ID` output before cutover. |
| `C14_MODULE_03_VS_05_ORDER` | `DEFINITION` | Module `03.A #3`, Module `05.B` | Circular phrasing: Module `03` needs Structure Shift to finish Collection, while Module `05` says valid Structure forms after Collection. | `NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY` | **`NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY`** (Sweep → Displacement → Post-sweep MSS completes Module `03`, then Module `05` validates subsequent delivery structure). |

---

## Part 2: Unsupported Entry Models (`NEEDS_CLARIFICATION`, Fail-Closed)

Source of truth: `zf_v6/models.py` & `skill/master-v6/SKILL.md` §07.B. All 10 remain strictly blocked until quantitative rules are approved.

| Model # | Name | Exact Missing Definition (`SKILL.md` §07.B) | Proposed Options | Recommendation |
|---|---|---|---|---|
| `#2` | Market Anchor Buy/Sell ATH | ATH lookback window (all-time vs broker history vs N-year) and SELL-side symmetry near ATL/range extremes not quantified. | (a) All-history monthly ATH (`ct.all_time_high`) + strict mirror; (b) 5-year lookback; (c) keep disabled. | Keep **disabled** unless you specify exact lookback & SELL symmetry. |
| `#3` | ICT Price Action Model 2 Amplified | Weekly/Monthly bias window (06:00 ET alignment?) and exact entry trigger candle rule unquantified. | (a) Weekly/Monthly bias + Model `#1` BODY FVG trigger; (b) H4/D1 anchor; (c) keep disabled. | Specify exact bias TF + trigger rule before enabling. |
| `#10` | IOFED | Exact partial-fill percentage threshold and nested FVG timeframe hierarchy unquantified. | (a) Touch `1%–25%` of FVG without reaching `50% CE`; (b) M1/M5 nested FVG only; (c) keep disabled. | Recommend specifying exact fill % (`0 < fill < 50% CE`) + allowed TF. |
| `#11` | Smart Money Three-Stage Staging ATH | Three-stage ATH spacing, retracement percentages, and invalidation between stages unquantified. | (a) Explicit 3-leg range/ATH distance spec; (b) keep disabled. | Keep **disabled** until formal 3-stage quantitative spec is written. |
| `#12` | Opening Range First Presented FVG AM | Exact `"tethered"` rule linking the AM Opening Range (`09:30–10:00 NY`?) to the first presented FVG is unquantified. | (a) First M1 `BODY` FVG forming inside/overlapping AM OR with `<= X` ticks separation; (b) keep disabled. | Define OR start/end minutes (NY), `BODY` vs `WICK`, and max tether distance. |
| `#13` | Opening Range First Presented FVG PM | Exact PM Opening Range window and `"tethered"` rule unquantified. | (a) Mirror `#12` on PM window (`13:30–14:00 NY`); (b) keep disabled. | Define PM OR window (NY), `BODY` vs `WICK`, and max tether distance. |
| `#14` | NY Lunch Macro to PM Continuation | NY Lunch Macro (`12:00–13:00 NY`) absolute block is enforced, but the exact PM continuation trigger is unquantified. | (a) Sweep of Lunch H/L + M1/M5 MSS + FVG after `13:30 NY`; (b) keep disabled. | Specify post-lunch sweep source, trigger TF, and latest entry minute. |
| `#17` | Venom | Exact fang spacing (range/time between first & second leg) and bearish symmetry unquantified. | (a) Explicit consolidation duration + double sweep + displacement FVG spec; (b) keep disabled. | Keep **disabled** until quantitative fang spacing & invalidation are supplied. |
| `#18` | Judas Swing Entry | Exact Asian Range timezone/hours (NY `20:00–00:00` vs UTC `00:00–06:00` vs Tokyo) and London sweep window unspecified. | (a) `20:00–00:00 NY` range swept `02:00–05:00 NY` + MSS + FVG; (b) UTC Asian session; (c) keep disabled. | Specify exact Asian Range clock (`America/New_York` vs `UTC`), DST rule, and entry trigger. |
| `#21` | Suspension Block Inversion | Exact 3-bar Suspension Block identification rule (gap thresholds on both sides of candle) awaits sign-off. | (a) Both upper & lower volume/body imbalances around middle candle + close inversion; (b) keep disabled. | Define exact top/bottom gap formulas (`BODY` vs `WICK`), min gap ticks, and inversion TF. |

---

## Notes
- **Implemented & hardened models (10, PAPER-verified)**: `#1, #4, #5, #6, #7, #8, #9, #19, #20, #22`.
- **Filter-only (2, never standalone triggers)**: `#15` (LRLR), `#16` (high-resistance filter, `PAPER_ONLY_HEURISTIC_UNAPPROVED`).
- **Gemini Skill unchanged**: `skill/master-v6/SKILL.md` remains unmodified.
