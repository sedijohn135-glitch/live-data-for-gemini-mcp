# Task: XAUUSD sniper bot — Phase 1 research (backtest), then paper trading

## Context

The operator trades XAUUSD with ICT concepts. He runs a service on Railway that uses the cTrader Open API on his IC Markets account.

The goal is a **deterministic bot**: Python only, no LLM calls, no Anthropic API key. It detects one well-defined setup every day, places limit orders with tight risk and manages them. It runs while the operator is away.

The only exception is hybrid mode (§6H): the bot wakes the operator's own Claude cloud scheduled task through its per-task trigger URL, which runs on his subscription.

**ONE service only (Railway credits).**
- Everything live runs inside the **existing IC Markets MCP server deployment** on Railway. Do not create a second Railway service or worker.
- The detector, the Telegram sender and the order logic run as a background task (asyncio) in the same process. They share the cTrader connection, the candle cache and `core/` with `get_sniper_context`.
- Keep it light: incremental candle updates, no busy loops, evaluate on M1/M5 candle close only.
- The backtest (Phase 1) runs **offline on the developer machine**, not on Railway. Only the live part is deployed.

The setup comes from manual analysis of 2026-12-01 and 2026-12-02 (reference examples in §5). The idea: **do not predict where a wick will end. Let the liquidity sweep happen first, wait for displacement that proves the reversal, then buy/sell the first retest of the FVG that the displacement left, with the stop beyond that structure.**

### Non-negotiable principles

1. **Phases with gates.**
   - Phase 1 = research only.
   - Phase 2 = paper trading on a cTrader **demo** account, only after the operator writes "go Phase 2".
   - Phase 3 = live, only after the operator explicitly enables it.
   - Live trading is **disabled by default in code and config**.
2. **Honesty over results.**
   - Report every variant you test.
   - Never tune on out-of-sample data.
   - If the setup has no edge after costs, say so plainly; that is a valid result.
3. **Causality.** At time t, use only information available at t: closed candles, plus the forming candle only for fills and stops.
4. If `CLAUDE_CODE_TASK_sniper_context.md` (the `get_sniper_context` MCP tool) exists in this repo, build/reuse **one shared `core/` package** with exactly those definitions. Use it for both the MCP tool and the bot, so the bot and the operator's Claude see the same numbers.

## 1. Data

- Download **24 months of XAUUSD M1 trendbars (Bid)** via cTrader Open API. Paginate and respect rate limits; resume if interrupted.
- Store as Parquet. Build M5/M15/H1/D1 by aggregation and check them against API bars on a sample.
- **Time convention = MT5 server time = New York + 7h.** cTrader timestamps are UTC: convert via `America/New_York` + 7h, so DST is handled. All reports use this clock.
- **Costs:**
  - Trendbars are Bid-only. Model Ask = Bid + spread, with spread as a parameter: default 0.15, sensitivity 0.10/0.20/0.30.
  - If possible, record live spreads from spot subscriptions for a few days and use an hour-of-day spread table.
  - Commission per lot round-turn is a parameter, converted to points.

## 2. Shared definitions (same as the context task)

- **ATR(n):** SMA of true range on closed candles.
- **Swing (k=2):** high strictly above the 2 highs on each side (mirror for lows).
- **FVG (wick based, candles c1/c2/c3):** bullish if `High[c1] < Low[c3]`, zone `[High c1, Low c3]`; bearish if `Low[c1] > High[c3]`, zone `[High c3, Low c1]`. "Unfilled" is checked against all later candles.
- **Displacement candle:** range ≥ 2.0 × ATR10 of its timeframe.
- **Windows (MT5 time):**
  - Asian range 02:00–07:00
  - London KZ 09:00–12:00
  - NY KZ 14:00–17:00
  - NY AM Silver Bullet 17:00–18:00
  - NY lunch 19:00–20:00 (never trade)
  - Midnight open = open of the 07:00 candle
- **Day bias (Judas / midnight open):** exact algorithm in `CLAUDE_CODE_TASK_sniper_context.md` §3.7.

## 3. Strategy v1 — "Sweep → Displacement → First FVG retest"

Defaults are given first; `{}` lists the variants to test.

1. **Liquidity pools** (known at time t):
   - PDH/PDL
   - Asian range H/L (usable after 07:00)
   - London KZ H/L (usable after 12:00)
   - previous NY KZ H/L
   - untaken M15 swing highs/lows from the last 2 trading days
   - EQH/EQL: M5 swings within `max(0.30, 0.05×ATR14(M15))` of each other
2. **Sweep:** an M5 candle trades beyond a pool. `X` = the most extreme price since that first breach. It keeps updating until confirmation.
3. **Confirmation (CHoCH):**
   - The first M5 close beyond the most recent opposing M5 swing (k=2) whose centre candle is before X.
   - It must occur within 12 M5 candles after the candle that set X, and within 6 hours of the first breach.
   - There must be at least one displacement candle in the reversal direction between X and CHoCH + 3 candles.
   - Otherwise: no trade.
4. **Entry zone:**
   - The first unfilled FVG in the reversal direction, on TF `{M5 default, M15}`, whose c3 closes between X and CHoCH + 60 min.
   - Place a limit when c3 closes, at the near edge (BUY = top, SELL = bottom) shifted by `e × ATR14(M15)`, `e ∈ {−0.10, 0 default, +0.10, +0.25}`. Positive = deeper into the zone.
   - If price is already inside the zone at placement: skip.
   - One order per sweep.
5. **Cancel rules:**
   - **First test only:** price comes within 0.2×ATR14(M15) of the entry, then moves 0.5×ATR14(M15) away without filling → cancel.
   - **Expiry:** `{60, 120 default, 240}` minutes after placement.
   - Optional variant: cancel if the TP level is touched before the fill `{off default, on}`.
6. **Stop loss** `{beyond FVG far edge — default, beyond X}`:
   - SL = that level + buffer (spread + 0.25×ATR14(M15)).
   - Skip the trade if SL distance > `{1.5 default, 2.0}` × ATR14(M15) or < 0.3×ATR14(M15).
7. **Exits:**
   - `{A: fixed TP 2R — default}`
   - `{B: 50% at 1R, then SL to break-even, rest at 3R}`
   - `{C: TP at the nearest opposing pool if ≥ 1.5R, else skip}`
8. **Time filter:** applies to the **fill** time. `{KZ only — default; KZ + 07:00–09:00; all day except lunch and 23:00–01:00}`.
9. **Bias filter:**
   - `{none — default}`
   - `{Judas day bias: trade only in its direction}`
   - `{DOL-complete: as Judas, but a counter-bias trade is allowed once the bias-side pool is taken (PDH on a bullish day / PDL on a bearish day)}`
10. **News:**
    - Tag fills within ±30 min of 15:15, 15:30 and 17:00 MT5 on weekdays (US data times). Report them separately; also test a variant that excludes them.
    - If the operator provides a historical calendar CSV (time, currency, impact), use it instead.
11. **Daily limits:** max 2 trades per day; no new orders after −2R on the day.

## 4. Backtest engine

- Event-driven on M1. An order is live from the bar after placement.
- **Fills:**
  - BUY limit fills when `Bid low + spread ≤ entry`.
  - SELL limit fills when `Bid high ≥ entry`.
  - Fill price = the entry (no price improvement).
- **Stops:**
  - BUY SL when `Bid low ≤ SL`.
  - SELL SL when `Bid high + spread ≥ SL`.
  - Add 0.05 slippage on stop exits.
- **Same bar, worst case:**
  - SL and TP in one bar → SL first.
  - Fill and SL in the same bar → a loss.
- **Units:** results in R (1R = entry-to-SL distance plus costs). Also an equity simulation at 0.5% risk per trade.
- **MAE (float):** record it for every trade, in points and in ATR units. This answers the "0 float" question with data.

## 5. Validation and report

**Splits**
- In-sample = first 16 months; out-of-sample = last 8 months.
- Pick **one** combination of variants on in-sample by a pre-declared rule: highest expectancy in R with ≥ 150 trades.
- Run it **once** on out-of-sample.
- Also run a 4-fold walk-forward (6 months each).

**Report** (Markdown + HTML with charts). Per variant:
- trades, trades/day, win %, average R, expectancy, profit factor
- max drawdown in R, longest losing streak, % of positive months
- MAE distribution for winners and losers
- splits by window, direction, pool type, bias state, and news-tagged vs not
- spread sensitivity
- 20 example trades as M5 chart images

**Reference examples.** With FVG TF = M15, SL = FVG far edge, time filter = "KZ + 07:00–09:00" and TP-touch cancel off, these should be detected. If one is not, explain which rule rejects it:

| Example | Sweep (X) | Zone | Retest |
|---|---|---|---|
| a) 2026-12-01, SELL | 11-30 high 3676.84, X = 3677.38 at 14:30 | M15 bearish FVG 3653.83–3662.21 | first retest 16:55 M5 (high 3653.98); price later fell to 3597.13 |
| b) 2026-12-02, BUY | PDL 3587.57, X = 3570.77 at 05:15 | M15 bullish FVG 3588.30–3594.07 | first retest 07:45 M15 (low 3593.35); price later rose to 3679.85 |
| c) 2026-12-02, BUY | NY EQL 3631.39/3631.53, X = 3630.48 at 15:12 | M15 bullish FVG 3639.91–3645.42 | first retest 16:20–16:40 M5 (low 3644.68), then +20.7 to 3665.35; the second test broke at 17:25 (low 3636.41) |

**Gate to Phase 2.** All must hold on out-of-sample, after costs:
- expectancy ≥ +0.15R per trade
- profit factor ≥ 1.25
- ≥ 100 trades
- max drawdown ≤ 15R
- ≥ 60% of months positive

If the gate fails: stop. Report honestly and propose at most 3 rule changes with reasoning. Do not iterate until it passes.

## 6. Phase 2 — paper trading (only after "go Phase 2")

- Background task inside the existing MCP server deployment (not a new service), connected to a **cTrader DEMO** account via Open API, live spots/M1.
- Use the same `core/` and strategy code.
- Place real limit orders with SL, TP and expiration, and apply the cancel rules. Log every event as JSON lines.
- **Telegram bot** (free) messages: setup detected, order placed / filled / cancelled / closed (with R), and a daily summary. `/stop` disables new orders; `/status` shows open orders.
- Run 4 weeks, then compare live vs backtest: fill rate, slippage, MAE, expectancy.

## 6H. Hybrid mode — the bot wakes Claude, Claude decides, Telegram tells the operator

This mode can run before, alongside or instead of automatic execution. The bot does the watching; Claude (Opus, on the operator's subscription) does the final check. The operator places the order in MT5.

**Mechanism (no Claude API key):**
- The operator creates a **cloud scheduled task** (formerly called a routine) at claude.ai/code/routines and adds an **API trigger**.
- The web UI shows the fire URL and a per-task bearer token (`sk-ant-oat01-…`, shown once). Store both as Railway env vars `CLAUDE_TASK_URL` and `CLAUDE_TASK_TOKEN`.
- Fire request: `POST {CLAUDE_TASK_URL}` with these headers:
  - `Authorization: Bearer {token}`
  - `anthropic-version: 2023-06-01`
  - `anthropic-beta: experimental-cc-routine-2026-04-01`
  - `Content-Type: application/json`
- Body: `{"text": "<candidate JSON, max 65,536 chars>"}`.
- The response returns as soon as the session is created (`claude_code_session_id`, `claude_code_session_url`). It does **not** return Claude's answer.
- **Never retry blindly:** there is no idempotency key, so every successful call creates a new session. Retry only on 429 (after `Retry-After`) or 503.
- Limits: 30 fires per hour per task, 100 per hour per account. Every run also uses the operator's subscription quota.
- The endpoint is experimental; check the current docs if a call fails.

**What the bot must do:**
1. **Detect candidates** with the strategy v1 rules (§3) up to the FVG being formed, i.e. before the retest. Only then fire, so Claude has minutes, not seconds.
2. **Hard pre-filters to save quota:**
   - inside a window
   - not in NY lunch
   - no high-impact news within ±30 min
   - at most 6 fires per day
   - 20-minute cooldown
   - never two fires for the same sweep
3. **Fire payload:** a compact JSON with:
   - the candidate (pool, X, CHoCH, FVG, proposed entry/SL/TP, time placed, expiry)
   - a `get_sniper_context` snapshot
   - a `candidate_id`
4. **Log** every fire (`candidate_id`, `session_url`) and, later, what price did. This shows whether Claude's filter improves on the raw rules.

**Telegram delivery:** Claude's answer is sent from the session through the operator's MCP connector, so no network allowlist is needed. Add a tool to the IC Markets MCP server:
- `send_telegram(text: str, candidate_id: str)`
- It sends only to the fixed `TELEGRAM_CHAT_ID` from env, with max 20 messages per hour.
- Bot token in env; never in code.

**Prompt for the cloud scheduled task** (the operator pastes this when creating it; model Opus, connector "IC Markets Raw Data" included):

```
You are the operator's XAUUSD sniper checker. The message after this prompt is a JSON candidate from his bot.
1. Call get_sniper_context (IC Markets connector) and verify the candidate with live data: still valid, not filled, not past expiry, news clear, day bias, first test not yet happened.
2. Apply the gold-sniper-entry skill rules (gates, score, MT5 price conversion). If the skill is not loaded, apply the rules stated in the candidate JSON.
3. Decide exactly one: BUY LIMIT, SELL LIMIT, BUY STOP, SELL STOP, BUY MARKET, SELL MARKET, or NO TRADE.
4. Call send_telegram with a short message in Albanian:
   ORDER: <type> · ENTRY <price> · SL <price> · TP1/TP2/TP3 · VLEN DERI <HH:MM, Durrës/Tirana time> · QUALITY <%>
   (all times in the operator's Durrës/Tirana time; he cancels unfilled orders by hand, so no MT5 expiration)
   PSE: <max 2 lines>
   Use "NO TRADE: <one-line reason>" when rejecting.
5. Do nothing else. Never place orders.
```

## 7. Phase 3 — live (only when the operator explicitly enables it)

- **Position size** = equity × risk% / (SL distance × contract size). Risk% default 0.25%, hard cap 0.5%. **Never a fixed lot.**
- **Daily loss limit** 1.5% → no more orders that day.
- Max 2 trades per day, max 1 open position.
- No averaging down, no martingale.
- `/stop` kill switch. Every live action also goes to Telegram.

## 8. Engineering

- Python 3.11+. Packages: `data/`, `core/`, `strategy/`, `backtest/`, `live/`, `report/`. Config in YAML.
- Unit tests for `core` and for the fill/stop rules of the engine, including the same-bar worst case.
- Secrets only in Railway env vars; never commit credentials.
- README **in Albanian**: how to run the backtest, read the report, start paper and enable live.

**Deliver Phase 1 (code + report), then stop and wait for the operator.**
