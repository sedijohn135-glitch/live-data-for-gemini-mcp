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

## Phase 8: DONE (V13 into the factory)
- `confirmation.from_v13` converts a V13 Zero Float setup (`V13-` setupId, `kurthi_extreme` invalidation when it fits),
  and `on_register_v13` / `on_clear_v13` keep V13 and v6 isolated per symbol.
- Factory Telegram headers display `V13` or `V6`; `confirmation.simulate.replay_v13` (`--v13`) replays V13 setups.
- In live mode only factory-tracked V13 setups (`st["factory"]`) have their own V13 Telegram messages muted
  (`v13_muted`), while pre-merge V13 setups and open trades keep notifying normally; in simulation mode all V13
  messages keep sending.

## Phase 9: finish
Run all tests and ruff, merge, check the Railway logs, tell the owner in Albanian what changed, then delete this file.
