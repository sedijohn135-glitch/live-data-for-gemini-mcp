"""Phase 3 / 5B.4 / 5B.7: Post-Signal Lifecycle Monitor Executing Real Confirmation Agents.

ACTUALLY INVOKES the real original modules:
- TradeHealthManagerAgent (confirmation/agents/manager.py::run)
- First30MinAgent (confirmation/agents/first30.py::run)
- StopHuntAgent (confirmation/agents/hunter.py::run)
- AccountantAgent (confirmation/agents/accountant.py::day_key, month_key, pay)

Explicitly separates delivery/lifecycle states (NEVER records SIGNAL_SENT before ACK!):
  - CANDIDATE_ELIGIBLE
  - OUTBOX_PENDING
  - DISPATCH_REVALIDATING
  - DISPATCH_ABORTED
  - DISPATCH_ATTEMPTED
  - DELIVERY_ACKNOWLEDGED
  - DELIVERY_AMBIGUOUS
  - SUPPRESSED_PAPER
  - PAPER_SIMULATED_ENTRY
  - USER_CONFIRMED_ENTRY
  - ACTUAL_CONFIRMED_EXIT
  - HYPOTHETICAL_OUTCOME
  - ADVISORY_CANDIDATE (-SH / -RT; NEVER auto-authorizes real entry!)

Separate Accountant ledgers:
  - hypothetical (alerts/skipped/unconfirmed)
  - paper_simulated (paper-mode signals)
  - user_confirmed (real manual MT5 fills ONLY — feeds production risk-policy loss limits!)
  - unknown_unconfirmed (sent alerts where user fill was never confirmed)
"""
import json
from decimal import Decimal

from confirmation.agents import accountant, first30, hunter, manager, supervisor
from confirmation.contract import MIN, geo
from confirmation.orchestrator import call
from old import flip

from .db import ZFDatabase
from .decimal_utils import to_decimal
from .market_feed import Bar


def _bars_to_tuples(bars: list[Bar]) -> list[tuple]:
    return [(b.open_ms, float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume)) for b in bars]


def _make_conf_setup(row: dict, digits: int = 2) -> dict:
    side = str(row["side"]).upper()
    direction = "BUY" if side in ("LONG", "BUY") else "SELL"
    ref = float(row.get("actual_entry_price") or row.get("reference_alert_price") or 0.0)
    sl = float(row.get("sl") or 0.0)
    tps = [float(x) for x in (row.get("tp1"), row.get("tp2"), row.get("tp3")) if x is not None]
    notes = json.loads(row.get("notes_json") or "{}")
    zlo = float(notes.get("zone_low", min(ref, sl)))
    zhi = float(notes.get("zone_high", max(ref, sl)))
    return {
        "setupId": f"{row['setup_id']}:v{row['setup_version']}",
        "symbol": row["symbol"],
        "direction": direction,
        "digits": digits,
        "timestamp": int(row["created_at_ms"]),
        "source": "WATCH_V6_UNIFIED",
        "zoneLow": zlo,
        "zoneHigh": zhi,
        "entry": ref,
        "stopLoss": sl,
        "takeProfits": tps or [ref],
        "invalidation": float(notes.get("invalidation_level", sl)),
        "timeframe": "M5",
    }


class PostSignalMonitor:
    def __init__(self, db: ZFDatabase):
        self.db = db
        self.invocations: dict[str, int] = {
            "manager": 0,
            "first30": 0,
            "hunter": 0,
            "accountant": 0,
            "supervisor": 0,
        }
        # Four strictly segregated Accountant ledgers (manual MT5 execution boundary!)
        self.ledgers: dict[str, dict] = {
            "hypothetical": {"score": accountant.new_score(), "daily": {}, "monthly": {}, "ledger": {}},
            "paper_simulated": {"score": accountant.new_score(), "daily": {}, "monthly": {}, "ledger": {}},
            "user_confirmed": {"score": accountant.new_score(), "daily": {}, "monthly": {}, "ledger": {}},
            "unknown_unconfirmed": {"score": accountant.new_score(), "daily": {}, "monthly": {}, "ledger": {}},
        }

    def record_lifecycle_event(
        self,
        *,
        setup_id: str,
        setup_version: int,
        symbol: str,
        side: str,
        status: str,
        reference_alert_price: str | None,
        sl: str | None,
        tp1: str | None,
        tp2: str | None,
        tp3: str | None,
        now_ms: int,
        zone_low: str | None = None,
        zone_high: str | None = None,
        invalidation_level: str | None = None,
        note: str = "",
        is_real_trade: bool = False,
    ) -> dict:
        """Record an explicit delivery/lifecycle state.
        NEVER writes DELIVERY_ACKNOWLEDGED/SIGNAL_SENT until actual transport ACK!
        NEVER writes USER_CONFIRMED_ENTRY on alert send!
        """
        rid = f"PS:{setup_id}:v{setup_version}"
        existing = self.db.get_post_signal(rid)
        if existing and existing["status"] in ("USER_CONFIRMED_ENTRY", "ACTUAL_CONFIRMED_EXIT") and not is_real_trade:
            return existing  # never downgrade real manual fill state
        notes = json.loads(existing["notes_json"]) if existing else {}
        notes.update({
            "is_real_trade": is_real_trade,
            "label": note or status,
            "zone_low": zone_low or notes.get("zone_low"),
            "zone_high": zone_high or notes.get("zone_high"),
            "invalidation_level": invalidation_level or notes.get("invalidation_level"),
        })
        row = {
            "record_id": rid,
            "setup_id": setup_id,
            "setup_version": setup_version,
            "parent_setup_id": None,
            "symbol": symbol.upper(),
            "side": side.upper(),
            "status": status,
            "reference_alert_price": reference_alert_price,
            "actual_entry_price": existing["actual_entry_price"] if existing else None,
            "actual_entry_ts_ms": existing["actual_entry_ts_ms"] if existing else None,
            "actual_exit_price": existing["actual_exit_price"] if existing else None,
            "actual_exit_ts_ms": existing["actual_exit_ts_ms"] if existing else None,
            "hypothetical_outcome": existing["hypothetical_outcome"] if existing else None,
            "hypothetical_mae_r": existing["hypothetical_mae_r"] if existing else None,
            "hypothetical_mfe_r": existing["hypothetical_mfe_r"] if existing else None,
            "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
            "notes_json": json.dumps(notes),
            "created_at_ms": existing["created_at_ms"] if existing else now_ms,
            "updated_at_ms": now_ms,
        }
        self.db.upsert_post_signal(row)
        return row

    def record_signal_emitted(
        self,
        *,
        setup_id: str,
        setup_version: int,
        symbol: str,
        side: str,
        mode: str,
        reference_alert_price: str,
        sl: str,
        tp1: str,
        tp2: str | None,
        tp3: str | None,
        now_ms: int,
        zone_low: str | None = None,
        zone_high: str | None = None,
        invalidation_level: str | None = None,
        delivery_acked: bool = False,
    ) -> dict:
        """Backward-safe wrapper enforcing strict delivery semantics:
        - paper mode -> PAPER_SIMULATED_ENTRY (never SIGNAL_SENT / delivered!)
        - live mode with delivery_acked=False -> CANDIDATE_ELIGIBLE (never SIGNAL_SENT!)
        - live mode with delivery_acked=True -> DELIVERY_ACKNOWLEDGED (still NOT a user fill!)
        """
        if mode == "paper":
            st = "PAPER_SIMULATED_ENTRY"
            note = "PAPER_SIMULATION_SUPPRESSED_NO_TELEGRAM"
        elif delivery_acked:
            st = "DELIVERY_ACKNOWLEDGED"
            note = "ALERT_DELIVERED_ACK_NO_USER_FILL_CONFIRMED"
        else:
            st = "CANDIDATE_ELIGIBLE"
            note = "CANDIDATE_NOT_YET_DELIVERED"
        return self.record_lifecycle_event(
            setup_id=setup_id, setup_version=setup_version, symbol=symbol, side=side,
            status=st, reference_alert_price=reference_alert_price,
            sl=sl, tp1=tp1, tp2=tp2, tp3=tp3, now_ms=now_ms,
            zone_low=zone_low, zone_high=zone_high, invalidation_level=invalidation_level,
            note=note, is_real_trade=False,
        )

    def acknowledge_manual_entry(self, setup_id: str, setup_version: int,
                                 actual_entry_price: str, actual_entry_ts_ms: int, now_ms: int) -> dict:
        """User explicitly acknowledges a manual MT5 fill (actual entry price & timestamp)."""
        rid = f"PS:{setup_id}:v{setup_version}"
        row = self.db.get_post_signal(rid)
        if row is None:
            raise KeyError(f"Post-signal record not found: {rid}")
        notes = json.loads(row["notes_json"])
        notes["is_real_trade"] = True
        notes["label"] = "USER_CONFIRMED_MANUAL_MT5_FILL"
        row.update({
            "status": "USER_CONFIRMED_ENTRY",
            "actual_entry_price": str(to_decimal(actual_entry_price)),
            "actual_entry_ts_ms": actual_entry_ts_ms,
            "notes_json": json.dumps(notes),
            "updated_at_ms": now_ms,
        })
        self.db.upsert_post_signal(row)
        return row

    def acknowledge_manual_exit(self, setup_id: str, setup_version: int,
                                actual_exit_price: str, actual_exit_ts_ms: int, now_ms: int,
                                *, worked: bool | None = None) -> dict:
        """User explicitly acknowledges closing their manual MT5 position; updates user_confirmed ledger ONLY."""
        rid = f"PS:{setup_id}:v{setup_version}"
        row = self.db.get_post_signal(rid)
        if row is None:
            raise KeyError(f"Post-signal record not found: {rid}")
        if row["status"] != "USER_CONFIRMED_ENTRY":
            raise ValueError("Cannot record ACTUAL_CONFIRMED_EXIT without prior USER_CONFIRMED_ENTRY")
        notes = json.loads(row["notes_json"])
        notes["label"] = "USER_CONFIRMED_MANUAL_MT5_EXIT"
        row.update({
            "status": "ACTUAL_CONFIRMED_EXIT",
            "actual_exit_price": str(to_decimal(actual_exit_price)),
            "actual_exit_ts_ms": actual_exit_ts_ms,
            "notes_json": json.dumps(notes),
            "updated_at_ms": now_ms,
        })
        self.db.upsert_post_signal(row)
        if worked is not None:
            self.record_accountant_outcome(
                ledger_kind="user_confirmed",
                setup_id=setup_id, setup_version=setup_version,
                worked=worked, entered=True, now_ms=now_ms,
            )
        return row

    def run_trade_health_manager(
        self,
        setup_id: str,
        setup_version: int,
        *,
        bars_m1: list[Bar],
        bars_m5: list[Bar],
        bid: float | None,
        ask: float | None,
        now_ms: int,
        digits: int = 2,
    ) -> dict:
        """Actually invoke confirmation/agents/manager.py::run() on real subsequent bars."""
        row = self.db.get_post_signal(f"PS:{setup_id}:v{setup_version}")
        if row is None:
            raise KeyError(f"Post-signal record not found: {setup_id} v{setup_version}")
        st = _make_conf_setup(row, digits=digits)
        g = geo(st)
        entry_px = float(row.get("actual_entry_price") or row.get("reference_alert_price"))
        entry_t = int(row.get("actual_entry_ts_ms") or row["created_at_ms"])
        post_m5 = [b for b in bars_m5 if b.close_ms > entry_t]
        s = g.s
        if post_m5:
            best = max(float(b.high) for b in post_m5) if s > 0 else min(float(b.low) for b in post_m5)
        else:
            best = entry_px
        trade = {
            "entry": {"px": entry_px, "t": entry_t, "sl": float(row["sl"])},
            "stop": float(row["sl"]),
            "hit": 0,
            "best": best,
            "tps": st["takeProfits"],
        }
        ctx = {
            "setup": st, "geo": g, "trade": trade,
            "m1": [flip(b, g.s) for b in _bars_to_tuples(bars_m1)],
            "m5": _bars_to_tuples(bars_m5),  # manager.py mirrors m5 internally!
            "bid": bid, "ask": ask, "now": now_ms,
        }
        self.invocations["manager"] += 1
        rep = call(manager, ctx)
        rep["ledger_scope"] = "REAL_USER_TRADE" if row["status"] == "USER_CONFIRMED_ENTRY" else "HYPOTHETICAL_OR_PAPER"
        return rep

    def run_first30_guard(
        self,
        setup_id: str,
        setup_version: int,
        *,
        bars_m5: list[Bar],
        now_ms: int,
        digits: int = 2,
    ) -> dict:
        """Actually invoke confirmation/agents/first30.py::run() during the first 30m post-entry."""
        row = self.db.get_post_signal(f"PS:{setup_id}:v{setup_version}")
        if row is None:
            raise KeyError(f"Post-signal record not found: {setup_id} v{setup_version}")
        st = _make_conf_setup(row, digits=digits)
        g = geo(st)
        entry_px = float(row.get("actual_entry_price") or row.get("reference_alert_price"))
        entry_t = int(row.get("actual_entry_ts_ms") or row["created_at_ms"])
        if now_ms - entry_t > first30.AFTER_MS:
            return {"agent": first30.SPEC.name, "key": "first30", "status": "NOT_APPLICABLE",
                    "summary": "outside first 30-minute window", "falseConfirmation": False}
        trade = {"entry": {"px": entry_px, "t": entry_t}}
        ctx = {"setup": st, "geo": g, "trade": trade, "m5": [flip(b, g.s) for b in _bars_to_tuples(bars_m5)]}
        self.invocations["first30"] += 1
        rep = call(first30, ctx)
        rep["ledger_scope"] = "REAL_USER_TRADE" if row["status"] == "USER_CONFIRMED_ENTRY" else "HYPOTHETICAL_OR_PAPER"
        return rep

    def run_stop_hunt_hunter(
        self,
        *,
        parent_setup_id: str,
        symbol: str,
        side: str,
        zone_low: float,
        zone_high: float,
        entry: float,
        sl: float,
        tp1: float,
        bars_m1: list[Bar],
        bars_m5: list[Bar],
        hunt_from_ms: int,
        hunt_until_ms: int,
        now_ms: int,
        digits: int = 2,
    ) -> dict:
        """Actually invoke confirmation/agents/hunter.py::run().
        Any detected trap candidate is registered strictly as ADVISORY_CANDIDATE (NEVER auto-authorized!).
        """
        direction = "BUY" if side.upper() in ("LONG", "BUY") else "SELL"
        st = {
            "setupId": f"{parent_setup_id}-SH", "symbol": symbol.upper(), "direction": direction,
            "digits": digits, "timestamp": hunt_from_ms, "source": "WATCH_V6_UNIFIED",
            "zoneLow": zone_low, "zoneHigh": zone_high, "entry": entry, "stopLoss": sl,
            "takeProfits": [tp1], "invalidation": sl, "timeframe": "M5",
        }
        g = geo(st)
        ctx = {
            "setup": st, "geo": g,
            "m1": [flip(b, g.s) for b in _bars_to_tuples(bars_m1)],
            "m5": [flip(b, g.s) for b in _bars_to_tuples(bars_m5)],
            "hunt": {"from": hunt_from_ms, "until": hunt_until_ms},
            "now": now_ms,
        }
        self.invocations["hunter"] += 1
        rep = call(hunter, ctx)
        if rep.get("trapDetected"):
            cand = self.register_derived_candidate(
                parent_setup_id=parent_setup_id, suffix="-SH",
                symbol=symbol, side=side,
                reason=f"hunter.py trap reclaim detected: {rep.get('summary')}",
                now_ms=now_ms,
            )
            rep["advisory_candidate_record_id"] = cand["record_id"]
            rep["auto_authorize_allowed"] = False
        return rep

    def record_accountant_outcome(
        self,
        *,
        ledger_kind: str,
        setup_id: str,
        setup_version: int,
        worked: bool,
        entered: bool,
        now_ms: int,
        board: dict[str, str] | None = None,
    ) -> dict:
        """Actually invoke confirmation/agents/accountant.py::pay() inside the isolated ledger!
        NEVER mixes hypothetical/paper losses into `user_confirmed` (production loss limit source)!
        """
        if ledger_kind not in self.ledgers:
            raise ValueError(f"Unknown ledger_kind {ledger_kind!r}; expected one of {sorted(self.ledgers)}")
        box = self.ledgers[ledger_kind]
        rec = {
            "paid": False, "updated": now_ms, "enterSent": entered,
            "setup": {"timestamp": now_ms, "setupId": f"{setup_id}:v{setup_version}"},
            "board": board or {},
        }
        self.invocations["accountant"] += 1
        accountant.pay(box, rec, worked, now_ms)
        return {
            "ledger_kind": ledger_kind,
            "day": accountant.day_key(now_ms),
            "month": accountant.month_key(now_ms),
            "score": box["score"],
            "counts_toward_real_daily_loss_limit": (ledger_kind == "user_confirmed"),
        }

    def user_confirmed_daily_losses(self, now_ms: int) -> int:
        """Return ONLY actual user-confirmed losing manual trades for today (Tirana time)!
        Hypothetical/paper losses NEVER count here!
        """
        dk = accountant.day_key(now_ms)
        day_sc = self.ledgers["user_confirmed"]["daily"].get(dk)
        return int(day_sc["entered"][1]) if day_sc else 0

    def evaluate_hypothetical_outcome(
        self,
        setup_id: str,
        setup_version: int,
        bars_m1: list[Bar],
        now_ms: int,
        *,
        digits: int = 2,
    ) -> dict:
        """Track alert reference price strictly as HYPOTHETICAL_OUTCOME (never overwrites real user fills!)."""
        rid = f"PS:{setup_id}:v{setup_version}"
        row = self.db.get_post_signal(rid)
        if row is None:
            raise KeyError(f"Post-signal record not found: {rid}")
        if row["status"] in ("USER_CONFIRMED_ENTRY", "ACTUAL_CONFIRMED_EXIT"):
            return row

        ref = to_decimal(row["reference_alert_price"])
        sl = to_decimal(row["sl"])
        tp1 = to_decimal(row["tp1"])
        s = 1 if row["side"] == "LONG" else -1
        risk = abs(ref - sl)
        mae = Decimal("0")
        mfe = Decimal("0")
        outcome = "OPEN_HYPOTHETICAL"
        for b in bars_m1:
            if b.close_ms < row["created_at_ms"]:
                continue
            fav = (b.high - ref) if s > 0 else (ref - b.low)
            adv = (b.low - ref) if s > 0 else (ref - b.high)
            if risk > 0:
                mfe = max(mfe, fav / risk)
                mae = min(mae, adv / risk)
            hit_sl = (b.low <= sl) if s > 0 else (b.high >= sl)
            hit_tp1 = (b.high >= tp1) if s > 0 else (b.low <= tp1)
            if hit_sl:
                outcome = "HYPOTHETICAL_SL"
                break
            if hit_tp1:
                outcome = "HYPOTHETICAL_TP1"
                break

        notes = json.loads(row["notes_json"])
        notes["is_real_trade"] = False
        notes["label"] = "HYPOTHETICAL_OUTCOME_NOT_REAL_FILL"
        row.update({
            "status": "HYPOTHETICAL_OUTCOME",
            "hypothetical_outcome": outcome,
            "hypothetical_mae_r": str(mae.quantize(Decimal("0.01"))),
            "hypothetical_mfe_r": str(mfe.quantize(Decimal("0.01"))),
            "notes_json": json.dumps(notes),
            "updated_at_ms": now_ms,
        })
        self.db.upsert_post_signal(row)
        if outcome in ("HYPOTHETICAL_SL", "HYPOTHETICAL_TP1"):
            self.record_accountant_outcome(
                ledger_kind="hypothetical", setup_id=setup_id, setup_version=setup_version,
                worked=(outcome == "HYPOTHETICAL_TP1"), entered=False, now_ms=now_ms,
            )
        return row

    def register_derived_candidate(
        self,
        *,
        parent_setup_id: str,
        suffix: str,
        symbol: str,
        side: str,
        reason: str,
        now_ms: int,
    ) -> dict:
        """Derived -SH / -RT setups are strictly ADVISORY_CANDIDATE — NEVER auto-authorize real entry!"""
        if suffix not in ("-SH", "-RT"):
            raise ValueError(f"Derived candidate suffix must be '-SH' or '-RT', got {suffix!r}")
        cid = f"{parent_setup_id}{suffix}"
        rid = f"CAND:{cid}:{now_ms}"
        row = {
            "record_id": rid,
            "setup_id": cid,
            "setup_version": 1,
            "parent_setup_id": parent_setup_id,
            "symbol": symbol.upper(),
            "side": side.upper(),
            "status": "ADVISORY_CANDIDATE",
            "reference_alert_price": None,
            "actual_entry_price": None,
            "actual_entry_ts_ms": None,
            "actual_exit_price": None,
            "actual_exit_ts_ms": None,
            "hypothetical_outcome": None,
            "hypothetical_mae_r": None,
            "hypothetical_mfe_r": None,
            "sl": None, "tp1": None, "tp2": None, "tp3": None,
            "notes_json": json.dumps({
                "is_real_trade": False,
                "auto_authorize_allowed": False,
                "requires_fresh_unified_v6_contract": True,
                "reason": reason,
            }),
            "created_at_ms": now_ms,
            "updated_at_ms": now_ms,
        }
        self.db.upsert_post_signal(row)
        return row
