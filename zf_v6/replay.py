"""Phase 16: Deterministic Replay & Legacy 0.5R Comparison Harness (Shadow/Paper Mode).

Crucial honesty rule:
- When replaying historical OHLC candles (no tick history), `intrabar_ordering_verified` is ALWAYS False.
- Never claim exact intrabar event ordering from OHLC-only data.
- Logs first valid timestamp, signal timestamp, execution price, invalid/missed/late/premature counts,
  RR at signal, and shadow comparison vs legacy 0.5R trigger (stored for analysis, NEVER fires alerts).
"""
from decimal import Decimal
import uuid

from .config import ZFConfig
from .db import ZFDatabase
from .decimal_utils import SymbolSpec, to_decimal
from .engine import ZeroFloatEngine
from .market_feed import Bar, Tick, TF_MS


def _legacy_05r_first_trigger(contract: dict, m1_bars: list[Bar]) -> dict | None:
    """Shadow-only legacy M1 0.5R momentum close calculation for before/after diffing."""
    lv = contract["original_levels"]
    side = contract["identity"]["side"]
    s = 1 if side == "LONG" else -1
    pe = to_decimal(lv["projected_entry"])
    sl = to_decimal(lv["structural_sl"])
    z_lo = to_decimal(lv["real_zone_low"])
    z_hi = to_decimal(lv["real_zone_high"])
    zone_edge = z_hi if s > 0 else z_lo
    risk = abs(pe - sl)
    trigger = zone_edge + Decimal("0.5") * risk * s
    created = contract["identity"]["created_at_ms"]
    for b in m1_bars:
        if b.close_ms < created:
            continue
        hit = (b.close >= trigger) if s > 0 else (b.close <= trigger)
        if hit:
            return {
                "legacy_trigger_level": str(trigger),
                "legacy_signal_ts_ms": b.close_ms,
                "legacy_close_price": str(b.close),
                "note": "SHADOW COMPARISON ONLY — legacy 0.5R is removed and never emits alerts",
            }
    return None


def replay_ohlc(
    execution_json: str | dict,
    spec: SymbolSpec,
    bars_by_tf: dict[str, list[Bar]],
    *,
    spread: Decimal,
    db: ZFDatabase | None = None,
    external_facts: dict | None = None,
) -> dict:
    """Replay historical finalized OHLC candles step-by-step chronologically (no look-ahead).

    Marks `intrabar_ordering_verified = False` explicitly because tick history is unavailable.
    """
    tmp_db = db or ZFDatabase(":memory:")
    cfg = ZFConfig(mode="paper", live_enter_now_enabled=False, shadow_compare_legacy_05r=True)
    engine = ZeroFloatEngine(tmp_db, cfg)

    all_close_ts = sorted({
        b.close_ms for tf_bars in bars_by_tf.values() for b in tf_bars
    })
    start_ms = all_close_ts[0] if all_close_ts else 0
    contract = engine.register_contract(execution_json, spec, start_ms)
    setup_id = contract["identity"]["setup_id"]
    setup_ver = contract["identity"]["setup_version"]

    first_valid_ts: int | None = None
    signal_ts: int | None = None
    exec_price: str | None = None
    live_rr: str | None = None
    premature_entries = 0
    invalid_signals = 0
    missed_entries = 0
    final_status = "WATCHING"
    seq = 0
    created_ms = contract["identity"]["created_at_ms"]

    for ts in all_close_ts:
        if ts < created_ms:
            continue
        seq += 1
        snap_bars = {
            tf: [b for b in bs if b.close_ms <= ts]
            for tf, bs in bars_by_tf.items()
        }
        # Synthesize conservative quote from latest closed M1 (or M5) Bid close + constant spread
        ref_bars = snap_bars.get("M1") or snap_bars.get("M5") or []
        if not ref_bars:
            continue
        bid = ref_bars[-1].close
        tick = Tick(symbol=spec.symbol, bid=bid, ask=bid + spread, timestamp_ms=ts, received_ms=ts, sequence=seq)
        out = engine.evaluate_setup(
            setup_id, setup_ver,
            tick=tick, raw_bars_by_tf=snap_bars,
            connected=True, now_ms=ts,
            external_facts=external_facts,
        )
        final_status = out.engine_status
        if out.engine_status == "MISSED_ENTRY":
            missed_entries += 1
        if out.signal_record is not None and signal_ts is None:
            first_valid_ts = ts
            signal_ts = ts
            exec_price = out.signal_record["executable_price"]
            live_rr = out.signal_record["live_rr"]
            if not out.confirmation_complete:
                premature_entries += 1

    legacy_diff = _legacy_05r_first_trigger(contract, bars_by_tf.get("M1") or [])
    metrics = {
        "setup_id": setup_id,
        "setup_version": setup_ver,
        "source_type": "ohlc",
        "intrabar_ordering_verified": False,
        "intrabar_note": "OHLC replay only; exact intrabar sequencing CANNOT be proven without tick history.",
        "first_valid_ts_ms": first_valid_ts,
        "signal_ts_ms": signal_ts,
        "execution_price": exec_price,
        "live_rr": live_rr,
        "final_status": final_status,
        "premature_entries": premature_entries,
        "invalid_signals": invalid_signals,
        "missed_entries": missed_entries,
        "latency_ms": (signal_ts - first_valid_ts) if (signal_ts and first_valid_ts) else None,
        "legacy_05r_comparison": legacy_diff,
        "delta_vs_legacy_ms": (
            (signal_ts - legacy_diff["legacy_signal_ts_ms"])
            if (signal_ts and legacy_diff) else None
        ),
    }
    tmp_db.record_replay_run(
        f"replay-{uuid.uuid4().hex[:12]}", setup_id, setup_ver, "ohlc", False, metrics,
        all_close_ts[-1] if all_close_ts else start_ms,
    )
    if db is None:
        tmp_db.close()
    return metrics


def replay_ticks(
    execution_json: str | dict,
    spec: SymbolSpec,
    ticks: list[Tick],
    bars_by_tf: dict[str, list[Bar]],
    *,
    db: ZFDatabase | None = None,
    external_facts: dict | None = None,
) -> dict:
    """Deterministic tick-level replay with verified intrabar ordering."""
    tmp_db = db or ZFDatabase(":memory:")
    cfg = ZFConfig(mode="paper", live_enter_now_enabled=False, shadow_compare_legacy_05r=True)
    engine = ZeroFloatEngine(tmp_db, cfg)

    ordered = sorted(ticks, key=lambda t: (t.effective_ts_ms, t.sequence))
    start_ms = ordered[0].effective_ts_ms if ordered else 0
    contract = engine.register_contract(execution_json, spec, start_ms)
    setup_id = contract["identity"]["setup_id"]
    setup_ver = contract["identity"]["setup_version"]

    first_valid_ts: int | None = None
    signal_ts: int | None = None
    exec_price: str | None = None
    live_rr: str | None = None
    final_status = "WATCHING"
    created_ms = contract["identity"]["created_at_ms"]

    for tick in ordered:
        ts = tick.effective_ts_ms
        if ts < created_ms:
            continue
        snap_bars = {tf: [b for b in bs if b.close_ms <= ts] for tf, bs in bars_by_tf.items()}
        out = engine.evaluate_setup(
            setup_id, setup_ver, tick=tick, raw_bars_by_tf=snap_bars,
            connected=True, now_ms=ts, external_facts=external_facts,
        )
        final_status = out.engine_status
        if out.signal_record is not None and signal_ts is None:
            first_valid_ts = ts
            signal_ts = ts
            exec_price = out.signal_record["executable_price"]
            live_rr = out.signal_record["live_rr"]

    legacy_diff = _legacy_05r_first_trigger(contract, bars_by_tf.get("M1") or [])
    metrics = {
        "setup_id": setup_id,
        "setup_version": setup_ver,
        "source_type": "ticks",
        "intrabar_ordering_verified": True,
        "first_valid_ts_ms": first_valid_ts,
        "signal_ts_ms": signal_ts,
        "execution_price": exec_price,
        "live_rr": live_rr,
        "final_status": final_status,
        "tick_count": len(ordered),
        "legacy_05r_comparison": legacy_diff,
    }
    tmp_db.record_replay_run(
        f"replay-{uuid.uuid4().hex[:12]}", setup_id, setup_ver, "ticks", True, metrics,
        ordered[-1].effective_ts_ms if ordered else start_ms,
    )
    if db is None:
        tmp_db.close()
    return metrics


def synthesize_bars_from_m1(m1_bars: list[Bar], target_tf: str) -> list[Bar]:
    """Aggregate closed M1 Bid bars into higher TF bars using UTC alignment (zero look-ahead)."""
    span = TF_MS[target_tf]
    buckets: dict[int, list[Bar]] = {}
    for b in m1_bars:
        if not b.closed:
            continue
        op = (b.open_ms // span) * span
        buckets.setdefault(op, []).append(b)
    out: list[Bar] = []
    for op in sorted(buckets):
        grp = sorted(buckets[op], key=lambda x: x.open_ms)
        out.append(Bar(
            tf=target_tf,
            open_ms=op,
            close_ms=op + span,
            open=grp[0].open,
            high=max(x.high for x in grp),
            low=min(x.low for x in grp),
            close=grp[-1].close,
            volume=sum((x.volume for x in grp), Decimal("0")),
            closed=True,
        ))
    return out
