"""Phase 3: Post-Signal Lifecycle Monitor (Manual MT5 Execution Boundary Preserved!).

Preserves capabilities of:
- TradeHealthManagerAgent (confirmation/agents/manager.py)
- First30MinAgent (confirmation/agents/first30.py)
- StopHuntAgent (confirmation/agents/hunter.py)
- AccountantAgent (confirmation/agents/accountant.py)
- Supervisor (confirmation/agents/supervisor.py)

CRITICAL boundary (manual MT5 execution):
A Telegram alert is NEVER proof that the user opened a trade!
Explicitly separates:
  - SIGNAL_SENT
  - PAPER_POSITION
  - USER_CONFIRMED_ENTRY
  - ACTUAL_CONFIRMED_EXIT
  - HYPOTHETICAL_OUTCOME (clearly labeled hypothetical; NEVER recorded as real fill/loss!)
  - ADVISORY_CANDIDATE (derived -SH / -RT setups; CANNOT auto-authorize real entry!)
"""
import json
from decimal import Decimal

from confirmation.agents import accountant, first30, hunter, manager, supervisor
from confirmation.contract import MIN, geo
from confirmation.orchestrator import View
from old import flip

from .db import ZFDatabase
from .decimal_utils import to_decimal
from .market_feed import Bar


class PostSignalMonitor:
    def __init__(self, db: ZFDatabase):
        self.db = db
        # Keep references to preserved agent modules for explicit auditability
        self.preserved_agents = {
            "manager": manager.SPEC.key,
            "first30": first30.SPEC.key,
            "hunter": hunter.SPEC.key,
            "accountant": accountant.SPEC.key,
            "supervisor": "supervisor",
        }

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
    ) -> dict:
        """Record a sent alert or paper signal. NEVER marks USER_CONFIRMED_ENTRY or real trade!"""
        status = "PAPER_POSITION" if mode == "paper" else "SIGNAL_SENT"
        rid = f"PS:{setup_id}:v{setup_version}"
        row = {
            "record_id": rid,
            "setup_id": setup_id,
            "setup_version": setup_version,
            "parent_setup_id": None,
            "symbol": symbol.upper(),
            "side": side.upper(),
            "status": status,
            "reference_alert_price": reference_alert_price,
            "actual_entry_price": None,
            "actual_entry_ts_ms": None,
            "actual_exit_price": None,
            "actual_exit_ts_ms": None,
            "hypothetical_outcome": None,
            "hypothetical_mae_r": None,
            "hypothetical_mfe_r": None,
            "sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "notes_json": json.dumps({
                "is_real_trade": False,
                "label": "PAPER_SIMULATION" if mode == "paper" else "ALERT_ONLY_NO_USER_FILL_CONFIRMED",
                "preserved_agents": list(self.preserved_agents.values()),
            }),
            "created_at_ms": now_ms,
            "updated_at_ms": now_ms,
        }
        self.db.upsert_post_signal(row)
        return row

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
                                actual_exit_price: str, actual_exit_ts_ms: int, now_ms: int) -> dict:
        """User explicitly acknowledges closing their manual MT5 position."""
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
        return row

    def evaluate_hypothetical_outcome(
        self,
        setup_id: str,
        setup_version: int,
        bars_m1: list[Bar],
        now_ms: int,
        *,
        digits: int = 2,
    ) -> dict:
        """Track what price did after alert reference price as strictly HYPOTHETICAL_OUTCOME.

        NEVER overwrites USER_CONFIRMED_ENTRY / ACTUAL_CONFIRMED_EXIT and NEVER counts as a real loss!
        """
        rid = f"PS:{setup_id}:v{setup_version}"
        row = self.db.get_post_signal(rid)
        if row is None:
            raise KeyError(f"Post-signal record not found: {rid}")
        if row["status"] in ("USER_CONFIRMED_ENTRY", "ACTUAL_CONFIRMED_EXIT"):
            return row  # Real user trade is tracked separately; never overwrite with hypothetical!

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
        return row

    def register_derived_candidate(
        self,
        *,
        parent_setup_id: str,
        suffix: str,  # "-SH" or "-RT"
        symbol: str,
        side: str,
        reason: str,
        now_ms: int,
    ) -> dict:
        """Derived -SH / -RT setups are strictly ADVISORY_CANDIDATE — they NEVER bypass the unified
        V6 strategy or auto-authorize real entry under an invalidated original thesis!
        """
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
