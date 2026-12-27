"""Unified-owned Telegram registration acknowledgement (informational only).

Gemini's initial trade decision is only "NO TRADE NOW"; the operational deliverable is the
exact real zone(s) plus a complete executable v6.1 contract registered for subsequent
monitoring. This module owns the single authoritative acknowledgement of that registration:

- headline: "SETUP REGISTERED — WATCHING" (never "NO TRADE", never "ENTER NOW", never a
  confirmation claim - no technical confirmation or entry authorization exists yet);
- enqueued through the EXISTING transactional outbox (db.enqueue_outbox, INSERT OR IGNORE
  on the deterministic outbox_id ``REG:<setup_id>:v<setup_version>`` -> exactly one logical
  event per setup_id + setup_version);
- the message carries ONLY truthful stored contract data: the exact unmodified registered
  zone (original_levels.real_zone_low/real_zone_high) and identity. It never modifies,
  widens, recenters or invents Gemini's zone;
- the source label is the minimal explicit label supplied at the Unified watch_v6
  registration boundary (default DEFAULT_SOURCE_LABEL; the correlated shadow record stores
  source="MASTER_V6", shadow.py:141). The source is never inferred from symbol/setup_id;
- informational only: never sets setup_valid / confirmation_complete / execution_valid,
  never creates technical confirmation, first-eligible-entry, dispatch evidence or an
  ENTER NOW event, and never changes zone-touch / confirmation / MISSED_ENTRY /
  invalidation / expiry semantics.

Dispatch is OutboxDispatcher.dispatch_registration_acks (same table, same send_fn, same
IN_FLIGHT -> SENT / AMBIGUOUS_MANUAL_CHECK no-blind-retry state machine as ENTER NOW).
"""

from __future__ import annotations

from typing import Any

REG_ACK_OUTBOX_PREFIX = "REG:"
REG_ACK_DEDUP_SUFFIX = "REGISTRATION_ACK"
DEFAULT_SOURCE_LABEL = "Gemini MASTER V6 — v6.1 contract"


def reg_ack_outbox_id(setup_id: str, setup_version: int) -> str:
    """Deterministic outbox id -> the outbox PRIMARY KEY makes the enqueue idempotent."""
    return f"{REG_ACK_OUTBOX_PREFIX}{setup_id}:v{setup_version}"


def reg_ack_dedup_key(setup_id: str, setup_version: int) -> str:
    return f"{setup_id}:v{setup_version}:{REG_ACK_DEDUP_SUFFIX}"


def is_registration_ack(item: dict[str, Any]) -> bool:
    return str(item.get("outbox_id", "")).startswith(REG_ACK_OUTBOX_PREFIX)


def build_registration_ack_text(contract: dict[str, Any],
                                source_label: str = DEFAULT_SOURCE_LABEL) -> str:
    """The registration acknowledgement, built ONLY from the stored contract's own data."""
    ident = contract["identity"]
    lv = contract["original_levels"]
    zone = f"{lv['real_zone_low']}–{lv['real_zone_high']}"
    try:
        from .mode_store import lir_active
        if lir_active():
            word = "BLEJ" if ident["side"] == "LONG" else "SHIT"
            far = lv["real_zone_low"] if ident["side"] == "LONG" else lv["real_zone_high"]
            return "\n".join([
                f"📌 Zona u regjistrua — {word} {ident['symbol']}",
                f"Zona: {zone}",
                f"🎣 Sweep i pritshëm: përtej {far} — gjuetia e stop-eve para lëvizjes së vërtetë.",
                "Konfirmimet PARA sweep-it = hyrje të hershme (DD e mundshme); "
                "konfirmimi PAS sweep-it është klasiku i fortë.",
                "Po ndiqet. Prit prekjen dhe konfirmimin. Hyrja ende e lejuar? JO.",
                f"ID: {ident['setup_id']} · v{ident['setup_version']}",
            ])
    except Exception:
        pass
    return "\n".join([
        "SETUP REGISTERED — WATCHING",
        "",
        f"Analysis source: {source_label}",
        "Initial analysis: NO TRADE NOW — real zone submitted for monitoring",
        "Monitoring / confirmation / entry authority: Unified v6.1",
        "Comparison engine: 32 agents + Supervisor — SHADOW / non-authoritative",
        f"Setup: {ident['setup_id']} · v{ident['setup_version']}",
        f"Symbol / side: {ident['symbol']} / {ident['side']}",
        f"Registered zone: {zone}",
        "",
        "Monitoring the registered zone. Waiting for market interaction and full confirmation. "
        "No entry is authorized yet.",
    ])


def maybe_enqueue_registration_ack(db, contract: dict[str, Any], now_ms: int, *,
                                    source_label: str = DEFAULT_SOURCE_LABEL,
                                    mode: str = "paper") -> bool:
    """After durable successful registration AND after the setup is established as actively
    monitored, enqueue exactly one logical registration acknowledgement.

    Returns True only when a NEW acknowledgement was enqueued. Never enqueues when the
    registration is not durable (no row) or the setup is already terminal/inactive (a false
    "WATCHING" claim must never be sent). Idempotent for repeated registration attempts of
    the same setup_id + setup_version (identical contract re-submission included).
    """
    ident = contract["identity"]
    setup_id = ident["setup_id"]
    setup_version = ident["setup_version"]
    row = db.get_setup(setup_id, setup_version)
    if row is None:
        return False  # not durably registered -> never claim WATCHING
    if (row.get("engine_status") != "WATCHING" or row.get("permanent_invalidation")
            or row.get("needs_reanalysis_reason")):
        return False  # already terminal/inactive -> never a false WATCHING message
    lv = contract["original_levels"]
    item = {
        "outbox_id": reg_ack_outbox_id(setup_id, setup_version),
        "dedup_key": reg_ack_dedup_key(setup_id, setup_version),
        "setup_id": setup_id,
        "setup_version": setup_version,
        "symbol": ident["symbol"],
        "side": ident["side"],
        "mode": "live" if mode == "live" else "paper",
        "state": "PENDING",
        "attempts": 0,
        "telegram_text": build_registration_ack_text(contract, source_label),
        "valid_entry_low": str(lv["real_zone_low"]),
        "valid_entry_high": str(lv["real_zone_high"]),
        # No candidate entry price exists (informational message only - never entry evidence).
        "candidate_exec_price": "",
        "quote_side": "ASK" if ident["side"] == "LONG" else "BID",
        # No technical confirmation and no first-eligible entry exist yet (truthful zeros).
        "confirmation_ts_ms": 0,
        "first_eligible_event_ts_ms": 0,
        "dispatch_ts_ms": None,
        "last_error": None,
        "created_at_ms": now_ms,
        "updated_at_ms": now_ms,
    }
    return db.enqueue_outbox(item)
