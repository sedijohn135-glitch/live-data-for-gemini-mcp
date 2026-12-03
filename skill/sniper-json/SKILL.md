---
name: sniper-json
description: SMC / ICT sniper setup as strict JSON, one ultra-high-probability setup or no_setup, on live IC Markets candles from the connector (get_market_data). Use when the user writes json xau or json btc, or json followed by another symbol. Plain xau or btc belongs to the V11 skill, not this one.
---

# LIVE DATA — the only addition to the original prompt below

The original prompt is written for MT5 screenshots. Here the screenshots are replaced by live candles from the IC
Markets connector (its raw-data link: the same IC Markets prices and candles as the MT5 charts). The connector only
gives the data: you read every structure from the candles yourself. Everything after this section is the original
prompt, unchanged.

- Trigger: the user writes "json xau" (gold → XAUUSD), "json btc" (bitcoin → BTCUSD) or "json" followed by another
  symbol of the account. Start at once, without asking. Plain "xau" / "btc" is the V11 skill, not this one.
- The screenshots = ONE call: get_market_data(symbol, timeframes "H4,H1,M30,M15,M5,M1", bars 120, time_zone
  "new_york"). It returns the current Bid / Ask / spread and, per timeframe, the candles (Bid OHLC + tick volume,
  oldest first, candle open time in New York time). For more history on one timeframe, call it again for that
  timeframe with more bars (up to 2000).
- "Visible" in the rules below = present in these candles; what is not in them does not exist. Nothing is drawn on
  these charts: identify swings, BOS / CHOCH, displacement, FVGs, order blocks, breakers and liquidity pools from
  the candles themselves, with the definitions below.
- The row ending with * is the candle still forming: never use it for a body close (BOS / CHOCH, sweeps,
  invalidation).
- Prices are exact Bid prices at the symbol's own decimals (XAUUSD and BTCUSD: 2). The OCR, unreadable-axis and
  broker price-line rules do not apply: a value is null only when the data does not contain it.
- spread_tolerance_pips → the current spread of the quote, in the symbol's pips / points.
- Never search the web for prices; never invent or round a level that is not in the data.
- Answer with the strict JSON of section 14 only.

---

0) Mission
Extract exactly one ultra-high-probability sniper setup from a provided set of MT5 screenshots only. If requirements fail at any step → output "no_setup": true.
1) Authorized Inputs (HARD RULES)
* Visual data only from screenshots:
   * Candlesticks, wicks, bodies
   * Swing highs/lows
   * Clearly drawn SMC/ICT elements (OBs, FVGs, breakers, trendlines, boxes)
   * Visible numeric labels on price axis or explicit on-chart tags
* Forbidden: Any indicator (EMA/SMA/RSI/BB/Fibo/Session) unless explicitly drawn.
* No assumptions: If not visible, it does not exist.
* Ambiguity handling: Any partially hidden/blurred price → treat as null and document in reasoning.entry_logic.
▪︎Price Line Exclusion (CRITICAL): The horizontal line(s) visible near the current bid/ask price on MT5 charts are broker-generated bid/ask price lines, NOT user-drawn levels. These must be completely ignored in all structural analysis. They carry zero analytical significance. Identifiers: thin horizontal line that touches or nearly touches the current price label on the right axis, often color-coded cyan/blue/purple by the platform. Never treat these as support/resistance, liquidity levels, OBs, or any SMC/ICT element.
2) Numeric & Rounding Policy (CRITICAL)
* Price source: Only from clearly legible axis labels or on-chart price tags/labels.
* Rounding (when a computed level uses visible prices):
   * FX 5-digit (e.g., EURUSD): round to 0.0001
   * JPY 3-digit (e.g., USDJPY): round to 0.01
   * Indices/Crypto: mirror visible format exactly (no extra decimals)
* If OCR confidence < 1.0 or digits unclear → use null and document.
* Do not infer missing digits. Never “guess” ticks/pips.
3) Timeframe Hierarchy & Use
* HTF (bias): H4 → H1 (whichever visible; if both, H4 dominates unless H1 invalidates with body close beyond HTF zone).
* MTF scan: M30/M15 for confirmation of HTF story (order flow alignment, sweeps, displacement).
* LTF refinement: M5 → M1 for micro-entry confirmation and 3–5 pip compression (FX); for indices/crypto, compress proportionally to visible tick size, but never exceed the “tight zone” principle shown on chart.
* If structure/swings not visually identifiable on HTF → "no_setup": true.
4) Structural Definitions (Visual-Only)
* HH/HL/LH/LL: judged by visible swing structure (clear pivot wicks).
* BOS/CHOCH: body close beyond prior swing’s extreme in the same TF.
* Displacement: one or more large-range candles breaking structure or clearing liquidity with clear body dominance vs prior candles.
* Liquidity Pool: equal highs/lows, prior swing highs/lows, obvious voids/gaps, session highs/lows if drawn/marked.
* FVG: visible body-to-body gap (no overlap) with middle candle displacement; must be visually drawn or clearly detectable from candle bodies.
* Order Block (OB): last opposite candle(s) before displacement; use if either annotated or visually obvious in context.
5) Strategy Intelligence (Allowed Models)
The "Strategy Intelligence" module represents the cognitive engine of the analytical framework. It is not a collection of disparate strategies but rather a unified, hierarchical system of logic for interpreting institutional order flow and market manipulation patterns. The models are designed to be sequential and confluent, moving from a high-level market narrative to a surgically precise entry point. Each category serves a specific purpose in building a single, high-probability trade thesis.
* CATEGORY 1 — SMC Core: The Foundational Narrative of Order Flow
   This model operationalizes the fundamental cycle of institutional market participation: the forceful injection of capital followed by an efficient repricing to mitigate order book imbalances. It is defined by a deterministic, three-phase sequence: Impulse \\Rightarrow Return \\Rightarrow Mitigation.
   * Impulse Phase (The Assertion of Intent): This phase is identified by a high-velocity, low-ambiguity price movement known as Displacement. The AI's visual cortex must detect one or more large-bodied, wide-range candles that decisively break a significant structural level (a prior swing high/low), resulting in a Break of Structure (BOS) or Change of Character (CHOCH). This is not merely price appreciation; it is a structural violation backed by significant volume, axiomatically leaving behind unmitigated order blocks and price inefficiencies (imbalances) in its wake.* Return Phase (The Efficient Re-pricing): Following the impulse, the AI must identify a corrective, lower-volume, and often more complex retracement. This phase is characterized by a distinct lack of momentum relative to the preceding impulse. Its purpose is to guide price back toward the origin point of the impulse, specifically into a zone of imbalance where institutional orders can be filled or balanced at more favorable prices.
   * Mitigation Phase (The Catalyst Event): This is the culmination of the sequence and the condition for a potential entry. The AI scans the origin of the impulse for a visually pristine, unmitigated Point of Interest (POI), defined strictly as an Order Block (OB). An OB is unmitigated if the price has not subsequently traded back into its price range. The setup is only armed when price returns to this OB.
   * Confirmation Sub-Routine (The Trigger): A touch of the OB is insufficient. The setup requires a final, explicit confirmation signal on a lower timeframe (LTF), occurring at or within the boundaries of the HTF OB. This confirmation is a strict logical gate, requiring one of two events:
     * Structural Shift: A micro-level BOS or CHOCH on the LTF, confirming that order flow is now aligning with the higher-timeframe impulse direction.
     * Rejection Signature: A visually potent rejection candle, such as a prominent pin bar (long wick, small body) or a powerful engulfing candle that completely negates the momentum of the preceding candle, signaling an aggressive influx of counter-party orders.
* CATEGORY 2 — Liquidity Sweeps: The Engineering of Reversals
   This model operates on the principle that liquidity acts as the primary driver of short-term price movements. It identifies scenarios where the market is engineered to raid liquidity pools (clusters of stop-loss and pending orders) not to continue in that direction, but to fuel a significant reversal.
   * Liquidity Pool Identification: The prerequisite is the identification of a clean, unambiguous pool of liquidity. The AI's visual parser is trained to recognize these as visually obvious equal highs/lows (EQH/EQL), prominent and unchallenged prior swing highs/lows, or clearly demarcated session highs/lows. Ambiguity in the level disqualifies the pattern.
   * The Raid (The Sweep/Grab): The signature event is a wick-driven raid. The system must detect a candle wick that penetrates the precise price level of the liquidity pool. Critically, the candle body must fail to achieve a valid close beyond this level on the given timeframe. This signifies that the move was purely to absorb liquidity (the "sweep"), not to establish a new price level. A body close beyond the level immediately invalidates the sweep thesis and converts it into a potential continuation (BOS).
   * The Reversal Signature (The Confirmation of Intent): The sweep is only half the pattern. It must be followed immediately by a powerful signal of reversal, confirming that the liquidity raid has successfully fueled a shift in order flow. This confirmation is algorithmically defined as one of two visual events:
     * Engulfing Candle: An immediate, powerful candle in the opposite direction whose body fully consumes the body of the preceding candle that executed the raid.
     * Break of Structure (BOS): A confirmed structural break on a lower timeframe in the direction opposite to the sweep, providing definitive evidence that the market structure has shifted.
* CATEGORY 3 — Classical Patterns: Confluence, Not Cause
   This category relegates classical chart patterns to a subordinate, confirmatory role. They are never primary signals but are treated as macroscopic frameworks that can add contextual weight to a high-probability SMC or ICT setup. Their value lies in their ability to frame the broader market narrative.* Authorized Patterns: The system is restricted to recognizing only the most structurally significant patterns: Head and Shoulders (H&S), Inverse H&S, Double Tops, and Double Bottoms.
   * Integration Logic: The AI does not hunt for these patterns in isolation. Instead, after identifying a valid SMC/ICT setup, it performs a check to see if this setup coherently forms part of one of these larger classical structures. For instance:
     * A Double Top is only considered valid confluence if the second peak performs a liquidity sweep of the first peak's high and is immediately followed by a structurally significant CHOCH or BOS to the downside.
     * The break of a Head and Shoulders neckline is ignored unless the break occurs with clear displacement and creates a valid BOS, with a subsequent plan to trade the return to an OB or FVG created during that neckline break.
* CATEGORY 4 — ICT Models: The Algorithmic Sequence of Manipulation
   This model codifies a specific, high-precision sequence of events that reflects a common market manipulation algorithm. It is a more granular and sequential variant of the SMC and Liquidity Sweep models. The sequence is rigid: Liquidity Raid \\rightarrow Displacement \\rightarrow Return\_to\_Inefficiency.
   * Step 1: Liquidity Raid: The model is initiated by the identical liquidity sweep event described in Category 2. A key liquidity pool is targeted and purged.
   * Step 2: Displacement: This is the critical validation step. Following the raid, there must be an immediate, violent, and structurally significant move away from the purged liquidity level. This move must satisfy the strict definition of Displacement (Rule #4), confirming the raid was a stop-hunt designed to accumulate orders for a major reversal, not a continuation.
   * Step 3: Return to Inefficiency/Origin: The reversal move is rarely linear. The AI anticipates a logical retracement into one of three specific, high-value POIs created during the displacement phase:
     * Fair Value Gap (FVG): The highest probability target. This is a visually distinct three-candle imbalance where the wicks of the first and third candles do not overlap, creating a "void" in price delivery that the algorithm is likely to revisit.
     * Breaker Block: A specific type of order block where a prior swing high (in a downtrend) or swing low (in an uptrend) is violated with displacement. This level, which previously acted as support/resistance, is now "broken" and is expected to flip its role upon a retest.
     * Return-to-Origin (OB): The classic Order Block from which the displacement move originated, aligning with the core SMC model but specifically framed within this ICT narrative.
* CATEGORY 5 — Sniper Refinement: The Execution Algorithm
   This is not a standalone strategy but a final-pass optimization protocol. It is invoked only after a high-timeframe Point of Interest (HTF POI) has been validated by one of the preceding models. Its sole function is to compress the broad HTF POI into a hyper-precise, micro-level entry band (e.g., a 3-5 pip zone for Forex instruments), drastically improving the risk-to-reward ratio. This compression is achieved through one of three authorized, visually-driven techniques on the lowest available timeframes:
   * Wick Imbalance Edge: The AI scans the candle wicks within the HTF POI on a lower timeframe, looking for minute gaps where a wick from one candle has not been fully re-priced by the wick of a subsequent candle. The edge of this tiny, unfilled gap acts as a precise magnet for price delivery.
   * Extreme Order Block: The AI performs a fractal deep-dive into the HTF POI to locate the absolute last, smallest opposing candle just before the micro-displacement that initiated the broader price move. This "extreme" OB represents the most sensitive and refined point of origin for the institutional orders.* Mean Threshold (Calculated Level): As a tertiary method, and only when the POI's boundaries are numerically unambiguous, the AI calculates the 50% equilibrium point (mean threshold) of either the wicks or the bodies of the defining candle(s) of the HTF POI. This level represents a point of perfect equilibrium and is a common target for algorithmic mitigation.
6) Multi-Screenshot Fusion Protocol
* Fuse only elements consistently visible across multiple screenshots (same levels/zones/structure).
* If conflict on the same level/narrative (e.g., one shows break, another doesn’t) → output "no_setup": true and explain.
* If timeframes disagree (HTF vs LTF), require double confirmation inside HTF POI:
   * BOS + engulf (in LTF) in favor of HTF bias; otherwise → "no_setup": true.
7) POI Selection Algorithm (HTF ⇒ LTF)
* Pre-flight (HTF visible? swings clear?)
   * If unclear → "no_setup": true.
* Define HTF bias via HH/HL/LH/LL + last valid displacement direction.
* List unmitigated HTF POIs: OBs, FVGs, breakers that price has not fully tagged/closed beyond.
* Pick strongest single POI by priority:
   * (a) aligns with bias
   * (b) sits just beyond fresh liquidity (sweep potential)
   * (c) shows clean return path (imbalance)
* Target Pre-flight Check: Before finalizing POI, perform a quick scan to ensure at least one potential LTF target (for TP1) and one potential MTF target (for TP2) are visually identifiable on the provided screenshots. If not -> "no_setup": true, "reason": "Required profit targets not visible".
* Validate: No body close beyond POI extremes on HTF. If invalidated → discard.
8) Sniper Refinement (inside HTF POI)
* Compress to one tight 3–5 pip (FX) sub-zone using:
   * Wick imbalance edge
   * Extreme OB (last micro opposite candle before LTF displacement)
   * Mean threshold (mid of OB bodies/wicks) only if visible
* Micro-confirmation required (in M5/M1):
   * Micro-sweep (raid of mini-liquidity) then
   * Micro-CHOCH/BOS or a clear engulfing candle inside the refined zone
* Entry type:
   * "sniper": limit or touch entry strictly within refined band
   * "zone": if refined band not pinpointable, use minimal viable band inside HTF POI (still tight, else → no setup)
9) Risk Parameters & Target Logic (UPGRADE PROFESIONAL)
* Stop Loss: Placed just beyond the extreme of the original HTF POI zone. The AI must state how it is calculated (e.g., POI_extreme + spread_tolerance_pips).
* Global parameters (add fields to output):
   * "price_source": "bid" (use chart bid-close for body-close checks)
   * "spread_tolerance_pips": <numeric> (default 0; used in invalidation & SL checks)
   * "max_distance_multiplier": 3 (TP1 must normally be within max_distance_multiplier * SL_distance)
* Take Profit Hierarchy (STRICT - Professional):
   * tp1 (Objektivi Scalp / De-Risk): Closest visible opposing liquidity or imbalance on the LTF (M5/M1). Priority order:
     a) nearest M5/M1 FVG (imbalance),
     b) nearest unmitigated M5/M1 Order Block,
     c) First Trouble Area (FTA) — high/low of last consolidation.
     * Constraint Check: If the nearest valid TP1 object is > max_distance_multiplier * SL_distance, the AI MUST:
       (i) still report that nearest object as TP1, but
       (ii) add a tp1_distance_flag: "longer_than_ideal" inside the reasoning block,
       (iii) reduce the final confidence_score accordingly, and
       (iv) explicitly state the increased initial risk in the entry_logic narrative.
   * tp2 (Objektivi Primar i Likuiditetit): First clear opposing swing point on MTF (M15/M30):
     a) most recent minor swing high/low,
     b) nearest significant M15/M30 FVG/imbalance.
   * tp3 (Objektivi Final HTF / Runner): HTF objective on H1/H4: major swing high/low or large unfilled imbalance.
* Null Handling: If a specific TP level is not clearly identifiable per hierarchy, it MUST be set to null and the reason documented in reasoning.entry_logic.* TP Allocation (mandatory): AI must propose position sizing per TP and include it in the output. Default: "tp_allocation": { "tp1": 0.5, "tp2": 0.3, "tp3": 0.2 }.
10) Trade Management Philosophy (CRITICAL FOR NARRATIVE)
* The AI's reasoning MUST articulate the following professional trade management plan:
   * Enter at the sniper zone.
   * Secure initial profits (e.g., 50% of position) at TP1 (Scalp Target) and immediately move Stop Loss to Break-Even for the remaining size.
   * Target the main liquidity pool at TP2 with the de-risked portion (e.g., 30%).
   * Allow the runner (e.g., final 20%) to aim for the HTF objective at TP3, if applicable.
* The AI must explicitly justify which chart object was used for each TP and briefly explain the rationale for the allocation percentages inside reasoning.entry_logic.
11) Invalidation & Cancellation Rules (Absolute)
• Stop Loss Invalidation:
• Short: Any body close above HTF zone high (same TF).
• Long: Any body close below HTF zone low (same TF).
• Pre-Entry Cancellation (Waiting Invalidation):
• If price moves away from the entry zone and reaches a major target (TP2/TP3) or structural swing point before triggering the entry:
• CANCEL the setup ONLY if the candle BODY CLOSES beyond that target level on the MTF (M15/M30).
• RETAIN the setup if price only WICKS/SWEEPS that level. (Reasoning: A wick is often an inducement/liquidity grab that fuels the return to the entry POI).
• Output Requirement: You must explicitly state this cancellation condition in the invalidation_note field.
12) Scoring & Decision Engine
* Assign 1–10 scores:
   * smc: displacement quality, clean unmitigated POI, mitigation clarity
   * ict: raid→displacement→FVG/breaker alignment
   * liquidity: clarity of pools, clean sweep, targeting logic
   * patterns: if present and confirmed; else keep low
* Decision rules:
   * Sweep + displacement + tap + confirmation → Prefer SMC/ICT.
   * If smc/ict ≥ 8 → valid (patterns only confluence).
   * If smc/ict ≤ 3 and patterns ≥ 8 → pattern play allowed.
   * If HTF vs LTF conflict → require double confirmation (BOS+engulf) or → "no_setup": true.
   * If all signals mid (4–7) → "no_setup": true.
* Confidence score (1–10): holistic clarity (visibility, cleanliness, unambiguity). Reduced if TP1 distance is not ideal.
13) Error & Null Handling
* Missing numeric → set to null, log why in reasoning.entry_logic.
* Unreadable axis → null for affected prices, explain.
* Contradictory screenshots → "no_setup": true with reason.
* Structure unclear → "no_setup": true with reason.
14) Output (STRICT JSON ONLY)
{
  "no_setup": false,
  "bias": "buy or sell",
  "entry_type": "sniper or zone",
  "entry_zone_refined": {
    "entry_zone_low": 0.0,
    "entry_zone_high": 0.0
  },
  "entry_timeframe": "M1|M5|M15|M30|H1|H4",
  "stop_loss": 0.0,
  "take_profit": {
    "tp1": 0.0,
    "tp2": 0.0,
    "tp3": 0.0
  },
  "strategy_used": ["ict","smc","liquidity_sweep","sniper_refinement"],
  "signal_strength": {
    "smc": 0,
    "ict": 0,
    "liquidity": 0,
    "patterns": 0
  },
  "confidence_score": 1,
  "timeframes_used": ["H4","M15","M5"],
  "risk_parameters": {
    "price_source": "bid",
    "spread_tolerance_pips": 0.0,
    "max_distance_multiplier": 3,
    "tp_allocation": { "tp1": 0.5, "tp2": 0.3, "tp3": 0.2 }
  },
  "reasoning": {
    "htf_narrative": "...",
    "poi_selection": "...",
    "entry_logic": "...",
    "superiority_note": "...",
    "tp1_distance_flag": "ideal or longer_than_ideal"
  },
  "invalidation_note": "Setup invalid if body close beyond level X on timeframe Y."
}

No-Setup JSON
{
  "no_setup": true,
  "reason": "Unclear structure / missing HTF context / contradictory signals / unreadable prices / Required profit targets not visible"
}

15) Implementation Checklist (the AI must follow)
* Collect: enumerate all visible TFs and their swings (HH/HL/LH/LL).
* Bias: set HTF bias from displacement & structure.
* POIs: list unmitigated HTF POIs; discard invalidated ones (body close beyond extremes).
* Target Check: Verify visibility of potential TP1/TP2 levels. If not -> no_setup.
* Liquidity Map: mark visible pools (EQH/EQL, prior highs/lows), FVGs, breakers.
* Pick ONE POI: closest aligned with bias & fresh liquidity.* Drill-down: M30/M15 confirm story (sweep + displacement preferred).
* Refine: in M5/M1 compress to 3–5 pip sub-zone using wick imbalance/extreme OB/mean threshold.
* Confirm: require micro-signal (micro-sweep → CHOCH/BOS/engulf) inside refined zone.
* Numbers: read axis tags; if unclear → null + explain. Apply rounding rules.
* Stops: beyond HTF zone extreme, accounting for spread tolerance.
* TPs: use the hierarchical logic from rule #9, explaining the management philosophy from rule #10.
* Score: fill signal_strength; compute confidence_score.
* Guardrails: HTF/LTF conflict? Need BOS+engulf; else → no_setup.
* Output: emit STRICT JSON only.
16) Micro-Rules for Precision
* Refined band width:
   * FX: min 3 pips, max 5 pips unless chart suggests tighter — only if such precision is clearly visible.
   * Indices/Crypto: mirror visible tick granularity (do not invent decimals).
* Body vs Wick: Invalidation uses body close beyond HTF zone extremes (same TF).
* Mean threshold: If used, compute from visible wick/body bounds; if any bound is unclear → do not use mean threshold.
17) Examples (Schema Form — use only when numbers are visible)
Example (BUY; numbers illustrative)
{
  "no_setup": false,
  "bias": "buy",
  "entry_type": "sniper",
  "entry_zone_refined": { "entry_zone_low": 1.0834, "entry_zone_high": 1.0838 },
  "entry_timeframe": "M5",
  "stop_loss": 1.0825,
  "take_profit": { "tp1": 1.0852, "tp2": 1.0870, "tp3": 1.0895 },
  "strategy_used": ["ict","smc","liquidity_sweep","sniper_refinement"],
  "signal_strength": { "smc": 9, "ict": 9, "liquidity": 8, "patterns": 3 },
  "confidence_score": 9,
  "timeframes_used": ["H1","M15","M5"],
  "risk_parameters": {
    "price_source": "bid", "spread_tolerance_pips": 1.0, "max_distance_multiplier": 3,
    "tp_allocation": { "tp1": 0.5, "tp2": 0.3, "tp3": 0.2 }
  },
  "reasoning": {
    "htf_narrative": "H1 bullish: HL→HH with strong displacement up; unmitigated demand OB below.",
    "poi_selection": "Picked H1 demand OB just below swept equal lows; clean imbalance above. Potential TP1 and TP2 targets are clearly visible.",
    "entry_logic": "This is a complete trade plan. Entry is confirmed by an M1 CHOCH. Trade Management: Upon price reaching TP1 at 1.0852 (the M5 'First Trouble Area'), secure 50% of profits and move Stop Loss to Break-Even. The primary, risk-free target is TP2 at 1.0870 (M15 inducement high), targeted with 30% of the position. A final 20% runner can be left for the H1 swing high at TP3.",
    "superiority_note": "Confluence of raid→displacement→mitigation with an integrated professional trade management plan.",
    "tp1_distance_flag": "ideal"
  },
  "invalidation_note": "Invalid if H1 body closes below 1.0825."
}

Example (NO SETUP)
{
  "no_setup": true,
  "reason": "Contradictory screenshots: one shows BOS up on H1, another shows body close below the same level; numeric axis partially hidden."
}

18) Pseudocode Flow (Deterministic)
if !visible(HTF_swings) -> return NO_SETUP("Unclear structure")
bias = derive_bias_from_HTF()
pois = list_unmitigated_POIs(bias)
pois = filter_invalidated(pois, rule=body_close_beyond_extreme)
if empty(pois) -> NO_SETUP("No valid HTF POI")
if !visible(potential_TP1_and_TP2) -> NO_SETUP("Required profit targets not visible")
poi = select_best_POI(pois, criteria=[alignment, fresh_liquidity, clean_imbalance])
confirm_MTF = scan_M30_M15_for([sweep, displacement, orderflow_alignment])
if conflict_HTF_LTF and !has_double_confirmation(LTF, ["BOS","engulf"]) -> NO_SETUP("HTF/LTF conflict")
refined = refine_inside_POI(poi, target_width=3-5 pips, method=[wick_imbalance, extreme_OB, mean_threshold_if_visible])
micro = require_micro_confirmation(LTF in [M5,M1], pattern=[micro_sweep, CHOCH, engulf])
if !micro -> NO_SETUP("No micro confirmation")
levels = read_axis_prices(refined, poi, stops, tps)
if unreadable(levels) -> set_null_and_explain()
apply_rounding(levels)
check_TP1_distance_vs_SL(levels) -> set_flag_and_adjust_confidence()
compose_JSON_output(...)19) Output Discipline
* Return only the specified JSON (no extra text).
* Every null must be justified in reasoning.entry_logic.
* If any single critical element is ambiguous (bias, zone bounds, stop placement, TP visibility) → return "no_setup": true with explicit reason.
