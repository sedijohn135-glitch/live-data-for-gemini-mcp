# Task: add `get_sniper_context` to the IC Markets MCP server

You built the **IC Markets Raw Data** MCP server (tools `get_prices`, `get_market_data`). The operator uses it with Claude to find single-price "0-float" sniper entries on XAUUSD (rules: the `gold-sniper-entry` skill + the ICT V17 prompt).

**Problem today:** for every analysis Claude re-types hundreds of candles from `get_market_data` into CSV and computes everything by hand. This takes 12–19 minutes (price moves meanwhile). It also caps the statistics at ~300 M5 candles, so the 0-float numbers are noisy.

**Goal:** add one new read-only tool, `get_sniper_context`. In one call (< 3 s, cached) it returns every number the analysis needs, pre-computed, as one compact JSON (target ≤ 10 KB). Claude then only does the judgment and writes the setup.

**Hard limits**
- Do not change the behaviour or output of `get_prices` / `get_market_data`.
- Read-only: never place, modify or cancel orders.
- Every number must come from IC Markets data (same Bid candles as now). Never interpolate or invent prices.
- Write a clear tool description: it is the only documentation Claude sees.

---

## 1. Conventions (must match the skill exactly)

- **Prices:** Bid OHLC, 2 decimals. *Points* = price units (1.00 = $1 on XAUUSD).
- **Time:** MT5 server time = New York + 7h (same as `time_zone=mt5_server`). Output every time as `MM-DD HH:MM` MT5. Candle time = open time.
- **Closed vs forming:**
  - Use only closed candles for ATR, swings, structure, displacement and statistics.
  - Use all candles, including the forming one, for "filled / taken / touched" checks.
- **Trading day** = MT5 00:00–24:00 (D1 exactly as the IC Markets MT5 chart).
- **Windows (MT5 time):**

  | Window | MT5 time | NY time |
  |---|---|---|
  | ICT Asian range | 02:00–07:00 | 19:00–00:00 |
  | Asia session | 01:00–09:00 | |
  | London KZ | 09:00–12:00 | |
  | London Silver Bullet | 10:00–11:00 | |
  | NY KZ | 14:00–17:00 | |
  | NY AM Silver Bullet | 17:00–18:00 | |
  | NY lunch | 19:00–20:00 | |
  | PM Silver Bullet | 21:00–22:00 | |

  NY midnight open = open of the 07:00 MT5 candle.
- **ATR(n)** = simple average of true range over the last n closed candles. Default n = 14.
- **Swing (k=2):** a high strictly greater than the 2 highs on each side (mirror for lows). A swing is **untaken** while no later candle has traded beyond it.
- **Range filter:** return PDAs and levels only within `range_atr_mult × ATR14(H1)` of the current Bid (default 3). Return at most 8 nearest per timeframe.

## 2. Tool signature

```
get_sniper_context(
  symbol: str = "XAUUSD",
  lookback_days: int = 20,          # history for the 0-float statistics
  range_atr_mult: float = 3.0,
  check_order: {side: "BUY"|"SELL", entry: float, placed_at: "MM-DD HH:MM", expires_at: "MM-DD HH:MM"} | null = null
)
```

Fetch D1, H4, H1, M15, M5, M1, plus W1 and MN1 for weekly/monthly levels. Cache history and update incrementally; do not re-download 20 days of M5 on every call.

## 3. What to compute

### 3.1 meta
- Bid, ask, spread, server time.
- Time of the last M1 candle; `market_open` = last M1 ≤ 5 min old.
- Current window name from the table above.

### 3.2 atr
- ATR14 for H1, M15 and M5.
- ADR = average range of the last 5 closed D1 candles.

### 3.3 levels / pools (liquidity)
- PDH/PDL, PWH/PWL, PMH/PML, today's high/low.
- Asian range H/L, London KZ H/L and NY KZ H/L (today); previous day's NY KZ H/L.
- Untaken swing highs/lows on M5, M15, H1 and H4.
- EQH/EQL clusters: untaken swings (M1/M5/M15) within `max(0.30, 0.05×ATR14(M15))` points of each other. Report the extreme level, member count, timeframes and times.
- Round numbers (xx00, xx50) in range.
- For every pool: `taken` (true/false) and the time of the first trade beyond it today.

### 3.4 pdas (per TF: H4, H1, M15, M5, M1)

**FVG (wick based, 3 candles c1, c2, c3)**
- Bullish if `High[c1] < Low[c3]`, zone `[High[c1], Low[c3]]`.
- Bearish if `Low[c1] > High[c3]`, zone `[High[c3], Low[c1]]`.
- Report the original zone, the unfilled part (checked with all candles after c3), CE (50%) and the 25/75% quadrants.
- Status:
  - `unfilled` / `partial` / `filled`.
  - `inverted` when a later closed candle's body closes beyond the far edge.

**Displacement candle**
- `range ≥ 2.0 × ATR10` of that TF. Flag `institutional` if `≥ 3.0 × ATR10`. Report the ratio.

**Order block**
- Bullish: last down-close candle before a displacement up that closes above the most recent swing high. Bearish: the mirror.
- Report the open (level), mean threshold (50% of body), high/low and status:
  - `valid`
  - `mitigated` (traded into)
  - `broken` (a close beyond the far side). A broken OB becomes a **breaker** with the opposite role.

**Propulsion block**
- Last opposing candle right before a displacement candle. Report its body and mean threshold.

**Strong zones (overlaps)**
- Price intersection of any unfilled H1/M15 FVG with any unfilled M5/M1 FVG or OB. Report the range and its members.

**Immediate rebalance**
- PDA edges or CEs where ≥ 2 candle price points (any OHLC, any TF) land within 0.20 points. Report the count.

### 3.5 structure (D1, H4, H1, M15, M5)
- Last swing high and swing low.
- Last BOS: a close beyond the last swing in trend direction.
- Last MSS/CHoCH: the first close beyond the last swing against the prior trend.
- Trend label: `bull` / `bear` / `unclear`.
- Report times and levels for each.

### 3.6 premium_discount
Position (0–100%) of the Bid inside each of:
- today's range
- previous day's range
- the current H4 dealing range (last H4 swing low ↔ swing high)
- IPDA 20/40/60-day high/low
- the weekly range

### 3.7 day_bias (Judas / midnight-open model, exact algorithm)

```
AH, AL = high/low of the Asian range (02:00-07:00 MT5); MO = open of the 07:00 candle
ssl_taken = today price traded below PDL, or (time >= 07:00) below AL
bsl_taken = today price traded above PDH, or (time >= 07:00) above AH
bias = UNCLEAR
for each CLOSED M15 candle from 07:00 (update ssl/bsl flags with that candle first):
    if bias != BULLISH and ssl_taken and close > max(AH, MO): bias = BULLISH
    elif bias != BEARISH and bsl_taken and close < min(AL, MO): bias = BEARISH
    elif bias == BULLISH and close < MO: bias = UNCLEAR
    elif bias == BEARISH and close > MO: bias = UNCLEAR
```

Return the current bias, AH, AL, MO, `ssl_taken`, `bsl_taken`, and every transition (time, close, new bias).

### 3.8 runs_today
Pools taken today, in time order (e.g. `PDL 03:00`, `EQL 3631.39 15:05`, `PDH 15:40`).

### 3.9 zero_float (core statistics, M5, last `lookback_days`)

For every M5 swing level L (k=2):
- For a swing **low**: `sgn = +1`, `x = low`, `y = high`.
- For a swing **high**: `sgn = −1`, `x = high`, `y = low`.
- `A` = ATR14(M15) known at the test time (last closed M15 before the test candle). Thresholds:
  - `B = 0.20·A` (approach)
  - `RV = 0.50·A` (reversal)
  - `S = 0.50·A` (break)

```
first test j = first index >= i+k+1 with sgn*(L - x[j]) >= -B
measure from q=j onward:
    m = running max of sgn*(L - x[q])            # how far beyond L (negative = stopped before L)
    if m > S: BREAK; stop                         # check the break first
    if sgn*(y[q] - (L - sgn*m)) >= RV: REV with d = m; stop
second test (only after a REV) = first index p > q_rev with sgn*(L - x[p]) >= -B; measure the same way
tests still unresolved (neither REV nor BREAK) at the end of the data are not counted
```

Report:
- Counts: first tests (REV / BREAK) and second tests (REV / BREAK).
- Quantiles of first-test `d/A` over REVs: p10, p25, p30, p50, p75, p90, max.
- Entry table for offsets `e/A ∈ {-0.20, -0.15, -0.10, -0.07, -0.05, -0.03, 0, 0.05, 0.10, 0.15, 0.20}`. For each offset:
  - `fill%` = share of REVs with d ≥ e
  - `win%` = REV fills / (REV fills + all BREAKs)
  - `avg_float` and `max_float` = mean and max of (d − e) over fills, in A units and in points at the current ATR14(M15)
- **Recommended single entry:** `e* = p30` of first-test `d/A` (fills about 70% of reactions). Give it in points at the current ATR, with its fill%, win% and avg/max float.
- The same block split by window (Asia / London / NY) when n ≥ 30.

Negative `e` means *before* the level:
- BUY at a sell-side pool: entry = L + |e|.
- SELL at a buy-side pool: entry = L − |e|.

### 3.10 news
High-impact USD events in `[now − 60 min, now + 180 min]`, with MT5 time, title and impact.
- Use a calendar source you are allowed to use, configured by env var / config.
- If it fails, return `news_status: "unavailable"`; never return an empty list as if there were no news.

### 3.11 order_check (only when `check_order` is given)
Return one status for the pending order:
- `untouched`
- `filled` (with time)
- `first_test_missed`: since `placed_at`, price came within `B` of the entry and then moved `RV` away from it without filling. **The operator's rule: cancel.**
- `expired`: now is past `expires_at`.

## 4. Output shape (example keys)

```json
{"meta":{...},"atr":{...},"levels":{...},"pools":[...],"pdas":{"H1":[...],"M15":[...]},
 "strong_zones":[...],"structure":{...},"premium_discount":{...},"day_bias":{...},
 "runs_today":[...],"zero_float":{...},"news":{...},"order_check":{...}}
```

Keep it compact: no raw candle dumps, numbers rounded to 2 decimals (ratios to 3).

## 5. Tests (must pass before you finish)

1. **Unit tests** with small synthetic candle lists:
   - FVG detection, fill and inversion
   - swings
   - day-bias transitions
   - zero-float REV/BREAK, including a candle that hits both the break and the reversal thresholds (the break must win)
2. **Regression on real data.** Fetch XAUUSD M5/M15 from `12-01 13:10` to `12-02 17:25` MT5 (2026) and check:
   - `day_bias` on 12-02: AH 3606.47, AL 3570.77, MO 3601.48. Transitions: 07:15 BULLISH (close 3613.81), 08:00 UNCLEAR (3596.89), 08:30 BULLISH (3613.02).
   - With the points variant of 3.9 (`B=1.0`, `RV=3.0`, `S=3.0`, k=2) on M5 of that range:
     - first tests 74 → REV 63 / BREAK 11
     - second tests 63 → REV 36 / BREAK 27
   - M15 bullish FVG with c1 = `12-02 15:00`: zone 3639.91–3645.42. By 17:30 it is filled and inverted (M15 17:15 closed 3639.80).

   If a number differs, find out why. Report it if the difference comes from the source data rather than from your code.
3. **Speed:** a warm-cache call runs in < 3 s. Print the JSON size.

When done, give the operator a short summary in Albanian: what the tool returns, how to call it, and the test results.
