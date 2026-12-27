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

Whichever of the old system, A or B confirms first sends 🟢 HYR TANI — ONCE per zone
(zf_zone_emissions is the durable first-wins gate shared with the old system; the dispatcher
claims it before transport, so no confirmer can ever double-send).
An SL touch before the entry only warns (⚠️, once). All numbers live in zf_v6/lir.py.
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal

from . import lir
from .db import ZFDatabase
from .decimal_utils import fmt_price, to_decimal
from .market_feed import Bar, Tick, closed_only

log = logging.getLogger("prices")

AB_OUTBOX_PREFIX = "ABX:"

SOURCE_OLD = "OLD"
SOURCE_MODEL_A = "MODEL_A"
SOURCE_MODEL_B = "MODEL_B"

MODEL_A_LABEL = "A"
MODEL_B_LABEL = "B"
MODEL_B_TEXT = "B — ritest + 3 kuota lart"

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
    """'A' or 'B' from the ABX dedup key "<zone_key>:AB:<model>[:aN]"."""
    tail = str(item.get("dedup_key", "")).split(":AB:", 1)
    if len(tail) != 2:
        return "A"
    model = tail[1].split(":", 1)[0]
    return model if model in (MODEL_A_LABEL, MODEL_B_LABEL) else "A"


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
        if saved:
            for model, saved_state in saved.items():
                if model == "A" and isinstance(saved_state, dict):
                    self.a = {**self._default_a(), **saved_state}
                elif model == "B" and isinstance(saved_state, dict):
                    self.b = {**self._default_b(), **saved_state}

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
                # The old system already signaled for this zone: A/B stay silent forever.
                try:
                    state = json.loads(row.get("state_json") or "{}")
                except Exception:
                    state = {}
                delivered = self.db.has_delivered_unified_outbox(row["setup_id"], row["setup_version"])
                if state.get("alerted_dedup_key") or delivered:
                    tr.emitted = True
                    if delivered and self.db.get_zone_emission(zk) is None:
                        try:  # heal the once-per-zone registry if delivery recording was missed
                            self.db.record_zone_emission(
                                zone_key=zk, setup_id=row["setup_id"],
                                setup_version=int(row["setup_version"]), symbol=row["symbol"],
                                side=row["side"], source=SOURCE_OLD, model_label=tr.old_model_label,
                                dedup_key=str(state.get("alerted_dedup_key") or zk),
                                now_ms=now_ms, telegram_text="")
                        except Exception:
                            log.exception("zone emission reconcile failed for %s", zk)
                    self._persist(tr, "A", tr.a, now_ms)
        for zk in list(self.zones):
            if zk not in seen:
                del self.zones[zk]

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
                connected: bool) -> list[dict]:
        """Evaluate every tracked zone of `symbol` on one price. Returns newly enqueued rows."""
        out: list[dict] = []
        if not connected or tick is None or tick.bid <= 0 or tick.ask <= 0:
            return out
        bars_m1 = closed_only(bars_by_tf.get("M1") or [], now_ms)
        bars_m5 = closed_only(bars_by_tf.get("M5") or [], now_ms)
        atr = self._atr14(bars_m1, now_ms)
        for zk, tr in list(self.zones.items()):
            if tr.symbol != str(symbol).upper() or tr.emitted or tr.cancel_kind:
                continue
            if tr.status in AB_OWNED_STATUSES:
                item = self._ab_owned_cancellation(tr, bars_m5, now_ms)
                if item is not None:
                    out.append(item)
                    continue
            if atr is None:
                continue
            item = self._step_a(tr, tick, atr, bars_m1, now_ms)
            if item is not None:
                out.append(item)
                continue
            item = self._step_b(tr, tick, atr, now_ms)
            if item is not None:
                out.append(item)
        return out

    # -- A/B-owned cancellation (the old system no longer evaluates these rows) -------------
    def _ab_owned_cancellation(self, tr: ZoneTracker, bars_m5: list[Bar], now_ms: int) -> dict | None:
        if tr.valid_until_ms is not None and now_ms > tr.valid_until_ms:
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
        if not tr.warned_sl and bid <= tr.sl_flipped():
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
        if bottom <= ask <= region_high:
            return self._emit(tr, MODEL_B_LABEL, MODEL_B_TEXT, tick, now_ms)
        if st.get("warned_return_E") != st["E"]:
            st["warned_return_E"] = st["E"]
            self._persist(tr, "B", st, now_ms)
            return self._warn_item(tr, f"RETURN-{self._price_id(e_val, tr)}B",
                                   self._return_text(tr, MODEL_B_LABEL, tick), now_ms)
        return None

    # -- emission / warnings -----------------------------------------------------------------
    def _live_delivery_enabled(self) -> bool:
        return bool(self.config.mode == "live" and self.config.live_enter_now_enabled)

    def _price_id(self, value: Decimal, tr: ZoneTracker) -> str:
        return fmt_price(value, tr.digits).replace(".", "_")

    def _emit(self, tr: ZoneTracker, model: str, label: str, tick: Tick, now_ms: int) -> dict | None:
        """One 🟢 HYR TANI per zone, whoever confirms first. The once-per-zone claim itself is
        taken by the dispatcher right before transport (no duplicate is ever possible)."""
        if tr.emitted:
            return None
        if self.db.get_zone_emission(tr.zone_key) is not None or tr.old_alerted:
            tr.emitted = True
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
        prefix = f"{AB_OUTBOX_PREFIX}{tr.zone_key}:{model}"
        attempts = self.db.count_outbox_with_prefix(prefix)
        outbox_id = prefix if attempts == 0 else f"{prefix}:a{attempts}"
        item = {
            "outbox_id": outbox_id,
            "dedup_key": f"{tr.zone_key}:AB:{model}:a{attempts}",
            "setup_id": tr.setup_id,
            "setup_version": tr.setup_version,
            "symbol": tr.symbol,
            "side": tr.side,
            "mode": "live" if self.config.mode == "live" else "paper",
            "state": state,
            "attempts": 0,
            "telegram_text": text,
            "valid_entry_low": zone_low,
            "valid_entry_high": zone_high,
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
            self._persist(tr, "A" if model == MODEL_A_LABEL else "B",
                          tr.a if model == MODEL_A_LABEL else tr.b, now_ms)
            log.info("lir zone model %s confirmed %s (%s)", model, tr.zone_key, label)
            return item
        return None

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
