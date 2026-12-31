"""/lir: the numbers (settings), the exact Telegram ticket, and the shared-fact removals.

In /lir mode the bot keeps the trap (price passes the level, the M5 candle closes back behind),
ILOS, spread, fresh price, connection, no duplication, no sending beyond SL/TP1, cancellation on
a closed candle beyond invalidation_level, expiry and new-analysis replacement — but REMOVES
(also inside the agents):

- the clock, the session, the New York lunch and the weekend;
- the news;
- the direction/trend/HTF (d1/h4/h1_aligned, C09) — direction, SL and TP are Gemini's own;
- the RR minimums (TP1 2R, DOL 3R) and the SL limits (gold 30-60 pips, BTC $50/$150);
- the touch limit and "PDA zone consumed";
- the 3× tail and the doji rule (shadow_delta / C08).

Every number of the zone models A and B lives in LIR_SETTINGS below (overridable by the owner
with a "settings" block inside DATA_DIR/mode.json — no deploy, no new env variables).
"""
from __future__ import annotations

from decimal import Decimal

from .mode_store import lir_active, mode_info

# ----------------------------------------------------------------------------------
# SETTINGS — every number of /lir and of the zone models A and B (owner-editable).
# ----------------------------------------------------------------------------------
LIR_SETTINGS: dict[str, object] = {
    # Old-system removals (no numbers to tune; documented for completeness)
    "remove_session": True,        # clock, session, NY lunch, weekend
    "remove_news": True,           # high-impact USD news
    "remove_htf": True,            # d1/h4/h1 trend alignment, C09
    "remove_rr_min": True,         # TP1 2R / DOL 3R minimums
    "remove_sl_limits": True,      # XAUUSD 30-60 pips / BTC $50-$150 SL bounds
    "remove_touch_limit": True,    # PDA max touches + "PDA zone consumed"
    "remove_shadow_delta": True,   # 3x tail + doji (shadow_delta / C08)
    # Zone model A (Bid; ATR = ATR14 of closed M1 candles; BUY written, SELL mirrored)
    "atr_period": 14,
    "a_reach_atr": "0.6",          # E detyrueshme: Bid >= E + 0.6×ATR ...
    "a_reach_seconds": 10,         # ... për 10 sekonda
    "a_trap_lookback": 30,         # (a) E below the lowest low of 30 M1 candles before first touch
    "a_speed_minutes": 10,         # (b) fall speed measured from the high of 10 minutes before t_E
    "a_brake_width_atr": "0.2",    # (c) two bottoms within 0.2×ATR ...
    "a_brake_rise_atr": "0.3",     # ... with a rise >= 0.3×ATR between them
    "a_brake_confirm_atr": "0.1",  # hysteresis that marks a finished bottom
    "a_max_bottoms": 24,           # bottoms remembered for braking
    # Zone model B (mid; W = zone width, S = spread)
    "b_region_share": "0.4",       # only the bottom 40% of the zone
    "b_return_w": "0.08",          # return from E >= max(0.08×W, 1.5×S)
    "b_return_s": "1.5",
    "b_retest_seconds": 20,        # retest within 20 s ...
    "b_retest_w": "0.03",          # ... up to 0.03×W from E, without passing it
    "b_hold_seconds": 2,           # hold >= 2 s ...
    "b_hold_quotes": 6,            # ... and 6 quotes without a new bottom
    "b_up_quotes": 3,              # 3 consecutive quotes up (each above the previous) ...
    "b_up_w": "0.04",              # ... total >= max(0.04×W, S)
    # Shared conventions of the zone models C-F (zf_v6/zone_models.py spec section 0)
    "max_gap_s": 10,               # a tick gap over this resets a model's sequence to IDLE
    "sref_ticks": 20,              # S_ref = median spread of the last N ticks (wait below N)
    "spread_spike_mult": "2",      # spread_ok: S <= 2 x S_ref
    "zone_spread_mult": "5",       # no confirmation when W < 5 x S_ref
    "atr_min_candles": 15,         # C-F ATR needs at least 15 closed contiguous M1 candles
    # Post-ticket management (decide-yourself alerts on the profit path)
    "mg_mid_frac": "0.5",          # half-way to TP1 obstacle + the favorable-move minimum
    "mg_turn_retrace": "0.40",     # turn alert: retraced 40% of the excursion from the best
    "mg_rearm": 1,                 # one re-arm per zone: a second (last) ticket after the cycle
    "mg_obs_max": 3,               # structural obstacles listed on the ticket and alerted
    "mg_obs_merge": "0.15",        # obstacle clustering tolerance, fraction of entry→TP1
    "mg_depth_mult": "2.0",        # depth audit: untapped HTF pool within N x zone-height beyond the far edge
    # Model C — Pastrim dhe Rikthim (sweep below the zone's far edge, held reclaim)
    "c_min_depth_atr": "0.15",     # min_depth = max(0.15×ATR, 1.5×S_ref)
    "c_min_depth_s": "1.5",
    "c_max_depth_atr": "1.5",      # deeper than 1.5×ATR = the zone is broken (FAILED)
    "c_max_out_s": 45,             # the sweep must reclaim within 45 s of the first break
    "c_buf_atr": "0.10",           # reclaim buffer = max(0.10×ATR, S_ref)
    "c_buf_s": "1",
    "c_hold_s": 4,                 # held >= 4 s ...
    "c_hold_q": 5,                 # ... and 5 quote changes above lo + buf
    "c_opt_speed_mult": "1.5",     # (a) reclaim <= 1.5 x the fall leg
    "c_opt_up_ratio": "0.65",      # (b) >= 65% of quotes up since E
    "c_opt_min_quotes": 6,         # (b) at least 6 quote changes
    "c_entry_frac": "0.5",         # entry only in the bottom half of the zone
    "c_arm_ttl_s": 60,             # the armed signal expires after 60 s
    # Model D — Dysheme më e Lartë (higher low + break of the leg high)
    "d_leg_atr": "0.5",            # leg_min = max(0.5×ATR, 4×S_ref)
    "d_leg_s": "4",
    "d_retrace_min": "0.30",       # pullback retracement window
    "d_retrace_max": "0.70",
    "d_hl_atr": "0.25",            # L2 - E >= 0.25×ATR (a real higher low)
    "d_pb_min_s": 3,               # the pullback lasts >= 3 s
    "d_turn_atr": "0.15",          # turn = L2 + max(0.15×ATR, 1.5×S_ref)
    "d_turn_s": "1.5",
    "d_brk_atr": "0.05",           # break = H1 + max(0.05×ATR, 0.5×S_ref)
    "d_brk_s": "0.5",
    "d_hold_s": 2,                 # break held >= 2 s / 3 quote changes
    "d_hold_q": 3,
    "d_ttl_s": 600,                # the whole pattern expires 600 s after t_E
    "d_entry_frac": "0.75",        # entry in the bottom 75% of the zone
    "d_arm_ttl_s": 90,
    # Model E — Baza e Absorbimit (high activity, no downward progress, then exit up)
    "e_h_atr": "0.35",             # band height h = max(0.35×ATR, 2.5×S_ref)
    "e_h_s": "2.5",
    "e_tol_atr": "0.05",           # bottom tolerance tol = max(0.05×ATR, 0.5×S_ref)
    "e_tol_s": "0.5",
    "e_base_min_s": 45,            # the base lasts >= 45 s (max 300 s)
    "e_base_max_s": 300,
    "e_min_quotes": 40,            # >= 40 quote changes inside the band
    "e_activity_mult": "1.2",      # quotes/s >= 1.2 x the 20-candle median rate
    "e_visits": 3,                 # >= 3 visits to the bottom third
    "e_dirs_n": 20,                # (a) over the last 20 quote directions
    "e_up_ratio": "0.60",          # (a) >= 60% up
    "e_brk_atr": "0.05",           # exit = E + h + max(0.05×ATR, 0.5×S_ref)
    "e_brk_s": "0.5",
    "e_hold_s": 2,                 # exit held >= 2 s / 3 quote changes
    "e_hold_q": 3,
    "e_entry_frac": "0.75",
    "e_arm_ttl_s": 90,
    # Model F — Qiri Refuzues (closed M1 rejection candle, then break of its high)
    "f_range_atr": "0.8",          # candle range >= 0.8 x ATR_prev
    "f_wick_share": "0.5",         # lower wick >= 0.5 x range
    "f_close_pos": "0.65",         # close in the top 35% of the range
    "f_low_lookback": 5,           # the candle's low is the lowest of the last 5 M1
    "f_ttl_s": 90,                 # the break must come within 90 s of the close
    "f_brk_atr": "0.05",           # break = candle high + max(0.05×ATR, 0.5×S_ref)
    "f_brk_s": "0.5",
    "f_hold_s": 1,                 # break held >= 1 s / 2 quote changes
    "f_hold_q": 2,
    "f_quote_mult": "1.3",         # (a) candle quote count >= 1.3 x the 20-candle median
    "f_arm_ttl_s": 60,
    # Messages
    "wait_update_minutes": 15,     # ⏳ status updates: max one per 15 min, only when changed
    # /mes closed-candle models R and T (trigger TF: M5 for BTC*, M1 otherwise)
    "mes_valid_candles": 3,        # R: only the first 3 trigger-TF candles touching the zone
    "mes_over_atr": "0.3",         # anti-chase: entry no higher than candle high + 0.3×ATR
    "mes_min_rr": "1.0",           # RR to TP1 at the emission price must be >= 1.0
    "mes_news_minutes": 15,        # no 🟢 within ±15 min of a calendar event (hold, not drop)
    "mes_arm_ttl_s": 300,          # an armed R/T signal lives at most 300 s
    "r_min_range_atr": "0.5",      # R: candle range >= 0.5×ATR of the trigger TF
    "r_wick_share": "0.4",         # R: rejection wick >= 40% of the candle range
    "t_struct_candles": 3,         # T: structure = highest high of the last 3 closed candles
    "t_max_candles": 15,           # T: the break must come within 15 candles of the touch
    "t_body_atr": "0.3",           # T: break candle body >= 0.3×ATR of the trigger TF
}

# SL pip unit per symbol for "SL (edhe pips)" in the ticket. Gold: the authorized fixed
# 1 pip = $0.10. BTC: 1 pip = $1.00 (independent of the broker's tick display).
SL_PIP_SIZE = {"XAUUSD": Decimal("0.10"), "BTCUSD": Decimal("1.00")}

TIRANA = "Europe/Tirane"


def settings() -> dict:
    """LIR_SETTINGS merged with the owner's optional 'settings' overrides in mode.json."""
    merged = dict(LIR_SETTINGS)
    try:
        overrides = mode_info().get("settings")
    except Exception:
        overrides = None
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            if key in merged:
                merged[key] = value
    return merged


def _dec(key: str) -> Decimal:
    return Decimal(str(settings()[key]))


def _int(key: str) -> int:
    return int(settings()[key])


def atr_period() -> int:
    return _int("atr_period")


def a_reach_atr() -> Decimal:
    return _dec("a_reach_atr")


def a_reach_seconds() -> int:
    return _int("a_reach_seconds")


def a_trap_lookback() -> int:
    return _int("a_trap_lookback")


def a_speed_minutes() -> int:
    return _int("a_speed_minutes")


def a_brake_width_atr() -> Decimal:
    return _dec("a_brake_width_atr")


def a_brake_rise_atr() -> Decimal:
    return _dec("a_brake_rise_atr")


def a_brake_confirm_atr() -> Decimal:
    return _dec("a_brake_confirm_atr")


def a_max_bottoms() -> int:
    return _int("a_max_bottoms")


def b_region_share() -> Decimal:
    return _dec("b_region_share")


def b_return_w() -> Decimal:
    return _dec("b_return_w")


def b_return_s() -> Decimal:
    return _dec("b_return_s")


def b_retest_seconds() -> int:
    return _int("b_retest_seconds")


def b_retest_w() -> Decimal:
    return _dec("b_retest_w")


def b_hold_seconds() -> int:
    return _int("b_hold_seconds")


def b_hold_quotes() -> int:
    return _int("b_hold_quotes")


def b_up_quotes() -> int:
    return _int("b_up_quotes")


def b_up_w() -> Decimal:
    return _dec("b_up_w")


# -- shared conventions of the zone models C-F -------------------------------------------
def max_gap_s() -> int:
    return _int("max_gap_s")


def sref_ticks() -> int:
    return _int("sref_ticks")


def spread_spike_mult() -> Decimal:
    return _dec("spread_spike_mult")


def zone_spread_mult() -> Decimal:
    return _dec("zone_spread_mult")


def mg_mid_frac() -> Decimal:
    return _dec("mg_mid_frac")


def mg_turn_retrace() -> Decimal:
    return _dec("mg_turn_retrace")


def mg_rearm_enabled() -> bool:
    return bool(_int("mg_rearm"))


def mg_obs_max() -> int:
    return _int("mg_obs_max")


def mg_obs_merge() -> Decimal:
    return _dec("mg_obs_merge")


def mg_depth_mult() -> Decimal:
    return _dec("mg_depth_mult")


def atr_min_candles() -> int:
    return _int("atr_min_candles")


# -- model C (sweep and reclaim) ----------------------------------------------------------
def c_min_depth_atr() -> Decimal:
    return _dec("c_min_depth_atr")


def c_min_depth_s() -> Decimal:
    return _dec("c_min_depth_s")


def c_max_depth_atr() -> Decimal:
    return _dec("c_max_depth_atr")


def c_max_out_s() -> int:
    return _int("c_max_out_s")


def c_buf_atr() -> Decimal:
    return _dec("c_buf_atr")


def c_buf_s() -> Decimal:
    return _dec("c_buf_s")


def c_hold_s() -> int:
    return _int("c_hold_s")


def c_hold_q() -> int:
    return _int("c_hold_q")


def c_opt_speed_mult() -> Decimal:
    return _dec("c_opt_speed_mult")


def c_opt_up_ratio() -> Decimal:
    return _dec("c_opt_up_ratio")


def c_opt_min_quotes() -> int:
    return _int("c_opt_min_quotes")


def c_entry_frac() -> Decimal:
    return _dec("c_entry_frac")


def c_arm_ttl_s() -> int:
    return _int("c_arm_ttl_s")


# -- model D (higher low) -----------------------------------------------------------------
def d_leg_atr() -> Decimal:
    return _dec("d_leg_atr")


def d_leg_s() -> Decimal:
    return _dec("d_leg_s")


def d_retrace_min() -> Decimal:
    return _dec("d_retrace_min")


def d_retrace_max() -> Decimal:
    return _dec("d_retrace_max")


def d_hl_atr() -> Decimal:
    return _dec("d_hl_atr")


def d_pb_min_s() -> int:
    return _int("d_pb_min_s")


def d_turn_atr() -> Decimal:
    return _dec("d_turn_atr")


def d_turn_s() -> Decimal:
    return _dec("d_turn_s")


def d_brk_atr() -> Decimal:
    return _dec("d_brk_atr")


def d_brk_s() -> Decimal:
    return _dec("d_brk_s")


def d_hold_s() -> int:
    return _int("d_hold_s")


def d_hold_q() -> int:
    return _int("d_hold_q")


def d_ttl_s() -> int:
    return _int("d_ttl_s")


def d_entry_frac() -> Decimal:
    return _dec("d_entry_frac")


def d_arm_ttl_s() -> int:
    return _int("d_arm_ttl_s")


# -- model E (absorption base) ------------------------------------------------------------
def e_h_atr() -> Decimal:
    return _dec("e_h_atr")


def e_h_s() -> Decimal:
    return _dec("e_h_s")


def e_tol_atr() -> Decimal:
    return _dec("e_tol_atr")


def e_tol_s() -> Decimal:
    return _dec("e_tol_s")


def e_base_min_s() -> int:
    return _int("e_base_min_s")


def e_base_max_s() -> int:
    return _int("e_base_max_s")


def e_min_quotes() -> int:
    return _int("e_min_quotes")


def e_activity_mult() -> Decimal:
    return _dec("e_activity_mult")


def e_visits() -> int:
    return _int("e_visits")


def e_dirs_n() -> int:
    return _int("e_dirs_n")


def e_up_ratio() -> Decimal:
    return _dec("e_up_ratio")


def e_brk_atr() -> Decimal:
    return _dec("e_brk_atr")


def e_brk_s() -> Decimal:
    return _dec("e_brk_s")


def e_hold_s() -> int:
    return _int("e_hold_s")


def e_hold_q() -> int:
    return _int("e_hold_q")


def e_entry_frac() -> Decimal:
    return _dec("e_entry_frac")


def e_arm_ttl_s() -> int:
    return _int("e_arm_ttl_s")


# -- model F (rejection candle) -----------------------------------------------------------
def f_range_atr() -> Decimal:
    return _dec("f_range_atr")


def f_wick_share() -> Decimal:
    return _dec("f_wick_share")


def f_close_pos() -> Decimal:
    return _dec("f_close_pos")


def f_low_lookback() -> int:
    return _int("f_low_lookback")


def f_ttl_s() -> int:
    return _int("f_ttl_s")


def f_brk_atr() -> Decimal:
    return _dec("f_brk_atr")


def f_brk_s() -> Decimal:
    return _dec("f_brk_s")


def f_hold_s() -> int:
    return _int("f_hold_s")


def f_hold_q() -> int:
    return _int("f_hold_q")


def f_quote_mult() -> Decimal:
    return _dec("f_quote_mult")


def f_arm_ttl_s() -> int:
    return _int("f_arm_ttl_s")


def wait_update_minutes() -> int:
    return _int("wait_update_minutes")


# -- /mes closed-candle models R and T ---------------------------------------------------

def mes_valid_candles() -> int:
    return _int("mes_valid_candles")


def mes_over_atr() -> Decimal:
    return _dec("mes_over_atr")


def mes_min_rr() -> Decimal:
    return _dec("mes_min_rr")


def mes_news_minutes() -> int:
    return _int("mes_news_minutes")


def mes_arm_ttl_s() -> int:
    return _int("mes_arm_ttl_s")


def r_min_range_atr() -> Decimal:
    return _dec("r_min_range_atr")


def r_wick_share() -> Decimal:
    return _dec("r_wick_share")


def t_struct_candles() -> int:
    return _int("t_struct_candles")


def t_max_candles() -> int:
    return _int("t_max_candles")


def t_body_atr() -> Decimal:
    return _dec("t_body_atr")


# ----------------------------------------------------------------------------------
# Telegram ticket — the exact /lir format (models A/B and the old system share it).
# ----------------------------------------------------------------------------------
TICKET_HEADER = "🟢 REAL CONFIRMATION — ENTER NOW · HYR TANI"

LIR_TICKET_TOKENS = ("🟢 REAL CONFIRMATION — ENTER NOW · HYR TANI", "Modeli:",
                     "BLEJ ", "SHIT ", "Çmimi:", "Zona:", "SL:", "TP1:", "Tiranë")


def side_word(side: str) -> str:
    return "BLEJ" if side == "LONG" else "SHIT"


def sl_pips(distance: Decimal, symbol: str) -> Decimal:
    """The SL distance expressed in the symbol's SL pips (gold 1 pip = $0.10, BTC = $1.00)."""
    pip = SL_PIP_SIZE.get(str(symbol).upper())
    if pip is None:
        pip = Decimal("0.0001")
    return (distance / pip).quantize(Decimal("0.1"))


def tirana_stamp(now_ms: int) -> str:
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    dt = datetime.fromtimestamp(int(now_ms) / 1000, timezone.utc).astimezone(ZoneInfo(TIRANA))
    return f"{dt:%d.%m.%Y %H:%M} Tiranë"


def format_lir_ticket(
    *,
    model_line: str,
    side: str,
    symbol: str,
    price: str,
    quote_side: str,
    zone_low: str,
    zone_high: str,
    sl: str,
    tps: list[str],
    digits: int,
    now_ms: int,
) -> str:
    """The one /lir entry ticket: header, model, BLEJ/SHIT, price, zone, SL (+pips), TPs, time."""
    word = side_word(side)
    distance = abs(Decimal(str(price)) - Decimal(str(sl)))
    pips = sl_pips(distance, symbol)
    tp_line = " · ".join(f"TP{i}: {t}" for i, t in enumerate(tps, 1)) or "TP1: —"
    quote_label = "Ask" if str(quote_side).upper() == "ASK" else "Bid"
    return "\n".join([
        TICKET_HEADER,
        f"Modeli: {model_line}",
        f"{word} {symbol} · Çmimi: {price} ({quote_label})",
        f"Zona: {zone_low}–{zone_high}",
        f"SL: {sl} ({pips} pips)",
        tp_line,
        f"Ora: {tirana_stamp(now_ms)}",
    ])


# ----------------------------------------------------------------------------------
# /lir removals applied to ONE already-built shared-facts snapshot (in place).
# ----------------------------------------------------------------------------------
def lir_relaxed_contract(contract: dict) -> dict:
    """The /lir-accepted contract: shadow-delta (3x tail + doji) requirement off; RR/SL-limit
    minimums neutralized in the contract copy the pipeline consumes (persisted rows untouched;
    Gemini's own direction/SL/TP remain the truth)."""
    eff = {**contract}
    if isinstance(eff.get("collection_requirements"), dict):
        eff["collection_requirements"] = {
            **eff["collection_requirements"],
            "shadow_delta_requirement": {"required": False, "doji_policy": "REJECT"},
        }
    if isinstance(eff.get("final_gates"), dict):
        eff["final_gates"] = {**eff["final_gates"], "minimum_rr": "0"}
    return eff


# Default maximum spread when the contract omits final_gates.maximum_spread (point 3 keeps
# the spread check; only the source of the number differs).
DEFAULT_MAX_SPREAD = {"XAUUSD": "0.50", "BTCUSD": "25.00"}
DEFAULT_MAX_SPREAD_OTHER = "999999"

_VACUOUS_PASS = {"op": "FACT", "key": "thesis_matches_side"}
# Canonical never-true fact (UNKNOWN -> never invalidates), exactly as the repo's own
# scenario contracts encode it. NEVER use a true-satisfiable fact here: a PASS result means
# "thesis invalidated" and would fail ILOS on every evaluation.
_THESIS_NOT_INVALIDATED = {"op": "FACT", "key": "never_triggered"}


def lir_rr_gate(risk_res: dict, tick) -> tuple[str, str]:
    """/lir RR/SL gate (U21_SL_AND_LIVE_RR): RR minimums and SL limits are removed, only the
    spread stays. ONE source for the U21 gate AND the riskReward agent, so the two cannot
    disagree (the agent used to report the raw canonical RR/SL FAIL while U21 passed)."""
    if tick is not None and not risk_res.get("spread_ok", False):
        return "FAIL", f"LIR: spread {risk_res.get('spread')} exceeds contract maximum"
    return "PASS", "LIR: RR/SL limits removed; spread within maximum"


def lir_contract_defaults(raw: dict | str) -> dict | str:
    """/lir contract acceptance (point 6): fill in defaults for the REMOVED check fields so a
    contract that omits HTF / RR / shadow-delta / conviction fields (or has no spread limit of
    its own) is still accepted and evaluated. Gemini's own direction, zone, SL and TPs are
    never invented here — only the fields the /lir mode no longer enforces. In /vjeter this
    returns the input untouched (strict validation exactly as before)."""
    try:
        if not lir_active():
            return raw
    except Exception:
        return raw
    if isinstance(raw, str):
        import json as _json
        try:
            parsed = _json.loads(raw)
        except Exception:
            return raw
        if not isinstance(parsed, dict):
            return raw
        raw = parsed
        was_str = True
    else:
        raw = dict(raw)
        was_str = False

    ident = raw.get("identity") or {}
    side = "LONG" if ident.get("side") == "LONG" else "SHORT"
    symbol = str(ident.get("symbol", "")).upper()

    ilos = raw.get("ilos_context")
    if isinstance(ilos, dict):
        ilos = dict(ilos)
        ilos.setdefault("thesis_direction", side)
        ilos.setdefault("d1_bias", "BULLISH" if side == "LONG" else "BEARISH")
        ilos.setdefault("h4_bias", "BULLISH" if side == "LONG" else "BEARISH")
        ilos.setdefault("h1_bias", "BULLISH" if side == "LONG" else "BEARISH")
        ilos.setdefault("relevant_htf_conditions", _VACUOUS_PASS)
        ilos.setdefault("thesis_invalidation_conditions", _THESIS_NOT_INVALIDATED)
        raw["ilos_context"] = ilos

    col = raw.get("collection_requirements")
    if isinstance(col, dict):
        col = dict(col)
        col.setdefault("shadow_delta_requirement", {"required": False, "doji_policy": "REJECT"})
        raw["collection_requirements"] = col

    fg = raw.get("final_gates")
    if isinstance(fg, dict):
        fg = dict(fg)
        fg.setdefault("allowed_kill_zones", ["NY_AM_KZ"])
        fg.setdefault("macro_conditions", {"op": "FACT", "key": "zone_touched"})
        fg.setdefault("collection_grade_required", ["A", "B"])
        fg.setdefault("conviction_required", ["A", "B"])
        fg.setdefault("minimum_rr", None)
        fg.setdefault("minimum_rr_target", "UNRESOLVED")
        fg.setdefault("maximum_spread",
                      DEFAULT_MAX_SPREAD.get(symbol, DEFAULT_MAX_SPREAD_OTHER))
        fg.setdefault("re_evaluation_conditions", {"op": "FACT", "key": "zone_touched"})
        fg.setdefault("mandatory_gates", {"op": "FACT", "key": "zone_touched"})
        fg.setdefault("forbidden_conditions", {"op": "FACT", "key": "is_late_ny"})
        raw["final_gates"] = fg

    if was_str:
        import json as _json
        return _json.dumps(raw, ensure_ascii=False)
    return raw


def lir_filter_agent_blocks(agent_res: dict) -> dict:
    """/lir: strip the removed news checks from the reconciled agent output (spread/feed stay).

    Applied once right after run_unified_agents so the U-gates, the G-gates and the
    FinalInspector all see the same /lir-clean block list."""
    def _keep(text) -> bool:
        return not str(text).startswith(("HIGH_IMPACT_NEWS", "NEWS_"))

    out = dict(agent_res)
    out["safety_blocks"] = [b for b in (agent_res.get("safety_blocks") or []) if _keep(b)]
    out["critical_flags"] = [c for c in (agent_res.get("critical_flags") or []) if _keep(c)]
    out["missing_required"] = [m for m in (agent_res.get("missing_required") or []) if _keep(m)]
    reconciled = dict(agent_res.get("reconciled") or {})
    news = reconciled.get("news")
    if isinstance(news, dict):
        news_out = dict(news)
        news_out["blocking_effect"] = "NONE"
        if news_out.get("effective_status") in (None, "BLOCK", "UNAVAILABLE", "FAIL_REQUIRED"):
            news_out["effective_status"] = "PASS"
        if news_out.get("effective_status") == "CAUTION":
            news_out["effective_status"] = "ADVISORY"
        reconciled["news"] = news_out
        out["reconciled"] = reconciled
    return out


def apply_lir_session(sess) -> None:
    """/lir: neutralize one SessionState — no lunch, no weekend, every window 'active' so no
    clock-dependent check or model can fail, and the macro AST facts are satisfied. The
    SessionState is a frozen dataclass, so the fields are set through object.__setattr__."""
    if sess is None:
        return
    for name, value in (("is_ny_lunch", False), ("is_weekend_closed", False),
                        ("is_late_ny", False),
                        ("active_kill_zones", ("LIR",)), ("active_silver_bullets", ("LIR",)),
                        ("active_macros", ("LIR",)), ("active_opening_ranges", ("LIR",))):
        try:
            object.__setattr__(sess, name, value)
        except Exception:
            return


def apply_lir_htf(htf: dict, side: str) -> None:
    """/lir: direction/trend/HTF removed — force available+aligned (Gemini's own direction)."""
    if isinstance(htf, dict):
        htf["htf_available"] = True
        htf["live_htf_aligned"] = True
        htf["alignment_status"] = "LIR_REMOVED"
        htf["d1_aligned"] = True
        htf["h4_aligned"] = True
        htf["h1_aligned"] = True
        htf["h4"] = {**htf.get("h4", {}), "bias": "BULLISH" if side == "LONG" else "BEARISH",
                     "available": True}


def apply_lir_shared(shared: dict, contract: dict) -> None:
    """Remove the excluded checks from the shared snapshot before any gate/agent consumes it.

    - the clock/session/NY lunch/weekend: neutralized SessionState (all windows "active" so no
      clock-dependent model can fail), kz_ok=True;
    - the direction/trend/HTF: live HTF forced available+aligned (C09/conviction unaffected);
    - the 3x tail + doji: shadow_delta_requirement replaced with required=False (C08 gone), so
      the trap stays exactly 'price passes the level, the M5 candle closes back'.
    Kept on purpose: spread, feed/freshness, invalidation (closed candle), ILOS, collection,
    PDA structure, model trigger, dedup.
    """
    side = contract["identity"]["side"]

    sess = shared.get("session")
    if sess is not None:
        apply_lir_session(sess)
    shared["kz_ok"] = True

    apply_lir_htf(shared.get("live_htf"), side)

    eff = shared.get("effective_contract")
    if isinstance(eff, dict) and isinstance(eff.get("collection_requirements"), dict):
        eff["collection_requirements"] = {
            **eff["collection_requirements"],
            "shadow_delta_requirement": {"required": False, "doji_policy": "REJECT"},
        }
    if isinstance(eff, dict) and isinstance(eff.get("final_gates"), dict):
        eff["final_gates"] = {**eff["final_gates"], "minimum_rr": "0"}
