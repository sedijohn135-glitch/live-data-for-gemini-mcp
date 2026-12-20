# MULTISNIPER07 v6.0 — Zero Float Live Execution Engine Audit & Conflict Report

Generated for repository `sedijohn135-glitch/live-data-for-gemini-mcp` (baseline commit `3571549`).
`skill/master-v6/SKILL.md` is preserved completely untouched; Section 4 replacement text is delivered separately in `docs/GEMINI_SKILL_SECTION_4_REPLACEMENT.md`.

## 1. Phase 1 Rule-to-Code Audit Matrix (Pre-Upgrade Baseline vs Post-Upgrade Engine)

| Strategy Area / Rule | Canonical Source | Baseline Implementation | Baseline Status | Post-Upgrade Module (`zf_v6/` & repo) |
|---|---|---|---|---|
| **Manual execution only (no broker orders)** | User constraint, `config.yaml` | Read-only cTrader WS client; `confirmation/` import allowlist | `IMPLEMENTED` | Preserved — ZERO order/broker execution code anywhere |
| **Remove M1 +0.5R fixed close entry** | Phase 2 | `v6.py:MOMENTUM_R=0.5`, `confirmation/agents/momentum.py:84-88` (+10 bonus) | `CONFLICTING` | **REMOVED** from `v6.py`, `confirmation/__init__.py`, `confirmation/agents/momentum.py` |
| **Remove H4 30-bar-only authorization** | Phase 2 | `main.py:v6_trend` (`h4[-1].close > h4[-31].close`) | `CONFLICTING` | **REMOVED** from `v6.py` entry path; HTF is context input only in `zf_v6/engine.py` |
| **Review 3h `MOMENTUM_WINDOW` override** | Phase 2 | `v6.py:MOMENTUM_WINDOW = 3*HOUR` silently expired touched setups | `CONFLICTING` | **REMOVED**; lifecycle strictly follows contract `valid_until` / `not_after` |
| **Versioned execution contract & AST combinators** | Phase 3 | Flat `watch_v6` floats + optional booleans | `MISSING` | `zf_v6/contract.py`, `zf_v6/conditions.py`, `get_v6_contract_schema`, `docs/watch_v6_execution_contract.schema.json` |
| **Legacy scenario non-executability** | Phase 3 | Legacy `watch_v6` could fire `HYR TANI` | `CONFLICTING` | Tagged `legacy_v0` / `legacyContract=True`; blocked in `v6.py`, `confirmation/__init__.py`, `confirmation/agents/final.py` (`allow_legacy_v6=False`) |
| **Live Bid/Ask/Spread/Tick TS/Specs/Event loop** | Phase 4 | `ctrader.py` dropped tick `timestamp`, `pipPosition`, `tickSize`, no callbacks; 10s poll | `PARTIALLY_IMPLEMENTED` | `ctrader.py` (`tick_meta`, `symbol_specs`, `add_spot_listener`, `connected_at_ms`, `last_event_ms`), `zf_v6/market_feed.py`, `main.py:zf_v6_event_loop` |
| **Forming vs finalized candle separation** | Phase 4 | Partial in `v6.py` / `core` | `PARTIALLY_IMPLEMENTED` | `zf_v6/market_feed.py:closed_only` enforces `closed and close_ms <= now_ms` before every gate |
| **ASK for BUY / BID for SELL executable quotes** | Phase 4, 13 | `v6.py` Bid-only quotes & RR | `MISSING` | `zf_v6/market_feed.py:executable_quote`, `zf_v6/risk.py` |
| **Feed gap/stale/disconnect/out-of-order block** | Phase 4 | Absent in `v6.py`; partial in `confirmation/agents/feed.py` | `PARTIALLY_IMPLEMENTED` | `zf_v6/market_feed.py:check_data_health` blocks entry on any anomaly |
| **DST-aware NY strategy clock & Tirane display** | Phase 4 | `ZoneInfo` used in `v6.py` | `IMPLEMENTED` | `zf_v6/market_feed.py:session_state`, `format_dual_ts`, `KILL_ZONES`, `SILVER_BULLETS`, `MACROS`, `OPENING_RANGES` |
| **ILOS thesis/objective/lock/Conviction C guard** | Phase 5 | None | `MISSING` | `zf_v6/engine.py:_evaluate_ilos`, `_compute_live_conviction`, SQLite `zf_setups` |
| **Module 02: 6 Trap Types (observable proxies)** | Phase 6 | None | `MISSING` | `zf_v6/trap.py` (states `ENGINEERING`/`ACTIVE`/`COMPLETE`, Type 4 & Type 6 rejection) |
| **Module 03: Collection 3/3 + Shadow Delta + Grades A-D** | Phase 7 | Partial M1 sweep only in `v6.py`; SELL-side flip bug in `confirmation/agents/liquidity.py:77` | `PARTIALLY_IMPLEMENTED` | `zf_v6/collection.py` (ordered 3/3, doji-safe Shadow Delta, non-standalone, C09/C14 guarded) + fixed `liquidity.py` SELL flip |
| **Module 05: Non-repainting structure + 7 provenance fields** | Phase 8 | `v6.py:_mss_displacement` scanned anywhere w/o post-sweep/FVG/provenance | `PARTIALLY_IMPLEMENTED` | `zf_v6/structure.py` (`confirmed_swings`, `detect_structure_events`, `detect_cisd`, 7-field provenance) |
| **Opposing FVG / body-close IFVG lifecycle** | Phase 9 | `v6.py` checked unordered closes; SELL-side flip bug in `confirmation/agents/price_action.py:55` | `PARTIALLY_IMPLEMENTED` | `zf_v6/fvg.py` (`FRESH`/`PARTIALLY_MITIGATED`/`FULLY_MITIGATED`/`INVERTED`/`FAILED_INVERSION`/`RECLAIMED`, Type 4 check) + fixed `price_action.py` SELL flip |
| **Module 06: Single real PDA zone & breaker precedence** | Phase 10 | Only zone low/high in `v6.py` | `MISSING` | `zf_v6/pda.py` |
| **Module 07: 22-model registry & 3-part separation** | Phase 11 | None | `MISSING` | `zf_v6/models.py` (10 `IMPLEMENTED`, 10 `NEEDS_CLARIFICATION`, 2 `FILTER_ONLY`; `MISSED_ENTRY` guard; see §3) |
| **Zero Float atomic gate evaluation** | Phase 12 | `confirmation/agents/final.py` added 60s hold + new M1 + 0.5 ATR live acceptance | `CONFLICTING` | `zf_v6/engine.py` evaluates all 30 gates atomically with zero extra momentum/candle/delay |
| **SL/TP/RR exact Decimal & ADDITIONS 3 dynamic SL** | Phase 13 | Float arithmetic, Bid-only RR, no BTC/XAU dynamic SL checks | `PARTIALLY_IMPLEMENTED` | `zf_v6/decimal_utils.py`, `zf_v6/risk.py` (BTCUSD `$50-$150` / max `1.2%`; XAUUSD `10-20` / `25-30` pip w/ C13) |
| **ADDITIONS 3 Rule 4 permanent M5/M15 invalidation** | Phase 14 | `v6.py` & `invalidation.py` checked M5 only; no same-ts race guard | `PARTIALLY_IMPLEMENTED` | `zf_v6/engine.py:_evaluate_invalidation`, gate `29_no_same_ts_invalidation_race`, `POST_CONFIRM_INVALIDATED` |
| **Concise Telegram signal + persistent dedup** | Phase 15 | Verbose multi-line template; JSON `sent` list capped at 500 | `PARTIALLY_IMPLEMENTED` | `zf_v6/engine.py:format_telegram_signal` + SQLite `UNIQUE (setup_id, setup_version, execution_event_key)` |
| **SQLite persistence + migrations** | Phases 3, 5, 15, 16 | Single `DATA_DIR/state.json` | `MISSING` | `zf_v6/db.py` + `migrations/001_initial_zf_v6.sql` & `002_evidence_snapshots.sql` (WAL mode) |
| **Tick/OHLC replay + 0.5R diff + 19 edge scenarios** | Phase 16 | `backtest/v6_confirmations.py` (OHLC only) | `PARTIALLY_IMPLEMENTED` | `zf_v6/replay.py` (`intrabar_ordering_verified=False` for OHLC, `True` for ticks) + `test_zf_v6.py` |
| **Production cutover safety gate** | Phase 16 | N/A | N/A | `ZF_V6_MODE=paper` and `ZF_V6_LIVE_ENTER_NOW=false` by default |

## 2. Phase 17 Strategy Ambiguities & Conflicts (Fail-Closed Until Approved)

All 14 conflicts are encoded verbatim in `zf_v6/conflicts.py`. None are resolved silently.

| ID | Title | Source Locations | Severity | Default Runtime Behavior |
|---|---|---|---|---|
| `C01_MIN_RR` | Minimum RR `1:3` vs `1:2` (and target TP1/TP2/DOL) | 07.A #5, 07.D, ADDITIONS 3 #5 | `HARD_GATE` | `CONFLICT_UNRESOLVED` unless explicit |
| `C02_SINGLE_VS_MULTI_MODEL` | Single primary model vs multi-model examples | 07.B, ADDITIONS 2 | `HARD_GATE` | Strict single integer `1..22` enforced |
| `C03_MSS_TIMEFRAME_OP` | `M1/M5` MSS: `AND` vs `OR` | ADDITIONS 2, 3 #3, 03.A, 07.A | `HARD_GATE` | `CONFLICT_UNRESOLVED` if `UNRESOLVED` |
| `C04_INVALIDATION_TIMEFRAME_OP` | `M5/M15` invalidation: `AND` vs `OR` | ADDITIONS 3 #4 | `HARD_GATE` | `CONFLICT_UNRESOLVED` if `UNRESOLVED` |
| `C05_DISPLACEMENT_DEFINITION` | Quantitative ATR multiple / body ratio / FVG min size undefined | 03.A, 06.A, ADDITIONS 3 #2 | `DEFINITION` | `CONFLICT_UNRESOLVED` unless explicit |
| `C06_MSS_SWING_DEFINITION` | MSS fractal width `k` and internal vs external rule undefined | 03.A #3, 05.B | `DEFINITION` | `CONFLICT_UNRESOLVED` unless explicit |
| `C07_FVG_BOUNDARY_BODY_VS_WICK` | FVG boundary: body gap vs wick gap | 06.A #4, 07.B #1, `core.fvg_at` | `DEFINITION` | `CONFLICT_UNRESOLVED` unless explicit |
| `C08_SHADOW_DELTA_TIMEFRAME` | Shadow Delta TF & zero-body doji threshold undefined | 03.A, Iron Rule #16, 6.4, ADDITIONS 3 #3 | `DEFINITION` | `CONFLICT_UNRESOLVED` unless explicit |
| `C09_CONVICTION_B_HTF_ALIGNMENT` | Grade B without HTF alignment (03.B) vs Conviction B requiring HTF alignment (07.E) | 03.B, 07.E | `HARD_GATE` | `CONFLICT_UNRESOLVED` unless explicit |
| `C10_TRAP_SCORE_FORMULA` | 9-point Trap Score (`7-9/9`) rubric undefined | 7.1, 7.3, ADDITIONS 2 | `HARD_GATE` | `CONFLICT_UNRESOLVED` if `trap_score` set without resolution |
| `C11_SL_BEYOND_PDA_VS_SWEEP` | SL beyond PDA (07.A #4) vs beyond trap/sweep extreme + spread | 07.A #4, 07.C/D, Iron Rule #11, ADDITIONS 3 #5 | `HARD_GATE` | `CONFLICT_UNRESOLVED` unless explicit |
| `C12_KILL_ZONE_WINDOWS` | Overlapping NY Pre-Open / KZ / Last Hour macro boundaries | 00 §3.4, §3.8, §3.10, §3.11 | `PARAMETER` | Explicit `allowed_kill_zones` enum required |
| `C13_XAUUSD_PIP_SIZE` | XAUUSD pip convention (`$0.10` vs `$0.01` vs `$1.00`) | ADDITIONS 3 #5, 07.D, cTrader `pipPosition` | `PARAMETER` | `CONFLICT_UNRESOLVED` unless explicit |
| `C14_MODULE_03_VS_05_ORDER` | Module 03 Shift vs Module 05 post-collection circularity | 03.A #3, 05.B | `DEFINITION` | Non-circular: Sweep -> Disp+FVG -> Post-sweep MSS -> Module 05 delivery |

## 3. 22-Model Registry Classification (`zf_v6/models.py`)

Current inventory, cross-checked against `skill/master-v6/SKILL.md` §07.B and `zf_v6/models.py`:

- **IMPLEMENTED (10):** #1 ICT 2022; #4 Turtle Soup; #5 Turtle Soup Deferred + Rejection; #6 London Silver Bullet; #7 AM Silver Bullet; #8 PM Silver Bullet; #9 OTE; #19 CISD; #20 Breaker Block; #22 Power of 3 (PO3).
- **NEEDS_CLARIFICATION (10 — fail-closed):** #2 Market Anchor Buy/Sell ATH; #3 ICT Price Action Model 2 Amplified; #10 IOFED; #11 Smart Money Three-Stage Staging ATH; #12 Opening Range First Presented FVG AM; #13 Opening Range First Presented FVG PM; #14 NY Lunch Macro to PM Continuation; #17 Venom; #18 Judas Swing Entry; #21 Suspension Block Inversion.
- **FILTER_ONLY (2 — context/avoidance filters, never standalone entry triggers):** #15 Low Resistance Liquidity Run; #16 High Resistance Conditions.

`IMPLEMENTED` describes code support and does not imply operator approval, broker-data verification, production validation, or live readiness. The registry and model behavior tests remain the source of truth; the inventory above is not a separate approval list.

## 4. Cutover Checklist Before Enabling Live `ENTER NOW`

Production remains gated by default:
- `ZF_V6_MODE=paper`
- `ZF_V6_LIVE_ENTER_NOW=false`
- `CONFIRMATION_ALLOW_LEGACY_V6=false`

Do NOT set `ZF_V6_MODE=live` and `ZF_V6_LIVE_ENTER_NOW=true` until:
1. Operator explicitly signs off resolutions for `C01`–`C14` (especially `C01_MIN_RR`, `C03_MSS_TIMEFRAME_OP`, `C04_INVALIDATION_TIMEFRAME_OP`, `C07_FVG_BOUNDARY_BODY_VS_WICK`, `C09_CONVICTION_B_HTF_ALIGNMENT`, `C11_SL_BEYOND_PDA_VS_SWEEP`, `C13_XAUUSD_PIP_SIZE`).
2. `docs/GEMINI_SKILL_SECTION_4_REPLACEMENT.md` is installed into the Gemini Custom Gem so `watch_v6` receives full `execution_json` payloads.
3. Paper validation on live IC Markets cTrader ticks confirms exact `pipPosition`/`tickSize`, zero premature/duplicate signals, and acceptable latency.
