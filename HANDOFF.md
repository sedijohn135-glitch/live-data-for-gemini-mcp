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
  - `ruff check --select E,W,F --line-length 120 confirmation test_confirmation.py` is clean (main.py has 40 old
    errors: don't add any).
- **Merging.** Merge into `claude/wizardly-keller-kal05c` (Railway deploys every merge). Then check the Railway logs
  for "multi-agent confirmation on" and "cTrader ready".

## Phase 7: DONE (Old Sniper bot removed)
- The tools `watch_old` / `clear_old` / `get_old_status`, the loop step, the README section, the old-sniper skill
  files and `test_old.py` are gone. A stored `root["old"]` is dropped on load (it is no longer in `STATE_KEYS`).
- `old.py` keeps only the shared helpers (`ensure_state(root, key)`, `flip`, `last_swing`, `trade_bar`, `result`,
  `management`, `trade_text`, `flush` and their constants). Their checks are in `test_v13.py`
  (`check_shared_helpers`).
- The V13 skill now sends Turtle Soup Deferred setups to `watch_v6` (Scenario A), so the factory confirms them.
  Its zip was rebuilt.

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
    `v13.step` (around main.py line 892). Its HYR TANI at the first touch would bypass the multi-agent decision.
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
