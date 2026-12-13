# HANDOFF 2: remove the Old Sniper bot, add V13 to the factory

The owner decided this on 13 Dec 2026: "Old Sniper të fshihet komplet nga boti; V13 të shtohet te fabrika."

## Rules (never break)
- The owner is a non-technical trader. Write to them in Albanian, in simple words.
- The bot never trades: no orders, no execution, no MT5 link for trading, and it never modifies or closes
  positions. Telegram is the owner's bridge; they enter by hand in MT5 Mobile only if they decide to.
- No ENTER NOW without a score, evidence and risk notes. No single agent decides an entry. The Final Decision Agent
  never ignores a hard invalidation.
- Quality over speed, but never so strict that every real setup is blocked. Don't rewrite what works.
- **Tests.** After each phase:
  - all test files pass;
  - `ruff check --select E,W,F --line-length 120 confirmation test_confirmation.py` is clean (main.py has 43 old
    errors: don't add any).
- **Merging.** Merge into `claude/wizardly-keller-kal05c` (Railway deploys every merge). Then check the Railway logs
  for "multi-agent confirmation on" and "cTrader ready".

## Phase 7: remove the Old Sniper bot
- **Delete from `main.py`:**
  - the MCP tools `watch_old`, `clear_old` and `get_old_status` (`_run_watch_old`, `_run_clear_old`,
    `_run_old_status` and their `tool(...)` lines, around line 1289-1337);
  - the loop's `await old.step(...)` (around line 896);
  - every mention of Old in the server instructions (around line 397-410) and in the `watch_v13` docstring
    ("setup goes to watch_old ...", around line 1361).
- **Delete elsewhere:**
  - the README section "Skill-i `old-sniper` ...";
  - the old-sniper skill files, if they are in the repo;
  - the Old bot's checks in `test_old.py`.
- **Keep old.py's shared helpers.** The factory and V13 import them:
  - `flip`, `last_swing`, `CHASE_R`, `FOLLOW`, `result`, `trade_bar`, `trade_text`, `flush`;
  - the importers are `confirmation/after.py`, `agents/structure.py`, `agents/risk.py`, `confirmation/__init__.py`,
    `orchestrator.py`, `v13.py` and `main.py`.
  - In `old.py`, remove only the bot (`register`, `step`, its status and its texts).
  - Grep that nothing still imports a deleted name.
  - Any helper checks in `test_old.py` move to `test_confirmation.py`.
- **Stored state:** state.json may still hold `root["old"]`. Ignore it, or drop it on load; never crash on it.

## Phase 8: V13 into the factory
- **Converter.** Add `from_v13(symbol, watch, sc)` next to `from_v6` in `confirmation/__init__.py`. It turns a V13 setup
  into the intake format:
  - side, entry zone, SL, TPs;
  - `kurthi_extreme` as the invalidation level, if it fits.
  - See `v13.register(root, symbol, digits, bid, now, side, kurthi_extreme, entry_zone_low, entry_zone_high, sl,
    tps, ...)`.
- **Hooks.**
  - `_run_watch_v13` calls the confirmation's register for V13, the way `watch_v6` calls `confirmation.on_register`.
  - `_run_clear_v13` cancels only the V13 setups.
- **Sources stay apart.** Key the records by source (e.g. `V13-` in the setupId).
  - A new V13 analysis replaces only that symbol's older V13 setups.
  - `clear_v13` never cancels the v6 setups of the same symbol, and v6 never cancels V13's.
- **One voice.**
  - While the factory runs live, V13's own Telegram is muted, exactly like v6: pass `confirmation.muted(telegram)` to
    `v13.step` (around main.py line 901). Its HYR TANI at the first touch would bypass the multi-agent decision.
  - In simulation mode V13 keeps sending.
- **Intake.** The intake checks (RR, zone width, SL side, age) must accept V13's real setups. A rejection must say
  why in the reply.
- **The owner sees the source.** The factory's Telegram header names it, e.g. "V13" or "V6".
- **Tests:**
  - a V13 setup through the simulator (`confirmation/simulate.py` registers through v6 today: add a V13 path);
  - `clear_v13` leaves v6 setups alone;
  - V13 is muted in live mode.
- **README:** the factory section says it serves master-v6 and V13.

## Phase 9: finish
Run all tests and ruff, merge, check the Railway logs, tell the owner in Albanian what changed, then delete this file.
