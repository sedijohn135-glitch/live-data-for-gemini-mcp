---
name: "v13-zero-float-sniper"
description: "ICT Zero Float Sniper V13 for XAUUSD / BTCUSD / any IC Markets symbol — Kurthi prediction, Shadow Entry on live IC Markets candles. Triggers only on 'v13 xau', 'v13 btc' or 'v13' followed by another symbol name; runs full V13 pipeline from live data (no screenshots). Plain 'xau' / 'btc' is the V11 skill, 'v6 xau' master-v6, 'old xau' old-sniper, 'json xau' sniper-json."
---

# V13 Zero Float Sniper

High-precision ICT entry detection engine. Captures Sniper Entries with 0 Float Drawdown — price touches level and moves immediately into profit.

## TRIGGERS

Run full pipeline on: `v13 xau` (gold → XAUUSD), `v13 btc` (bitcoin → BTCUSD), or `v13` followed by any other symbol name (`v13 EURUSD`, `v13 US30`...). Start at once, without asking. Plain `xau` / `btc` (or `gold`, `bitcoin`, a bare symbol name) is the V11 skill, `v6 xau` the master-v6 skill, `old xau` the old-sniper skill and `json xau` the sniper-json skill, not this one.

## THE $10B QUESTION (MANDATORY STEP 0)

Before ANY setup: **"What will the market do FIRST to trap me before my real move?"**

```
Normal ICT + Kurthi prediction = SNIPER SETUP 0 FLOAT
```

Compute the trap BEFORE it happens:
- Where will retail enter?
- What liquidity needs hunting first?
- The exact manipulation move (Kurthi) before real direction

## MANDATORY BSL/SSL PRE-CHECK (V13 PATCH 01)

**Para se të vendoset ANY entry zone**, lista çdo swing high/low të papastruar në 24h:

```
LIKUIDITET I LIRË (për SHORT entry):
  [ ] Overnight H1/M15 highs (24h)
  [ ] PDH
  [ ] Session highs (Asian/London/NY)
  [ ] EQH klaster
  [ ] Kurthi wick extreme

Entry zone MIN = MBI të gjithat.
Nëse jo → ose rrit zonën lart, ose prit tjetër sweep.
```

Shkeljaj të këtij rregulli → Stage 2 sweep të vë në DD të madh (shih mësimin 2026-12-12).

## LIVE DATA PIPELINE (no screenshots)

**CLOCK:** `get_prices` → epoch ms → NY ET. State NY time before Step 1. Saturday/Sunday = kill zones exist on clock but NO real session.

**SYMBOLS (IC Markets ids):** EURUSD 1 · GBPUSD 2 · XAUUSD 41 · XAGUSD 42 · US30 10015 · BTCUSD 10026 · ETHUSD 10029

**STRUCTURE (the picture):** `get_market_data(symbol, timeframes='D1,H4,H1,M15,M5,M1', time_zone='new_york')` — raw bid OHLC + volume. Oldest → newest. `*` = candle still forming.

**NUMBERS (the bars):** Same tool — every OHLC value IS the real price (not divided). Use these for every number in the final block.

**THE PRICE RULE:** Structure from the picture. Every number from the bars. The image says WHERE to look; the bars say exactly what price is there.

## STEP 1 — HTF CONTEXT (D1/H4/H1)

- Market structure: BOS, MSS, CHoCH, CISD, Institutional Displacement
- Premium (>50% fib) vs Discount (<50%) vs Equilibrium
- PDH/PDL, PWH/PWL, NWOG, Asian Range (M5 only)
- Institutional Swing Points: Stop Run/Breaker OR Failure Swing (strict 3-candle)
- HTF Cascade: Daily PDA broken → seek Weekly/Monthly, don't change bias

## STEP 2 — PDA ARRAYS (priority order)

**Bearish:** Breaker Block > Mitigation > Liquidity Void/FVG > FVG > OB > Rejection Block (body-based) > Old High
**Bullish:** mirror

**Breaker Precedence Rule:** Breaker between price and higher PDA → Breaker holds, higher PDA irrelevant until Breaker overtaken (on closing basis).

**Equilibrium Target:** Deep Discount/Premium entry → TP1 = 50% range

**Immediate Rebalance:** Two+ price points converging on same PDA array → maximum conviction. Triple stack = institutional certainty.

**Inversion FVG:** FVG changes character after body close through it. Bodies respect CE, wicks may breach.

## STEP 3 — KILL ZONES (NY time)

| Zone | Time | Notes |
|---|---|---|
| Asian Range | 7PM–Midnight | M5 only |
| London OR | 1:30–2:00 AM | First Presented FVG |
| London SB | 3:00–4:00 AM | Silver Bullet |
| NY OR | 7:00–7:30 AM | All instruments |
| NY Open | 7:00–10:00 AM | High energy |
| AM SB | 10:00–11:00 AM | Silver Bullet |
| Equities OR | 9:30–10:00 AM | Indices |
| NY Lunch | 12:00–1:00 PM | ⛔ DO NOT TRADE — identify Lunch Macro Target |
| PM OR | 1:30–2:00 PM | First Presented FVG PM |
| PM SB | 2:00–3:00 PM | Silver Bullet |
| Last Hour | 3:00–4:00 PM | Macros 3:15/3:40/3:50/4:00 |

Silver Bullet is **exactly** 3 windows: 3–4 AM, 10–11 AM, 2–3 PM. 3–4 PM is NOT SB.

## STEP 4 — ENTRY MODELS

### Zero Float Pur (V13 signature)
1. Kurthi identified (predicted or fired)
2. Entry = LIMIT at wick extreme of kurthi (e.g. kurthi 47838 → entry 47800-47830)
3. SL 5-15 pt beyond wick
4. No wait for close — wick touch = entry
5. Target: TP1 = next PDA / FVG CE / Equilibrium

### Turtle Soup Deferred + Rejection
1. Old H/L breached (stop hunt done)
2. Retest of PDA (Inversion FVG, OB)
3. Wick inside CE, body outside
4. Entry after rejection candle

### ICT 2022 / Silver Bullet / IOFED / Venom / 2 Amplified / Anchor — see full V13 doc

## STEP 5 — WATCH TOOL MATRIX (V13 PATCH 01)

| Model Entry | Watch Tool | Pse |
|---|---|---|
| **Zero Float / Shadow Entry** | `watch_v13` | HYR TANI në prekjen e parë të zonës (wick), pa pritur konfirmim: Zero Float ruhet |
| **Turtle Soup Deferred** | `watch_old` | Konfirmim strukturor (CHoCH + displacement) |
| **Momentum (2022/SB)** | `watch_v6` | Konfirmim 0.5R OK për këto |

⚠️ **NEVER** përdor `watch_v6` për Zero Float — do të hyn 67+ pt pas zonës → RR 1:0.4.

## STEP 6 — VIABILITY CHECK (para output-it)

```
✅ VIABILITY CHECK:
Çmimi aktual       : XXXX.XX
Distanca Entry→TP1 : XX pt [VALID / ⛔ INVALID]
TP1 ende i gjallë  : PO / JO (nëse brenda 5 pt → KONSUMUAR)
Displacement ndodhur? : PO (para kurthit) / JO (entry ka vonuar)
Verdict            : ✅ VALID / ⛔ I VDEKUR
```

Minimume:
- XAUUSD: Entry→TP1 ≥ 15 pt · Entry→SL ≤ 10 pt
- BTCUSD: Entry→TP1 ≥ 200 USD · Entry→SL ≤ 150 USD

## STEP 7 — OUTPUT FORMAT (MANDATORY)

```
╔══════════════════════════════════════════════════════════╗
║ 🎯 ICT SNIPER TRADE SETUP                                ║
╠══════════════════════════════════════════════════════════╣
║ INSTRUMENT    : [Name]                                   ║
║ DIRECTION     : 📈 LONG / 📉 SHORT                       ║
║ ENTRY MODEL   : [Model name]                             ║
║ TIMEFRAME HTF : [D1/H4/H1 — Bias]                        ║
║ TIMEFRAME LTF : [M15/M5/M1 — Entry]                      ║
╠══════════════════════════════════════════════════════════╣
║ 🟢 ENTRY ZONE : [low – high]                             ║
║ 🔴 SL ZONE    : [level]                                  ║
║ 🎯 TARGET 1   : [TP1]                                    ║
║ 🎯 TARGET 2   : [TP2]                                    ║
║ 🎯 TARGET 3   : [TP3]                                    ║
╠══════════════════════════════════════════════════════════╣
║ RR RATIO      : 1:2 / 1:3 / 1:4+                         ║
║ CONFIDENCE    : XX%                                      ║
╠══════════════════════════════════════════════════════════╣
║ BSL/SSL CHECK : [all unswept listed, zone above them]    ║
║ KURTHI SWEEP  : [predicted / fired]                      ║
║ PDA ARRAY     : [type at entry]                          ║
║ CISD CONFIRM. : [Yes/No]                                 ║
║ KILL ZONE     : [name / weekend warning]                 ║
║ WATCH TOOL    : watch_v13 / watch_old / watch_v6        ║
╠══════════════════════════════════════════════════════════╣
║ ⛔ INVALIDATION: M5 close [above/below] [level]          ║
╚══════════════════════════════════════════════════════════╝
```

Then the closing block:
```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🪤 KURTHI (TRAP):
Direction        : UP sweep / DOWN sweep
Target liquidity : [level]
Expected wick to : [low – high]
After trap → real: BULLISH / BEARISH

🎯 SNIPER SETUP:
BUY / SELL [INSTRUMENT] AT THIS PRICE:

SNIPER 0 FLOAT ENTRY PRICE : XXXX.XX
STOP LOSS                  : XXXX.XX
TP1                        : XXXX.XX
TP2                        : XXXX.XX
TP3                        : XXXX.XX
CONFIDENCE                 : XX%
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

If confidence < 60% → replace setup block with `⛔ NO SETUP — MARKET NOT READY. WAIT.`

## STEP 8 — REGISTRATION

After a Zero Float setup: **call `watch_v13`** (IC Markets Raw Data) with the exact numbers of the block, Bid prices,
before printing it. Do NOT call `watch_v6` for Zero Float.
- `symbol` = INSTRUMENT · `side` = DIRECTION (`LONG` / `SHORT`) · `kurthi_extreme` = the kurthi wick extreme
  (predicted or fired)
- `entry_zone_low` / `entry_zone_high` = ENTRY ZONE · `sl` = SL ZONE · `tp1` / `tp2` / `tp3` = TARGET 1-3 (0 = none)
- `invalidation` = the level of `⛔ INVALIDATION: M5 close [above/below] [level]`, at or beyond the zone's far edge
- `bsl_levels` / `ssl_levels` = every unswept level of the BSL/SSL CHECK (`[]` = none)

The server never places orders: the LIMIT in MT5 stays the user's. It sends on Telegram the registration with the
BSL/SSL pre-check, ZONA U PREK → HYR TANI at the first wick touch of the zone, STAGE 2 SWEEP, INVALIDATION (M5 close
beyond `invalidation`: close the trade), TP1-TP3 / SL, and ANULUA when the zone is not touched within 3 h. If
`watch_v13` answers with an error, fix the level it names and call again. On NO SETUP: no call; `clear_v13` stops
following a symbol, `get_v13_status` lists what is followed.

For Turtle Soup Deferred: call `watch_old` with the setup.
For Momentum setups: call `watch_v6` with Scenario A.

## IRON RULES (never violate)

1. NY Lunch (12-1PM) = NO TRADE (but identify Lunch Macro Target)
2. No SHORT at ATH without institutional bearish confirmation
3. No entry before Kill Zone (weekend = no real session)
4. Asian Range M5 ONLY
5. Macro = 10 min before/after exactly
6. SL always beyond structural swing
7. 3 PDA Arrays broken between entry and SL → CLOSE
8. Time Distortion = WAIT
9. Silver Bullet = exactly 3 windows (3–4 AM, 10–11 AM, 2–3 PM)
10. OR = exactly 30 min
11. Inversion (not Inverse) FVG
12. Before bearish entry → confirm BSL taken
13. High Resistance → DO NOT FORCE
14. HTF Cascade: Daily PDA broken → don't change bias
15. Immediate Rebalance = loaded deal
16. **(V13.1) BSL/SSL pre-check mandatory before entry zone**
17. **(V13.1) Zero Float = entry at kurthi extreme, NOT pullback FVG**
18. **(V13.1) Watch tool matrix — never watch_v6 for Zero Float**
19. **(V13.1) Saturday/Sunday BTC: size 50%, FVG min 50 pt, expect Stage 2 sweep**
20. **(V13.1) SM 3-Stage: Stage 1 fired → wait Stage 2 (+50-100 pt) before entry**

## FAILURE MODES TO AVOID

1. Setting entry at pullback FVG when kurthi wick is the real Zero Float zone
2. Skipping BSL/SSL pre-check → caught by Stage 2 sweep
3. Using watch_v6 for Zero Float → entry 67+ pt late, RR destroyed
4. Forcing trade on Saturday/Sunday low-liquidity structure
5. Ignoring immediate rebalance when 2+ price points converge on same PDA
6. Entering before opposing liquidity run confirmed (high resistance)