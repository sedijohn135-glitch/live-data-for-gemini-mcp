# HANDOFF: continue the trading "factory" (Multi-Agent Confirmation Bot)

Written for the next AI coding agent. Read all of it before you change anything.
Where this file and the code disagree about today's behaviour, the code is right.

## 1. Who you work for

- The owner is a manual trader, not a programmer. They write Albanian, often with typos.
  **Always answer in Albanian, in simple words, short.** New Telegram texts for the owner: Albanian.
- They gave you autonomy on technical choices ("une te kerkova autonomi... une sdi rregulla"). Decide yourself;
  ask only about money, risk and merging.
- Two numbers are still missing (ask the owner): money per 1R, and monthly costs (AI tools + Railway).

## 2. Absolute rules (the owner's spec, never break)

> Ky bot nuk është bot trading-u. Ky bot nuk hap urdhra. Ky bot nuk bën auto-trading. Ky bot nuk lidhet me MT5 për
> execution. Ky bot nuk vendos BUY/SELL automatikisht. Telegram është ura ime. Unë marr mesazhin dhe hyj manualisht
> në MT5 Mobile vetëm nëse vendos vetë.

- Never open, create, modify or close an order or a position. No MT5 / broker execution code anywhere.
  `check_no_execution` in `test_confirmation.py` enforces it (allowed imports only): keep it passing.
- Never send ENTER NOW without score, evidence and risk notes. Never send a signal without a reason.
- No single agent decides the final entry. The final desk never ignores a hard invalidation.
- Quality over speed: better WAIT than a weak ENTER NOW, but not so strict that every real setup is blocked.
- Do not break existing code. No total rewrite without a reason.

## 3. Where things are

- The default branch `claude/wizardly-keller-kal05c` **is the live bot**: Railway deploys every change merged into it,
  automatically. Nothing else deploys.
- This file sits on branch `claude/relaxed-planck-vwa05h` (a draft PR that only adds this file). Make your own branch
  from it (e.g. `factory-staff`), push there, and open a PR into `claude/wizardly-keller-kal05c`. Close the draft PR
  once yours is merged.
- **Merge only when all 8 test files pass and the owner says yes.** If the live bot misbehaves after a merge, revert
  that PR on GitHub: Railway redeploys the previous version.
- Live settings on Railway (already set): `CONFIRMATION_SYSTEM_ENABLED=true`, `CONFIRMATION_MAX_SETUP_AGE_MINUTES=1440`.
  New features must work with their defaults; new env vars are optional.
- `main.py`: the server (cTrader feed, MCP tools, Telegram). The confirmation bot's dependencies are wired in the
  `CONFIRM` dict (around line 1482): state, save, quote, history(symbol, tf, count, bid, now), trend, news, telegram,
  ready, now, log_path. `history(symbol, tf, count, None, now)` works for any symbol (use it for the SMT partner).
- `confirmation/` package:
  - `contract.py`: `Spec`, `report()`, `not_applicable()`, `validate()`, `geo()` (the setup in BUY terms; `g.px(x)`
    converts back to real prices), `CORE`, `NEVER`, `SEVERE`, `follow_mode`.
  - `orchestrator.py`: `View` (a worker sees only the inputs listed in its SPEC), `call()` (a crashing worker becomes
    a FAIL with `AGENT_ERROR`), `evaluate(rec, snap, cfg, now)` runs the line.
  - `agents/`: one module per worker, each with `SPEC` and `run(ctx)`; `agents/__init__.py` lists `CORE7`, `BOARD`,
    `SPECIALISTS`, `ALL`.
  - `state.py`: the box (setups, journal, `ledger`, `score`); `apply()` saves `rec["board"]` (every worker's stance) at
    the last ENTER NOW / WAIT / AVOID after the touch.
  - `after.py`: follows after the decision (modes trade / hunt / retest `-RT` / outcome); `pay()` pays the ledger and
    the results table once per setup.
  - `market.py` (`snapshot`, `Market` cache), `config.py` (`Config`, `settings()`), `simulate.py` (`replay()` of a
    day), `__init__.py` (register, step, send loop, `status_text`, `health`, `AGENT_KEYS`).
- Tests (each prints a "passed" line): `python test_confirmation.py`, `python test_main.py`, `python test_v6.py`,
  `python test_core.py`, `python test_bot.py`, `python test_v11.py`, `python test_old.py`, `python test_v13.py`.
  Lint: `ruff check --select E,W,F --line-length 120 .`
- README section "Multi-Agent Confirmation (23 agjentë) mbi skenarët v6" (Albanian) explains the bot to the owner.

## 4. Today's line (23 workers) and the decision

intake → zone_touch → metrics (the candle mathematician) → 7 core (price_action, structure, liquidity, momentum, risk,
invalidation, session) + 7 board (patterns, htf, ltf, volatility, manipulation, false_confirm, historian) → quality →
consensus → final → inspector (turns a faulty ENTER NOW back into WAIT) → reporter. After the decision: manager
(trade health), `false_confirm.after_entry` (first 30 min), `manipulation.hunt` (after the SL / zone break).

- Consensus weights: price action 22, structure 20, liquidity 20, momentum 13, risk 15, session/news/spread 5,
  zone touch 5. Effective weight = weight × confidence × QC reliability.
- ENTER NOW needs every gate in `final.gates()`: quality OK, no hard block, touch OK, price action PASS, structure not
  against, liquidity PASS/CAUTION, momentum acceptable, RR PASS, ≥3 of the 5 core (`contract.CORE`) supporting,
  conflict allowed, confidence ≥ min, no major risk, against the H4 trend only with a reclaim, score ≥85 (≥75 when
  price action, structure and risk all support), no weak evidence, the board does not block (only when 3+ board
  members are against and they outnumber the supporters), not already sent.
- **Phase 1 must not change any decision.** `check_real_day` and `check_textbook` assert exact results.

## 5. The owner's model: a factory

- Every worker does **exactly one process**, fast and exact. Workers share information; no worker does another's job.
- **Përgjegjësi** (the supervisor) knows every process and does not produce. He owns the **combination** of the
  confirmations (consensus and final are his desks). He checks the work **from time to time, not always**, warns the
  worker whose work is crooked, **stops the line** when someone is stuck until it is fixed, and explains every error to
  the owner: the machine, the circumstances, or carelessness. A worker who keeps working badly is removed; the owner
  decides.
- The manipulation detector must be strong and smart, and cooperate with the others through shared facts.
- At the end the accountant counts the pieces. At month end the owner takes the money, pays the costs and keeps the
  profit.
- Goal: clean setups, so the owner enters MT5 comfortably.

## 6. The plan (approved by the owner: "shtoji të gjitha")

In this order. After each phase: all 8 test files pass, ruff is clean, commit, tell the owner in Albanian.

### Phase 1: one process per worker (no decision may change)
1. Split `agents/session.py` (time + news + spread + stale data) into 4 workers, same rules and numbers:
   - `session`, time only: session name; ROLLOVER 16:55–18:05 New York −20; FRIDAY_CLOSE Friday ≥16:00 NY −10;
     WEEKLY_OPEN Sunday 18–19 NY −10. Confidence 80.
   - `news`: high-impact USD news within 30 min → BLOCK `HIGH_IMPACT_NEWS`; 30–90 min → `NEWS_SOON` −25; no calendar
     → `NEWS_DATA_UNAVAILABLE`; non-USD symbol → not applicable. Confidence 90 with a calendar on a USD symbol,
     else 80.
   - `spread`: ≥4× baseline → BLOCK `ABNORMAL_SPREAD`; ≥2.5× → `WIDE_SPREAD` −20; no baseline → `SPREAD_NOT_JUDGED`.
     Confidence 85 when judged, else 80.
   - `feed`: data missing or older than 3 min → BLOCK `MARKET_STALE`. Confidence 80.
   - Each part outputs its `penalty`. Consensus rebuilds the old single voice (weight 5) exactly: score =
     clamp(100 − Σ penalties), capped at 30 if any part blocks; confidence = 80 + Σ(confidence − 80) of news, spread
     and feed; PASS ≥80 else CAUTION; recommendation NO_OPINION on PASS, else WAIT; reliability = the lowest of the 4.
     Add a test that the 4 parts combined equal the old session report on many inputs.
   - Update every reader of `session`: the CHECK notes in `final.py` (news and spread flags), MARKET_STALE in
     `quality.py` (now `feed`), `AGENT_KEYS`, the "23 agents" text, the README, and the tests (`check_specs` count,
     `check_session`, the "abnormal spread" case in `check_quality_rules`).
2. Move `manipulation.hunt()` (after the SL / zone break) into its own worker, `agents/hunter.py`; update `after.py`.
3. Move `false_confirm.after_entry()` (first 30 min after the entry) into its own worker (e.g. `agents/first30.py`).
4. New worker `agents/accountant.py` owns the books: move `after.pay()` there (ledger `box["ledger"][agent] =
   [right, wrong]`, results `box["score"]`) and add daily and monthly counters (Tirana time, `Europe/Tirane`).
5. `momentum` stays one process ("movement after the touch"): only reword its SPEC role.

Acceptance: every test passes unchanged, except the expected worker counts and names.

### Phase 2: shared facts and a smarter manipulation detector
- Each report may carry a `facts` dict; the orchestrator collects them into `data["facts"][worker]`; only workers with
  "facts" in their SPEC inputs read them.
- Liquidity publishes its pools and sweep (real prices), news its events, volatility and momentum the spike and the
  regime, structure its shift (CHoCH level), htf its levels, intermarket its SMT.
- Manipulation reads liquidity's pools from the facts instead of calling `liquidity.pools()` itself, and adds proof:
  HTF level swept +5, structure shift after the sweep +5, SMT divergence +10. News within ±15 min of the sweep → a
  note and confidence −10. Intermarket runs before manipulation.
- A test for each proof. If an old expected result changes, write why in the commit.

### Phase 3: intermarket (SMT) worker and daily guard
- SMT worker: DONE (`agents/intermarket.py`, key `intermarket`, on the board before manipulation; env
  `CONFIRMATION_SMT_PAIRS`, default `XAUUSD:XAGUSD,XAUUSD:EURUSD,BTCUSD:ETHUSD`, `off` disables; `Market.twin_m1`
  fetches the twins' M1, the orchestrator mirrors them like the setup's into `data["partners"]`). New extreme that a
  twin did not make → PASS, SUPPORT_ENTRY, `smt` IN_FAVOUR; no divergence → CAUTION, NO_OPINION; no twin data →
  NOT_APPLICABLE with needsMoreData. Never against. Phase 2: publish its `divergences` as facts for manipulation.
- Daily guard: DONE (`accountant.daily_guard`, added to the ENTER NOW text in `state.apply`: 2+ ENTER NOW lost
  today, Tirana date → "⚠️ ROJA DITORE", never a block).

### Phase 4: Përgjegjësi (the supervisor)
- Staff sheet: DONE (`supervisor.sheet(box, cfg.bench)`, computed from `box["ledger"]` every step and passed to
  `orchestrator.evaluate(..., staff)` as `data["staff"]`: earned weight 1 ± 0.3 after 30 cases, PROBATION under 45%
  (weight ×0.5, half a vote), BENCHED via env `CONFIRMATION_BENCH`, the walls never; consensus multiplies its WEIGHTS,
  final counts the core and board votes with it; /status lists the workers off weight 1 or not ACTIVE). Still to add:
  the spot checks' warnings in the sheet.
- Line stop: DONE (`agents/supervisor.py` `stuck` / `line`: a crashed worker or evaluation for ≥30 s → "⛔ LINJA U
  NDAL" once, then "✅ LINJA RINISI").
- Spot checks, about every 5 min per active setup, one worker in rotation: re-run gives the same answer, status and
  recommendation agree, every price it quotes is inside the real candle range; re-measure the zone touch and the
  liquidity sweep. A defect → a warning in that worker's file (no Telegram).

### Phase 5: post-mortems, gate costs, discipline, monthly report
- Post-mortem: DONE (`supervisor.snapshot` saves `rec["why"]` at the decision; `supervisor.post_mortem`, called when
  the accountant pays, sends "🔍 PËRGJEGJËSI · pse doli gabim" with causes MAKINË and RRETHANË). Still to add after
  Phase 4: PAKUJDESI from the spot checks, and the blame in the worker files.
- Gate costs: DONE (`final.GATE_KEYS`, output `failedKeys`; `supervisor.gate_costs` keeps `box["gates"][key] =
  [winners blocked, losers blocked]` for touched setups without an entry; shown in /status, /health and the monthly
  report).
- Discipline: DONE for the accuracy (`supervisor.discipline`: PROBATION → "📋 PËRGJEGJËSI · … në PROVË" once; 30 cases
  later still on probation → "🗳 … propozim: hiqe …" once; back above 45% → "✅ … doli nga prova"). Still to add with the
  spot checks: 3+ warnings in 7 days → PROBATION.
- Monthly report: DONE (`accountant.month_report`, sent once at the Tirana month change; production, results, R,
  money with the optional env `CONFIRMATION_MONEY_PER_R` and `CONFIRMATION_MONTHLY_COSTS`, the workers' record).
  After Phase 4, add each worker's earned weight, warnings and status to it, and the gate costs and proposals.

### Phase 6: finish
- Tests for every piece; a README section in Albanian ("Fabrika: punëtorët dhe Përgjegjësi"); ruff; all 8 test
  files; PR into `claude/wizardly-keller-kal05c`; the owner's yes; merge; delete this file at the end.

Staff after the plan: about 29 workers + 1 Përgjegjës (today 23).
