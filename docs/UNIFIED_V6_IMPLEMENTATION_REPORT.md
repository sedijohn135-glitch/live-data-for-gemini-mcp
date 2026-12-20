# Unified MULTISNIPER07 v6.0 (v6.1 Contract) — Local Paper Implementation Report

> **STATUS: LOCAL PAPER TESTING ONLY — NOT READY FOR PRODUCTION CUTOVER OR GEMINI INSTALLATION**
> Defaults verified untouched: `ZF_V6_MODE=paper`, `ZF_V6_LIVE_ENTER_NOW=false`, `CONFIRMATION_ALLOW_LEGACY_V6=false`.
> Zero pushes, zero Railway deploys, zero live Telegram entry sends, zero broker orders, `skill/master-v6/SKILL.md` untouched, V13 untouched.

## 1. Checkpoints (Local Only, Branch `arena/8b9eaf3d-live-data-for-gemini-mcp`)

| Checkpoint | Commit | Scope | Recovery |
|---|---|---|---|
| Base (pre-existing) | `3571549` | Upstream branch base | `git reset --hard 3571549` |
| Pre-integration | `a458b94` | Prior uncommitted `zf_v6` + audit docs (36 files) | `git reset --hard a458b94` |
| Phase 1 | `dd80750` | Canonical 22-model registry, v6.1 contract, 33-module policy matrix, `003_unified_v6.sql` (11 files) | `git reset --hard dd80750` |
| Phase 2 | `1e63602` | `shared_facts.py`, `agent_bridge.py`, `unified_authority.py` (3 files) | `git reset --hard 1e63602` |
| Phase 3 | `8cd0ead` | `event_stream.py`, `outbox.py`, `post_signal.py`, unified `main.py` wiring (4 files) | `git reset --hard 8cd0ead` |
| Phase 4 | *(this commit)* | `test_unified_v6.py`, `test_zf_v6.py` v6.1 update, bug fixes, `UNIFIED_AGENT_GATE_MATRIX.json`, draft docs | `git reset --hard HEAD` |

## 2. Canonical Model Registry (`SKILL.md` §07.B)

- **Implemented & Positive+Negative Tested (10 models)**: `#1` ICT 2022, `#4` Turtle Soup (Immediate), `#5` Turtle Soup Deferred + Rejection, `#6` London Silver Bullet, `#7` AM Silver Bullet, `#8` PM Silver Bullet, `#9` OTE (`0.618–0.790`, deep `0.705–0.790`), `#19` CISD (wired to `detect_cisd()`), `#20` Breaker Block, `#22` PO3 (AMD).
- **Filters Only (2 models, fail closed as primary)**: `#15`, `#16`.
- **Unimplemented / Fail Closed (10 models)**: `#2, #3, #10, #11, #12, #13, #14, #17, #18, #21` (explicitly tested in `test_unified_v6.py` test #40; zero fallback to `authorized_execution_boundaries`).

## 3. Agent & Gate Integration

- **33 modules integrated**: all 32 agents in `confirmation/agents/__init__.py::ALL` + `confirmation/agents/supervisor.py`.
- Full machine-readable matrix: `docs/UNIFIED_AGENT_GATE_MATRIX.json` (33 modules, 22 models, 14 conflicts, 32 `GATE_KEYS` + 30 `zf_v6` gates + runtime checks).
- Single unified authority: `zf_v6/unified_authority.py` (`UnifiedV6Pipeline`). Legacy `confirmation/agents/final.py` retained solely for V13/legacy compatibility.

## 4. Phase 4 Bugs Found & Fixed During Testing

1. `zf_v6/shared_facts.py`: `C10_TRAP_SCORE_FORMULA` string aligned with `zf_v6/conflicts.py` (`PROPOSED_9_COMPONENT_PAPER_ONLY`).
2. `zf_v6/agent_bridge.py`: populated `data["specs"]` and `data["available"]` before calling `confirmation.agents.quality`.
3. `zf_v6/shared_facts.py`: `evaluate_ilos_v2()` checks both finalized M1 and M5 bars so objective collection completes on the first closed M1 without waiting for an enclosing M5 close.
4. `zf_v6/models.py`: Model #5 (`Turtle Soup Deferred + Rejection`) tightened `body_out` to require the entire candle body (`max(open, close) <= pda_lo` for SHORT, `min(open, close) >= pda_hi` for LONG) outside the PDA.
5. `main.py`: `_run_watch_v6()` moved mixed flat-arg + `execution_json` rejection before `await resolve_symbol(symbol)` so invalid calls fail fast without touching broker lookup.

## 5. Replay Latency Benchmark (SYNTHETIC, Local Memory + SQLite)

200 sequential unified evaluations (33 modules + canonical v6.1 gates + Decimal RR + SQLite persistence):
- `feed_lag_ms` (synthetic input): `p50=5.0`, `p95=5.0`, `p99=5.0`, `max=5.0`
- `process_ms` (real local CPU): `p50=2.519`, `p95=2.637`, `p99=3.125`, `max=3.658`
- `broker_to_dispatch_ms`: `count=0` (suppressed in `paper` mode — live Telegram/broker network latency **NOT** measured locally)

## 6. Pending Live Verification & Production Cutover Blockers

1. **Operator sign-off on `C01`–`C14`** (currently `paper_c01_c14` dev profile is active only in `paper` mode and ignored in `live` mode).
2. **Live IC Markets `tickSize` check** (`ctrader.py:274` currently keeps `tick_size_verified=False`).
3. **`requirements.txt` Python compatibility** (`ngrok==1.8.0` requires Python >= 3.12; local test venv is 3.11.2).
4. **Railway Volume** for persistent SQLite storage across restarts (`railway.json` has no volume configured).
5. **Gemini Custom Gem Section 4 update** (draft in `docs/GEMINI_SKILL_SECTION_4_REPLACEMENT.md`, marked `NOT READY FOR INSTALLATION`).
6. **Live `paper` soak test** against real IC Markets tick stream and Telegram latency measurement before flipping `ZF_V6_MODE=live` / `ZF_V6_LIVE_ENTER_NOW=true`.
7. **Remaining 10 unimplemented models** (`#2, #3, #10–#14, #17, #18, #21`) — either implement with full tests or formally restrict allowed Gemini models.
