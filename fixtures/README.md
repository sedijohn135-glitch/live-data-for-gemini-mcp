# XAUUSD reference candles (IC Markets, Bid OHLC)

Source: IC Markets Raw Data connector (`get_market_data`, time_zone=mt5_server), captured 2026-12-02.
Times are candle OPEN times in MT5 server time (New York + 7h), format `MM-DD HH:MM`, year 2026.

Only CLOSED candles are included. Cross-checked by aggregation:
- M5 → M15: 0 mismatches
- M15 → H1: 0 mismatches
- M1 → M5: 0 mismatches

Use these files as fixtures for the regression tests in §5 of CLAUDE_CODE_TASK_sniper_context.md:
- day bias on 12-02
- zero-float counts on M5 (12-01 13:10 → 12-02 17:25)
- M15 FVG 3639.91–3645.42

`XAUUSD_M1_2026-12-04.csv`: XAUUSD M1 (Bid) of 2026-12-04 14:00-21:59 UTC from the cTrader history route; `t` = candle
open time in UTC ms. The day of the operator's v6 Scenario A (LONG 3708-3715) and B (SHORT 3779-3787); used by
`test_v6.py`.
