"""/lir: the two independent zone models A and B (alerting only — ZERO order code).

They run ONLY in /lir mode, on every price, for every zone the old system still tracks — and
they KEEP following a zone even when the old system refuses it or stops tracking it
(NEEDS_REANALYSIS, MISSED_ENTRY). They send on their own, even when every agent says NO; only
the point-3 conditions apply (spread, fresh price, connection, no duplication, never beyond
SL/TP1, cancellation on a closed candle beyond invalidation_level, expiry, new analysis).

Model A (Bid; ATR = ATR14 of closed M1 candles; BUY written, SELL mirrored):
  - starts when Bid <= zone_high; E = lowest Bid, t_E = its time;
  - mandatory: Bid >= E + 0.6×ATR sustained for 10 seconds;
  - and 2 of 4:
      (a) trap: E below the lowest low of 30 closed M1 candles before the first touch, and
          Bid returns above it;
      (b) fast reversal: speed E -> first threshold moment > fall speed from the high of the
          10 minutes before t_E down to E;
      (c) braking: two bottoms within 0.2×ATR with a rise >= 0.3×ATR between them;
      (d) break: Bid above the high of the closed M1 candle before E's minute;
  - a new low resets (the bottoms history is kept for braking);
  - entry: Ask inside the zone, otherwise once "↩️ Prit kthimin në zonë".

Model B (mid; W = zone width, S = spread), only in the bottom 40% of the zone:
  - E = the low; a new low resets;
  - return from E >= max(0.08×W, 1.5×S);
  - within 20 s a retest to 0.03×W of E without passing it;
  - hold >= 2 s and 6 quotes without a new bottom;
  - 3 consecutive quotes up (each above the previous), total >= max(0.04×W, S);
  - entry: Ask still in the bottom 40%.

Whichever of the old system, A, B, C, D, E or F confirms first sends 🟢 HYR TANI — ONCE per zone
(zf_zone_emissions is the durable first-wins registry shared with the old system; the delivered
outbox rows prove the winner across restarts, so no confirmer can ever double-send).
Every OTHER model that completes its conditions AFTER the first 🟢 sends exactly one 🟡
"Konfirmoi edhe Modeli X" informational row (no entry price, once per model per zone) — the
owner sees who else confirmed and who lost the race; the first 🟢 stays the only entry ticket.
After the ticket is delivered, the trade itself is watched (decide-yourself alerts, once each
unless noted): 🎯 TP reached → close some or let it run, 🎯 half-way to TP1 → scale-out point,
💰 turn from the best price (re-arms on every new extreme) → close some + SL to breakeven,
⚠️ back inside the zone, 💰 back at the entry → exit without a loss, ⚠️ SL touched → close
everything and stop.
An SL touch before the entry only warns (⚠️, once). All numbers live in zf_v6/lir.py.

Models C-F share one set of conventions (flipped BUY-terms space, S = raw spread):
  - S_ref = the median spread of the last 20 ticks (they wait for fewer); a quote is a CHANGE
    of p = sgn×Bid; 10 s without a quote drops every C-F machine back to IDLE (warned flags and
    the spread history survive); W < 5×S_ref never confirms; S > 2×S_ref never confirms;
  - C: sweep below the zone's near edge (0.15-1.5×ATR deep), reclaim above lo+max(0.10×ATR,S_ref)
    within 45 s, held 4 s / 5 quotes → armed; entry only in the bottom half of the zone;
  - D: leg H1-E ≥ max(0.5×ATR, 4×S_ref), pullback retrace 0.30-0.70 with L2-E ≥ 0.25×ATR lasting
    ≥ 3 s, turn above L2+max(0.15×ATR, 1.5×S_ref), break above H1+max(0.05×ATR, 0.5×S_ref)
    held 2 s / 3 quotes → armed; the whole pattern expires 600 s after t_E;
  - E: a base on [E-tol, E+h] with h=max(0.35×ATR, 2.5×S_ref), tol=max(0.05×ATR, 0.5×S_ref)
    lasting ≥ 45 s with ≥ 40 quotes at ≥ 1.2× the 20-candle median rate and ≥ 3 visits to the
    bottom half, then a breakout above E+h+max(0.05×ATR, 0.5×S_ref) held 2 s / 3 quotes;
  - F: a closed M1 rejection candle (range ≥ 0.8×ATR_prev over the 15 candles before it, its low
    reaches the zone and it closes above the zone bottom, lower wick ≥ half the range, close in
    the top 35%, lowest low of the last 5 candles), then a tick break of its high
    +max(0.05×ATR_prev, 0.5×S_ref) held 1 s / 2 quotes within 90 s of the close;
  - an armed signal disarms below its floor or after its TTL; confirmation needs the price inside
    the model's entry region of the zone (otherwise one ↩️ per arming).

/mes adds the closed-candle models R and T (they run ONLY in /mes; /lir stays bit-identical):
  - trigger TF: M5 for BTC*, M1 otherwise; both judge CLOSED candles only (no retro-evaluation);
  - R (refuzim me bisht): a candle among the first 3 touching the zone, range >= 0.5×ATR,
    rejection wick >= 40% of the range, close in the upper half and back inside/above the zone;
  - T (thyerje strukture): after a touching candle, a close above the micro-structure high
    (highest high of the last 3 candles at the touch) with a body >= 0.3×ATR, within 15 candles;
  - shared guards at confirmation: RR to TP1 >= 1.0, no 🟢 within ±15 min of a calendar event
    (hold, not drop), anti-chase cap = candle high + 0.3×ATR (one ↩️ if the price ran away);
  - same once-per-zone registry, same 🟡 late-confirms, same point-3 dispatch revalidation
    (the R/T dispatch band is [arm floor, anti-chase cap] instead of the registered zone).
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal

from . import lir, mode_store
from .db import ZFDatabase
from .decimal_utils import fmt_price, to_decimal
from .market_feed import Bar, Tick, closed_only

log = logging.getLogger("prices")

AB_OUTBOX_PREFIX = "ABX:"

SOURCE_OLD = "OLD"
SOURCE_MODEL_A = "MODEL_A"
SOURCE_MODEL_B = "MODEL_B"
SOURCE_MODEL_C = "MODEL_C"
SOURCE_MODEL_D = "MODEL_D"
SOURCE_MODEL_E = "MODEL_E"
SOURCE_MODEL_F = "MODEL_F"
SOURCE_MODEL_R = "MODEL_R"
SOURCE_MODEL_T = "MODEL_T"
FIRST_CONFIRMER_OLD = "OLD"  # tr.emitted_by value when the old system confirmed first

MODEL_A_LABEL = "A"
MODEL_B_LABEL = "B"
MODEL_C_LABEL = "C"
MODEL_D_LABEL = "D"
MODEL_E_LABEL = "E"
MODEL_F_LABEL = "F"
MODEL_R_LABEL = "R"
MODEL_T_LABEL = "T"
MODEL_LABELS = (MODEL_A_LABEL, MODEL_B_LABEL, MODEL_C_LABEL, MODEL_D_LABEL,
                MODEL_E_LABEL, MODEL_F_LABEL, MODEL_R_LABEL, MODEL_T_LABEL)
MODEL_CF_LABELS = (MODEL_C_LABEL, MODEL_D_LABEL, MODEL_E_LABEL, MODEL_F_LABEL)
MODEL_RT_LABELS = (MODEL_R_LABEL, MODEL_T_LABEL)  # /mes only
MODEL_B_TEXT = "B — ritest + 3 kuota lart"

SOURCE_OF_MODEL = {
    MODEL_A_LABEL: SOURCE_MODEL_A, MODEL_B_LABEL: SOURCE_MODEL_B,
    MODEL_C_LABEL: SOURCE_MODEL_C, MODEL_D_LABEL: SOURCE_MODEL_D,
    MODEL_E_LABEL: SOURCE_MODEL_E, MODEL_F_LABEL: SOURCE_MODEL_F,
    MODEL_R_LABEL: SOURCE_MODEL_R, MODEL_T_LABEL: SOURCE_MODEL_T,
}
MODEL_OF_SOURCE = {
    SOURCE_MODEL_A: MODEL_A_LABEL, SOURCE_MODEL_B: MODEL_B_LABEL,
    SOURCE_MODEL_C: MODEL_C_LABEL, SOURCE_MODEL_D: MODEL_D_LABEL,
    SOURCE_MODEL_E: MODEL_E_LABEL, SOURCE_MODEL_F: MODEL_F_LABEL,
    SOURCE_MODEL_R: MODEL_R_LABEL, SOURCE_MODEL_T: MODEL_T_LABEL,
}

# The old system stops evaluating these two states, but A and B keep following the zone and
# own the expiry / invalidation cancellation messages themselves (no duplicates: the unified
# lifecycle notification for those transitions was enqueued exactly once at the transition).
AB_OWNED_STATUSES = ("NEEDS_REANALYSIS", "MISSED_ENTRY")

MIN_MS = 60_000


def zone_key_of(setup_id: str, setup_version: int) -> str:
    return f"{setup_id}:v{setup_version}"


def is_ab_item(item: dict) -> bool:
    """True for /lir zone-model A/B rows (entry tickets and warnings alike)."""
    return str(item.get("outbox_id", "")).startswith(AB_OUTBOX_PREFIX)


def is_ab_warning(item: dict) -> bool:
    """A/B informational rows carry no candidate entry price (never entry evidence)."""
    return is_ab_item(item) and not str(item.get("candidate_exec_price") or "")


def ab_model_of(item: dict) -> str:
    """'A' … 'F' from the ABX dedup key "<zone_key>:AB:<model>[:aN]"."""
    tail = str(item.get("dedup_key", "")).split(":AB:", 1)
    if len(tail) != 2:
        return "A"
    model = tail[1].split(":", 1)[0]
    return model if model in MODEL_LABELS else "A"


def _d(value) -> Decimal:
    return to_decimal(value)


def _dec_str(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _bar_high_flipped(bar: Bar, f: int) -> Decimal:
    """The bar's upper extreme in flipped (BUY-terms) space: SELL candles negate like old.flip."""
    return bar.high if f > 0 else -bar.low


def _bar_low_flipped(bar: Bar, f: int) -> Decimal:
    """The bar's lower extreme in flipped (BUY-terms) space."""
    return bar.low if f > 0 else -bar.high


class ZoneTracker:
    """One zone (setup_id + version): zone metadata + the state of models A and B."""

    def __init__(self, row: dict, saved: dict[str, dict] | None = None):
        self.zone_key = zone_key_of(row["setup_id"], row["setup_version"])
        self.setup_id = row["setup_id"]
        self.setup_version = int(row["setup_version"])
        self.symbol = str(row["symbol"]).upper()
        self.side = row["side"]
        self.status = row["engine_status"]
        self.row_updated = row["updated_at_ms"]
        self.emitted = False
        self.emitted_by: str | None = None  # "OLD" or the model label of the FIRST ticket
        self.warned_sl = False
        self.cancel_kind: str | None = None
        self.last_m5_check_ms: int | None = None
        contract = json.loads(row["contract_json"])
        lv = contract["original_levels"]
        self.zone_low = _d(lv["real_zone_low"])
        self.zone_high = _d(lv["real_zone_high"])
        self.sl = _d(lv["structural_sl"])
        self.tps = [_d(lv[k]) for k in ("tp1", "tp2", "tp3") if lv.get(k) is not None]
        self.invalidation = _d(lv["invalidation_level"])
        # Extra registration details for the full-setup block of the 🟢 ticket (legacy rows
        # may lack them — every field is optional and simply omitted from the text).
        self.projected_entry = _d(lv["projected_entry"]) if lv.get("projected_entry") is not None else None
        _pda = contract.get("pda_context") or {}
        self.pda_type = _pda.get("pda_type")
        self.pda_rank = _pda.get("pda_rank")
        ident = contract["identity"]
        self.created_ms = int(ident["created_at_ms"])
        self.valid_until_ms = ident.get("valid_until_ms")
        self.max_spread = _d(contract["final_gates"]["maximum_spread"])
        self.digits = int(contract.get("symbol_spec", {}).get("digits", 2))
        em = contract.get("execution_model", {})
        self.old_model_label = f"#{em.get('primary_entry_model', '?')} {em.get('primary_entry_model_name', '')}".strip()
        state = json.loads(row.get("state_json") or "{}")
        self.old_alerted = bool(state.get("alerted_dedup_key"))
        self.a = self._default_a()
        self.b = self._default_b()
        self.c = self._default_c()
        self.d = self._default_d()
        self.e = self._default_e()
        self.f_m = self._default_f_m()
        self.r = self._default_r()
        self.t = self._default_t()
        if saved:
            defaults = {"A": self._default_a(), "B": self._default_b(), "C": self._default_c(),
                        "D": self._default_d(), "E": self._default_e(), "F": self._default_f_m(),
                        "R": self._default_r(), "T": self._default_t()}
            attrs = {"A": "a", "B": "b", "C": "c", "D": "d", "E": "e", "F": "f_m",
                     "R": "r", "T": "t"}
            for model, saved_state in saved.items():
                if model in defaults and isinstance(saved_state, dict):
                    setattr(self, attrs[model], {**defaults[model], **saved_state})

    def state_of(self, model: str) -> dict:
        """The persisted state dict of one model label ('A' … 'F', 'R', 'T')."""
        return {"A": self.a, "B": self.b, "C": self.c, "D": self.d,
                "E": self.e, "F": self.f_m, "R": self.r, "T": self.t}[model]

    # -- persisted state shapes (flipped BUY-terms space; Decimals as strings) -------------
    @staticmethod
    def _default_a() -> dict:
        return {"E": None, "t_E": None, "first_touch_ms": None, "min_low30": None,
                "thr_first_ms": None, "hold_since_ms": None, "ref_high": None,
                "high10": None, "t_high_ms": None, "a_ok": False, "b_ok": False, "d_ok": False,
                "c_ok": False, "bottoms": [], "pend_low": None, "pend_ms": None,
                "bounce_max": None, "warned_return_E": None}

    @staticmethod
    def _default_b() -> dict:
        return {"E": None, "t_E": None, "under": False, "armed_return": False,
                "returned_ms": None, "retest_ms": None, "hold_quotes": 0,
                "run": [], "hold_ok_seen": False, "up_ok_seen": False, "warned_return_E": None}

    # -- models C-F (flipped BUY-terms space; Decimals as strings) ---------------------------
    # "phase" is the machine state; warned=True means the ↩️ return warning was already sent
    # for the current arming; arm_* freeze the armed signal (floor, TTL, arming time).
    @staticmethod
    def _default_c() -> dict:
        return {"phase": "IDLE", "t_break": None, "E": None, "t_E": None, "t_reclaim": None,
                "q_n": 0, "up_n": 0, "hold_since_ms": None, "opt": "", "warned": False,
                "armed_ts_ms": None, "arm_floor": None, "arm_ttl_s": None, "atr": None}

    @staticmethod
    def _default_d() -> dict:
        return {"phase": "IDLE", "E": None, "t_E": None, "H1": None, "t_H1": None,
                "L2": None, "t_L2": None, "q_leg": 0, "q_at_H1": 0, "q_pb": 0, "q_pb_at_L2": 0,
                "hold_since_ms": None, "hold_n": 0, "opt": "", "warned": False,
                "armed_ts_ms": None, "arm_floor": None, "arm_ttl_s": None, "arm_brk": None,
                "atr": None}

    @staticmethod
    def _default_e() -> dict:
        return {"phase": "IDLE", "E": None, "t_E": None, "q_n": 0, "visits": 0,
                "seen_upper": False, "dirs": [], "t_qual": None, "spread_at_qual": None,
                "hold_since_ms": None, "hold_n": 0, "opt": "", "warned": False,
                "armed_ts_ms": None, "arm_floor": None, "arm_ttl_s": None, "atr": None}

    @staticmethod
    def _default_f_m() -> dict:
        return {"phase": "IDLE", "last_eval_candle_ts": None, "opt": "", "warned": False,
                "armed_ts_ms": None, "arm_floor": None, "arm_ttl_s": None, "arm_brk": None,
                "deadline_ms": None, "hold_since_ms": None, "hold_n": 0}

    # -- /mes models R and T (closed candles on the trigger TF: M5 for BTC*, M1 otherwise) --
    @staticmethod
    def _default_r() -> dict:
        return {"phase": "IDLE", "last_eval_candle_ts": None, "touch_n": 0, "warned": False,
                "armed_ts_ms": None, "arm_floor": None, "arm_cap": None, "arm_ttl_s": None,
                "atr": None}

    @staticmethod
    def _default_t() -> dict:
        return {"phase": "IDLE", "last_eval_candle_ts": None, "struct": None, "n": 0,
                "warned": False, "armed_ts_ms": None, "arm_floor": None, "arm_cap": None,
                "arm_ttl_s": None, "atr": None}

    def refresh(self, row: dict) -> None:
        """Status change (e.g. into NEEDS_REANALYSIS) — the zone stays, metadata updates."""
        self.status = row["engine_status"]
        self.row_updated = row["updated_at_ms"]

    # -- geometry (flipped BUY-terms space) ------------------------------------------------
    def f(self) -> int:
        return 1 if self.side == "LONG" else -1

    def top_bottom(self) -> tuple[Decimal, Decimal]:
        """(top, bottom) of the zone in flipped space: price falls into `top` like a BUY."""
        if self.side == "LONG":
            return self.zone_high, self.zone_low
        return -self.zone_low, -self.zone_high

    def width(self) -> Decimal:
        top, bottom = self.top_bottom()
        return top - bottom

    def sl_flipped(self) -> Decimal:
        return self.f() * self.sl

    def invalidation_flipped(self) -> Decimal:
        return self.f() * self.invalidation


class ZoneModelRunner:
    """Evaluates models A and B on every price; enqueues ABX outbox rows for delivery."""

    def __init__(self, db: ZFDatabase, config):
        self.db = db
        self.config = config
        self.zones: dict[str, ZoneTracker] = {}
        self._loaded_zone_keys: set[str] = set()
        self._last_sync_ms: int | None = None
        # Models C-F bookkeeping, per zone key (runner memory — rebuilt after a restart):
        self._sref: dict[str, list[tuple[int, str]]] = {}     # last N tick spreads (S_ref)
        self._cf_env: dict[str, dict] = {}                    # envelope: last p, ts, spreads
        self._cf_quotes: dict[str, dict] = {}                 # quote changes per closed M1 candle
        self._bars_m5: dict[str, list[Bar]] = {}              # latest closed M5 bars (obstacle map)
        self._bars_m1: dict[str, list[Bar]] = {}              # latest closed M1 bars (obstacle verdict)
        self._news: list = []                                 # calendar events for the /mes guard

    # -- persistence -----------------------------------------------------------------------
    def attach(self, row: dict) -> ZoneTracker:
        zk = zone_key_of(row["setup_id"], row["setup_version"])
        saved: dict[str, dict] = {}
        try:
            for r in self.db.load_ab_states():
                if r["zone_key"] == zk:
                    try:
                        saved[r["model"]] = json.loads(r["state_json"])
                    except Exception:
                        pass
        except Exception:
            log.exception("zf_ab_state load failed for %s", zk)
        tr = ZoneTracker(row, saved)
        self.zones[zk] = tr
        self._loaded_zone_keys.add(zk)
        return tr

    def _persist(self, tr: ZoneTracker, model: str, state: dict, now_ms: int) -> None:
        try:
            self.db.save_ab_state(tr.zone_key, model, tr.symbol, tr.side,
                                  json.dumps(state, ensure_ascii=False, sort_keys=True), now_ms)
        except Exception:
            log.exception("zf_ab_state persist failed for %s %s", tr.zone_key, model)

    # -- sync ------------------------------------------------------------------------------
    def sync(self, now_ms: int) -> None:
        """Refresh the tracked zone set (throttled to once per second — the hot tick path
        calls this on every price). Nothing is ever deleted: zones that leave the trackable
        set (invalidated / cancelled / expired / superseded) simply stop — the unified
        lifecycle notification already covered that transition in /lir. The A/B state rows
        in zf_ab_state are kept (asgjë e fshihet)."""
        if self._last_sync_ms is not None and 0 <= now_ms - self._last_sync_ms < 1000:
            return
        self._last_sync_ms = now_ms
        rows = self.db.list_trackable_setups()
        # "New analysis replaces": only the newest version of a setup is followed, even when
        # the older one sits in NEEDS_REANALYSIS / MISSED_ENTRY (which the old system keeps).
        newest_version: dict[str, int] = {}
        for row in rows:
            sid = row["setup_id"]
            newest_version[sid] = max(newest_version.get(sid, 0), int(row["setup_version"]))
        rows = [r for r in rows if int(r["setup_version"]) == newest_version[r["setup_id"]]]
        seen: set[str] = set()
        for row in rows:
            zk = zone_key_of(row["setup_id"], row["setup_version"])
            seen.add(zk)
            tr = self.zones.get(zk)
            if tr is None:
                tr = self.attach(row)
            elif tr.row_updated != row["updated_at_ms"]:
                tr.refresh(row)
            if not tr.emitted:
                # The zone already has its first ticket (old system OR a zone model, durably
                # proven by delivered outbox rows): the models never send a second 🟢, and the
                # winner stays known for the 🟡 late-confirm notices after a restart.
                try:
                    state = json.loads(row.get("state_json") or "{}")
                except Exception:
                    state = {}
                delivered = self.db.has_delivered_unified_outbox(row["setup_id"], row["setup_version"])
                ab_oid = self.db.first_delivered_ab_entry(zk)
                if state.get("alerted_dedup_key") or delivered or ab_oid:
                    tr.emitted = True
                    if delivered or state.get("alerted_dedup_key"):
                        tr.emitted_by = FIRST_CONFIRMER_OLD
                    elif ab_oid:
                        tr.emitted_by = str(ab_oid).rsplit(":", 1)[-1]
                    if (delivered or ab_oid) and self.db.get_zone_emission(zk) is None:
                        source = SOURCE_OLD if tr.emitted_by == FIRST_CONFIRMER_OLD \
                            else SOURCE_OF_MODEL.get(tr.emitted_by, SOURCE_OLD)
                        label = tr.old_model_label if source == SOURCE_OLD else f"Modeli {tr.emitted_by}"
                        try:  # heal the once-per-zone registry if delivery recording was missed
                            self.db.record_zone_emission(
                                zone_key=zk, setup_id=row["setup_id"],
                                setup_version=int(row["setup_version"]), symbol=row["symbol"],
                                side=row["side"], source=source, model_label=label,
                                dedup_key=str(state.get("alerted_dedup_key") or ab_oid or zk),
                                now_ms=now_ms, telegram_text="")
                        except Exception:
                            log.exception("zone emission reconcile failed for %s", zk)
                    self._persist(tr, "A", tr.a, now_ms)
        for zk in list(self.zones):
            if zk not in seen:
                del self.zones[zk]
                self._sref.pop(zk, None)
                self._cf_env.pop(zk, None)
                self._cf_quotes.pop(zk, None)

    # -- indicators ------------------------------------------------------------------------
    def _atr14(self, bars_m1: list[Bar], now_ms: int) -> Decimal | None:
        closed = [b for b in bars_m1 if b.close_ms <= now_ms]
        period = lir.atr_period()
        if len(closed) < period:
            return None
        trs = [b.high - b.low for b in closed[-period:]]
        atr = sum(trs, Decimal("0")) / Decimal(period)
        return atr if atr > 0 else None

    # -- per-tick entry --------------------------------------------------------------------
    def on_tick(self, symbol: str, tick: Tick, bars_by_tf: dict[str, list[Bar]], now_ms: int,
                connected: bool, news_events: list | None = None) -> list[dict]:
        """Evaluate every tracked zone of `symbol` on one price. Returns newly enqueued rows."""
        out: list[dict] = []
        self._news = news_events if news_events is not None else getattr(self, "_news", [])
        if not connected or tick is None or tick.bid <= 0 or tick.ask <= 0:
            return out
        bars_m1 = closed_only(bars_by_tf.get("M1") or [], now_ms)
        bars_m5 = closed_only(bars_by_tf.get("M5") or [], now_ms)
        self._bars_m5[str(symbol).upper()] = bars_m5
        self._bars_m1[str(symbol).upper()] = bars_m1
        atr = self._atr14(bars_m1, now_ms)
        for zk, tr in list(self.zones.items()):
            # emitted zones keep being evaluated: every OTHER model that completes its
            # conditions after the first 🟢 sends one 🟡 late-confirm notice (no second ticket)
            if tr.symbol != str(symbol).upper():
                continue
            item = self._depth_touch(tr, tick, now_ms)
            if item is not None:
                out.append(item)
            if tr.cancel_kind:
                continue
            if tr.status in AB_OWNED_STATUSES:
                item = self._ab_owned_cancellation(tr, bars_m5, now_ms)
                if item is not None:
                    out.append(item)
                    continue
            self._track_sweeps(tr, tick, now_ms)
            item = self._depth_check(tr, bars_by_tf, now_ms)
            if item is not None:
                out.append(item)
            if tr.emitted:  # post-ticket: 🎯 TP / 🧱 obstacles / ⚠️ SL / 💰 returns / 🔄 re-arm
                item = self._rearm_step(tr, tick, now_ms)
                if item is not None:
                    out.append(item)
                if not (tr.a.get("mg") or {}).get("done"):
                    item = self._manage_open(tr, tick, now_ms)
                    if item is not None:
                        out.append(item)
                item = self._manage_prev_open(tr, tick, now_ms)
                if item is not None:
                    out.append(item)
                if (tr.a.get("mg") or {}).get("done") and not self._second_shot(tr):
                    continue  # SL hit and no re-arm available: the zone is finished
            if atr is None:
                continue
            item = self._step_a(tr, tick, atr, bars_m1, now_ms)
            if item is not None:
                out.append(item)
                continue
            item = self._step_b(tr, tick, atr, now_ms)
            if item is not None:
                out.append(item)
                continue
            item = self._step_cf(tr, tick, atr, bars_m1, now_ms)
            if item is not None:
                out.append(item)
                continue
            if mode_store.mes_active():  # /mes only: the closed-candle models R and T
                item = self._step_rt(tr, tick, bars_m1, bars_m5, now_ms)
                if item is not None:
                    out.append(item)
        return out

    # -- A/B-owned cancellation (the old system no longer evaluates these rows) -------------
    def _ab_owned_cancellation(self, tr: ZoneTracker, bars_m5: list[Bar], now_ms: int) -> dict | None:
        if tr.valid_until_ms is not None and now_ms > tr.valid_until_ms and not mode_store.lir_active():
            # /lir & /mes: no time expiry — the zone stays tracked until a new analysis
            # supersedes it, or invalidation / SL kills it. /vjeter expires as before.
            tr.cancel_kind = "expired"
            self._persist(tr, "A", tr.a, now_ms)
            return self._warn_item(tr, "EXPIRED", self._expired_text(tr), now_ms)
        since = tr.last_m5_check_ms if tr.last_m5_check_ms is not None else (tr.created_ms - 1)
        inv = tr.invalidation_flipped()
        breached = None
        newest = since
        for b in bars_m5:
            if b.close_ms < tr.created_ms or b.close_ms <= since:
                continue
            newest = max(newest, b.close_ms)
            if (tr.f() * b.close) < inv:
                breached = b
                break
        tr.last_m5_check_ms = newest
        if breached is not None:
            tr.cancel_kind = "invalidated"
            self._persist(tr, "A", tr.a, now_ms)
            return self._warn_item(
                tr, "INVALIDATED", self._invalidated_text(tr, fmt_price(breached.close, tr.digits)), now_ms)
        return None

    # -- MODEL A ---------------------------------------------------------------------------
    def _step_a(self, tr: ZoneTracker, tick: Tick, atr: Decimal, bars_m1: list[Bar],
                now_ms: int) -> dict | None:
        st = tr.a
        f = tr.f()
        bid = f * tick.bid
        ask = f * tick.ask
        top, bottom = tr.top_bottom()

        # ⚠️ SL touch before the entry only warns (once per zone); tracking continues.
        if not tr.warned_sl and not tr.emitted and bid <= tr.sl_flipped():
            tr.warned_sl = True
            self._persist(tr, "A", st, now_ms)
            return self._warn_item(tr, "SLWARN", self._sl_warn_text(tr, tick), now_ms)

        # Start of the episode: the first time Bid reaches the zone's near edge.
        if st["E"] is None:
            if bid > top:
                return None
            st["first_touch_ms"] = now_ms

        # E = the lowest Bid; a new low resets the measurement (bottoms history is kept).
        if st["E"] is None or bid < Decimal(str(st["E"])):
            st["E"] = _dec_str(bid)
            st["t_E"] = now_ms
            st["thr_first_ms"] = None
            st["hold_since_ms"] = None
            st["a_ok"] = False
            st["b_ok"] = False
            st["d_ok"] = False
            st["ref_high"] = None
            st["high10"] = None
            st["t_high_ms"] = None
            st["warned_return_E"] = None
            st["pend_low"] = _dec_str(bid)
            st["pend_ms"] = now_ms
            st["bounce_max"] = _dec_str(bid)
            # (a) the lowest low of the 30 closed M1 candles before the first touch
            lookback = lir.a_trap_lookback()
            first_touch = int(st["first_touch_ms"] or now_ms)
            prior = [b for b in bars_m1 if b.close_ms <= first_touch][-lookback:]
            if len(prior) >= lookback:
                st["min_low30"] = _dec_str(min(_bar_low_flipped(b, f) for b in prior))
            # (d) the high of the closed M1 candle before E's minute
            e_minute = (now_ms // MIN_MS) * MIN_MS
            prev_bar = next((b for b in bars_m1 if b.open_ms == e_minute - MIN_MS
                             and b.close_ms <= now_ms), None)
            if prev_bar is not None:
                st["ref_high"] = _dec_str(_bar_high_flipped(prev_bar, f))
            # (b) the fall-speed reference: the high of the 10 minutes before t_E
            window_start = now_ms - lir.a_speed_minutes() * MIN_MS
            window = [b for b in bars_m1
                      if window_start <= b.open_ms < e_minute and b.close_ms <= now_ms]
            if window:
                hb = max(window, key=lambda b: _bar_high_flipped(b, f))
                st["high10"] = _dec_str(_bar_high_flipped(hb, f))
                st["t_high_ms"] = hb.close_ms
            self._persist(tr, "A", st, now_ms)

        e_val = Decimal(str(st["E"]))
        t_e = int(st["t_E"] or now_ms)

        # braking bottoms: local lows confirmed by a 0.1×ATR rise (history kept for braking)
        confirm = lir.a_brake_confirm_atr() * atr
        pend_low = Decimal(str(st["pend_low"])) if st["pend_low"] is not None else bid
        bounce_max = Decimal(str(st["bounce_max"])) if st["bounce_max"] is not None else bid
        bottoms_changed = False
        if bid < pend_low:
            st["pend_low"], st["pend_ms"] = _dec_str(bid), now_ms
            bottoms_changed = True
        if bid > bounce_max:
            st["bounce_max"] = _dec_str(bid)
            bottoms_changed = True
        if bid >= pend_low + confirm:
            pend_px, pend_ms = Decimal(str(st["pend_low"])), int(st["pend_ms"])
            bottoms = st["bottoms"]
            if not bottoms or bottoms[-1][0] != pend_ms:
                bottoms.append([pend_ms, _dec_str(pend_px)])
                del bottoms[:-lir.a_max_bottoms()]
                bounce = Decimal(str(st["bounce_max"]))
                width_max = lir.a_brake_width_atr() * atr
                rise_min = lir.a_brake_rise_atr() * atr
                for _, prev_px in bottoms[:-1]:
                    if (abs(pend_px - Decimal(prev_px)) <= width_max
                            and bounce - min(pend_px, Decimal(prev_px)) >= rise_min):
                        st["c_ok"] = True
            st["pend_low"], st["pend_ms"] = _dec_str(bid), now_ms
            st["bounce_max"] = _dec_str(bid)
            bottoms_changed = True
        if bottoms_changed:
            self._persist(tr, "A", st, now_ms)

        # mandatory: Bid >= E + 0.6×ATR sustained 10 s
        thr = e_val + lir.a_reach_atr() * atr
        mandatory_ok = False
        if bid >= thr:
            if st["thr_first_ms"] is None:
                st["thr_first_ms"] = now_ms
                self._eval_speed_b(st, e_val, t_e, thr)
                self._persist(tr, "A", st, now_ms)
            if st["hold_since_ms"] is None:
                st["hold_since_ms"] = now_ms
                self._persist(tr, "A", st, now_ms)
            mandatory_ok = (now_ms - int(st["hold_since_ms"])) >= lir.a_reach_seconds() * 1000
        elif st["hold_since_ms"] is not None:
            st["hold_since_ms"] = None  # the 10 seconds must be sustained
            self._persist(tr, "A", st, now_ms)

        # (a) E below the 30-candle low, and Bid returns above it
        if not st["a_ok"] and st["min_low30"] is not None:
            low30 = Decimal(str(st["min_low30"]))
            if e_val < low30 and bid > low30:
                st["a_ok"] = True
                self._persist(tr, "A", st, now_ms)
        # (d) Bid above the high of the closed M1 candle before E's minute
        if not st["d_ok"] and st["ref_high"] is not None and bid > Decimal(str(st["ref_high"])):
            st["d_ok"] = True
            self._persist(tr, "A", st, now_ms)

        count = sum(1 for k in ("a_ok", "b_ok", "c_ok", "d_ok") if st.get(k))
        if not (mandatory_ok and count >= 2):
            return None
        if tr.emitted and not self._second_shot(tr):  # first 🟢 out: report this model once (🟡)
            return self._late_confirm(tr, MODEL_A_LABEL, self._a_label(st), tick, now_ms)
        if bottom <= ask <= top:
            return self._emit(tr, MODEL_A_LABEL, self._a_label(st), tick, now_ms)
        if st.get("warned_return_E") != st["E"]:
            st["warned_return_E"] = st["E"]
            self._persist(tr, "A", st, now_ms)
            return self._warn_item(tr, f"RETURN-{self._price_id(e_val, tr)}",
                                   self._return_text(tr, MODEL_A_LABEL, tick), now_ms)
        return None

    def _eval_speed_b(self, st: dict, e_val: Decimal, t_e: int, thr: Decimal) -> None:
        """(b) fast reversal: rise speed E -> first threshold moment beats the previous fall."""
        t_thr = int(st["thr_first_ms"] or 0)
        if st["high10"] is None or t_thr <= t_e:
            return
        high10 = Decimal(str(st["high10"]))
        t_high = int(st["t_high_ms"] or t_e)
        if t_high >= t_e or high10 <= e_val:
            return
        rise = (thr - e_val) / Decimal(max(1, t_thr - t_e))
        fall = (high10 - e_val) / Decimal(max(1, t_e - t_high))
        if rise > fall:
            st["b_ok"] = True

    @staticmethod
    def _a_label(st: dict) -> str:
        names = {"a_ok": "gracka", "b_ok": "kthim i shpejtë", "c_ok": "frenim", "d_ok": "thyerje"}
        return "A — " + " + ".join(name for key, name in names.items() if st.get(key))

    # -- MODEL B ---------------------------------------------------------------------------
    def _step_b(self, tr: ZoneTracker, tick: Tick, atr: Decimal, now_ms: int) -> dict | None:
        st = tr.b
        f = tr.f()
        bid = f * tick.bid
        ask = f * tick.ask
        top, bottom = tr.top_bottom()
        width = tr.width()
        region_high = bottom + lir.b_region_share() * width

        if st["E"] is None and bid > region_high:
            return None  # only the bottom 40% of the zone is model B's ground

        if st["E"] is None or bid < Decimal(str(st["E"])):
            # E = the low; a new low resets the whole sequence
            st["E"], st["t_E"] = _dec_str(bid), now_ms
            st["under"] = False
            st["armed_return"] = False
            st["returned_ms"] = None
            st["retest_ms"] = None
            st["hold_quotes"] = 0
            st["run"] = [_dec_str(bid)]
            st["warned_return_E"] = None
            self._persist(tr, "B", st, now_ms)

        e_val = Decimal(str(st["E"]))
        s_spread = tick.spread
        ret_thr = e_val + max(lir.b_return_w() * width, lir.b_return_s() * s_spread)

        # 1) return from E >= max(0.08×W, 1.5×S)
        if not st["armed_return"]:
            changed = False
            if bid < ret_thr:
                if not st["under"]:
                    st["under"] = True
                    changed = True
            elif st["under"] and bid >= ret_thr:
                st["armed_return"] = True
                st["returned_ms"] = now_ms
                st["under"] = False
                changed = True
            if changed:
                self._persist(tr, "B", st, now_ms)
            return None

        # 2) within 20 s a retest to 0.03×W of E, without passing it
        if st["retest_ms"] is None:
            if now_ms - int(st["returned_ms"]) > lir.b_retest_seconds() * 1000:
                st["armed_return"] = False
                st["returned_ms"] = None
                st["under"] = False
                self._persist(tr, "B", st, now_ms)
                return None
            if bid <= e_val + lir.b_retest_w() * width and bid >= e_val:
                st["retest_ms"] = now_ms
                st["hold_quotes"] = 0
                st["run"] = [_dec_str(bid)]
                self._persist(tr, "B", st, now_ms)
            return None

        # 3) hold >= 2 s and 6 quotes without a new bottom
        prev_hold, prev_up = bool(st.get("hold_ok_seen")), bool(st.get("up_ok_seen"))
        st["hold_quotes"] = int(st["hold_quotes"]) + 1
        hold_ok = ((now_ms - int(st["retest_ms"])) >= lir.b_hold_seconds() * 1000
                   and int(st["hold_quotes"]) >= lir.b_hold_quotes())

        # 4) 3 consecutive quotes up (each above the previous), total >= max(0.04×W, S)
        run = [Decimal(x) for x in st["run"]]
        prev_run_len = len(run)
        if run and bid > run[-1]:
            run.append(bid)
        else:
            run = [bid]
        run_resets = len(run) == 1 and prev_run_len > 1
        st["run"] = [_dec_str(x) for x in run]
        up_thr = max(lir.b_up_w() * width, s_spread)
        up_ok = len(run) >= lir.b_up_quotes() and (run[-1] - run[0]) >= up_thr
        if hold_ok:
            st["hold_ok_seen"] = True
        if up_ok:
            st["up_ok_seen"] = True
        if run_resets or hold_ok != prev_hold or up_ok != prev_up:
            self._persist(tr, "B", st, now_ms)

        if not (hold_ok and up_ok):
            return None
        if tr.emitted and not self._second_shot(tr):  # first 🟢 out: report this model once (🟡)
            return self._late_confirm(tr, MODEL_B_LABEL, MODEL_B_TEXT, tick, now_ms)
        if bottom <= ask <= region_high:
            return self._emit(tr, MODEL_B_LABEL, MODEL_B_TEXT, tick, now_ms)
        if st.get("warned_return_E") != st["E"]:
            st["warned_return_E"] = st["E"]
            self._persist(tr, "B", st, now_ms)
            return self._warn_item(tr, f"RETURN-{self._price_id(e_val, tr)}B",
                                   self._return_text(tr, MODEL_B_LABEL, tick), now_ms)
        return None

    # -- MODELS C-F: shared conventions ------------------------------------------------------
    def _step_cf(self, tr: ZoneTracker, tick: Tick, atr: Decimal, bars_m1: list[Bar],
                 now_ms: int) -> dict | None:
        """One envelope per zone for all four machines: p = sgn×Bid moves only on quote
        changes; the gap, S_ref, spread and width gates are shared exactly as specified."""
        st = self._cf_env.setdefault(
            tr.zone_key, {"p": None, "ts_ms": None, "spreads": [], "s_ref": None})
        f = tr.f()
        p = f * tick.bid
        ts = int(tick.timestamp_ms or now_ms)
        s_ref = self._sref_tick(tr, ts, tick.spread)
        if s_ref is None:
            return None  # fewer than 20 spreads seen: C-F wait (fail-closed)
        bars_cf = sorted(bars_m1, key=lambda b: b.open_ms)  # C-F need a deterministic order
        if not self._atr_ready(bars_cf):
            return None  # fewer than 15 contiguous closed M1 candles: C-F wait
        gap = st["p"] is not None and ts - int(st["ts_ms"]) > lir.max_gap_s() * 1000
        prev_p = Decimal(str(st["p"])) if st["p"] is not None else None
        changed = p != prev_p
        if changed:
            st["p"], st["ts_ms"] = _dec_str(p), ts
            st["spreads"] = (st["spreads"] + [_dec_str(tick.spread)])[-20:]
            if len(st["spreads"]) >= 2:
                vals = sorted(Decimal(x) for x in st["spreads"])
                n = len(vals)
                st["s_ref"] = _dec_str(vals[n // 2] if n % 2
                                       else (vals[n // 2 - 1] + vals[n // 2]) / 2)
            self._count_quotes(tr, ts)
        if gap:
            # a hole in the feed: every C-F machine drops to IDLE; warned flags and the
            # spread history survive (nothing is deleted)
            for model in MODEL_CF_LABELS:
                mst = tr.state_of(model)
                if str(mst.get("phase")) != "IDLE":
                    mst["phase"] = "IDLE"
            self._persist_states(tr, now_ms)
        top, bottom = tr.top_bottom()
        env = {"p": p, "prev_p": prev_p, "changed": changed, "ts": ts, "now_ms": now_ms,
               "tick": tick, "s_ref": s_ref, "spread": tick.spread,
               "spread_ok": tick.spread <= lir.spread_spike_mult() * s_ref,
               "top": top, "bottom": bottom, "width": tr.width(), "atr": atr, "bars_m1": bars_cf}
        for step, model in ((self._step_c, MODEL_C_LABEL), (self._step_d, MODEL_D_LABEL),
                            (self._step_e, MODEL_E_LABEL), (self._step_f, MODEL_F_LABEL)):
            item = step(tr, tr.state_of(model), env)
            if item is not None:
                return item
        return None

    @staticmethod
    def _atr_ready(bars_m1: list[Bar]) -> bool:
        """The C-F ATR needs at least 15 contiguous closed M1 candles (fail-closed)."""
        if len(bars_m1) < lir.atr_min_candles():
            return False
        window = bars_m1[-lir.atr_min_candles():]
        return all(cur.open_ms - prev.open_ms == MIN_MS for prev, cur in zip(window, window[1:]))

    def _sref_tick(self, tr: ZoneTracker, ts: int, spread: Decimal) -> Decimal | None:
        """S_ref = the median spread of the last 20 ticks (any ticks, not only changes)."""
        hist = self._sref.setdefault(tr.zone_key, [])
        hist.append((ts, _dec_str(spread)))
        del hist[:-lir.sref_ticks()]
        if len(hist) < lir.sref_ticks():
            return None
        vals = sorted(Decimal(s) for _, s in hist)
        n = len(vals)
        return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2

    def _count_quotes(self, tr: ZoneTracker, ts: int) -> None:
        """Quote changes per M1 candle: model E's activity rate and model F's optional (a)."""
        candle = (ts // MIN_MS) * MIN_MS
        ring = self._cf_quotes.setdefault(tr.zone_key, {"open": None, "count": 0, "hist": []})
        if ring["open"] != candle:
            if ring["open"] is not None:
                ring["hist"] = (ring["hist"] + [[int(ring["open"]), int(ring["count"])]])[-25:]
            ring["open"], ring["count"] = candle, 0
        ring["count"] += 1

    def _candle_quote_count(self, tr: ZoneTracker, open_ms: int) -> int | None:
        ring = self._cf_quotes.get(tr.zone_key)
        if ring is None:
            return None
        if ring["open"] == open_ms:
            return int(ring["count"])
        for o, c in reversed(ring["hist"]):
            if o == open_ms:
                return int(c)
        return None

    def _median_quotes_before(self, tr: ZoneTracker, open_ms: int) -> Decimal | None:
        """Median of the last 20 closed candles' quote counts before `open_ms`."""
        ring = self._cf_quotes.get(tr.zone_key)
        if ring is None:
            return None
        rows = [c for o, c in ring["hist"] if o < open_ms][-20:]
        if len(rows) < 20:
            return None
        vals = sorted(Decimal(c) for c in rows)
        return (vals[9] + vals[10]) / 2

    def _median_quotes_current(self, tr: ZoneTracker) -> Decimal | None:
        ring = self._cf_quotes.get(tr.zone_key)
        if ring is None or len(ring["hist"]) < 20:
            return None
        vals = sorted(Decimal(c) for _, c in ring["hist"][-20:])
        return (vals[9] + vals[10]) / 2

    def _env_spread_median(self, tr: ZoneTracker) -> Decimal | None:
        st = self._cf_env.get(tr.zone_key)
        if not st or len(st.get("spreads") or []) < 20:
            return None
        vals = sorted(Decimal(x) for x in st["spreads"])
        return (vals[9] + vals[10]) / 2

    @staticmethod
    def _cf_gate_ok(st: dict, env: dict) -> bool:
        """An armed signal survives while p stays at/above its floor inside its TTL."""
        return env["p"] >= Decimal(str(st["arm_floor"])) and \
            env["ts"] - int(st["armed_ts_ms"]) <= int(st["arm_ttl_s"]) * 1000

    def _cf_arm(self, tr: ZoneTracker, model: str, st: dict, env: dict, floor: Decimal,
                ttl_s: int) -> None:
        st["phase"] = "ARMED"
        st["armed_ts_ms"] = env["ts"]
        st["arm_floor"] = _dec_str(floor)
        st["arm_ttl_s"] = ttl_s
        st["hold_since_ms"] = None
        st["hold_n"] = 0
        st["warned"] = False  # a fresh signal may warn ↩️ once again

    def _cf_confirm(self, tr: ZoneTracker, model: str, st: dict, env: dict,
                    region_high: Decimal) -> dict | None:
        """The shared confirmation gate: expired/under the floor disarms; otherwise spread,
        width and the model's entry region decide between 🟢 and one ↩️ warning."""
        if not self._cf_gate_ok(st, env):
            st["phase"] = "IDLE"
            self._persist(tr, model, st, env["now_ms"])
            return None
        if tr.emitted and not self._second_shot(tr):  # first 🟢 out: report this model once (🟡)
            return self._late_confirm(tr, model, self._cf_label(model, st), env["tick"],
                                      env["now_ms"])
        if not env["spread_ok"] or env["width"] < lir.zone_spread_mult() * env["s_ref"]:
            return None
        if env["bottom"] <= env["p"] <= region_high:
            return self._emit_cf(tr, model, st, env)
        if env["p"] > region_high and not st.get("warned"):
            st["warned"] = True
            self._persist(tr, model, st, env["now_ms"])
            return self._warn_item(tr, f"RETURN-{self._price_id(env['p'], tr)}{model}",
                                   self._return_text(tr, model, env["tick"]), env["now_ms"])
        return None

    def _emit_cf(self, tr: ZoneTracker, model: str, st: dict, env: dict) -> dict | None:
        # the other machines keep running: each completing model later reports itself once (🟡)
        return self._emit(tr, model, self._cf_label(model, st), env["tick"], env["now_ms"])

    @staticmethod
    def _cf_label(model: str, st: dict) -> str:
        names = {MODEL_C_LABEL: "C — pastrim+rikthim", MODEL_D_LABEL: "D — dysheme më e lartë",
                 MODEL_E_LABEL: "E — baza e absorbimit", MODEL_F_LABEL: "F — qiri refuzues"}
        label = names[model]
        opt = str(st.get("opt") or "")
        return f"{label} ({opt})" if opt else label

    def _persist_states(self, tr: ZoneTracker, now_ms: int) -> None:
        for model in MODEL_LABELS:
            self._persist(tr, model, tr.state_of(model), now_ms)

    # -- MODEL C: pastrim dhe rikthim --------------------------------------------------------
    def _step_c(self, tr: ZoneTracker, st: dict, env: dict) -> dict | None:
        atr, p, ts = env["atr"], env["p"], env["ts"]
        top, bottom = env["top"], env["bottom"]
        phase = str(st.get("phase"))

        if phase == "ARMED":
            return self._cf_confirm(tr, MODEL_C_LABEL, st, env,
                                    bottom + lir.c_entry_frac() * env["width"])

        if phase == "FAILED":
            a_f = Decimal(str(st["atr"])) if st.get("atr") is not None else atr
            if p >= bottom + max(lir.c_buf_atr() * a_f, lir.c_buf_s() * env["s_ref"]):
                st["phase"] = "INSIDE"  # back inside: the pattern may start over
                st["atr"] = _dec_str(atr)
                st["t_break"] = st["E"] = st["t_E"] = st["t_reclaim"] = None
                st["q_n"] = st["up_n"] = 0
                st["hold_since_ms"] = None
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
            return None

        if phase == "IDLE":
            if p > top:
                return None
            st["phase"] = "INSIDE"
            st["atr"] = _dec_str(atr)  # the ATR freezes at the anchor
            st["t_break"] = st["E"] = st["t_E"] = st["t_reclaim"] = None
            st["q_n"] = st["up_n"] = 0
            st["hold_since_ms"] = None
            phase = "INSIDE"

        a_f = Decimal(str(st["atr"])) if st.get("atr") is not None else atr
        min_depth = max(lir.c_min_depth_atr() * a_f, lir.c_min_depth_s() * env["s_ref"])
        max_depth = lir.c_max_depth_atr() * a_f
        buf = max(lir.c_buf_atr() * a_f, lir.c_buf_s() * env["s_ref"])

        # quote counters since t_E (a new sweep low zeroes them together with t_E below)
        if env["changed"] and st.get("t_E") is not None and ts >= int(st["t_E"]):
            st["q_n"] = int(st["q_n"]) + 1
            if env["prev_p"] is not None and p > env["prev_p"]:
                st["up_n"] = int(st["up_n"]) + 1

        if str(st["phase"]) == "INSIDE":
            if p < bottom:  # the first break: the sweep begins (the 45 s window opens)
                st["phase"], st["t_break"] = "SWEEP", ts
                st["E"], st["t_E"], st["t_reclaim"] = _dec_str(p), None, None
                st["q_n"] = st["up_n"] = 0
                st["hold_since_ms"] = None
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
            return None

        if str(st["phase"]) in ("SWEEP", "HOLD"):
            e_val = Decimal(str(st["E"])) if st.get("E") is not None else p
            if p < e_val:  # a new low: E and t_E move down, the counters and hold restart
                st["E"] = _dec_str(p)
                st["hold_since_ms"] = None
                if bottom - p > max_depth:
                    st["phase"] = "FAILED"  # deeper than 1.5×ATR: the zone is broken
                    self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
                    return None
                if bottom - p >= min_depth:
                    st["t_E"] = ts
                    st["q_n"] = st["up_n"] = 0
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
            elif st.get("t_E") is None and bottom - e_val >= min_depth:
                st["t_E"] = ts  # the sweep just became deep enough: counters restart
                st["q_n"] = st["up_n"] = 0
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
            if p >= bottom + buf and st.get("t_E") is not None and \
                    bottom - Decimal(str(st["E"])) >= min_depth:
                if str(st["phase"]) == "SWEEP":  # the reclaim
                    st["phase"], st["t_reclaim"] = "HOLD", ts
                    st["hold_since_ms"] = ts
                    self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
            elif str(st["phase"]) == "SWEEP" and \
                    ts - int(st.get("t_break") or ts) > lir.c_max_out_s() * 1000:
                st["phase"] = "FAILED"  # no reclaim within 45 s of the first break
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
                return None

        if str(st["phase"]) == "HOLD":
            if p < bottom:  # back below the edge: the sweep continues (t_break survives)
                st["phase"] = "SWEEP"
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
                return None
            if p < bottom + buf:  # reclaimed but under the buffer: the held time restarts
                if st.get("hold_since_ms") is not None:
                    st["hold_since_ms"] = None
                    self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
                return None
            if st.get("hold_since_ms") is None:
                st["hold_since_ms"] = ts
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
            if ts - int(st["hold_since_ms"]) >= lir.c_hold_s() * 1000 and \
                    int(st.get("q_n") or 0) >= lir.c_hold_q():
                self._c_opt(st)
                self._cf_arm(tr, MODEL_C_LABEL, st, env, bottom, lir.c_arm_ttl_s())
                self._persist(tr, MODEL_C_LABEL, st, env["now_ms"])
                return self._cf_confirm(tr, MODEL_C_LABEL, st, env,
                                        bottom + lir.c_entry_frac() * env["width"])
        return None

    def _c_opt(self, st: dict) -> None:
        """Optional quality flag (1 of 2), recorded for the label only — never gating."""
        t_e, t_break = int(st.get("t_E") or 0), int(st.get("t_break") or 0)
        t_reclaim = int(st.get("t_reclaim") or 0)
        q_n, up_n = int(st.get("q_n") or 0), int(st.get("up_n") or 0)
        a_ok = (t_reclaim > t_e > t_break and
                Decimal(t_reclaim - t_e) <= lir.c_opt_speed_mult() * Decimal(t_e - t_break))
        b_ok = (q_n >= lir.c_opt_min_quotes() and q_n > 0 and
                Decimal(up_n) / Decimal(q_n) >= lir.c_opt_up_ratio())
        st["opt"] = "a" if a_ok else ("b" if b_ok else "")

    # -- MODEL D: dysheme më e lartë ---------------------------------------------------------
    def _step_d(self, tr: ZoneTracker, st: dict, env: dict) -> dict | None:
        atr, p, ts = env["atr"], env["p"], env["ts"]
        top, bottom = env["top"], env["bottom"]
        phase = str(st.get("phase"))

        if phase == "ARMED":
            if not self._cf_gate_ok(st, env):
                st["phase"] = "IDLE"
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
                return None
            if p >= Decimal(str(st["arm_brk"])):  # the leg-high break, held 2 s / 3 quotes
                if st.get("hold_since_ms") is None:
                    st["hold_since_ms"], st["hold_n"] = ts, 1
                else:
                    st["hold_n"] = int(st["hold_n"]) + 1
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
                if ts - int(st["hold_since_ms"]) >= lir.d_hold_s() * 1000 and \
                        int(st["hold_n"]) >= lir.d_hold_q():
                    self._d_opt(st)
                    return self._cf_confirm(tr, MODEL_D_LABEL, st, env,
                                            bottom + lir.d_entry_frac() * env["width"])
                return None
            if st.get("hold_since_ms") is not None:
                st["hold_since_ms"], st["hold_n"] = None, 0  # the hold must be sustained
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            return None

        if phase == "IDLE":
            if p > top:
                return None
            self._d_new_leg(st, p, ts, atr)
            self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            phase = "LEG"

        a_f = Decimal(str(st["atr"])) if st.get("atr") is not None else atr
        leg_min = max(lir.d_leg_atr() * a_f, lir.d_leg_s() * env["s_ref"])
        hl_min = lir.d_hl_atr() * a_f
        turn_thr = max(lir.d_turn_atr() * a_f, lir.d_turn_s() * env["s_ref"])
        brk_buf = max(lir.d_brk_atr() * a_f, lir.d_brk_s() * env["s_ref"])

        if ts - int(st.get("t_E") or ts) > lir.d_ttl_s() * 1000:
            st["phase"] = "IDLE"  # the whole pattern expires 600 s after t_E
            self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            return None

        if env["changed"]:  # the leg / pullback quote counters
            st["q_leg"] = int(st["q_leg"]) + 1
            if str(st["phase"]) in ("PULLBACK", "TURN"):
                st["q_pb"] = int(st["q_pb"]) + 1

        if str(st["phase"]) == "LEG":
            if p < Decimal(str(st["E"])):  # a new low: the leg restarts from it
                self._d_new_leg(st, p, ts, atr)
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            if st.get("H1") is None or p > Decimal(str(st["H1"])):
                st["H1"], st["t_H1"] = _dec_str(p), ts
                st["q_at_H1"] = int(st["q_leg"])
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            if Decimal(str(st["H1"])) - Decimal(str(st["E"])) >= leg_min:
                st["phase"] = "PULLBACK"
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            return None

        if str(st["phase"]) == "PULLBACK":
            if p > Decimal(str(st["H1"])):  # a new high: the leg grows, the pullback resets
                st["H1"], st["t_H1"] = _dec_str(p), ts
                st["q_at_H1"] = int(st["q_leg"])
                st["L2"], st["t_L2"] = None, None
                st["q_pb"] = st["q_pb_at_L2"] = 0
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
                return None
            if st.get("L2") is None or p < Decimal(str(st["L2"])):
                st["L2"], st["t_L2"] = _dec_str(p), ts
                st["q_pb_at_L2"] = int(st["q_pb"])
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            if self._d_pullback_ok(st, hl_min):
                st["phase"] = "TURN"
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            return None

        if str(st["phase"]) == "TURN":
            if p > Decimal(str(st["H1"])):  # the leg still grows
                st["H1"], st["t_H1"] = _dec_str(p), ts
                st["q_at_H1"] = int(st["q_leg"])
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            elif p < Decimal(str(st["E"])):  # below E: the leg restarts from this new low
                self._d_new_leg(st, p, ts, atr)
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
                return None
            elif p < Decimal(str(st["L2"])):  # a lower low above E: L2 moves, re-check
                st["L2"], st["t_L2"] = _dec_str(p), ts
                st["q_pb_at_L2"] = int(st["q_pb"])
                if self._d_retrace(st) > lir.d_retrace_max():
                    st["phase"], st["H1"], st["t_H1"] = "LEG", _dec_str(p), ts
                    st["L2"], st["t_L2"] = None, None
                    st["q_pb"] = st["q_pb_at_L2"] = 0
                self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
            if str(st["phase"]) == "TURN" and st.get("L2") is not None:
                l2 = Decimal(str(st["L2"]))
                if p >= l2 + turn_thr and self._d_pullback_ok(st, hl_min):
                    self._cf_arm(tr, MODEL_D_LABEL, st, env, l2, lir.d_arm_ttl_s())
                    st["arm_brk"] = _dec_str(Decimal(str(st["H1"])) + brk_buf)
                    self._persist(tr, MODEL_D_LABEL, st, env["now_ms"])
        return None

    def _d_new_leg(self, st: dict, p: Decimal, ts: int, atr: Decimal) -> None:
        st["phase"] = "LEG"
        st["atr"] = _dec_str(atr)  # the ATR freezes at the anchor (every new E re-freezes)
        st["E"], st["t_E"] = _dec_str(p), ts
        st["H1"], st["t_H1"] = None, None
        st["L2"], st["t_L2"] = None, None
        st["q_leg"] = st["q_at_H1"] = st["q_pb"] = st["q_pb_at_L2"] = 0

    def _d_retrace(self, st: dict) -> Decimal:
        h1, e_val, l2 = (Decimal(str(st["H1"])), Decimal(str(st["E"])), Decimal(str(st["L2"])))
        leg = h1 - e_val
        return (h1 - l2) / leg if leg > 0 else Decimal("2")

    def _d_pullback_ok(self, st: dict, hl_min: Decimal) -> bool:
        if st.get("L2") is None or st.get("t_L2") is None:
            return False
        retrace = self._d_retrace(st)
        if not (lir.d_retrace_min() <= retrace <= lir.d_retrace_max()):
            return False
        if Decimal(str(st["L2"])) - Decimal(str(st["E"])) < hl_min:
            return False
        return int(st["t_L2"]) - int(st["t_H1"]) >= lir.d_pb_min_s() * 1000

    def _d_opt(self, st: dict) -> None:
        """Optional quality flag (1 of 2): the pullback slower than the leg (speed or quotes)."""
        h1 = Decimal(str(st["H1"]))
        e_val = Decimal(str(st["E"]))
        l2 = Decimal(str(st["L2"]))
        t_e, t_h1, t_l2 = int(st["t_E"]), int(st["t_H1"]), int(st["t_L2"])
        a_ok = b_ok = False
        if t_h1 > t_e and t_l2 > t_h1:
            a_ok = (h1 - l2) / Decimal(t_l2 - t_h1) < (h1 - e_val) / Decimal(t_h1 - t_e)
            b_ok = (Decimal(int(st["q_pb_at_L2"])) / Decimal(t_l2 - t_h1)
                    < Decimal(int(st["q_at_H1"])) / Decimal(t_h1 - t_e))
        st["opt"] = "a" if a_ok else ("b" if b_ok else "")

    # -- MODEL E: baza e absorbimit ----------------------------------------------------------
    def _step_e(self, tr: ZoneTracker, st: dict, env: dict) -> dict | None:
        atr, p, ts = env["atr"], env["p"], env["ts"]
        top, bottom = env["top"], env["bottom"]
        phase = str(st.get("phase"))

        if phase == "ARMED":
            return self._cf_confirm(tr, MODEL_E_LABEL, st, env,
                                    bottom + lir.e_entry_frac() * env["width"])

        if phase == "IDLE":
            if p > top:
                return None
            self._e_new_base(st, p, ts, atr)
            self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
            return None  # the anchor tick itself is not a counted band quote

        a_f = Decimal(str(st["atr"])) if st.get("atr") is not None else atr
        h = max(lir.e_h_atr() * a_f, lir.e_h_s() * env["s_ref"])
        tol = max(lir.e_tol_atr() * a_f, lir.e_tol_s() * env["s_ref"])
        e_val = Decimal(str(st["E"]))
        band_lo, band_hi = e_val - tol, e_val + h
        mid = e_val + (h - tol) / 2

        if str(st["phase"]) == "WAIT_RETURN":
            if p < band_lo:  # it did not come back: the base restarts lower
                self._e_new_base(st, p, ts, atr)
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                return None
            if p <= band_hi:  # back inside the band: the counters restart
                st["phase"] = "BASE"
                st["q_n"] = st["visits"] = 0
                st["seen_upper"] = False
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
            return None

        if str(st["phase"]) == "BASE":
            if p < band_lo:  # below the base: it restarts lower
                self._e_new_base(st, p, ts, atr)
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                return None
            if p > band_hi:  # left the band upward: wait for the return
                st["phase"] = "WAIT_RETURN"
                st["hold_since_ms"], st["hold_n"] = None, 0
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                return None
            if ts - int(st["t_E"]) > lir.e_base_max_s() * 1000:
                self._e_new_base(st, min(e_val, p), ts, atr)  # too old: E = min(E, p)
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                return None
            if env["changed"]:
                st["q_n"] = int(st["q_n"]) + 1
                if env["prev_p"] is not None:
                    st["dirs"] = (st["dirs"] + ["u" if p > env["prev_p"] else "d"])[-lir.e_dirs_n():]
                if not st["seen_upper"] and p >= mid:
                    st["seen_upper"] = True
                elif st["seen_upper"] and p < mid:  # a full visit: upper half -> lower half
                    st["seen_upper"] = False
                    st["visits"] = int(st["visits"]) + 1
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
            if self._e_qualified(tr, st, ts):
                st["phase"] = "QUALIFIED"
                st["t_qual"] = ts
                st["spread_at_qual"] = _dec_str(self._env_spread_median(tr))
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
            return None

        if str(st["phase"]) == "QUALIFIED":
            brk = e_val + h + max(lir.e_brk_atr() * a_f, lir.e_brk_s() * env["s_ref"])
            if p >= brk:  # the breakout, held 2 s / 3 quote changes, arms the model
                if st.get("hold_since_ms") is None:
                    st["hold_since_ms"], st["hold_n"] = ts, 1
                else:
                    st["hold_n"] = int(st["hold_n"]) + 1
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                if ts - int(st["hold_since_ms"]) >= lir.e_hold_s() * 1000 and \
                        int(st["hold_n"]) >= lir.e_hold_q():
                    self._e_opt(tr, st)
                    self._cf_arm(tr, MODEL_E_LABEL, st, env, e_val - tol, lir.e_arm_ttl_s())
                    self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                    return self._cf_confirm(tr, MODEL_E_LABEL, st, env,
                                            bottom + lir.e_entry_frac() * env["width"])
                return None
            if st.get("hold_since_ms") is not None:
                st["hold_since_ms"], st["hold_n"] = None, 0  # the hold must be sustained
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
            if p < band_lo:  # it fell out of the base: a new base starts lower
                self._e_new_base(st, p, ts, atr)
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
                return None
            if p > band_hi:  # left the band without a breakout: wait for the return
                st["phase"] = "WAIT_RETURN"
                st["hold_since_ms"], st["hold_n"] = None, 0
                self._persist(tr, MODEL_E_LABEL, st, env["now_ms"])
        return None

    def _e_new_base(self, st: dict, e_val: Decimal, ts: int, atr: Decimal) -> None:
        st["phase"] = "BASE"
        st["atr"] = _dec_str(atr)  # the ATR freezes at the anchor (every new base re-freezes)
        st["E"], st["t_E"] = _dec_str(e_val), ts
        st["q_n"] = st["visits"] = 0
        st["seen_upper"] = False
        st["hold_since_ms"] = None
        st["hold_n"] = 0
        st["dirs"] = []

    def _e_qualified(self, tr: ZoneTracker, st: dict, ts: int) -> bool:
        if ts - int(st["t_E"]) < lir.e_base_min_s() * 1000:
            return False
        if int(st["q_n"]) < lir.e_min_quotes():
            return False
        if int(st["visits"]) < lir.e_visits():
            return False
        median = self._median_quotes_current(tr)
        if median is None:
            return False
        elapsed = max(1, (ts - int(st["t_E"])) // 1000)
        rate = Decimal(int(st["q_n"])) / Decimal(elapsed)
        return rate >= lir.e_activity_mult() * median / Decimal(60)

    def _e_opt(self, tr: ZoneTracker, st: dict) -> None:
        """Optional quality flag (1 of 2): last 20 quote directions mostly up, or the spread
        at the breakout no wider than the spread frozen at qualification."""
        dirs = list(st.get("dirs") or [])[-lir.e_dirs_n():]
        a_ok = len(dirs) == lir.e_dirs_n() and \
            Decimal(dirs.count("u")) / Decimal(len(dirs)) >= lir.e_up_ratio()
        b_ok = False
        frozen = st.get("spread_at_qual")
        if frozen is not None:
            cur = self._env_spread_median(tr)
            b_ok = cur is not None and cur <= Decimal(str(frozen))
        st["opt"] = "a" if a_ok else ("b" if b_ok else "")

    # -- MODEL F: qiri refuzues --------------------------------------------------------------
    def _step_f(self, tr: ZoneTracker, st: dict, env: dict) -> dict | None:
        p, ts = env["p"], env["ts"]
        top = env["top"]
        phase = str(st.get("phase"))

        if phase == "ARMED":
            if not self._cf_gate_ok(st, env) or ts > int(st["deadline_ms"]):
                st["phase"] = "IDLE"  # under the floor, too old, or past the 90 s deadline
                self._persist(tr, MODEL_F_LABEL, st, env["now_ms"])
                return None
            if p >= Decimal(str(st["arm_brk"])):  # the candle-high break, held 1 s / 2 quotes
                if st.get("hold_since_ms") is None:
                    st["hold_since_ms"], st["hold_n"] = ts, 1
                else:
                    st["hold_n"] = int(st["hold_n"]) + 1
                self._persist(tr, MODEL_F_LABEL, st, env["now_ms"])
                if ts - int(st["hold_since_ms"]) >= lir.f_hold_s() * 1000 and \
                        int(st["hold_n"]) >= lir.f_hold_q():
                    return self._cf_confirm(tr, MODEL_F_LABEL, st, env, top)
                return None
            if st.get("hold_since_ms") is not None:
                st["hold_since_ms"], st["hold_n"] = None, 0  # the hold must be sustained
                self._persist(tr, MODEL_F_LABEL, st, env["now_ms"])
            return None

        # a rejection candle is judged once, when it closes (last_eval_candle_ts)
        bars = env["bars_m1"]
        if st.get("last_eval_candle_ts") is None:
            if bars:
                st["last_eval_candle_ts"] = int(bars[-1].open_ms)  # no retro-evaluation
                self._persist(tr, MODEL_F_LABEL, st, env["now_ms"])
            return None
        for candle in [b for b in bars if b.open_ms > int(st["last_eval_candle_ts"])]:
            st["last_eval_candle_ts"] = int(candle.open_ms)
            self._eval_f_candle(tr, st, candle, bars, env, top)
        return None

    def _eval_f_candle(self, tr: ZoneTracker, st: dict, candle: Bar, bars: list[Bar],
                       env: dict, top: Decimal) -> None:
        """The closed-candle test: range, zone reach, wick, close position, lowest low."""
        idx = bars.index(candle)
        if idx < lir.atr_min_candles() or candle.open_ms < tr.created_ms:
            return  # 15 candles before C + C itself, and C must postdate the zone
        window = bars[idx - lir.atr_min_candles():idx + 1]
        for prev, cur in zip(window, window[1:]):
            if cur.open_ms - prev.open_ms != MIN_MS:
                return  # the 16 candles must be contiguous (fail-closed)
        atr_prev = sum((b.high - b.low for b in window[:-1]),
                       Decimal("0")) / Decimal(lir.atr_min_candles())
        if atr_prev <= 0:
            return
        f = tr.f()
        o, c = f * candle.open, f * candle.close
        h, l = _bar_high_flipped(candle, f), _bar_low_flipped(candle, f)
        rng = h - l
        if rng <= 0 or rng < lir.f_range_atr() * atr_prev:
            return
        if not (l <= top and c >= env["bottom"]):
            return
        wick = min(o, c) - l
        if wick < lir.f_wick_share() * rng or (c - l) / rng < lir.f_close_pos():
            return
        lows = [_bar_low_flipped(b, f)
                for b in bars[idx + 1 - lir.f_low_lookback():idx + 1]]
        if len(lows) < lir.f_low_lookback() or l > min(lows):
            return
        # optional (1 of 2): (a) the candle traded more quotes than usual, (b) it closed higher
        opt = ""
        c_count = self._candle_quote_count(tr, int(candle.open_ms))
        med = self._median_quotes_before(tr, int(candle.open_ms))
        if c_count is not None and med is not None and \
                Decimal(c_count) >= lir.f_quote_mult() * med:
            opt = "a"
        if c > f * bars[idx - 1].close:
            opt = opt or "b"
        floor = l + wick / 2
        brk = h + max(lir.f_brk_atr() * atr_prev, lir.f_brk_s() * env["s_ref"])
        st["phase"] = "ARMED"
        st["arm_floor"] = _dec_str(floor)
        st["arm_brk"] = _dec_str(brk)
        st["armed_ts_ms"] = int(candle.close_ms)
        st["arm_ttl_s"] = lir.f_arm_ttl_s()
        st["deadline_ms"] = int(candle.close_ms) + lir.f_ttl_s() * 1000
        st["hold_since_ms"], st["hold_n"] = None, 0
        st["opt"] = opt
        st["warned"] = False
        if env["p"] >= brk:  # the same tick may already hold the break level
            st["hold_since_ms"], st["hold_n"] = env["ts"], 1
        self._persist(tr, MODEL_F_LABEL, st, env["now_ms"])

    # -- /mes MODELS R and T (closed candles on the trigger TF; alerting only) ---------------
    # R — refuzim me bisht: one closed trigger-TF candle (M5 for BTC*, M1 otherwise) that
    #     touches the zone among the first `mes_valid_candles` touching candles, with range
    #     >= 0.5×ATR, a rejection wick >= 40% of the range and a close in the upper half.
    # T — thyerje strukture: after a touching candle, a closed candle within `t_max_candles`
    #     whose close breaks the micro-structure high (the highest high of the last
    #     `t_struct_candles` candles at the touch) with a body >= 0.3×ATR.
    # Both arm a [floor, cap] band and confirm on a tick inside it, guarded by RR >= 1.0 to
    # TP1, the ±15 min news window (hold, not drop) and the anti-chase cap (+0.3×ATR).
    def _rt_tf(self, tr: ZoneTracker) -> tuple[str, int]:
        return ("M5", 5 * MIN_MS) if tr.symbol.startswith("BTC") else ("M1", MIN_MS)

    def _rt_atr_prev(self, bars: list[Bar], idx: int, tf_ms: int) -> Decimal | None:
        """ATR of the `atr_period` contiguous candles BEFORE bars[idx] (fail-closed)."""
        period = lir.atr_period()
        if idx < period:
            return None
        window = bars[idx - period:idx + 1]
        for prev, cur in zip(window, window[1:]):
            if cur.open_ms - prev.open_ms != tf_ms:
                return None
        atr = sum((b.high - b.low for b in window[:-1]), Decimal("0")) / Decimal(period)
        return atr if atr > 0 else None

    def _step_rt(self, tr: ZoneTracker, tick: Tick, bars_m1: list[Bar], bars_m5: list[Bar],
                 now_ms: int) -> dict | None:
        tf, tf_ms = self._rt_tf(tr)
        bars = sorted(bars_m5 if tf == "M5" else bars_m1, key=lambda b: b.open_ms)
        if not bars:
            return None
        for step, model in ((self._step_r, MODEL_R_LABEL), (self._step_t, MODEL_T_LABEL)):
            item = step(tr, tr.state_of(model), tick, bars, tf, tf_ms, now_ms)
            if item is not None:
                return item
        return None

    def _step_r(self, tr: ZoneTracker, st: dict, tick: Tick, bars: list[Bar], tf: str,
                tf_ms: int, now_ms: int) -> dict | None:
        phase = str(st.get("phase"))
        if phase == "DONE":
            return None
        if phase == "ARMED":
            return self._rt_confirm(tr, MODEL_R_LABEL, st, tick, tf, now_ms)
        f = tr.f()
        top, bottom = tr.top_bottom()
        if st.get("last_eval_candle_ts") is None:
            st["last_eval_candle_ts"] = int(bars[-1].open_ms)  # no retro-evaluation
            self._persist(tr, MODEL_R_LABEL, st, now_ms)
            return None
        fresh = [b for b in bars if b.open_ms > int(st["last_eval_candle_ts"])]
        if not fresh:
            return None
        for candle in fresh:
            st["last_eval_candle_ts"] = int(candle.open_ms)
            if candle.open_ms < tr.created_ms:
                continue
            l = _bar_low_flipped(candle, f)
            if l > top:
                continue  # this candle never touched the zone
            st["touch_n"] = int(st.get("touch_n") or 0) + 1
            if int(st["touch_n"]) > lir.mes_valid_candles():
                continue  # only the FIRST N touching candles may confirm (freshness guard)
            idx = bars.index(candle)
            atr_prev = self._rt_atr_prev(bars, idx, tf_ms)
            if atr_prev is None:
                continue
            o, c = f * candle.open, f * candle.close
            h = _bar_high_flipped(candle, f)
            rng = h - l
            if rng <= 0 or rng < lir.r_min_range_atr() * atr_prev:
                continue
            if c < bottom:
                continue  # it must close back inside/above the zone
            wick = min(o, c) - l
            if wick < lir.r_wick_share() * rng or (c - l) / rng < Decimal("0.5"):
                continue
            st["phase"] = "ARMED"
            st["armed_ts_ms"] = int(candle.close_ms)
            st["arm_floor"] = _dec_str(l + wick / 2)
            st["arm_cap"] = _dec_str(h + lir.mes_over_atr() * atr_prev)
            st["arm_ttl_s"] = lir.mes_arm_ttl_s()
            st["atr"] = _dec_str(atr_prev)
            st["warned"] = False
        self._persist(tr, MODEL_R_LABEL, st, now_ms)
        if str(st.get("phase")) == "ARMED":
            return self._rt_confirm(tr, MODEL_R_LABEL, st, tick, tf, now_ms)
        return None

    def _step_t(self, tr: ZoneTracker, st: dict, tick: Tick, bars: list[Bar], tf: str,
                tf_ms: int, now_ms: int) -> dict | None:
        phase = str(st.get("phase"))
        if phase == "DONE":
            return None
        if phase == "ARMED":
            return self._rt_confirm(tr, MODEL_T_LABEL, st, tick, tf, now_ms)
        f = tr.f()
        top, _bottom = tr.top_bottom()
        if st.get("last_eval_candle_ts") is None:
            st["last_eval_candle_ts"] = int(bars[-1].open_ms)  # no retro-evaluation
            self._persist(tr, MODEL_T_LABEL, st, now_ms)
            return None
        fresh = [b for b in bars if b.open_ms > int(st["last_eval_candle_ts"])]
        if not fresh:
            return None
        for candle in fresh:
            st["last_eval_candle_ts"] = int(candle.open_ms)
            if candle.open_ms < tr.created_ms:
                continue
            idx = bars.index(candle)
            l = _bar_low_flipped(candle, f)
            h = _bar_high_flipped(candle, f)
            o, c = f * candle.open, f * candle.close
            phase = str(st.get("phase"))
            if phase == "IDLE":
                if l <= top:  # first touch: freeze the micro-structure above the zone
                    k = lir.t_struct_candles()
                    highs = [_bar_high_flipped(b, f) for b in bars[max(0, idx - k + 1):idx + 1]]
                    st["phase"] = "WAIT"
                    st["struct"] = _dec_str(max(highs))
                    st["n"] = 0
                continue
            if phase == "WAIT":
                st["n"] = int(st.get("n") or 0) + 1
                if int(st["n"]) > lir.t_max_candles():
                    st["phase"], st["struct"], st["n"] = "IDLE", None, 0  # pattern expired
                    continue
                atr_prev = self._rt_atr_prev(bars, idx, tf_ms)
                if atr_prev is None:
                    continue
                struct = Decimal(str(st["struct"]))
                if c > struct and (c - o) >= lir.t_body_atr() * atr_prev:
                    st["phase"] = "ARMED"
                    st["armed_ts_ms"] = int(candle.close_ms)
                    st["arm_floor"] = _dec_str(struct)
                    st["arm_cap"] = _dec_str(h + lir.mes_over_atr() * atr_prev)
                    st["arm_ttl_s"] = lir.mes_arm_ttl_s()
                    st["atr"] = _dec_str(atr_prev)
                    st["warned"] = False
        self._persist(tr, MODEL_T_LABEL, st, now_ms)
        if str(st.get("phase")) == "ARMED":
            return self._rt_confirm(tr, MODEL_T_LABEL, st, tick, tf, now_ms)
        return None

    def _rt_confirm(self, tr: ZoneTracker, model: str, st: dict, tick: Tick, tf: str,
                    now_ms: int) -> dict | None:
        """Shared /mes confirmation: floor/TTL discipline, then the sanity guards —
        the ±news window (hold, not drop), the anti-chase cap and RR >= 1.0 to TP1."""
        f = tr.f()
        p = f * tick.bid
        ts = int(tick.timestamp_ms or now_ms)
        floor = Decimal(str(st["arm_floor"]))
        cap = Decimal(str(st["arm_cap"]))
        if p < floor or ts - int(st["armed_ts_ms"]) > int(st["arm_ttl_s"]) * 1000:
            st["phase"] = "IDLE"  # under the floor or expired: disarm, the machine may re-arm
            self._persist(tr, model, st, now_ms)
            return None
        if tr.emitted and not self._second_shot(tr):  # first 🟢 out: report once (🟡)
            item = self._late_confirm(tr, model, self._rt_label(model, tf), tick, now_ms)
            st["phase"] = "DONE"
            self._persist(tr, model, st, now_ms)
            return item
        if self._news_near(now_ms):
            return None  # hold inside the news window; the TTL keeps running
        if p > cap:
            if not st.get("warned"):
                st["warned"] = True
                self._persist(tr, model, st, now_ms)
                return self._warn_item(tr, f"RTCHASE-{model}",
                                       self._rt_chase_text(tr, model, tick), now_ms)
            return None
        entry = tick.ask if f > 0 else tick.bid
        if not self._rr_ok(tr, entry):
            return None
        band = (floor, cap) if f > 0 else (-cap, -floor)
        item = self._emit(tr, model, self._rt_label(model, tf), tick, now_ms,
                          entry_band=band)
        if item is not None:
            st["phase"] = "DONE"
            self._persist(tr, model, st, now_ms)
        return item

    def _news_near(self, now_ms: int) -> bool:
        """True inside ±mes_news_minutes of any cached calendar event (R/T hold then)."""
        win = lir.mes_news_minutes() * 60_000
        for ev in self._news or []:
            try:
                if abs(int(ev.get("ms")) - now_ms) <= win:
                    return True
            except (AttributeError, TypeError, ValueError):
                continue
        return False

    def _rr_ok(self, tr: ZoneTracker, entry: Decimal) -> bool:
        """RR to TP1 at the emission price must reach mes_min_rr (R/T only)."""
        if not tr.tps:
            return True
        f = tr.f()
        risk = f * entry - tr.sl_flipped()
        reward = f * tr.tps[0] - f * entry
        if risk <= 0 or reward <= 0:
            return False
        return (reward / risk) >= lir.mes_min_rr()

    @staticmethod
    def _rt_label(model: str, tf: str) -> str:
        names = {MODEL_R_LABEL: "R — refuzim me bisht", MODEL_T_LABEL: "T — thyerje strukture"}
        return f"{names[model]} (qiri {tf} i mbyllur)"

    def _rt_chase_text(self, tr: ZoneTracker, model: str, tick: Tick) -> str:
        word = "BLEJ" if tr.f() > 0 else "SHIT"
        what = "refuzim me bisht" if model == MODEL_R_LABEL else "thyerje strukture"
        return "\n".join([
            f"↩️ Çmimi iku pa ne — Modeli {model} ({what}) {word} {tr.symbol}",
            self._side_line(tr, tick),
            f"Zona: {self._zone_line(tr)}",
            f"Konfirmimi u krye, por çmimi kaloi kufirin anti-ndjekje "
            f"(+{lir.mes_over_atr()}×ATR mbi qirin) — nuk ndjekim pas.",
            "Vetëm informacion — prit kthimin ose analizë të re.",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])

    # -- emission / warnings -----------------------------------------------------------------
    def _live_delivery_enabled(self) -> bool:
        return bool(self.config.mode == "live" and self.config.live_enter_now_enabled)

    def _price_id(self, value: Decimal, tr: ZoneTracker) -> str:
        return fmt_price(value, tr.digits).replace(".", "_")

    def _emit(self, tr: ZoneTracker, model: str, label: str, tick: Tick, now_ms: int,
              entry_band: tuple[Decimal, Decimal] | None = None) -> dict | None:
        """One 🟢 HYR TANI per zone, whoever confirms first. The once-per-zone claim itself is
        taken by the dispatcher right before transport (no duplicate is ever possible).
        `entry_band` (raw low, raw high) overrides the dispatch revalidation band for the
        /mes models R and T, whose confirmation can sit above the registered zone; the
        ticket text always keeps the registered zone untouched."""
        second = tr.emitted and self._second_shot(tr)
        if tr.emitted and not second:
            return None
        if not second:
            emission = self.db.get_zone_emission(tr.zone_key)
            if emission is not None or tr.old_alerted:
                tr.emitted = True
                tr.emitted_by = (MODEL_OF_SOURCE.get(str(emission["source"]), FIRST_CONFIRMER_OLD)
                                 if emission is not None else FIRST_CONFIRMER_OLD)
                return None
        state = "PENDING" if self._live_delivery_enabled() else "SUPPRESSED_PAPER"
        f = tr.f()
        price = tick.ask if f > 0 else tick.bid
        quote_side = "ASK" if f > 0 else "BID"
        zone_low = fmt_price(tr.zone_low, tr.digits)
        zone_high = fmt_price(tr.zone_high, tr.digits)
        text = lir.format_lir_ticket(
            model_line=label,
            side=tr.side, symbol=tr.symbol, price=fmt_price(price, tr.digits),
            quote_side=quote_side, zone_low=zone_low, zone_high=zone_high,
            sl=fmt_price(tr.sl, tr.digits), tps=[fmt_price(t, tr.digits) for t in tr.tps],
            digits=tr.digits, now_ms=now_ms,
        )
        obs = self._obstacles(tr, price)
        extra: list[str] = []
        if second:
            open_mg = tr.a.get("mg") or {}  # trade 1 is read BEFORE the 2/2 replaces it
            if ((tr.a.get("rearm") or {}).get("why") == "PUSHBACK"
                    and not (open_mg.get("done") or open_mg.get("be_done"))):
                extra.append("🔄 Tiketa 2/2 — pengesa e parë ktheu çmimin në zonë dhe u "
                             "rikonfirmua; pozicioni i parë mbetet i hapur (SL i tij s'u prek).")
            else:
                extra.append("🔄 Tiketa 2/2 — zona u ri-armua pas mbylljes së ciklit të parë.")
        if obs:
            extra.append("🧱 Pengesa në rrugë: "
                         + " · ".join(f"{fmt_price(px, tr.digits)} ({why})" for px, why in obs))
        note = self._second_sweep_note(tr)
        if note:
            extra.append(note)
        extra.append(self._sweep_status_line(tr))
        far = tr.zone_low if f > 0 else tr.zone_high
        extra.append(f"📐 DD normale: sweep i buzës së largët {fmt_price(far, tr.digits)} "
                     f"është i pritshëm — plani prishet vetëm te SL {fmt_price(tr.sl, tr.digits)}")
        # The entry ticket carries the FULL registered setup, so an old "forgotten" zone needs
        # no digging through Gemini chats: registration time, projected entry, invalidation,
        # PDA + rank, model — then the ID line the 🟡/🧱 alerts also carry.
        setup_bits: list[str] = []
        if tr.projected_entry is not None:
            setup_bits.append(f"hyrja e projektuar {fmt_price(tr.projected_entry, tr.digits)}")
        setup_bits.append(f"invalid {fmt_price(tr.invalidation, tr.digits)}")
        if tr.pda_type:
            setup_bits.append(f"PDA {tr.pda_type}" + (f" · rangu {tr.pda_rank}" if tr.pda_rank else ""))
        if tr.old_model_label and not tr.old_model_label.startswith("#?"):
            setup_bits.append(f"modeli {tr.old_model_label}")
        extra.append(f"📋 Setupi i regjistruar më {lir.tirana_stamp(tr.created_ms)}: "
                     + " · ".join(setup_bits))
        extra.append(f"ID: {tr.setup_id} · v{tr.setup_version}")
        text = text + "\n" + "\n".join(extra)
        prefix = (f"{AB_OUTBOX_PREFIX}{tr.zone_key}:R2:{model}" if second
                  else f"{AB_OUTBOX_PREFIX}{tr.zone_key}:{model}")
        attempts = self.db.count_outbox_with_prefix(prefix)
        outbox_id = prefix if attempts == 0 else f"{prefix}:a{attempts}"
        item = {
            "outbox_id": outbox_id,
            "dedup_key": f"{tr.zone_key}:AB:{model}:{'r2a' if second else 'a'}{attempts}",
            "setup_id": tr.setup_id,
            "setup_version": tr.setup_version,
            "symbol": tr.symbol,
            "side": tr.side,
            "mode": "live" if self.config.mode == "live" else "paper",
            "state": state,
            "attempts": 0,
            "telegram_text": text,
            "valid_entry_low": fmt_price(entry_band[0], tr.digits) if entry_band else zone_low,
            "valid_entry_high": fmt_price(entry_band[1], tr.digits) if entry_band else zone_high,
            "candidate_exec_price": fmt_price(price, tr.digits),
            "quote_side": quote_side,
            "confirmation_ts_ms": now_ms,
            "first_eligible_event_ts_ms": now_ms,
            "dispatch_ts_ms": None,
            "last_error": None,
            "created_at_ms": now_ms,
            "updated_at_ms": now_ms,
        }
        if self.db.enqueue_outbox(item):
            tr.emitted = True
            if not second:
                tr.emitted_by = model  # ticket 2 keeps the FIRST winner's attribution
            old_mg = tr.a.get("mg") or {}
            if second and old_mg and not (old_mg.get("done") or old_mg.get("be_done")):
                # a PUSHBACK re-arm: trade 1 is still open — it keeps its own SL/TP alerts
                rearm_prev = dict(tr.a.get("rearm") or {})
                rearm_prev["prev_mg"] = old_mg
                tr.a["rearm"] = rearm_prev
            tr.a["mg"] = {  # post-ticket trade management (decide-yourself alerts)
                "entry": str(item["candidate_exec_price"]), "started": False,
                "last_check_ms": 0, "mfe": "0", "best": None, "turn_armed": False,
                "turn_n": 0, "mid_done": False, "zone_done": False, "tp_hit": [],
                "be_done": False, "done": False, "oid": outbox_id,
                "obs": [str(px) for px, _ in obs], "obs_kind": [why for _, why in obs],
                "obs_hit": [], "fs_done": False, "ddh_done": False, "rc_done": False,
            }
            if second:
                rearm = dict(tr.a.get("rearm") or {})
                rearm["used"] = True  # one re-arm per zone: this was the LAST ticket
                tr.a["rearm"] = rearm
            else:
                try:  # durable once-per-zone record (source MODEL_A..F after migration 010)
                    self.db.record_zone_emission(
                        zone_key=tr.zone_key, setup_id=tr.setup_id,
                        setup_version=tr.setup_version, symbol=tr.symbol, side=tr.side,
                        source=SOURCE_OF_MODEL[model], model_label=label,
                        dedup_key=item["dedup_key"], now_ms=now_ms, telegram_text=text)
                except Exception:
                    log.exception("zone emission record failed for %s", tr.zone_key)
            self._persist(tr, model, tr.state_of(model), now_ms)
            log.info("lir zone model %s confirmed %s (%s)", model, tr.zone_key, label)
            return item
        return None

    def _late_confirm(self, tr: ZoneTracker, model: str, label: str, tick: Tick,
                      now_ms: int) -> dict | None:
        """After the zone's first 🟢 ticket, every OTHER model that completes its conditions
        sends exactly one 🟡 informational row (no entry price, never an entry ticket) —
        the owner sees who else confirmed and who lost the once-per-zone race."""
        if tr.emitted_by == model:
            return None  # the first confirmer does not report itself
        if tr.emitted_by == FIRST_CONFIRMER_OLD:
            first_line = f"I pari: sistemi i vjetër ({tr.old_model_label})"
        elif tr.emitted_by:
            first_line = f"I pari: Modeli {tr.emitted_by}"
        else:
            first_line = "I pari: (i panjohur — zona u konfirmua më parë)"
        text = "\n".join([
            f"🟡 Konfirmoi edhe Modeli {model} — {label}",
            first_line,
            self._side_line(tr, tick),
            f"Zona: {self._zone_line(tr)}",
            self._sweep_status_line(tr),
            "Vetëm njoftim: 🟢 e parë mbetet tiketa e vetme e hyrjes për këtë zonë.",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])
        return self._warn_item(tr, f"LATECONF-{model}", text, now_ms)

    def _manage_prev_open(self, tr: ZoneTracker, tick: Tick, now_ms: int) -> dict | None:
        """Trade 1 of a PUSHBACK re-arm, still open while trade 2 runs: the same management
        as ever, on its own state (its alert ids stay plain, trade 2's carry the T2 prefix)."""
        rearm = tr.a.get("rearm") or {}
        prev = rearm.get("prev_mg")
        if not prev or prev.get("done"):
            return None
        cur = tr.a.get("mg")
        tr.a["mg"] = prev
        try:
            item = self._manage_open(tr, tick, now_ms)
        finally:
            rearm = dict(tr.a.get("rearm") or {})
            rearm["prev_mg"] = tr.a["mg"]
            tr.a["rearm"] = rearm
            tr.a["mg"] = cur
        return item

    def _manage_open(self, tr: ZoneTracker, tick: Tick, now_ms: int) -> dict | None:
        """Post-ticket management alerts for the delivered 🟢 (decide-yourself notes — the
        bot never touches orders): 🎯 TP reached, 🧱 structural obstacle reached, half-way,
        💰 turn from the best / back at the entry, ⚠️ SL touched → close everything. Each
        fires exactly once per trade (ticket 2 alerts carry the T2 prefix); alerts start
        only when THIS trade's own ticket was actually delivered (SENT / AMBIGUOUS)."""
        mg = tr.a.get("mg")
        if not mg:
            return None
        if not mg.get("started"):
            if now_ms - int(mg.get("last_check_ms") or 0) < 2000:
                return None
            mg["last_check_ms"] = now_ms
            oid = str(mg.get("oid") or "")
            if oid:  # this trade's OWN ticket must be out (ticket 2 never rides ticket 1)
                row = self.db.get_outbox(oid)
                delivered = bool(row) and str(row.get("state")) in ("SENT", "AMBIGUOUS_MANUAL_CHECK")
            else:  # pre-upgrade mg rows carry no oid: the zone-level fallback
                delivered = self.db.first_delivered_ab_entry(tr.zone_key) is not None
            if not delivered:
                self._persist(tr, "A", tr.a, now_ms)
                return None
            mg["started"] = True  # the ticket is out: the management levels go live
            self._persist(tr, "A", tr.a, now_ms)
        entry = _d(mg["entry"])
        f = tr.f()
        pre = "T2" if ":R2:" in str(mg.get("oid") or "") else ""  # trade 2 gets its own alert ids
        # the exit-side quote decides: close-long sells at bid, close-short buys at ask
        exit_px = _d(tick.bid) if f > 0 else _d(tick.ask)
        fav = (exit_px - entry) * f  # the favorable excursion, flipped space
        if fav > _d(mg["mfe"]):
            mg["mfe"] = _dec_str(fav)  # in-memory; persisted with the next event
        best = _d(mg["best"]) if mg.get("best") else None
        if best is None or (exit_px - best) * f > 0:  # a new extreme in favor
            mg["best"] = _dec_str(exit_px)
            best = exit_px
            self._persist(tr, "A", tr.a, now_ms)
            if fav >= self._mg_be_min(tr, entry):
                mg["turn_armed"] = True  # armed: a retrace from here may fire a turn alert
        if f * exit_px <= f * tr.sl:  # SL touched after the entry
            mg["done"] = True
            self._persist(tr, "A", tr.a, now_ms)
            return self._warn_item(tr, f"{pre}SLHIT", self._mg_sl_text(tr, tick), now_ms)
        for i, tp in enumerate(tr.tps, 1):
            kind = f"{pre}TP{i}HIT"
            if kind in mg["tp_hit"]:
                continue
            if f * exit_px >= f * tp:
                mg["tp_hit"].append(kind)
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, kind, self._mg_tp_text(tr, i, tp, tick), now_ms)
        for i, o in enumerate(mg.get("obs") or [], 1):
            kind = f"{pre}OBS{i}HIT"
            if kind in (mg.get("obs_hit") or []) or kind in (mg.get("obs_pass") or []):
                continue
            touched = mg.setdefault("obs_touch", {})
            if kind not in touched:
                if f * exit_px < f * _d(o):  # not reached yet
                    continue
                touched[kind] = now_ms  # reached: silent, the next closed M1 candle decides
                self._persist(tr, "A", tr.a, now_ms)
            verdict = self._obs_verdict(tr, _d(o), f, int(touched[kind]))
            if verdict is None:
                continue  # no M1 candle has closed since the touch yet
            if verdict == "PASSED":  # price went through the obstacle: silent, never revisited
                mg.setdefault("obs_pass", []).append(kind)
                self._persist(tr, "A", tr.a, now_ms)
                continue
            mg.setdefault("obs_hit", []).append(kind)
            self._persist(tr, "A", tr.a, now_ms)
            kinds_l = mg.get("obs_kind") or []
            why = kinds_l[i - 1] if i - 1 < len(kinds_l) else ""
            return self._warn_item(tr, kind, self._mg_obs_text(tr, _d(o), why, tick), now_ms)
        if tr.tps and not mg.get("mid_done") and fav >= self._mg_be_min(tr, entry):
            mg["mid_done"] = True  # the half-way obstacle: the classic scale-out point
            self._persist(tr, "A", tr.a, now_ms)
            return self._warn_item(tr, f"{pre}MIDHIT", self._mg_mid_text(tr, tick), now_ms)
        if tr.tps and mg.get("turn_armed") and best is not None:
            best_dist = (best - entry) * f
            if best_dist > 0 and (best - exit_px) * f >= lir.mg_turn_retrace() * best_dist:
                # the price is turning from its best level (the drawn case): scale/protect now
                mg["turn_armed"] = False  # re-arms on the next new extreme
                mg["turn_n"] = int(mg.get("turn_n") or 0) + 1
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, f"{pre}TURN-{mg['turn_n']}",
                                       self._mg_turn_text(tr, best, tick), now_ms)
        if tr.tps and not mg.get("zone_done") and _d(mg["mfe"]) >= self._mg_be_min(tr, entry):
            inside = exit_px <= tr.zone_high if f > 0 else exit_px >= tr.zone_low
            if inside:  # back inside the zone after a favorable run: a structural obstacle
                mg["zone_done"] = True
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, f"{pre}ZONEHIT", self._mg_zone_text(tr, tick), now_ms)
        if tr.tps and not mg["be_done"]:  # the move favored the trade, then came back
            if _d(mg["mfe"]) >= self._mg_be_min(tr, entry) and fav <= 0:
                mg["be_done"] = True
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, f"{pre}BEEXIT", self._mg_be_text(tr, tick), now_ms)
        if not (mg.get("done") or mg.get("be_done")):  # the DD side: only while the trade lives
            adv = (entry - exit_px) * f  # the adverse excursion (positive = against the trade)
            beyond_far = exit_px < tr.zone_low if f > 0 else exit_px > tr.zone_high
            if not mg.get("fs_done") and beyond_far:
                mg["fs_done"] = True  # the engineered stop-hunt beyond the zone's far edge
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, f"{pre}FARSWEEP", self._mg_fs_text(tr, tick), now_ms)
            if not mg.get("ddh_done") and adv >= lir.mg_mid_frac() * abs(entry - tr.sl):
                mg["ddh_done"] = True  # half-way to the SL: the risk doubled
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, f"{pre}DDHALF", self._mg_ddh_text(tr, tick), now_ms)
            if mg.get("fs_done") and not mg.get("rc_done") and not beyond_far:
                inside = exit_px >= tr.zone_low if f > 0 else exit_px <= tr.zone_high
                if inside:  # the sweep closed back into the zone: the structure held
                    mg["rc_done"] = True
                    self._persist(tr, "A", tr.a, now_ms)
                    return self._warn_item(tr, f"{pre}RECLAIM", self._mg_rc_text(tr, tick), now_ms)
        return None

    @staticmethod
    def _mg_be_min(tr: ZoneTracker, entry: Decimal) -> Decimal:
        """The favorable-move minimum: half the distance to TP1 (never opens without a TP1)."""
        if not tr.tps:
            return Decimal("999999999999")
        return lir.mg_mid_frac() * abs(entry - tr.tps[0])

    def _second_shot(self, tr: ZoneTracker) -> bool:
        """True while the zone is re-armed for its second (and last) ticket."""
        rearm = tr.a.get("rearm") or {}
        return bool(rearm.get("armed")) and not rearm.get("used")

    def _rearm_step(self, tr: ZoneTracker, tick: Tick, now_ms: int) -> dict | None:
        """One re-arm per zone. Two ways in, one ticket 2/2 out:
        - CYCLE: the first trade's cycle is over (⚠️ SL or 💰 back at the entry) and the price
          has fully LEFT the zone → the six machines restart and 🔄 announces it.
        - PUSHBACK: the first trade is still alive, but the price went beyond the zone and
          came back INTO it (the first obstacle turned it). The machines restart silently at
          the return, so the retest's own full confirmation can send 2/2 before any stop-hunt;
          the 🔄 announcement waits for the cycle end (no extra noise mid-trade)."""
        if not lir.mg_rearm_enabled():
            return None
        mg = tr.a.get("mg") or {}
        cycle_over = bool(mg.get("done") or mg.get("be_done"))
        left_zone = tick.bid > tr.zone_high or tick.ask < tr.zone_low
        rearm = tr.a.get("rearm")
        if rearm is None:
            rearm = {"armed": False, "used": False}
            tr.a["rearm"] = rearm
            self._persist(tr, "A", tr.a, now_ms)
        if rearm.get("used"):
            return None
        if rearm.get("armed"):  # armed earlier (pushback): announce once, at the cycle end
            if cycle_over and left_zone and not rearm.get("announced"):
                rearm["announced"] = True
                self._persist(tr, "A", tr.a, now_ms)
                return self._warn_item(tr, "REARM", self._rearm_text(tr), now_ms)
            return None
        pushback = (not cycle_over) and self._pushback_back_in_zone(tr, mg, tick)
        if not (cycle_over or pushback):
            return None  # the first trade's cycle is still running
        if cycle_over and not left_zone:
            return None  # the price must first leave the zone entirely
        rearm["armed"] = True
        rearm["why"] = "PUSHBACK" if pushback else "CYCLE"
        keep = {k: tr.a.get(k) for k in ("mg", "rearm", "sweeps") if tr.a.get(k) is not None}
        tr.a = {**ZoneTracker._default_a(), **keep}
        tr.b = ZoneTracker._default_b()
        tr.c = ZoneTracker._default_c()
        tr.d = ZoneTracker._default_d()
        tr.e = ZoneTracker._default_e()
        tr.f_m = ZoneTracker._default_f_m()
        self._persist_states(tr, now_ms)
        log.info("lir zone %s re-armed for its second ticket (%s)", tr.zone_key, rearm["why"])
        if pushback:
            return None  # silent: the trade is alive; 2/2 itself is the news if confirmation comes
        rearm["announced"] = True
        self._persist(tr, "A", tr.a, now_ms)
        return self._warn_item(tr, "REARM", self._rearm_text(tr), now_ms)

    @staticmethod
    def _pushback_back_in_zone(tr: ZoneTracker, mg: dict, tick: Tick) -> bool:
        """The open trade's price went beyond the zone on the favorable side and has now come
        back INTO the zone — before any stop-hunt beyond the far edge."""
        if not mg.get("started") or not mg.get("best"):
            return False
        best = _d(mg["best"])
        if tr.f() > 0:  # long: the run went above the zone, now back at/below its top
            return best > tr.zone_high and tick.bid <= tr.zone_high
        return best < tr.zone_low and tick.ask >= tr.zone_low  # short: mirror image

    def _track_sweeps(self, tr: ZoneTracker, tick: Tick, now_ms: int) -> None:
        """Zone-wide sweep episodes beyond the far edge (flipped space): each episode's
        extreme is kept, so a repeated SHALLOWER sweep can strengthen the ticket note."""
        sw = tr.a.get("sweeps")
        if sw is None:
            sw = {"beyond": False, "ext": None, "exts": []}
            tr.a["sweeps"] = sw
        f = tr.f()
        pb = f * (tick.bid if f > 0 else tick.ask)
        _top, bottom = tr.top_bottom()
        if pb < bottom:
            if not sw["beyond"]:
                sw["beyond"] = True
                sw["ext"] = _dec_str(pb)
            elif pb < _d(sw["ext"]):
                sw["ext"] = _dec_str(pb)
        elif sw.get("beyond"):
            sw["beyond"] = False
            sw["exts"] = (sw.get("exts") or [])[-4:] + [sw["ext"]]
            sw["ext"] = None
            self._persist(tr, "A", tr.a, now_ms)  # persisted on episode close only

    def _depth_check(self, tr: ZoneTracker, bars_by_tf: dict[str, list[Bar]], now_ms: int) -> dict | None:
        """One-time HTF depth audit (anti-IDM, the 27-Dec BTC lesson): is there an UNTAPPED
        swing just beyond the zone's far edge (within mg_depth_mult x zone-height)? If yes,
        the registered zone may itself be the inducement and the sweep can extend to that
        deeper pool (BTC: zone ...-50087.66 vs the untapped M30 swing 50309.91 that turned
        the price to the tick). One 🧲 alert per zone — informational only, nothing is gated."""
        if tr.a.get("dpc"):
            return None
        sets = {tf: closed_only(bars_by_tf.get(tf) or [], now_ms) for tf in ("H1", "M30", "M15")}
        if not any(len(v) >= 10 for v in sets.values()):
            return None  # not enough HTF history yet — retry on a later tick
        f = tr.f()
        far = tr.zone_low if f > 0 else tr.zone_high
        cap = lir.mg_depth_mult() * (tr.zone_high - tr.zone_low)
        best = None  # (distance, level, tf-label)
        for tf in ("H1", "M30", "M15"):  # on an equal level the higher TF label wins
            bars = sorted(sets[tf], key=lambda b: b.open_ms)
            for i in range(2, len(bars) - 2):
                b = bars[i]
                if f > 0:  # LONG: untapped swing LOW below the zone
                    v = b.low
                    if not (v <= min(x.low for x in bars[i - 2:i])
                            and v <= min(x.low for x in bars[i + 1:i + 3])):
                        continue
                    if not (v < far and (far - v) <= cap):
                        continue
                    if any(x.low < v for x in bars[i + 3:]):
                        continue  # tapped later — the pool is spent
                    dist = far - v
                else:  # SHORT: untapped swing HIGH above the zone
                    v = b.high
                    if not (v >= max(x.high for x in bars[i - 2:i])
                            and v >= max(x.high for x in bars[i + 1:i + 3])):
                        continue
                    if not (v > far and (v - far) <= cap):
                        continue
                    if any(x.high > v for x in bars[i + 3:]):
                        continue
                    dist = v - far
                if best is None or dist < best[0]:
                    best = (dist, v, tf)
        tr.a["dpc"] = 1
        if best is not None:
            tr.a["dpc_lvl"] = str(best[1])
            tr.a["dpc_tf"] = best[2]
        self._persist(tr, "A", tr.a, now_ms)
        if best is None:
            return None
        return self._warn_item(tr, "DEPTH", self._depth_text(tr, best[1], best[2]), now_ms)

    def _depth_touch(self, tr: ZoneTracker, tick: Tick, now_ms: int) -> dict | None:
        """One ping when the deep wall (the 🧲 level) is finally TOUCHED — also after the
        zone is already dead (SL/invalidated/expired). The 27/28-Dec BTC night: the zone died
        in the afternoon, price tapped the M30 wall 50309.91 at 19:00 and dropped ~2000 points
        in silence. This alert is that missing ping — informational only, nothing is gated."""
        lvl_s = tr.a.get("dpc_lvl")
        if not lvl_s or tr.a.get("dpc_hit"):
            return None
        lvl = _d(lvl_s)
        f = tr.f()
        px = tick.bid if f > 0 else tick.ask
        if (f > 0 and px > lvl) or (f < 0 and px < lvl):
            return None
        tr.a["dpc_hit"] = 1
        self._persist(tr, "A", tr.a, now_ms)
        return self._warn_item(tr, "DEPTHHIT", self._depth_hit_text(tr, lvl), now_ms)

    def _depth_hit_text(self, tr: ZoneTracker, lvl: Decimal) -> str:
        f = tr.f()
        kind = "fund" if f > 0 else "majë"
        tf = str(tr.a.get("dpc_tf") or "M30")
        return "\n".join([
            f"🧲 Muri i thellë u prek — {'BLEJ' if f > 0 else 'SHIT'} {tr.symbol}",
            f"Çmimi preku {fmt_price(lvl, tr.digits)} ({kind} {tf}) — niveli i thellë "
            f"përtej zonës së regjistruar.",
            "Sweep-i i vërtetë ndodhi: vëzhgo refuzimin — moment klasik për analizë "
            "të re (v6) dhe për lëvizjen reale.",
            "Vetëm informacion — vendos vetë.",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])

    def _depth_text(self, tr: ZoneTracker, level, tf: str) -> str:
        f = tr.f()
        far = tr.zone_low if f > 0 else tr.zone_high
        kind = "fund" if f > 0 else "majë"
        return "\n".join([
            f"🧲 Kontroll thellësie — {'BLEJ' if f > 0 else 'SHIT'} {tr.symbol}",
            f"Likuiditet i pashfrytëzuar në {fmt_price(level, tr.digits)} ({kind} {tf}) — "
            f"përtej buzës së largët {fmt_price(far, tr.digits)}.",
            "Sweep-i mund të zgjatet deri aty: zona e regjistruar mund të jetë IDM dhe "
            "muri real më thellë.",
            "Asgjë nuk bllokohet — vetëm informacion, vendos vetë.",
            f"Zona: {self._zone_line(tr)}",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])

    def _sweep_status_line(self, tr: ZoneTracker) -> str:
        """Pre- or post-sweep? The one line that separates the early entries (DD ahead)
        from the classic post-stop-hunt confirmation the owner waits for."""
        sw = tr.a.get("sweeps") or {}
        far = tr.zone_low if tr.f() > 0 else tr.zone_high
        if (sw.get("exts") or []) or sw.get("beyond"):
            return (f"🎣 Sweep: ✅ u krye (përtej {fmt_price(far, tr.digits)}) — "
                    "konfirmim pas gjuetisë së stop-eve")
        return (f"🎣 Sweep: ⏳ ende pa ndodhur (përtej {fmt_price(far, tr.digits)}) — "
                "hyrje e hershme, DD e mundshme")

    def _second_sweep_note(self, tr: ZoneTracker) -> str | None:
        """A repeated sweep with a shallower extreme = a stronger reversal structure."""
        sw = tr.a.get("sweeps") or {}
        exts = [_d(x) for x in (sw.get("exts") or [])]
        if sw.get("beyond") and sw.get("ext") is not None:
            exts.append(_d(sw["ext"]))  # the still-open episode counts too
        if len(exts) >= 2 and exts[-1] > min(exts[:-1]):
            word = "majë më e ulët" if tr.f() < 0 else "fund më i lartë"
            return f"🔁 Pastrim i dytë i zonës — {word} se i pari: strukturë kthimi më e fortë."
        return None

    def _obstacles(self, tr: ZoneTracker, entry) -> list:
        """The turn-back map of the profit path (closed M5): WHERE the price tends to turn
        and WHY. Three detectors — (1) swing highs/lows (2-neighbor), (2) UNFILLED opposing
        FVGs (the imbalance zones that stopped both of today's BTC drops), (3) equal-level
        clusters (EQ — resting stop liquidity). Returns (level, why) pairs nearest-first,
        clustered, TP/SL duplicates dropped, max N."""
        bars = sorted(self._bars_m5.get(tr.symbol) or [], key=lambda b: b.open_ms)
        if len(bars) < 5 or not tr.tps:
            return []
        f = tr.f()
        entry = _d(entry)
        last_tp = tr.tps[-1]
        swings: list[Decimal] = []
        for i in range(2, len(bars) - 2):
            b = bars[i]
            if f > 0:
                v = b.high
                if (v >= max(x.high for x in bars[i - 2:i])
                        and v >= max(x.high for x in bars[i + 1:i + 3])
                        and entry < v < last_tp):
                    swings.append(v)
            else:
                v = b.low
                if (v <= min(x.low for x in bars[i - 2:i])
                        and v <= min(x.low for x in bars[i + 1:i + 3])
                        and last_tp < v < entry):
                    swings.append(v)
        fvgs: list[Decimal] = []
        for i in range(len(bars) - 2):
            c1, c3 = bars[i], bars[i + 2]
            if f > 0 and c1.low > c3.high:  # bearish gap above a LONG: unfilled resistance
                lvl, far = c3.high, c1.low  # the rising price meets the gap's near edge first
                if entry < lvl < last_tp and not any(b2.high >= far for b2 in bars[i + 3:]):
                    fvgs.append(lvl)
            elif f < 0 and c1.high < c3.low:  # bullish gap below a SHORT: unfilled support
                lvl, far = c3.low, c1.high
                if last_tp < lvl < entry and not any(b2.low <= far for b2 in bars[i + 3:]):
                    fvgs.append(lvl)
        tol = lir.mg_obs_merge() * abs(entry - tr.tps[0])
        eq_tol = tol / 2
        eqs: set[Decimal] = set()
        for ia in range(len(swings)):
            for ib in range(ia + 1, len(swings)):
                if abs(swings[ia] - swings[ib]) <= eq_tol:  # a stop cluster, not one swing
                    pair = (swings[ia], swings[ib])
                    eqs.add(max(pair) if f > 0 else min(pair))
        swing_word = "majë" if f > 0 else "fund"
        cands: list[tuple[Decimal, str]] = (
            [(v, "FVG") for v in fvgs] + [(v, "EQ") for v in sorted(eqs)]
            + [(v, swing_word) for v in swings
               if not any(abs(v - e) <= eq_tol for e in eqs)])
        if not cands:
            return []
        cands.sort(key=lambda t: abs(t[0] - entry))  # nearest to the entry first
        picked: list[tuple[Decimal, str]] = []
        for v, why in cands:
            if any(abs(v - p) <= tol for p, _ in picked):
                continue  # clustered with an already-picked level
            if any(abs(v - t) <= tol for t in tr.tps) or abs(v - tr.sl) <= tol:
                continue  # a TP/SL alert already covers that level
            picked.append((v, why))
            if len(picked) >= lir.mg_obs_max():
                break
        return sorted(picked, key=lambda t: f * t[0])  # in profit-path order on the ticket

    def _rearm_text(self, tr: ZoneTracker) -> str:
        return "\n".join([
            "🔄 Zona u ri-armua — cikli i tiketës së parë mbaroi dhe çmimi u largua nga zona.",
            "Modelet rinisën nga zeroja: mund të vijë edhe NJË tiketë e dytë (2/2) vetëm me "
            "konfirmim të ri të plotë.",
            f"{lir.side_word(tr.side)} {tr.symbol} · Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_fs_text(self, tr: ZoneTracker, tick: Tick) -> str:
        far = tr.zone_low if tr.f() > 0 else tr.zone_high
        return "\n".join([
            f"⚠️ Çmimi përtej buzës së largët {fmt_price(far, tr.digits)} — gjueti stop-esh "
            "(sweep) e zakonshme para lëvizjes së vërtetë — vendos vetë: duro me SL "
            "strukturor ose mbyll me humbje të vogël",
            self._side_line(tr, tick),
            f"SL: {fmt_price(tr.sl, tr.digits)} · Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_ddh_text(self, tr: ZoneTracker, tick: Tick) -> str:
        return "\n".join([
            "⚠️ Gjysma e rrugës drejt SL — rreziku u rrit — vendos vetë: mbyll me humbje "
            "të kontrolluar ose duro sweep-in me SL strukturor",
            self._side_line(tr, tick),
            f"SL: {fmt_price(tr.sl, tr.digits)} · Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_rc_text(self, tr: ZoneTracker, tick: Tick) -> str:
        return "\n".join([
            "✅ Çmimi u rikthye në zonë pas sweep-it — struktura mbajti — vendos vetë: "
            "mbaje planin (moment klasik shtese me konfirmimet 🟡)",
            self._side_line(tr, tick),
            f"Zona: {self._zone_line(tr)} · SL: {fmt_price(tr.sl, tr.digits)}",
            self._mg_footer(tr),
        ])

    def _obs_verdict(self, tr: ZoneTracker, o, f: int, touch_ms: int) -> str | None:
        """The FIRST closed M1 candle that closes after the obstacle touch decides, so the
        verdict comes within one minute of the touch (never after a long retrace):
        REVERSAL = its body closes back on the entry side of the obstacle (against the trade);
        PASSED = its body closes beyond the obstacle (price went through). None = no candle yet."""
        bars = sorted((b for b in (self._bars_m1.get(str(tr.symbol).upper()) or [])
                       if b.close_ms > touch_ms), key=lambda b: b.open_ms)
        if not bars:
            return None
        return "REVERSAL" if f * _d(bars[0].close) < f * o else "PASSED"

    def _mg_obs_text(self, tr: ZoneTracker, o, why: str, tick: Tick) -> str:
        reason = {
            "FVG": "FVG e pambushur — imbalancë ku çmimi shpesh kthehet",
            "EQ": "nivele të barabarta — klaster likuiditeti (stop-e)",
            "majë": "majë swing — pengesë strukturore",
            "fund": "fund swing — pengesë strukturore",
        }.get(why, "pengesë strukturore")
        return "\n".join([
            f"🧱 Pengesë në {fmt_price(o, tr.digits)} ({reason}) — kthim i vërtetë (M1 mbyllur "
            "kundër trade-it) — mbyll all tani",
            self._side_line(tr, tick),
            f"SL: {fmt_price(tr.sl, tr.digits)} · Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_footer(self, tr: ZoneTracker) -> str:
        return ("Vetëm njoftim — boti nuk hap apo mbyll urdhra: "
                f"ID: {tr.setup_id} · v{tr.setup_version}")

    def _mg_tp_text(self, tr: ZoneTracker, i: int, tp: Decimal, tick: Tick) -> str:
        return "\n".join([
            f"🎯 TP{i} u arrit — vendos vetë: mbyll disa ose la të vijojë — {self._side_line(tr, tick)}",
            f"TP{i}: {fmt_price(tp, tr.digits)} · SL: {fmt_price(tr.sl, tr.digits)} · "
            f"Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_sl_text(self, tr: ZoneTracker, tick: Tick) -> str:
        return "\n".join([
            f"⚠️ SL u prek pas hyrjes — vendos vetë: mbyll të gjitha ose rifikso — {self._side_line(tr, tick)}",
            f"SL: {fmt_price(tr.sl, tr.digits)} · Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_mid_text(self, tr: ZoneTracker, tick: Tick) -> str:
        return "\n".join([
            "🎯 Gjysma e rrugës drejt TP1 — pengesë — vendos vetë: mbyll disa dhe vendos SL në breakeven",
            self._side_line(tr, tick),
            f"TP1: {fmt_price(tr.tps[0], tr.digits)} · SL: {fmt_price(tr.sl, tr.digits)} · "
            f"Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_turn_text(self, tr: ZoneTracker, best: Decimal, tick: Tick) -> str:
        return "\n".join([
            f"💰 Kthim nga maja — çmimi po kthehet nga niveli më i mirë {fmt_price(best, tr.digits)} — "
            "vendos vetë: mbyll disa dhe vendos SL në breakeven",
            self._side_line(tr, tick),
            f"TP1: {fmt_price(tr.tps[0], tr.digits)} · SL: {fmt_price(tr.sl, tr.digits)} · "
            f"Zona: {self._zone_line(tr)}",
            self._mg_footer(tr),
        ])

    def _mg_zone_text(self, tr: ZoneTracker, tick: Tick) -> str:
        return "\n".join([
            "⚠️ Çmimi u kthye brenda zonës — pengesë — vendos vetë: mbyll disa / SL në breakeven",
            self._side_line(tr, tick),
            f"Zona: {self._zone_line(tr)} · SL: {fmt_price(tr.sl, tr.digits)}",
            self._mg_footer(tr),
        ])

    def _mg_be_text(self, tr: ZoneTracker, tick: Tick) -> str:
        tp_line = f" · TP1: {fmt_price(tr.tps[0], tr.digits)}" if tr.tps else ""
        return "\n".join([
            "💰 Mundësi kthese — çmimi u kthye te çmimi i hyrjes pas një lëvizjeje në favor — "
            f"vendos vetë: mbyll pa humbje ose breakeven — {self._side_line(tr, tick)}",
            f"Zona: {self._zone_line(tr)}{tp_line}",
            self._mg_footer(tr),
        ])

    def _warn_item(self, tr: ZoneTracker, kind: str, text: str, now_ms: int) -> dict | None:
        """An informational /lir warning (⚠️ SL, ↩️ return, ⌛, ❌) through the same outbox."""
        item = {
            "outbox_id": f"{AB_OUTBOX_PREFIX}{tr.zone_key}:W:{kind}",
            "dedup_key": f"{tr.zone_key}:ABW:{kind}",
            "setup_id": tr.setup_id,
            "setup_version": tr.setup_version,
            "symbol": tr.symbol,
            "side": tr.side,
            "mode": "live" if self.config.mode == "live" else "paper",
            "state": "PENDING" if self._live_delivery_enabled() else "SUPPRESSED_PAPER",
            "attempts": 0,
            "telegram_text": text,
            "valid_entry_low": fmt_price(tr.zone_low, tr.digits),
            "valid_entry_high": fmt_price(tr.zone_high, tr.digits),
            "candidate_exec_price": "",
            "quote_side": "ASK" if tr.f() > 0 else "BID",
            "confirmation_ts_ms": 0,
            "first_eligible_event_ts_ms": 0,
            "dispatch_ts_ms": None,
            "last_error": None,
            "created_at_ms": now_ms,
            "updated_at_ms": now_ms,
        }
        return item if self.db.enqueue_outbox(item) else None

    # -- /lir warning texts -----------------------------------------------------------------
    def _side_line(self, tr: ZoneTracker, tick: Tick | None) -> str:
        price = ""
        if tick is not None:
            price = f" · Çmimi: {fmt_price(tick.ask if tr.f() > 0 else tick.bid, tr.digits)}"
        return f"{lir.side_word(tr.side)} {tr.symbol}{price}"

    def _zone_line(self, tr: ZoneTracker) -> str:
        return f"{fmt_price(tr.zone_low, tr.digits)}–{fmt_price(tr.zone_high, tr.digits)}"

    def _sl_warn_text(self, tr: ZoneTracker, tick: Tick) -> str:
        return "\n".join([
            f"⚠️ SL u prek para hyrjes — {self._side_line(tr, tick)}",
            f"SL: {fmt_price(tr.sl, tr.digits)} · Zona: {self._zone_line(tr)}",
            "Vetëm paralajmërim: zona po ndiqet ende nga modelet A/B.",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])

    def _return_text(self, tr: ZoneTracker, model: str, tick: Tick) -> str:
        return "\n".join([
            f"↩️ Prit kthimin në zonë — {self._side_line(tr, tick)}",
            f"Modeli {model} plotësoi kushtet, por çmimi është jashtë zonës.",
            f"Zona: {self._zone_line(tr)}",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])

    def _expired_text(self, tr: ZoneTracker) -> str:
        return "\n".join([
            f"⌛ Zona skadoi — {lir.side_word(tr.side)} {tr.symbol}",
            f"Zona: {self._zone_line(tr)} · u hoq nga ndjekja e modeleve A/B.",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])

    def _invalidated_text(self, tr: ZoneTracker, close: str) -> str:
        return "\n".join([
            f"❌ Zona u anulua — {lir.side_word(tr.side)} {tr.symbol}",
            f"M5 u mbyll përtej invalidation_level {fmt_price(tr.invalidation, tr.digits)} "
            f"(mbyllje {close}). Mos hyr.",
            f"Zona: {self._zone_line(tr)} · u hoq nga ndjekja e modeleve A/B.",
            f"ID: {tr.setup_id} · v{tr.setup_version}",
        ])


def build_ab_runner(db: ZFDatabase, config) -> ZoneModelRunner:
    return ZoneModelRunner(db, config)
