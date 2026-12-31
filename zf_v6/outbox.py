"""Phase 3 / 5B.1 / 5B.2 / 5B.4: Transactional Outbox with Full Dispatch-Time Revalidation.

Guarantees:
- Never marks DELIVERY_ACKNOWLEDGED/SENT before actual successful transport ACK.
- Immediately before dispatch, revalidates against the LATEST safely received authoritative snapshot
  (catches OUTSIDE -> INSIDE -> OUTSIDE even within a single drained batch!).
- Supports full `revalidate_dispatch_fn` returning updated Telegram ticket using the LATEST approved
  executable quote (while keeping `first_eligible_quote` retained for audit!).
- Explicit states: OUTBOX_PENDING / PENDING, DISPATCH_REVALIDATING, DISPATCH_ABORTED,
  DISPATCH_ATTEMPTED / IN_FLIGHT, DELIVERY_ACKNOWLEDGED / SENT, DELIVERY_AMBIGUOUS, SUPPRESSED_PAPER.
- Does NOT permanently consume a retracement-capable setup when a tentative candidate is aborted!
- Handles ambiguous Telegram network exceptions WITHOUT blind duplicate retry.
"""
import asyncio
import logging
from collections.abc import Awaitable, Callable

from .config import ZFConfig
from .db import ZFDatabase
from .decimal_utils import to_decimal
from .emission_authority import (
    is_consolidated_config,
    validate_fresh_dispatch_audit,
    validate_persisted_emission_identity,
)
from .market_feed import Tick
from .registration_ack import is_registration_ack
from .lifecycle_notify import is_lifecycle_notification
from .mode_store import lir_active
from .zone_models import is_ab_item, is_ab_warning


def is_lir_zone_model_row(item: dict) -> bool:
    """/lir zone-model A/B row ("ABX:..." outbox ids, produced only by zf_v6/zone_models.py).

    These rows are emitted ONLY in /lir mode, carry no UnifiedAuthority provenance by design
    (they are the independent zone models, not the old gate chain), and their pre-send check
    is the point-3-only LIR branch of main._revalidate_dispatch. Their first-wins, once-per-
    zone gate is the zf_zone_emissions registry + the dispatcher's own SENT/AMBIGUOUS claim,
    so no provenance bundle is required for them. In /vjeter this predicate is always False
    and the dispatcher behaves exactly as before.
    """
    return bool(lir_active() and is_ab_item(item))


def _is_entry_ticket_text(text: object) -> bool:
    """Recognize entry layouts without trusting an informational outbox-id prefix.

    V13 has no zf_outbox producer, so unlike the legacy confirmation transport there is no
    V13 exemption here.  An entry-shaped REG:/NOTIF: row must go through entry proof checks.
    """
    lines = str(text or "").splitlines()
    first = lines[0].strip() if lines else ""
    return (first.startswith("🟢 REAL CONFIRMATION — ENTER NOW")
            or (first.startswith("MULTISNIPER07 v6.") and len(lines) > 1
                and lines[1].strip() == "REAL CONFIRMATION — ENTER NOW"))


def is_informational(item: dict) -> bool:
    """Only genuine non-entry REG:/NOTIF: rows use the informational dispatchers.

    Prefixes alone are not authority: an entry-shaped row remains in ``dispatch_pending`` and
    therefore requires the consolidated persisted/fresh proof instead of bypassing it.
    """
    return ((is_registration_ack(item) or is_lifecycle_notification(item))
            and not _is_entry_ticket_text(item.get("telegram_text")))


_log = logging.getLogger("zf_v6.outbox")

# Rows left in these claimed states after a crash/restart are NEVER re-sent automatically:
# IN_FLIGHT may already have been accepted by Telegram. They are only reported for manual check.
STUCK_DISPATCH_STATES = ("DISPATCH_REVALIDATING", "IN_FLIGHT")
STUCK_DISPATCH_THRESHOLD_MS = 5 * 60 * 1000


def _notify_abort(on_abort_fn: Callable[[dict, str, int], None], item: dict, reason: str, ts: int) -> None:
    """Best-effort abort notification: a failing callback must not re-enter the abort path."""
    try:
        on_abort_fn(item, reason, ts)
    except Exception:
        _log.exception("on_abort_fn failed for outbox row %s", item.get("outbox_id"))


def _notify_delivery(on_delivery_fn, item: dict, state: str, ts: int, audit: dict | None) -> None:
    """Best-effort delivery notification after a SENT/AMBIGUOUS/SUPPRESSED transition.

    The outbox state is already persisted before this runs. A failing callback must not stop the
    batch and must not move the row again.
    """
    if on_delivery_fn is None:
        return
    try:
        on_delivery_fn(item, state, ts, audit)
    except Exception:
        _log.exception("on_delivery_fn failed for outbox row %s (state %s)", item.get("outbox_id"), state)


def _mark_signal_delivered_best_effort(db: ZFDatabase, item: dict, ts: int) -> None:
    """zf_signals.delivered_at_ms is an audit field: the outbox row is already SENT when this runs.

    A failure here must not change the outbox state, must not re-send, and must not stop the batch.
    """
    try:
        db.mark_signal_delivered(item["dedup_key"], ts)
    except Exception:
        _log.exception("could not set zf_signals.delivered_at_ms for %s; outbox row stays SENT",
                       item.get("dedup_key"))


def _log_ambiguous(item: dict, route: str, reason: str) -> None:
    """One warning per transition into AMBIGUOUS_MANUAL_CHECK.

    Logs only the outbox id, the dispatch route and a short reason (exception class name or
    "non_ack"). Never the telegram_text, never the exception message (it may carry a URL/token).
    """
    _log.warning("outbox AMBIGUOUS_MANUAL_CHECK: outbox_id=%s route=%s reason=%s (not retried; verify manually)",
                 item.get("outbox_id"), route, reason)


def _send_ambiguous_reason(exc: BaseException) -> str:
    """Any exception raised by the transport may follow an accepted request: never retried."""
    return f"DELIVERY_AMBIGUOUS: send_fn raised {type(exc).__name__} (not retried to avoid duplicate delivery): {exc!r}"


def find_stuck_dispatch_rows(db: ZFDatabase, now_ms: int,
                             threshold_ms: int = STUCK_DISPATCH_THRESHOLD_MS) -> list[dict]:
    """Read-only audit of rows stuck in DISPATCH_REVALIDATING / IN_FLIGHT.

    Never changes state and never sends. Returns metadata only (no telegram_text).
    """
    rows = db.list_stuck_outbox(
        states=STUCK_DISPATCH_STATES, updated_before_ms=now_ms - threshold_ms,
    )
    return [
        {k: r[k] for k in ("outbox_id", "setup_id", "symbol", "state", "attempts", "updated_at_ms")}
        for r in rows
    ]


class OutboxDispatcher:
    def __init__(self, db: ZFDatabase, config: ZFConfig):
        self.db = db
        self.config = config

    def _abort_internal(self, item: dict, exc: BaseException, now_ms_fn: Callable[[], int],
                        on_abort_fn: Callable[[dict, str, int], None] | None, fallback_ts: int) -> str:
        """Failure after claim and before any Telegram call: DISPATCH_ABORTED, never sent, never retried.

        The state write is best-effort. If it fails too, the row stays in its claimed state and the
        startup audit reports it; nothing is re-sent automatically.
        """
        reason = f"DISPATCH_INTERNAL_ERROR: {type(exc).__name__}: {exc}"
        try:
            ts = now_ms_fn()
        except Exception:
            ts = fallback_ts
        try:
            self.db.update_outbox_state(item["outbox_id"], "DISPATCH_ABORTED", ts, last_error=reason)
        except Exception:
            _log.exception("could not persist DISPATCH_ABORTED for %s; row stays claimed (audit will report it)",
                           item.get("outbox_id"))
        if on_abort_fn is not None:
            _notify_abort(on_abort_fn, item, reason, ts)
        return reason

    async def dispatch_pending(
        self,
        *,
        send_fn: Callable[[str], Awaitable[bool]],
        latest_tick_fn: Callable[[str], Tick | None],
        safety_ok_fn: Callable[[str, str, int], tuple[bool, str]],
        now_ms_fn: Callable[[], int],
        revalidate_dispatch_fn: Callable[[dict, Tick, int], tuple[bool, str, str | None, dict]] | None = None,
        on_delivery_fn: Callable[[dict, str, int, dict | None], None] | None = None,
        on_abort_fn: Callable[[dict, str, int], None] | None = None,
    ) -> list[dict]:
        """Drain all PENDING/OUTBOX_PENDING outbox items with full dispatch-time revalidation."""
        results: list[dict] = []
        pending_items = self.db.list_outbox(states=("PENDING", "OUTBOX_PENDING"))
        # Registration acknowledgement ("REG:...") and lifecycle notification ("NOTIF:...") items
        # are informational and dispatched by dispatch_registration_acks /
        # dispatch_lifecycle_notifications only - they never enter the ENTER NOW paths below.
        pending_items = [i for i in pending_items if not is_informational(i)]
        consolidated = is_consolidated_config(self.config)
        if (self.config.mode != "live" or not self.config.live_enter_now_enabled
                or getattr(self.config, "operating_mode", "") == "UNIFIED_SHADOW"):
            # Unified ENTER NOW is never delivered in paper/shadow: truthful SUPPRESSED_PAPER
            # evidence is persisted instead (Task 21: UNIFIED_SHADOW/paper never sends ENTER NOW).
            for item in pending_items:
                now = now_ms_fn()
                self.db.update_outbox_state(
                    item["outbox_id"], "SUPPRESSED_PAPER", now,
                    last_error="live delivery disabled (paper/shadow mode or ZF_V6_LIVE_ENTER_NOW=false)",
                )
                _notify_delivery(on_delivery_fn, item, "SUPPRESSED_PAPER", now, None)
                results.append({"outbox_id": item["outbox_id"], "state": "SUPPRESSED_PAPER", "sent": False})
            return results

        if consolidated and getattr(self.config, "operating_mode", "") != "UNIFIED_LIVE":
            # Direct ZFConfig construction bypasses load_config normalization.  Consolidated
            # live delivery is valid only in the explicit UNIFIED_LIVE operating mode.
            for item in pending_items:
                now = now_ms_fn()
                reason = "CONSOLIDATED_LIVE_CONFIG=FAIL: OPERATING_MODE must be UNIFIED_LIVE"
                self.db.update_outbox_state(item["outbox_id"], "FAILED_EXPIRED", now, last_error=reason)
                if on_abort_fn is not None:
                    _notify_abort(on_abort_fn, item, reason, now)
                results.append({"outbox_id": item["outbox_id"], "state": "FAILED_EXPIRED", "sent": False, "reason": reason})
            return results

        for item in pending_items:
            now = now_ms_fn()
            oid = item["outbox_id"]
            if not self.db.claim_outbox(oid, now, "DISPATCH_REVALIDATING"):
                # Another worker claimed this row after the list was read: do nothing with it.
                continue
            try:
                sym = item["symbol"]
                side = item["side"]

                if consolidated and not is_lir_zone_model_row(item):
                    # A pending row without its own persisted UnifiedAuthority proof is not
                    # dispatchable, including rows left by an older version or a compatibility writer.
                    authorization = self.db.get_emission_authorization(item["dedup_key"])
                    signal = self.db.get_signal(item["dedup_key"])
                    proof_ok, proof_reason = validate_persisted_emission_identity(
                        authorization, item, signal,
                    )
                    if item.get("mode") != "live":
                        proof_ok, proof_reason = False, "consolidated outbox row is not live"
                    if not proof_ok:
                        reason = f"CONSOLIDATED_PROVENANCE=FAIL: {proof_reason}"
                        self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                        if on_abort_fn is not None:
                            _notify_abort(on_abort_fn, item, reason, now)
                        results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": reason})
                        continue
                    if revalidate_dispatch_fn is None:
                        reason = "CONSOLIDATED_REVALIDATION=FAIL: fresh UnifiedAuthority revalidation is required"
                        self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                        if on_abort_fn is not None:
                            _notify_abort(on_abort_fn, item, reason, now)
                        results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": reason})
                        continue
                elif consolidated and revalidate_dispatch_fn is None:
                    # /lir zone-model rows still require the point-3 pre-send revalidation.
                    reason = "LIR_REVALIDATION=FAIL: dispatch revalidation is required"
                    self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                    if on_abort_fn is not None:
                        _notify_abort(on_abort_fn, item, reason, now)
                    results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "sent": False, "reason": reason})
                    continue

                # (DISPATCH_REVALIDATING was already set atomically by claim_outbox above.)

                # 1. Basic quote existence, validity & freshness check against LATEST received tick
                tick = latest_tick_fn(sym)
                if tick is None or tick.bid <= 0 or tick.ask <= 0:
                    reason = "missing or invalid latest quote at dispatch"
                    self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                    if on_abort_fn is not None:
                        _notify_abort(on_abort_fn, item, reason, now)
                    results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": reason})
                    continue

                if tick.quote_validity in ("MISSING_SIDE", "INVALID_PRICE", "CROSSED_QUOTE", "STALE_OPPOSITE_SIDE"):
                    reason = f"QUOTE_INVALID_AT_DISPATCH:{tick.quote_validity}"
                    self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                    if on_abort_fn is not None:
                        _notify_abort(on_abort_fn, item, reason, now)
                    results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": reason})
                    continue

                # Freshness on the truthful clock: broker timestamp when supplied, otherwise the
                # local receive time (effective_ts_ms — never relabelled as broker time). Missing
                # broker-timestamp metadata alone must NOT skip the genuine-staleness check.
                if (now - tick.effective_ts_ms) > self.config.max_tick_age_ms:
                    reason = "stale latest quote at dispatch"
                    self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                    if on_abort_fn is not None:
                        _notify_abort(on_abort_fn, item, reason, now)
                    results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": reason})
                    continue

                live_px = tick.ask if side == "LONG" else tick.bid
                # /lir A/B informational rows (⌛ expired, ❌ invalidated, ↩️ return-to-zone, ⚠️ SL)
                # carry no entry price: they must be delivered wherever price is, so the entry
                # band check applies only to entry tickets.
                if not (is_lir_zone_model_row(item) and is_ab_warning(item)):
                    v_lo = to_decimal(item["valid_entry_low"])
                    v_hi = to_decimal(item["valid_entry_high"])
                    if not (v_lo <= live_px <= v_hi):
                        reason = f"STALE_OUT_OF_RANGE: live {live_px} left [{v_lo}, {v_hi}] before dispatch"
                        self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                        if on_abort_fn is not None:
                            _notify_abort(on_abort_fn, item, reason, now)
                        results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": reason})
                        continue

                ok_safety, safety_reason = safety_ok_fn(item["setup_id"], sym, item["setup_version"])
                if not ok_safety:
                    reason = f"SAFETY_ABORT: {safety_reason}"
                    self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                    if on_abort_fn is not None:
                        _notify_abort(on_abort_fn, item, reason, now)
                    results.append({"outbox_id": oid, "state": "FAILED_EXPIRED", "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": safety_reason})
                    continue

                # 2. Full authoritative snapshot revalidation (Phase 5B.2):
                # Re-checks spread, news, newly closed M5/M15 invalidation, window, RR, agents, QC, FinalInspector!
                # Updates Telegram ticket text to LATEST approved executable quote!
                text_to_send = item["telegram_text"]
                dispatch_audit: dict | None = None
                if revalidate_dispatch_fn is not None:
                    ok_reval, reval_reason, fresh_text, dispatch_audit = revalidate_dispatch_fn(item, tick, now)
                    if consolidated and not is_lir_zone_model_row(item):
                        fresh_ok, fresh_reason = validate_fresh_dispatch_audit(
                            dispatch_audit, setup_id=item["setup_id"], setup_version=item["setup_version"],
                            dedup_key=item["dedup_key"], symbol=sym, quote_symbol=tick.symbol,
                            side=item["side"], mode=item["mode"],
                            telegram_text=fresh_text, now_ms=now, quote_ts_ms=tick.effective_ts_ms,
                            confirmation_ts_ms=item["confirmation_ts_ms"],
                            event_id=tick.event_id or f"EV:{sym}:{now}", bid=tick.bid, ask=tick.ask,
                        )
                        if not fresh_ok:
                            ok_reval = False
                            reval_reason = f"CONSOLIDATED_FRESH_PROVENANCE=FAIL: {fresh_reason}"
                    if not ok_reval:
                        reason = f"DISPATCH_REVALIDATION_ABORT: {reval_reason}"
                        self.db.update_outbox_state(oid, "FAILED_EXPIRED", now, last_error=reason)
                        if on_abort_fn is not None:
                            _notify_abort(on_abort_fn, item, reason, now)
                        results.append({
                            "outbox_id": oid, "state": "FAILED_EXPIRED",
                            "dispatch_state": "DISPATCH_ABORTED", "sent": False,
                            "reason": reval_reason, "dispatch_audit": dispatch_audit,
                        })
                        continue
                    if fresh_text:
                        text_to_send = fresh_text

                # 3. Mark IN_FLIGHT atomically BEFORE network call (DISPATCH_ATTEMPTED)
                attempts = int(item["attempts"]) + 1
                self.db.update_outbox_state(oid, "IN_FLIGHT", now, attempts=attempts)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Failure BEFORE any Telegram call: the row is never sent and never retried.
                reason = self._abort_internal(item, exc, now_ms_fn, on_abort_fn, now)
                results.append({"outbox_id": oid, "state": "DISPATCH_ABORTED",
                                "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": reason})
                continue
            # 4. Call Telegram transport; NO blind duplicate retry on ambiguous timeout/exception!
            try:
                acked = await send_fn(text_to_send)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Every transport exception is ambiguous: the request may already be accepted.
                done_ms = now_ms_fn()
                self.db.update_outbox_state(
                    oid, "AMBIGUOUS_MANUAL_CHECK", done_ms,
                    attempts=attempts, last_error=_send_ambiguous_reason(exc),
                )
                _log_ambiguous(item, "dispatch_pending", type(exc).__name__)
                _notify_delivery(on_delivery_fn, item, "DELIVERY_AMBIGUOUS", done_ms, dispatch_audit)
                results.append({"outbox_id": oid, "state": "AMBIGUOUS_MANUAL_CHECK", "dispatch_state": "DELIVERY_AMBIGUOUS", "sent": False, "reason": str(exc)})
                continue

            done_ms = now_ms_fn()
            if acked:
                self.db.update_outbox_state(oid, "SENT", done_ms, attempts=attempts, dispatch_ts_ms=done_ms)
                _mark_signal_delivered_best_effort(self.db, item, done_ms)
                _notify_delivery(on_delivery_fn, item, "DELIVERY_ACKNOWLEDGED", done_ms, dispatch_audit)
                results.append({
                    "outbox_id": oid, "state": "SENT", "dispatch_state": "DELIVERY_ACKNOWLEDGED",
                    "sent": True, "dispatch_ts_ms": done_ms,
                    "dispatch_quote": str(live_px), "dispatch_audit": dispatch_audit,
                })
            else:
                self.db.update_outbox_state(
                    oid, "AMBIGUOUS_MANUAL_CHECK", done_ms, attempts=attempts,
                    last_error="DELIVERY_AMBIGUOUS: Telegram returned False/non-ACK (verify manually before resending)",
                )
                _log_ambiguous(item, "dispatch_pending", "non_ack")
                _notify_delivery(on_delivery_fn, item, "DELIVERY_AMBIGUOUS", done_ms, dispatch_audit)
                results.append({"outbox_id": oid, "state": "AMBIGUOUS_MANUAL_CHECK", "dispatch_state": "DELIVERY_AMBIGUOUS", "sent": False, "reason": "non_ack"})
        return results

    async def _dispatch_informational(
        self,
        *,
        predicate: Callable[[dict], bool],
        send_fn: Callable[[str], Awaitable[bool]],
        now_ms_fn: Callable[[], int],
    ) -> list[dict]:
        """Drain PENDING informational items matching ``predicate``.

        Informational messages ("SETUP REGISTERED — WATCHING" registration acknowledgements
        and "UNIFIED v6.1 — ..." lifecycle notifications): no ENTER NOW revalidation, no
        candidate entry, no entry/dispatch evidence, and no paper/live suppression - they
        never authorize entry, so their delivery is independent of mode/live_enter_now.

        State path: PENDING -> DISPATCH_REVALIDATING (atomic claim) -> IN_FLIGHT (written
        immediately before the network call) -> SENT on ACK. A failure before the network call
        is DISPATCH_ABORTED (never sent, never retried). A transport failure is
        AMBIGUOUS_MANUAL_CHECK (never retried). The network section is unchanged.
        """
        results: list[dict] = []
        for item in self.db.list_outbox(states=("PENDING", "OUTBOX_PENDING")):
            if not predicate(item):
                continue
            oid = item["outbox_id"]
            now = now_ms_fn()
            if not self.db.claim_outbox(oid, now, "DISPATCH_REVALIDATING"):
                # Already claimed or no longer dispatchable: never sent by this call.
                continue
            try:
                attempts = int(item["attempts"]) + 1
                self.db.update_outbox_state(oid, "IN_FLIGHT", now, attempts=attempts)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Failure BEFORE any Telegram call: the row is never sent and never retried.
                reason = self._abort_internal(item, exc, now_ms_fn, None, now)
                results.append({"outbox_id": oid, "state": "DISPATCH_ABORTED",
                                "dispatch_state": "DISPATCH_ABORTED", "sent": False, "reason": reason})
                continue
            try:
                acked = await send_fn(item["telegram_text"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Every transport exception is ambiguous: the request may already be accepted.
                done_ms = now_ms_fn()
                self.db.update_outbox_state(
                    oid, "AMBIGUOUS_MANUAL_CHECK", done_ms, attempts=attempts,
                    last_error=_send_ambiguous_reason(exc),
                )
                _log_ambiguous(item, "informational", type(exc).__name__)
                results.append({"outbox_id": oid, "state": "AMBIGUOUS_MANUAL_CHECK",
                                "dispatch_state": "DELIVERY_AMBIGUOUS", "sent": False, "reason": str(exc)})
                continue
            done_ms = now_ms_fn()
            if acked:
                self.db.update_outbox_state(oid, "SENT", done_ms, attempts=attempts, dispatch_ts_ms=done_ms)
                results.append({"outbox_id": oid, "state": "SENT", "dispatch_state": "DELIVERY_ACKNOWLEDGED",
                                "sent": True, "dispatch_ts_ms": done_ms})
            else:
                self.db.update_outbox_state(
                    oid, "AMBIGUOUS_MANUAL_CHECK", done_ms, attempts=attempts,
                    last_error="DELIVERY_AMBIGUOUS: Telegram returned False/non-ACK (verify manually before resending)",
                )
                _log_ambiguous(item, "informational", "non_ack")
                results.append({"outbox_id": oid, "state": "AMBIGUOUS_MANUAL_CHECK",
                                "dispatch_state": "DELIVERY_AMBIGUOUS", "sent": False, "reason": "non_ack"})
        return results

    async def dispatch_registration_acks(
        self,
        *,
        send_fn: Callable[[str], Awaitable[bool]],
        now_ms_fn: Callable[[], int],
    ) -> list[dict]:
        """Drain PENDING registration acknowledgement items (outbox_id "REG:...") only."""
        return await self._dispatch_informational(
            predicate=lambda item: is_registration_ack(item) and is_informational(item),
            send_fn=send_fn, now_ms_fn=now_ms_fn,
        )

    async def dispatch_lifecycle_notifications(
        self,
        *,
        send_fn: Callable[[str], Awaitable[bool]],
        now_ms_fn: Callable[[], int],
    ) -> list[dict]:
        """Drain PENDING Unified lifecycle notification items (outbox_id "NOTIF:...") only."""
        return await self._dispatch_informational(
            predicate=lambda item: is_lifecycle_notification(item) and is_informational(item),
            send_fn=send_fn, now_ms_fn=now_ms_fn,
        )
