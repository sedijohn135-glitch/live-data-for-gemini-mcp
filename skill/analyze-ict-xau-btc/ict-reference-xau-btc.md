# ICT REFERENCE V14 — XAUUSD & BTCUSD

Companion file of the skill `analyze-ict-xau-btc`. All times are New York (NY) unless stated otherwise.

---

## A. TIME

### A1. Conversions
- MT5 "New York close" broker: **Server = NY + 7h all year** (the server switches GMT+2 ↔ GMT+3 together with US daylight saving). The D1 candle opens at 00:00 server = 17:00 NY. Convert from server time whenever possible: **NY = server − 7h**.
- Tirana (Europe/Tirane): **Tirana = NY + 6h** and **server = Tirana + 1h** most of the year.
- Daylight-saving mismatch weeks (US and EU switch on different dates) → **Tirana = NY + 5h** and **server = Tirana + 2h**:
  - 2027: 14–27 March and 31 October – 6 November
  - 2028: 12–25 March and 29 October – 4 November
- Broker check: outside the mismatch weeks, the MT5 server clock should be exactly 1 hour ahead of the phone clock in Tirana. If not, the user must change SERVER_TIME in the skill settings.

### A2. Session map (NY · Tirana · Server)

| Window | NY | Tiranë / Server |
|---|---|---|
| Asian range — mark only, no trades | 19:00–00:00 | 01:00–06:00 / 02:00–07:00 |
| NY Midnight Open (true day open) | 00:00 | 06:00 / 07:00 |
| London Kill Zone | 02:00–05:00 | 08:00–11:00 / 09:00–12:00 |
| London macro 1 | 02:33–03:00 | 08:33–09:00 / 09:33–10:00 |
| London Silver Bullet | 03:00–04:00 | 09:00–10:00 / 10:00–11:00 |
| London macro 2 | 04:03–04:30 | 10:03–10:30 / 11:03–11:30 |
| LBMA gold AM auction (XAU) | 05:30 | 11:30 / 12:30 |
| NY AM Kill Zone | 07:00–10:00 | 13:00–16:00 / 14:00–17:00 |
| COMEX gold open (XAU) | 08:20 | 14:20 / 15:20 |
| US data releases | 08:30 | 14:30 / 15:30 |
| NY macro 1 | 08:50–09:10 | 14:50–15:10 / 15:50–16:10 |
| US equities open (BTC) | 09:30 | 15:30 / 16:30 |
| NY macro 2 | 09:50–10:10 | 15:50–16:10 / 16:50–17:10 |
| AM Silver Bullet | 10:00–11:00 | 16:00–17:00 / 17:00–18:00 |
| LBMA gold PM auction (XAU) + 10:00 US data | 10:00 | 16:00 / 17:00 |
| NY macro 3 | 10:50–11:10 | 16:50–17:10 / 17:50–18:10 |
| NY Lunch (warning) | 12:00–13:00 | 18:00–19:00 / 19:00–20:00 |
| PM macro | 13:10–13:40 | 19:10–19:40 / 20:10–20:40 |
| COMEX pit-close reference (XAU) | 13:30 | 19:30 / 20:30 |
| PM Silver Bullet | 14:00–15:00 | 20:00–21:00 / 21:00–22:00 |
| FOMC statement / press conference | 14:00 / 14:30 | 20:00 / 20:30 · 21:00 / 21:30 |
| Last-hour macro | 15:15–15:45 | 21:15–21:45 / 22:15–22:45 |
| XAU rollover (wide spreads; cancel pending orders) | 16:45–18:15 | 22:45–00:15 / 23:45–01:15 |
| BTC daily open (00:00 UTC) | 19:00 winter · 20:00 summer | 01:00 · 02:00 / 02:00 · 03:00 |

Notes: 15:00–16:00 is NOT a Silver Bullet. In the mismatch weeks, subtract 1 hour from the Tirana column (the NY and Server columns do not change).

### A3. Day-of-week and calendar
- The high or low of the week often forms Monday–Wednesday; Thursday can reverse the week's move around major data; Friday after 10:00–12:00 NY often retraces into the week's range → on Friday after 12:00 NY add a warning, and close everything before the Friday close (17:00 NY).
- Monday: the hours after the weekly open are thin; let London/NY establish direction.
- US bank holidays and CPI / NFP / FOMC days: warn in the note.

---

## B. STRICT DEFINITIONS

### B1. Structure
- **Swing high**: a candle whose high is higher than the highs of the candle immediately left and right. **Swing low**: the mirror. Nothing else counts as a swing.
- **Short-term high (STH)** = any swing high. **Intermediate-term high (ITH)** = an STH with lower STHs on both sides. **Long-term high (LTH)** = an ITH with lower ITHs on both sides. Mirror for lows. ITH/LTH hold more liquidity and make better DOLs and dealing-range anchors.
- **BOS**: a body close beyond a swing in the direction of the current order flow.
- **MSS**: after a liquidity raid, a body close through the most recent short-term swing in the opposite direction, made with displacement. A break without displacement is not an MSS.
- **CISD** (change in state of delivery): a body close through the opening price of the last opposite-colored candle (or run of candles) that started the previous leg. The fastest LTF confirmation; used as the trigger.
- **Displacement**: one to three large-bodied candles with small wicks moving decisively, normally leaving an FVG. Slow, overlapping movement is not displacement.
- **Institutional swing points** come in two forms only: (1) **Stop run / breaker** — price runs beyond the previous high/low, then reverses and breaks the short-term swing between them; (2) **Failure swing** — price fails to reach the previous high/low, then breaks structure. Entry for both: on the retracement to the broken level, after a body-close confirmation.

### B2. Liquidity
- **BSL** rests above swing highs, EQH (relatively equal highs), PDH, PWH and session highs. **SSL**: the mirror.
- **External range liquidity (ERL)** = the dealing range's highs/lows. **Internal range liquidity (IRL)** = FVGs/voids inside the range. Price alternates ERL → IRL → ERL.
- **Pools**: session (Asian H/L, London H/L, NY AM H/L), daily (PDH/PDL), weekly (PWH/PWL).
- **Low-resistance run**: price heads toward liquidity after the opposing side was already swept (shorts need BSL taken first; longs need SSL taken first). **High-resistance**: no clear sweep, overlapping candles, failing FVGs, unclear DOL → avoid.

### B3. PD arrays
- **FVG (standard ICT)**: three-candle pattern. Bullish FVG (BISI) = the gap between candle-1 HIGH and candle-3 LOW, candle 2 being displacement. Bearish FVG (SIBI) = the gap between candle-1 LOW and candle-3 HIGH. **CE** = 50% of the gap. Quadrants: 25 / 50 / 75%.
  - Strong FVG: bodies do not close beyond the CE (wicks may). A body close through the far edge = failed FVG (it may become an IFVG).
  - Wick-over tendency: if a wick crosses an FVG but no body enters it, a later revisit is common (tendency, not certainty).
- **Volume imbalance**: gap between two consecutive candle bodies whose wicks overlap. **Opening gap**: a real gap between one close and the next open (NDOG/NWOG).
- **Liquidity void**: a long one-sided run of displacement candles; tends to be rebalanced later.
- **Inversion FVG (IFVG)**: an FVG closed through by a body flips role (bullish ↔ bearish). The term is Inversion, never "Inverse".
- **Reclaimed FVG**: price returns inside an IFVG and confirms the FVG's original role again.
- **BPR (balanced price range)**: the overlap of a bullish and a bearish FVG; the overlap is the zone; its midpoint is the mean threshold.
- **Order block (OB)**: the last opposite-colored candle (or run of candles) before a displacement that breaks structure. Bullish OB = last down-close candle(s) before the up-move; bearish OB = last up-close candle(s) before the down-move. Key levels: the open (CISD line), the **mean threshold** (50% of the body), the high/low. A body close beyond the mean threshold weakens it; beyond the far end invalidates it.
- **Breaker block**: the failed order block of a stop run. Bearish breaker: price runs above an old high (BSL), then breaks below the short-term low that preceded that run (MSS); the candle range of that short-term low (full high–low, wicks included) becomes resistance. Bullish breaker: the mirror. Key level: its 50%. A body close back through the breaker turns it into an inversion breaker (opposite role).
- **Mitigation block**: like a breaker but without the stop run (failure swing).
- **Rejection block**: at a swing high/low made of long-wicked candles, the zone between the extreme body level and the wick extreme; the line is drawn at the bodies, not at the wick tips.
- **NDOG / NWOG** (XAU on MT5): NDOG = gap between the 17:00 NY close and the 18:00 NY reopen. NWOG = gap between Friday's 17:00 close and Sunday's 18:00 reopen. The CE is a magnet when the market is not trending. Keep the latest NWOG plus up to 4 older ones.
- **Suspension block** (optional, user definition): one candle with volume imbalances on both sides; treat it like an FVG with the CE as the key level. Its inversion is valid only after a displacement candle; a body close back beyond the CE cancels the inversion.
- **First presented FVG**: the first FVG formed after the main session open (08:20 for XAU, 09:30 for BTC). Use it as a reference PD array for the rest of the session.

### B4. PD array hierarchy (strongest first)
- Premium (for shorts): bearish breaker → bearish mitigation block → bearish FVG/SIBI and liquidity void → bearish OB → bearish rejection block → old high.
- Discount (for longs): the mirror, ending with old low.
- PD array retention: up to 20 trading days = fresh (priority), 40 = active, 60 = historical.

### B5. Premium/discount, OTE, projections
- **Dealing range**: from an ITH/LTH to an ITL/LTL that contain price. **Equilibrium** = 50%. Above = premium (sell zone); below = discount (buy zone).
- **OTE**: a retracement of 62–79% of the impulse leg (sweet spot 70.5%), measured from the swing extremes (wicks). Extension targets: −0.5 and −1.0.
- **Standard-deviation projections**: measure the manipulation leg (or the last dealing range) and project −1, −2, −2.5 (−4 for extended runs) in the delivery direction. Used for targets in price discovery. Optional: Asian range SD (1, 1.5, 2, 2.5) on M5.
- **Penetration depth**: the shallower price penetrates a strong array before reacting, the stronger the reaction tends to be. Watch which quadrant holds.

### B6. Rules of priority
- **Breaker precedence**: an active breaker between price and a deeper array blocks it on any timeframe; the deeper FVG/void is an inactive target until the breaker fails by body close.
- **HTF cascade**: if a D1 PD array fails, do not flip the bias immediately; the algorithm is likely reaching for a W1/MN array.
- **Equilibrium**: the 50% of the current range is a natural reaction zone — a candidate for TP1 or TP2 when entering from deep premium/discount.
- **Immediate rebalance ("loaded deal")**: two or more independent candles (any timeframes) whose open/high/low/close converge on the same PD level within a few ticks mark a high-conviction level. It never replaces the sweep + MSS/CISD confirmation.

### B7. Time-based concepts
- **Power of Three (AMD)**: accumulation (Asia) → manipulation (the false move around London open or 08:20/08:30 NY) → distribution (the real expansion). A bullish day opens, runs below the Midnight Open/Asian low, then expands up. A bearish day: the mirror.
- **Judas swing**: the early false move against the daily bias that runs a session pool, then displaces back through the Midnight Open.
- **Midnight Open = the true day open**: in bullish bias prefer longs below it; in bearish bias prefer shorts above it.
- **PM session**: if the AM move delivered its DOL, PM tends to retrace or consolidate. If AM failed to reach it, AM PD arrays in the failed direction often act as inversion levels in PM. Trade PM only with a fresh sweep + MSS.
- **Day profiles**: classic bullish/bearish (AM expansion, lunch consolidation, PM continuation); AM decline + PM rally or the reverse; seek-and-destroy (both sides raided, no clean direction → no trade).

---

## C. MODEL PLAYBOOK
Each card lists the required elements. If one is missing, it is not that model.

### C1. ICT 2022 Model
Required: (1) a raid on a clear pool (Asian/London H/L, PDH/PDL, EQH/EQL), ideally inside London KZ or NY AM; (2) displacement that closes through the short-term swing that preceded the raid (MSS); (3) an FVG inside that displacement leg; (4) direction agrees with the HTF bias or with a printed HTF reversal.
Entry: LIMIT at the FVG (stronger when it overlaps an OB/breaker) once the MSS is printed, or STOP just beyond the MSS level if only the sweep is printed. SL: beyond the raid extreme + buffer. TP1: just before the first reaction zone. TP2: the opposing session pool.
Invalid: a body close beyond the raid extreme, or beyond the FVG's far edge before entry.

### C2. Silver Bullet
Windows only: 03:00–04:00, 10:00–11:00, 14:00–15:00 NY.
Required: (1) the DOL is identified before the window (nearest untaken liquidity in the bias direction); (2) inside the window, a displacement leg forms an FVG pointing toward the DOL, ideally after a minor sweep; (3) distance from entry to the DOL ≥ 15% of ADR and ≥ 2 × the stop. Otherwise PASS.
Entry: LIMIT at the FVG once it is printed inside the window. Pending orders expire at the end of the window; open trades are managed normally.
DOL priority: PDH/PDL → previous session H/L → PWH/PWL → NWOG → FVG/BISI/SIBI.

### C3. Unicorn
Required: (1) a stop run above an old high / below an old low; (2) MSS with displacement; (3) the breaker formed by the stop run overlaps an FVG of the displacement leg. POI = the overlap. SL: beyond the stop-run extreme. Best inside London KZ or NY AM.

### C4. HTF-continuation OTE
Required: (1) clear D1/H4 order flow in the trade direction; (2) an intraday impulse in that direction with a BOS; (3) a retracement into 62–79% of the impulse; (4) the OTE overlaps an H1/M15 PD array located in discount (longs) or premium (shorts); (5) an LTF CISD/MSS trigger.
SL: beyond the impulse origin (the 100% level) + buffer. TP1: just before the first reaction zone (often the impulse extreme). TP2: the −0.5 extension or the next external liquidity.

### C5. Turtle Soup Deferred (with rejection)
Required: (1) an old high/low (PDH/PDL, session H/L, EQH/EQL) is raided; (2) an aggressive reversal back inside the range; (3) price returns to a PD array created by that reversal; (4) the retest candles wick into the array no further than its CE while the bodies stay outside; (5) entry only after the rejection candle closes — LIMIT back at the array, or STOP beyond the rejection candle. Never enter right at the raid.
SL: beyond the raid extreme. Targets: internal liquidity, then the opposite side of the range.

### C6. Context models (not entry models)
- **Market maker buy model**: consolidation → sell-side run (distribution down) → MSS → low-risk buys in the imbalance → rally. **Sell model**: the mirror.
- **ATH three-stage distribution**: when bodies close above an ATH, smart money sells in stages above the closes of successive higher candles; if after the third stage no body closes above the CE of the last stage, distribution is likely complete.

---

## D. ASSET PROFILES

### D1. XAUUSD (gold)
- Quote: usually 2 decimals. Every distance in $. Typical contract: 100 oz per lot → $1 = $100 per lot (verify with the broker).
- Best windows: London KZ and NY AM (08:20 COMEX open → 11:00). The 08:20–08:30 period often prints the day's manipulation leg.
- Liquidity events: LBMA auctions 05:30 and 10:00 NY; US data 08:30 and 10:00 NY; FOMC 14:00 / 14:30 NY.
- Low quality: the Asian session (mark H/L only), NY lunch, after 13:30 NY (COMEX pit close) except FOMC days, and the rollover 16:45–18:15 NY (wide spreads; trading break 17:00–18:00).
- Gaps: the daily break creates NDOGs; weekends create NWOGs (weekend geopolitical news can gap price). Both are valid PD arrays and magnets. After a large gap do not chase: wait for the gap's CE or a sweep + MSS.
- Drivers: US data, the Fed, the US dollar and real yields (often inverse), geopolitics. SMT partner: XAGUSD.
- Volatility: ADR from D1 (last 10 days). Expect violent spikes around news; stops must respect the minimum-stop rule and the spread.
- Behavior: London often raids the Asian high/low; NY often raids the London high/low; trending phases respect H1/H4 FVGs well; round numbers (00 / 50) are secondary references only.

### D2. BTCUSD (bitcoin)
- Quote: distances in $ and %. Contract size varies by broker (often 1 BTC per lot) — verify.
- Hours: 24/7 on most brokers (short maintenance breaks possible). If the broker closes BTC at the weekend and a gap appears, treat it as an NWOG.
- Best windows: NY AM (08:30 data, 09:30 US equities open, 10:00). During NY hours BTC tends to move with US equity risk sentiment. London KZ is secondary; Asia is low quality unless driven by major news.
- Reference opens: NY Midnight Open, 00:00 UTC daily open, Monday 00:00 UTC weekly open.
- Weekends: thin liquidity and frequent fake breaks of Friday's range → warn in the note. On Monday use Friday's high/low as PDH/PDL and treat the weekend high/low as its own liquidity pool (Monday often runs one side of it).
- Costs: wide CFD spreads and high overnight financing → favor intraday; include the spread in the stop buffer.
- Liquidation cascades: long wicks through EQH/EQL clusters create displacement; do not chase the cascade — trade the retracement into its FVG.
- Drivers: US data and the Fed, equities, ETF flows, crypto-specific news. SMT partner: ETHUSD.

---

## E. SCREENSHOT PROTOCOL — si i dërgon screenshot-et (quote this to the user only when screenshots are missing or unreadable)
1. **Analiza e parë: 6 screenshot-e horizontale, në këtë rend:** D1, H4, H1, M15, M5, M1. **Update në të njëjtin chat, brenda 2 orësh: mjaftojnë M15, M5, M1.**
2. Në çdo foto duhet të duken: simboli + TF (lart majtas), shkalla e çmimit (djathtas), shkalla e kohës (poshtë) dhe etiketa e çmimit aktual me numëruesin poshtë saj.
3. **Zoom:** D1 ≈ 3 muaj · H4 ≈ 2–3 javë · H1 ≈ 4–5 ditë · M15 ≈ 1.5–2 ditë · M5 nga mesnata NY (07:00 server) · M1 ≈ 1.5–2 orët e fundit.
4. **Vija vertikale në M1** = momenti i screenshot-eve. Nëse hyrja ose TP1 preket pas kësaj vije para se ta vendosësh urdhrin, setup-i nuk vlen.
5. **Vijat horizontale** që vizaton (p.sh. London High/Low) lexohen si çmime të sakta.
6. Shkruaj `@analyze-ict-xau-btc` në çdo mesazh, edhe në të njëjtin chat, dhe shto fotot. Shkruaj orën vetëm nëse numëruesi nuk duket; nëse je në trade, shkruaj hyrjen dhe SL-në.

---

## F. CALIBRATION
Log every sheet and every PRIT. After 30–50 sheets, compare results by model and by session (inside vs outside the kill zones); keep what works and tighten the rules where losses cluster.
