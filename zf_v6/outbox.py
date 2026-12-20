"""Phase 3: Transactional Telegram Outbox with Pre-Dispatch Revalidation.

Guarantees:
- Never marks a Telegram alert SENT before actual successful delivery ACK.
- Immediately before dispatch, revalidates the LATEST current executable Bid/Ask against
  `valid_entry_range`, invalidation, feed health, news/spread safety, and expiration.
- Prevents stale `ENTER NOW` delivery on OUTSIDE -> INSIDE -> OUTSIDE sequences!
- Handles ambiguous Telegram network exceptions without blindly retrying/duplicating alerts
  (transitions to `AMBIGUOUS_MANUAL_CHECK`).
- Keeps production delivery strictly disabled when `mode != 'live'` or `live_enter_now_enabled == False`.
"""
import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal

from .config import ZFConfig
from .db import ZFDatabase
from .decimal_utils import to_decimal
from .market_feed import Tick


class OutboxDispatcher:
    def __init__(self, db: ZFDatabase, config: ZFConfig):
        self.db = db
        self.config = config

    async def dispatch_pending(
        self,
        *,
        send_fn: Callable[[str], Awaitable[bool]],
        latest_tick_fn: Callable[[str], Tick | None],
        safety_ok_fn: Callable[[str, str, int], tuple[bool, str]],
        now_ms_fn: Callable[[], int],
    ) -> list[dict]:
        """Drain all PENDING outbox items immediately with pre-dispatch live revalidation.

        Returns list of dispatch result dicts for audit logging & tests.
        """
        results: list[dict] = []
        if self.config.mode != "live" or not self.config.live_enter_now_enabled:
            # Hard safety boundary: NEVER transmit real Telegram messages in paper mode
            for item in self.db.list_outbox(states=("PENDING",)):
                now = now_ms_fn()
                self.db.update_outbox_state(
                    item["outbox_id"], "SUPPRESSED_PAPER", now,
                    last_error="live delivery disabled (paper mode or ZF_V6_LIVE_ENTER_NOW=false)",
                )
                results.append({"outbox_id": item["outbox_id"], "state": "SUPPRESSED_PAPER", "sent": False})
            return results

        for item in self.db.list_outbox(states=("PENDING",)):
            now = now_ms_fn()
            oid = item["outbox_id"]
            sym = item["symbol"]
            side = item["side"]

            # 1. Pre-dispatch revalidation against LATEST current tick (catches OUTSIDE -> INSIDE -> OUTSIDE!)
            tick = latest_tick_fn(sym)
            if tick is None or tick.bid <= 0 or tick.ask <= 0:
                self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error="missing latest quote at dispatch")
                results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": "missing_tick"})
                continue

            if tick.timestamp_ms is not None and (now - tick.timestamp_ms) > self.config.max_tick_age_ms:
                self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error="stale latest quote at dispatch")
                results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": "stale_tick"})
                continue

            live_px = tick.ask if side == "LONG" else tick.bid
            v_lo = to_decimal(item["valid_entry_low"])
            v_hi = to_decimal(item["valid_entry_high"])
            if not (v_lo <= live_px <= v_hi):
                reason = f"STALE_OUT_OF_RANGE: live {live_px} left [{v_lo}, {v_hi}] before dispatch"
                self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": reason})
                continue

            ok_safety, safety_reason = safety_ok_fn(item["setup_id"], sym, item["setup_version"])
            if not ok_safety:
                self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=f"SAFETY_ABORT: {safety_reason}")
                results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": safety_reason})
                continue

            # 2. Mark IN_FLIGHT atomically BEFORE network call
            attempts = int(item["attempts"]) + 1
            self.db.update_outbox_state(oid, "IN_FLIGHT", now, attempts=attempts)

            # 3. Call Telegram delivery; handle ambiguous timeout/exception WITHOUT blind duplicate retry!
            try:
                acked = await send_fn(item["telegram_text"])
            except (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError) as exc:
                self.db.update_outbox_state(
                    oid, "AMBIGUOUS_MANUAL_CHECK", now_ms_fn(),
                    attempts=attempts,
                    last_error=f"ambiguous network failure (not retried to avoid duplicate ENTER NOW): {exc!r}",
                )
                results.append({"outbox_id": oid, "state": "AMBIGUOUS_MANUAL_CHECK", "sent": False, "reason": str(exc)})
                continue
            except Exception as exc:
                self.db.update_outbox_state(
                    oid, "FAILED_RETRYABLE", now_ms_fn(),
                    attempts=attempts, last_error=f"send error: {exc!r}",
                )
                results.append({"outbox_id": oid, "state": "FAILED_RETRYABLE", "sent": False, "reason": str(exc)})
                continue

            done_ms = now_ms_fn()
            if acked:
                self.db.update_outbox_state(oid, "SENT", done_ms, attempts=attempts, dispatch_ts_ms=done_ms)
                self.db.mark_signal_delivered(item["dedup_key"], done_ms)
                results.append({"outbox_id": oid, "state": "SENT", "sent": True, "dispatch_ts_ms": done_ms})
            else:
                self.db.update_outbox_state(
                    oid, "AMBIGUOUS_MANUAL_CHECK", done_ms, attempts=attempts,
                    last_error="Telegram returned False/non-ACK (verify manually before resending)",
                )
                results.append({"outbox_id": oid, "state": "AMBIGUOUS_MANUAL_CHECK", "sent": False, "reason": "non_ack"})
        return results
