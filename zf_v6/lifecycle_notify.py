"""Unified-owned non-entry lifecycle notifications (Task 21).

Unified v6.1 becomes the sole user-facing Telegram authority for the complete lifecycle of
every structured Gemini v6.1 contract:

1. SETUP REGISTERED — WATCHING            (registration_ack.py, PR51)
2. ZONE TOUCHED — WAIT FOR CONFIRMATION   (this module)
3. TECHNICALLY CONFIRMED — WAIT FOR VALID ENTRY (this module)
4. REAL CONFIRMATION — ENTER NOW          (existing Unified ticket + outbox, authority label added)
5. MISSED ENTRY — DO NOT CHASE            (this module)
6. SETUP INVALIDATED / EXPIRED — DO NOT ENTER (this module)
7. NEEDS NEW ANALYSIS — DO NOT ENTER      (this module)

All non-entry notifications are informational: they never set setup_valid /
confirmation_complete / execution_valid, never create entry or dispatch evidence, never
modify the registered zone and never authorize ENTER NOW. They are enqueued through the
EXISTING transactional outbox (deterministic ``NOTIF:<kind>:<setup_id>:v<version>`` ids,
INSERT OR IGNORE -> exactly one logical event per setup_id + setup_version + transition
identity) plus a durable ``zf_events`` record. Dispatch reuses the PR51 informational
delivery state machine (IN_FLIGHT -> SENT on Telegram ACK, AMBIGUOUS_MANUAL_CHECK on
exception/non-ACK, no blind retry). No replay of old current states during service startup:
only genuinely observed transitions or newly registered contracts may generate messages.
"""

from __future__ import annotations

from typing import Any

NOTIF_OUTBOX_PREFIX = "NOTIF:"

KIND_ZONE_TOUCHED = "ZONE_TOUCHED"
KIND_TECHNICALLY_CONFIRMED = "TECHNICALLY_CONFIRMED"
KIND_MISSED_ENTRY = "MISSED_ENTRY"
KIND_INVALIDATED = "INVALIDATED"
KIND_EXPIRED = "EXPIRED"
KIND_NEEDS_REANALYSIS = "NEEDS_REANALYSIS"


def notif_outbox_id(kind: str, setup_id: str, setup_version: int, event_identity: str | int | None = None) -> str:
    """Deterministic outbox id (outbox PRIMARY KEY -> idempotent enqueue).

    ``event_identity`` is the stable persisted transition identity where one exists
    (technical_confirmation_ts_ms for TECHNICALLY_CONFIRMED); otherwise the id is stable
    per setup_id + setup_version ("emit once").
    """
    base = f"{NOTIF_OUTBOX_PREFIX}{kind}:{setup_id}:v{setup_version}"
    return f"{base}:{event_identity}" if event_identity is not None else base


def notif_dedup_key(kind: str, setup_id: str, setup_version: int, event_identity: str | int | None = None) -> str:
    base = f"{setup_id}:v{setup_version}:NOTIF:{kind}"
    return f"{base}:{event_identity}" if event_identity is not None else base


def is_lifecycle_notification(item: dict[str, Any]) -> bool:
    return str(item.get("outbox_id", "")).startswith(NOTIF_OUTBOX_PREFIX)


def _zone_line(contract: dict[str, Any]) -> str:
    lv = contract["original_levels"]
    return f"{lv['real_zone_low']}–{lv['real_zone_high']}"


def build_zone_touched_text(contract: dict[str, Any]) -> str:
    ident = contract["identity"]
    return "\n".join([
        "UNIFIED v6.1 — ZONE TOUCHED",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        f"Symbol / side: {ident['symbol']} / {ident['side']}",
        f"Registered zone: {_zone_line(contract)}",
        "Status: WAIT FOR CONFIRMATION",
        "No entry is authorized yet.",
    ])


def build_technically_confirmed_text(contract: dict[str, Any], blocker: str | None = None) -> str:
    ident = contract["identity"]
    lines = [
        "UNIFIED v6.1 — TECHNICALLY CONFIRMED",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        "Status: WAIT FOR VALID ENTRY",
        "Technical confirmation is complete, but the entry is not currently executable.",
    ]
    if blocker:
        lines.append(f"Entry blocker: {blocker}")
    lines.append("Do not enter yet.")
    return "\n".join(lines)


def build_missed_entry_text(contract: dict[str, Any], reason: str | None = None) -> str:
    ident = contract["identity"]
    lines = [
        "UNIFIED v6.1 — MISSED ENTRY",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        "DO NOT CHASE.",
    ]
    if reason:
        lines.append(reason)
    return "\n".join(lines)


def build_invalidated_text(contract: dict[str, Any], reason: str | None = None) -> str:
    ident = contract["identity"]
    return "\n".join([
        "UNIFIED v6.1 — SETUP INVALIDATED",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        f"Reason: {reason or 'invalidated'}",
        "DO NOT ENTER.",
    ])


def build_expired_text(contract: dict[str, Any]) -> str:
    ident = contract["identity"]
    return "\n".join([
        "UNIFIED v6.1 — EXPIRED",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        "DO NOT ENTER.",
    ])


def build_needs_reanalysis_text(contract: dict[str, Any], reason: str | None = None) -> str:
    ident = contract["identity"]
    return "\n".join([
        "UNIFIED v6.1 — NEEDS NEW ANALYSIS",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        f"Symbol / side: {ident['symbol']} / {ident['side']}",
        "Status: NEEDS_REANALYSIS — DO NOT ENTER.",
        f"Reason: {reason or 'request Gemini reanalysis'}",
        "This setup version is no longer monitored.",
        "Request a fresh Gemini analysis. No entry is authorized.",
    ])
def build_lir_notification_text(contract: dict[str, Any], kind: str, *,
                                reason: str | None = None, blocker: str | None = None) -> str:
    """/lir: simple Albanian with emoji, one message per event. Same informational rules:
    no entry is ever authorized by these messages."""
    ident = contract["identity"]
    head = f"ID: {ident['setup_id']} · v{ident['setup_version']}"
    word = "BLEJ" if ident["side"] == "LONG" else "SHIT"
    if kind == KIND_ZONE_TOUCHED:
        return "\n".join([
            f"🎯 Zona u prek — {word} {ident['symbol']}",
            f"Zona: {_zone_line(contract)}",
            "Prit konfirmimin. Hyrja ende e lejuar? JO.",
            head,
        ])
    if kind == KIND_TECHNICALLY_CONFIRMED:
        lines = [
            f"⏳ Po prit hyrjen e vlefshme — ✅ konfirmimi teknik plotësoi",
            f"{word} {ident['symbol']} · Zona: {_zone_line(contract)}",
        ]
        if blocker:
            lines.append(f"Arsyeja e pritjes: {blocker}")
        lines.append("Hyrja ende e lejuar? JO. Mos hyr nën zonë.")
        lines.append(head)
        return "\n".join(lines)
    if kind == KIND_MISSED_ENTRY:
        return "\n".join([
            f"🚫 Hyrja u humb — {word} {ident['symbol']}",
            f"Zona: {_zone_line(contract)} · Mos e ndjek çmimin jashtë zonës.",
            head,
        ])
    if kind == KIND_INVALIDATED:
        return "\n".join([
            f"❌ Zona u anulua — {word} {ident['symbol']}",
            f"Zona: {_zone_line(contract)}" + (f" · {reason}" if reason else ""),
            "Mos hyr. Zona u hoq nga ndjekja.",
            head,
        ])
    if kind == KIND_EXPIRED:
        return "\n".join([
            f"⌛ Zona skadoi — {word} {ident['symbol']}",
            f"Zona: {_zone_line(contract)} · u hoq nga ndjekja.",
            head,
        ])
    if kind == KIND_NEEDS_REANALYSIS:
        return "\n".join([
            f"🔄 Analiza e re kërkohet — {word} {ident['symbol']}",
            f"Zona: {_zone_line(contract)}" + (f" · {reason}" if reason else ""),
            "Modelet A/B vazhdojnë të ndjekin zonën derisa analiza e re vjen.",
            head,
        ])
    raise ValueError(f"unknown lifecycle notification kind: {kind!r}")


def build_notification_text(contract: dict[str, Any], kind: str, *,
                            reason: str | None = None, blocker: str | None = None) -> str:
    """/vjeter: the exact texts from before. /lir: the simple Albanian emoji set."""
    try:
        from .mode_store import lir_active
        if lir_active():
            return build_lir_notification_text(contract, kind, reason=reason, blocker=blocker)
    except Exception:
        pass
    if kind == KIND_ZONE_TOUCHED:
        return build_zone_touched_text(contract)
    if kind == KIND_TECHNICALLY_CONFIRMED:
        return build_technically_confirmed_text(contract, blocker)
    if kind == KIND_MISSED_ENTRY:
        return build_missed_entry_text(contract, reason)
    if kind == KIND_INVALIDATED:
        return build_invalidated_text(contract, reason)
    if kind == KIND_EXPIRED:
        return build_expired_text(contract)
    if kind == KIND_NEEDS_REANALYSIS:
        return build_needs_reanalysis_text(contract, reason)
    raise ValueError(f"unknown lifecycle notification kind: {kind!r}")


def select_lifecycle_notification(*,
                                  enter_now: bool,
                                  eng_status: str,
                                  prev_engine_status: str | None,
                                  confirmation_complete: bool,
                                  tech_conf_now_set: bool,
                                  zone_touched_now: bool,
                                  prev_zone_obs: bool | None,
                                  new_contract: bool) -> str | None:
    """Per-evaluation transition selection with the required coalescing priority:

        ENTER NOW > MISSED ENTRY > INVALIDATED / EXPIRED > NEEDS NEW ANALYSIS
        > TECHNICALLY CONFIRMED — WAIT FOR VALID ENTRY > ZONE TOUCHED — WAIT FOR CONFIRMATION

    Returns at most ONE notification kind for this evaluation. ENTER NOW is never a
    notification of this module (the existing ticket + outbox item is the ENTER NOW event;
    in UNIFIED_SHADOW/paper it is persisted as suppressed evidence and is NOT replaced by a
    legacy ENTER NOW), and when several transitions become true in the same evaluation only
    the most advanced relevant notification is emitted.

    TECHNICALLY CONFIRMED fires on a genuine transition INTO CONFIRMED_AWAITING_ENTRY while
    the stable persisted confirmation identity (technical_confirmation_ts_ms) is set - the
    outbox id carries that identity, so later re-entries (re-arm, reanalysis resolution) of
    the SAME confirmation never produce a duplicate.
    """
    if enter_now:
        return None
    if eng_status == "MISSED_ENTRY" and prev_engine_status != "MISSED_ENTRY":
        return KIND_MISSED_ENTRY
    if eng_status in ("INVALIDATED", "POST_CONFIRM_INVALIDATED") and \
            prev_engine_status not in ("INVALIDATED", "POST_CONFIRM_INVALIDATED"):
        return KIND_INVALIDATED
    if eng_status == "EXPIRED" and prev_engine_status != "EXPIRED":
        return KIND_EXPIRED
    if (eng_status == "NEEDS_REANALYSIS"
            and prev_engine_status not in (None, "NEEDS_REANALYSIS")):
        return KIND_NEEDS_REANALYSIS
    if (eng_status == "CONFIRMED_AWAITING_ENTRY" and prev_engine_status != "CONFIRMED_AWAITING_ENTRY"
            and tech_conf_now_set):
        return KIND_TECHNICALLY_CONFIRMED
    if (zone_touched_now and not confirmation_complete and eng_status == "WATCHING"
            and (prev_zone_obs is False or (prev_zone_obs is None and new_contract))):
        return KIND_ZONE_TOUCHED
    return None


def maybe_enqueue_lifecycle_notification(db, contract: dict[str, Any], kind: str, now_ms: int, *,
                                         reason: str | None = None,
                                         blocker: str | None = None,
                                         event_identity: str | int | None = None,
                                         confirmation_ts_ms: int | None = None,
                                         mode: str = "paper") -> bool:
    """Durable, idempotent enqueue of one informational lifecycle notification.

    Returns True only when a NEW logical event was enqueued (the outbox PRIMARY KEY is
    the deduplication gate). Never touches setup_valid / confirmation_complete /
    execution_valid, never creates entry/dispatch evidence and never modifies the zone.
    """
    ident = contract["identity"]
    lv = contract["original_levels"]
    setup_id = ident["setup_id"]
    setup_version = ident["setup_version"]
    if kind == KIND_TECHNICALLY_CONFIRMED:
        try:
            # /lir: the ⏳ waiting message changes with the blocker but is sent at most once
            # per 15 minutes per zone (the /vjeter behavior is unchanged).
            from .lir import wait_update_minutes
            from .mode_store import lir_active
            if lir_active():
                prefix = f"NOTIF:{kind}:{setup_id}:v{setup_version}:"
                last = db.last_outbox_created_at(prefix)
                if last is not None and now_ms - last < wait_update_minutes() * 60 * 1000:
                    return False
        except Exception:
            pass
    item = {
        "outbox_id": notif_outbox_id(kind, setup_id, setup_version, event_identity),
        "dedup_key": notif_dedup_key(kind, setup_id, setup_version, event_identity),
        "setup_id": setup_id,
        "setup_version": setup_version,
        "symbol": ident["symbol"],
        "side": ident["side"],
        "mode": "live" if mode == "live" else "paper",
        "state": "PENDING",
        "attempts": 0,
        "telegram_text": build_notification_text(contract, kind, reason=reason, blocker=blocker),
        "valid_entry_low": str(lv["real_zone_low"]),
        "valid_entry_high": str(lv["real_zone_high"]),
        # No candidate entry price exists (informational message only - never entry evidence).
        "candidate_exec_price": "",
        "quote_side": "ASK" if ident["side"] == "LONG" else "BID",
        "confirmation_ts_ms": int(confirmation_ts_ms or 0),
        "first_eligible_event_ts_ms": 0,
        "dispatch_ts_ms": None,
        "last_error": None,
        "created_at_ms": now_ms,
        "updated_at_ms": now_ms,
    }
    newly = db.enqueue_outbox(item)
    if newly:
        db.record_event(
            f"{setup_id}:v{setup_version}:NOTIF:{kind}" + (f":{event_identity}" if event_identity is not None else ""),
            setup_id, setup_version, f"NOTIFICATION_{kind}", now_ms,
            {"reason": reason, "blocker": blocker}, now_ms,
        )
    return newly
