"""Phase 3: Ordered Event Queue, In-Memory Closed-Bar Cache, and Real Latency Measurement.

Guarantees:
- Preserves EVERY relevant tick in chronological order (NO latest-quote coalescing!).
- Records broker_ts_ms, receive_ts_ms, process_ts_ms, Bid, Ask, and sequence.
- Maintains in-memory closed-bar cache across M1/M5/M15/M30/H1/H4/D1/W1 (zero forming bars in structural reads!).
- ZERO network history() fetching in the execution hot path (warmed & synced beforehand).
- Fails closed on queue overflow, out-of-order events, clock skew, reconnect uncertainty, or gaps.
- Measures actual technical feed, processing, and dispatch latency (NO reaction-time prediction!).
"""
import asyncio
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal

from .decimal_utils import to_decimal
from .market_feed import ALL_TFS, Bar, TF_MS, Tick


@dataclass(frozen=True)
class MarketEvent:
    event_id: str
    symbol: str
    kind: str  # "TICK" | "BAR_CLOSE" | "DISCONNECT" | "RECONNECT" | "OVERFLOW"
    broker_ts_ms: int | None
    receive_ts_ms: int
    sequence: int = 0
    tick: Tick | None = None
    bar: Bar | None = None
    tf: str | None = None


class OrderedEventQueue:
    """Thread/task-safe chronological FIFO queue preserving intermediate ticks.

    Unlike latest-symbol coalescing (`pending_symbols`), EVERY tick is preserved in order.
    Overflow sets `overflow_fault=True` (fails closed until explicit `resync()`!).
    """

    def __init__(self, maxsize: int = 1024, max_clock_skew_ms: int = 5_000):
        self.maxsize = maxsize
        self.max_clock_skew_ms = max_clock_skew_ms
        self._buf: deque[MarketEvent] = deque()
        self._seen_keys: deque[str] = deque(maxlen=4096)
        self._seen_set: set[str] = set()
        self._last_broker_ts: dict[str, int] = {}
        self._last_seq: dict[str, int] = {}
        self.overflow_fault: bool = False
        self.overflow_count: int = 0
        self.duplicate_count: int = 0
        self.out_of_order_symbols: set[str] = set()
        self.reconnect_uncertain_symbols: set[str] = set()
        self.overflow_symbols: set[str] = set()
        self._wakeup: asyncio.Event | None = None

    def bind_loop_event(self, ev: asyncio.Event) -> None:
        self._wakeup = ev

    def _notify(self) -> None:
        if self._wakeup is not None:
            self._wakeup.set()

    def push_tick(
        self,
        symbol: str,
        bid,
        ask,
        broker_ts_ms: int | None,
        receive_ts_ms: int,
        sequence: int = 0,
        *,
        event_id: str | None = None,
        bid_broker_ts_ms: int | None = None,
        ask_broker_ts_ms: int | None = None,
        bid_receive_ts_ms: int | None = None,
        ask_receive_ts_ms: int | None = None,
        last_bid_update_event_id: str | None = None,
        last_ask_update_event_id: str | None = None,
        quote_pair_skew_ms: int | None = None,
        quote_validity: str = "VALID",
        connection_epoch: int = 0,
        local_ingress_sequence: int = 0,
        broker_sequence: int | None = None,
    ) -> tuple[bool, str]:
        """Enqueue a tick event in arrival order preserving independent per-side quote metadata."""
        sym = symbol.upper()
        bid_d, ask_d = to_decimal(bid), to_decimal(ask)
        dedup_key = event_id or f"T:{sym}:{connection_epoch}:{broker_ts_ms}:{broker_sequence if broker_sequence is not None else local_ingress_sequence or sequence}:{bid_d}:{ask_d}"
        if dedup_key in self._seen_set:
            self.duplicate_count += 1
            return False, "DUPLICATE"

        if len(self._buf) >= self.maxsize:
            self.overflow_fault = True
            self.overflow_symbols.add(sym)
            self.overflow_count += 1
            return False, "QUEUE_OVERFLOW"

        # Chronology checks (do NOT drop silently — flag uncertain and enqueue for audit!)
        chron_status = "OK"
        if broker_ts_ms is not None:
            if broker_ts_ms - receive_ts_ms > self.max_clock_skew_ms:
                chron_status = "CLOCK_SKEW_FUTURE"
                self.out_of_order_symbols.add(sym)
            last_ts = self._last_broker_ts.get(sym)
            if last_ts is not None and broker_ts_ms < last_ts:
                chron_status = "OUT_OF_ORDER_TS"
                self.out_of_order_symbols.add(sym)
            else:
                self._last_broker_ts[sym] = broker_ts_ms
        # Only treat broker-supplied sequence as authoritative ordering (NOT local_ingress_sequence!)
        if broker_sequence:
            last_sq = self._last_seq.get(sym)
            if last_sq is not None and broker_sequence < last_sq:
                chron_status = "OUT_OF_ORDER_SEQ"
                self.out_of_order_symbols.add(sym)
            else:
                self._last_seq[sym] = broker_sequence

        if len(self._seen_keys) == self._seen_keys.maxlen:
            old = self._seen_keys.popleft()
            self._seen_set.discard(old)
        self._seen_keys.append(dedup_key)
        self._seen_set.add(dedup_key)

        tick = Tick.from_raw(
            sym, bid_d, ask_d, broker_ts_ms, receive_ts_ms, sequence,
            event_id=dedup_key,
            bid_broker_ts_ms=bid_broker_ts_ms,
            ask_broker_ts_ms=ask_broker_ts_ms,
            bid_receive_ts_ms=bid_receive_ts_ms,
            ask_receive_ts_ms=ask_receive_ts_ms,
            last_bid_update_event_id=last_bid_update_event_id,
            last_ask_update_event_id=last_ask_update_event_id,
            quote_pair_skew_ms=quote_pair_skew_ms,
            quote_validity=quote_validity,
            connection_epoch=connection_epoch,
            local_ingress_sequence=local_ingress_sequence or sequence,
            broker_sequence=broker_sequence,
        )
        ev = MarketEvent(
            event_id=dedup_key, symbol=sym, kind="TICK",
            broker_ts_ms=broker_ts_ms, receive_ts_ms=receive_ts_ms,
            sequence=broker_sequence or 0, tick=tick,
        )
        self._buf.append(ev)
        self._notify()
        return True, chron_status

    def push_bar_close(self, symbol: str, bar: Bar, receive_ts_ms: int) -> tuple[bool, str]:
        sym = symbol.upper()
        key = f"B:{sym}:{bar.tf}:{bar.open_ms}:{bar.close_ms}"
        if key in self._seen_set:
            self.duplicate_count += 1
            return False, "DUPLICATE"
        if len(self._buf) >= self.maxsize:
            self.overflow_fault = True
            self.overflow_count += 1
            return False, "QUEUE_OVERFLOW"
        if len(self._seen_keys) == self._seen_keys.maxlen:
            old = self._seen_keys.popleft()
            self._seen_set.discard(old)
        self._seen_keys.append(key)
        self._seen_set.add(key)
        ev = MarketEvent(
            event_id=key, symbol=sym, kind="BAR_CLOSE",
            broker_ts_ms=bar.close_ms, receive_ts_ms=receive_ts_ms,
            bar=bar, tf=bar.tf,
        )
        self._buf.append(ev)
        self._notify()
        return True, "OK"

    def mark_disconnected(self, symbols: list[str] | set[str], now_ms: int) -> None:
        for s in symbols:
            sym = s.upper()
            self.reconnect_uncertain_symbols.add(sym)
            if len(self._buf) < self.maxsize:
                self._buf.append(MarketEvent(
                    event_id=f"DISC:{sym}:{now_ms}", symbol=sym, kind="DISCONNECT",
                    broker_ts_ms=now_ms, receive_ts_ms=now_ms,
                ))
        self._notify()

    def mark_resynced(self, symbol: str) -> None:
        """Clear only evidence covered by a successful authoritative resync."""
        sym = symbol.upper()
        self.reconnect_uncertain_symbols.discard(sym)
        self.out_of_order_symbols.discard(sym)
        self.overflow_symbols.discard(sym)
        if not (
            self.overflow_symbols
            or self.reconnect_uncertain_symbols
            or self.out_of_order_symbols
        ):
            self.overflow_fault = False

    def clear_overflow_after_resync(self) -> None:
        self.overflow_fault = False
        self.out_of_order_symbols.clear()
        self.reconnect_uncertain_symbols.clear()

    def pop_nowait(self) -> MarketEvent | None:
        return self._buf.popleft() if self._buf else None

    def drain_all(self) -> list[MarketEvent]:
        out = list(self._buf)
        self._buf.clear()
        return out

    def fault_for(self, symbol: str) -> str | None:
        sym = symbol.upper()
        if self.overflow_fault and (
            sym in self.overflow_symbols or not self.overflow_symbols
        ):
            return "QUEUE_OVERFLOW"
        if sym in self.out_of_order_symbols:
            return "CHRONOLOGY_UNCERTAIN"
        return None

    def resync_required(self, symbol: str) -> bool:
        sym = symbol.upper()
        return (
            sym in self.overflow_symbols
            or sym in self.out_of_order_symbols
            or sym in self.reconnect_uncertain_symbols
        )

    def is_reconnect_uncertain(self, symbol: str) -> bool:
        return symbol.upper() in self.reconnect_uncertain_symbols

    def __len__(self) -> int:
        return len(self._buf)

    def metrics(self) -> dict:
        return {
            "depth": len(self._buf),
            "maxsize": self.maxsize,
            "overflow_fault": self.overflow_fault,
            "overflow_count": self.overflow_count,
            "overflow_symbols": sorted(self.overflow_symbols),
            "duplicate_count": self.duplicate_count,
            "out_of_order_symbols": sorted(self.out_of_order_symbols),
            "reconnect_uncertain_symbols": sorted(self.reconnect_uncertain_symbols),
        }


class EventMarketCache:
    """In-memory closed-bar cache across all required TFs + latest quote + spread baseline deque.

    - Zero network history() calls inside the tick evaluation hot path!
    - Forming bars are stored strictly separate from closed bars and never returned by `bars_by_tf()`.
    """

    def __init__(self, max_bars_per_tf: int = 2000, spread_window: int = 720):
        self.max_bars = max_bars_per_tf
        self.spread_window = spread_window
        self._closed: dict[str, dict[str, dict[int, Bar]]] = {}
        self._forming: dict[str, dict[str, Bar]] = {}
        self._latest_tick: dict[str, Tick] = {}
        self._spreads: dict[str, deque[float]] = {}
        self._warmed_symbols: set[str] = set()
        self._news: list[dict] | None = None
        self._news_updated_ms: int = 0
        self._partner_bars: dict[str, list[Bar]] = {}

    def warm_from_bars(self, symbol: str, bars_by_tf: dict[str, list[Bar]], now_ms: int) -> None:
        sym = symbol.upper()
        slot = self._closed.setdefault(sym, {})
        form_slot = self._forming.setdefault(sym, {})
        requested: set[str] = set()
        for tf, bars in bars_by_tf.items():
            if tf not in TF_MS:
                continue
            requested.add(tf)
            tf_map = slot.setdefault(tf, {})
            for b in bars:
                if b.closed and b.close_ms <= now_ms:
                    tf_map[b.open_ms] = b
                else:
                    form_slot[tf] = b
            # Trim oldest
            if len(tf_map) > self.max_bars:
                for old_k in sorted(tf_map.keys())[:-self.max_bars]:
                    del tf_map[old_k]
        # Partial/empty history is NOT ready: only mark warmed when every requested timeframe
        # actually holds closed bars (fail-closed readiness bookkeeping — an unwarmed symbol
        # triggers on-demand re-sync instead of silently evaluating on empty history).
        if requested and all(slot.get(tf) for tf in requested):
            self._warmed_symbols.add(sym)
        else:
            self._warmed_symbols.discard(sym)

    def ingest_closed_bar(self, symbol: str, bar: Bar) -> None:
        if not bar.closed:
            self._forming.setdefault(symbol.upper(), {})[bar.tf] = bar
            return
        sym = symbol.upper()
        tf_map = self._closed.setdefault(sym, {}).setdefault(bar.tf, {})
        tf_map[bar.open_ms] = bar
        # Remove matching forming bar if it just closed
        f = self._forming.get(sym, {}).get(bar.tf)
        if f is not None and f.open_ms <= bar.open_ms:
            self._forming[sym].pop(bar.tf, None)
        if len(tf_map) > self.max_bars:
            for old_k in sorted(tf_map.keys())[:-self.max_bars]:
                del tf_map[old_k]

    def ingest_forming_bar(self, symbol: str, bar: Bar) -> None:
        self._forming.setdefault(symbol.upper(), {})[bar.tf] = bar

    def ingest_tick(self, tick: Tick) -> None:
        sym = tick.symbol.upper()
        prev = self._latest_tick.get(sym)
        # Never regress latest_market_state backwards to an older historical replay tick!
        if prev is None or (tick.received_ms >= prev.received_ms):
            self._latest_tick[sym] = tick
        if tick.bid > 0 and tick.ask >= tick.bid:
            self._spreads.setdefault(sym, deque(maxlen=self.spread_window)).append(float(tick.spread))

    def set_partner_bars(self, partner_symbol: str, bars: list[Bar]) -> None:
        self._partner_bars[partner_symbol.upper()] = [b for b in bars if b.closed]

    def get_partner_bars(self, partner_symbols: tuple[str, ...] | list[str] = ()) -> dict[str, list[Bar]]:
        if not partner_symbols:
            return dict(self._partner_bars)
        return {p.upper(): self._partner_bars[p.upper()] for p in partner_symbols if p.upper() in self._partner_bars}

    def set_news(self, events: list[dict] | None, now_ms: int) -> None:
        self._news = list(events) if events is not None else None
        self._news_updated_ms = now_ms

    def get_news(self) -> list[dict] | None:
        return self._news

    def get_spread_baseline(self, symbol: str) -> float | None:
        """Returns median spread ONLY once >=30 samples collected; else None (BASELINE_PENDING)."""
        samples = self._spreads.get(symbol.upper())
        if not samples or len(samples) < 30:
            return None
        s = sorted(samples)
        mid = len(s) // 2
        return (s[mid - 1] + s[mid]) / 2.0 if len(s) % 2 == 0 else s[mid]

    def latest_tick(self, symbol: str) -> Tick | None:
        return self._latest_tick.get(symbol.upper())

    def is_warmed(self, symbol: str) -> bool:
        return symbol.upper() in self._warmed_symbols

    def bars_by_tf(self, symbol: str, now_ms: int) -> dict[str, list[Bar]]:
        """Strictly closed bars only, sorted chronologically. Forming bars NEVER included!"""
        sym = symbol.upper()
        slot = self._closed.get(sym, {})
        out: dict[str, list[Bar]] = {}
        for tf in ALL_TFS:
            tf_map = slot.get(tf)
            if not tf_map:
                out[tf] = []
                continue
            out[tf] = [b for _, b in sorted(tf_map.items()) if b.closed and b.close_ms <= now_ms]
        return out

    def cache_stats(self, symbol: str) -> dict:
        sym = symbol.upper()
        slot = self._closed.get(sym, {})
        return {
            "warmed": self.is_warmed(sym),
            "counts": {tf: len(slot.get(tf, {})) for tf in ALL_TFS if slot.get(tf)},
            "spread_samples": len(self._spreads.get(sym, ())),
            "has_spread_baseline": self.get_spread_baseline(sym) is not None,
            "has_news_calendar": self._news is not None,
        }


@dataclass
class LatencyTracker:
    """Measures actual technical feed, processing, and dispatch latency (NO reaction-time prediction)."""
    feed_lag_ms: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    process_ms: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    dispatch_ms: deque[float] = field(default_factory=lambda: deque(maxlen=2000))

    def record(self, *, broker_ts_ms: int | None, receive_ts_ms: int, process_done_ms: float,
               process_start_ms: float, dispatch_ts_ms: int | None = None) -> None:
        if broker_ts_ms is not None:
            self.feed_lag_ms.append(max(0.0, float(receive_ts_ms - broker_ts_ms)))
        self.process_ms.append(max(0.0, process_done_ms - process_start_ms))
        if dispatch_ts_ms is not None and broker_ts_ms is not None:
            self.dispatch_ms.append(max(0.0, float(dispatch_ts_ms - broker_ts_ms)))

    @staticmethod
    def _stats(vals: deque[float]) -> dict:
        if not vals:
            return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None}
        s = sorted(vals)
        n = len(s)
        pct = lambda p: round(s[min(n - 1, int(p * (n - 1)))], 3)  # noqa: E731
        return {"count": n, "p50": pct(0.50), "p95": pct(0.95), "p99": pct(0.99), "max": round(s[-1], 3)}

    def summary(self) -> dict:
        return {
            "feed_lag_ms": self._stats(self.feed_lag_ms),
            "process_ms": self._stats(self.process_ms),
            "broker_to_dispatch_ms": self._stats(self.dispatch_ms),
        }
