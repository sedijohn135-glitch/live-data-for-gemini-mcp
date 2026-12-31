"""Phase 4: Real-time market observation, DST-aware session clock, and feed integrity checks.

- Bid OHLC is used for ALL structural analysis.
- ASK is used for executable BUY quotes; BID is used for executable SELL quotes.
- Forming candles are NEVER treated as finalized candles.
- Strategy session logic uses America/New_York (DST automatic).
- Display timestamps use Europe/Tirane (DST automatic).
- Any unreliable data condition blocks entry (fail-closed).
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .decimal_utils import SymbolSpec, fmt_price, to_decimal

NY = ZoneInfo("America/New_York")
TIRANA = ZoneInfo("Europe/Tirane")
MIN_MS = 60_000
TF_MS = {
    "M1": 1 * MIN_MS,
    "M5": 5 * MIN_MS,
    "M15": 15 * MIN_MS,
    "M30": 30 * MIN_MS,
    "H1": 60 * MIN_MS,
    "H4": 240 * MIN_MS,
    "D1": 1440 * MIN_MS,
    "W1": 7 * 1440 * MIN_MS,
}
ALL_TFS = tuple(TF_MS.keys())


@dataclass(frozen=True)
class Tick:
    symbol: str
    bid: Decimal
    ask: Decimal
    timestamp_ms: int | None
    received_ms: int
    sequence: int = 0
    # Independent per-side quote integrity fields (Phase 5B.3)
    event_id: str | None = None
    bid_broker_ts_ms: int | None = None
    ask_broker_ts_ms: int | None = None
    bid_receive_ts_ms: int | None = None
    ask_receive_ts_ms: int | None = None
    last_bid_update_event_id: str | None = None
    last_ask_update_event_id: str | None = None
    quote_pair_skew_ms: int | None = None
    quote_validity: str = "VALID"
    connection_epoch: int = 0
    local_ingress_sequence: int = 0
    broker_sequence: int | None = None  # None when broker does not supply one!

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def effective_ts_ms(self) -> int:
        return self.timestamp_ms if self.timestamp_ms is not None else self.received_ms

    def bid_age_ms(self, now_ms: int) -> int | None:
        rx = self.bid_receive_ts_ms if self.bid_receive_ts_ms is not None else self.received_ms
        return now_ms - rx if rx is not None else None

    def ask_age_ms(self, now_ms: int) -> int | None:
        rx = self.ask_receive_ts_ms if self.ask_receive_ts_ms is not None else self.received_ms
        return now_ms - rx if rx is not None else None

    @classmethod
    def from_raw(
        cls,
        symbol: str,
        bid,
        ask,
        timestamp_ms: int | None,
        received_ms: int,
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
    ) -> "Tick":
        b_rx = bid_receive_ts_ms if bid_receive_ts_ms is not None else received_ms
        a_rx = ask_receive_ts_ms if ask_receive_ts_ms is not None else received_ms
        skew = quote_pair_skew_ms if quote_pair_skew_ms is not None else abs(b_rx - a_rx)
        ev_id = event_id or f"T:{symbol.upper()}:{timestamp_ms}:{broker_sequence if broker_sequence is not None else sequence}:{bid}:{ask}"
        return cls(
            symbol=symbol.upper(),
            bid=to_decimal(bid),
            ask=to_decimal(ask),
            timestamp_ms=timestamp_ms,
            received_ms=received_ms,
            sequence=broker_sequence if broker_sequence is not None else sequence,
            event_id=ev_id,
            bid_broker_ts_ms=bid_broker_ts_ms if bid_broker_ts_ms is not None else timestamp_ms,
            ask_broker_ts_ms=ask_broker_ts_ms if ask_broker_ts_ms is not None else timestamp_ms,
            bid_receive_ts_ms=b_rx,
            ask_receive_ts_ms=a_rx,
            last_bid_update_event_id=last_bid_update_event_id or ev_id,
            last_ask_update_event_id=last_ask_update_event_id or ev_id,
            quote_pair_skew_ms=skew,
            quote_validity=quote_validity,
            connection_epoch=connection_epoch,
            local_ingress_sequence=local_ingress_sequence or sequence,
            broker_sequence=broker_sequence,
        )


@dataclass(frozen=True)
class Bar:
    tf: str
    open_ms: int
    close_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    closed: bool = True

    @property
    def bar_id(self) -> str:
        return f"{self.tf}:{self.open_ms}"

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open

    @property
    def body(self) -> Decimal:
        return abs(self.close - self.open)

    @property
    def range(self) -> Decimal:
        return self.high - self.low

    @property
    def upper_wick(self) -> Decimal:
        return self.high - max(self.open, self.close)

    @property
    def lower_wick(self) -> Decimal:
        return min(self.open, self.close) - self.low

    @classmethod
    def from_tuple(cls, tf: str, row: tuple, now_ms: int) -> "Bar":
        """Convert legacy (open_ms, o, h, l, c, v) Bid tuple into Decimal Bar with strict closed flag."""
        open_ms, o, h, lo, c, v = row[:6]
        if isinstance(open_ms, datetime):
            # core.aggregate() keys H4/D1 groups by the naive MT5-server bucket datetime
            # (New York + 7h); convert it to epoch milliseconds.
            open_ms = int((open_ms - timedelta(hours=7)).replace(tzinfo=NY).timestamp() * 1000)
        span = TF_MS[tf]
        close_ms = int(open_ms) + span
        return cls(
            tf=tf,
            open_ms=int(open_ms),
            close_ms=close_ms,
            open=to_decimal(o),
            high=to_decimal(h),
            low=to_decimal(lo),
            close=to_decimal(c),
            volume=to_decimal(v),
            closed=(close_ms <= now_ms),
        )


def closed_only(bars: list[Bar], now_ms: int) -> list[Bar]:
    """Strictly exclude any forming bar (close_ms > now_ms or closed=False). Never look ahead."""
    return [b for b in bars if b.closed and b.close_ms <= now_ms]


def executable_quote(side: str, tick: Tick) -> tuple[Decimal, str]:
    """Executable quote rule: ASK for BUY/LONG, BID for SELL/SHORT."""
    s = side.upper()
    if s in ("LONG", "BUY"):
        return tick.ask, "ASK"
    if s in ("SHORT", "SELL"):
        return tick.bid, "BID"
    raise ValueError(f"Unknown side {side!r}")


def format_dual_ts(ms: int) -> tuple[str, str]:
    """Return (Europe/Tirane display, America/New_York strategy clock) with DST applied automatically."""
    dt = datetime.fromtimestamp(ms / 1000, timezone.utc)
    tirana = dt.astimezone(TIRANA).strftime("%Y-%m-%d %H:%M:%S Tiranë")
    ny = dt.astimezone(NY).strftime("%Y-%m-%d %H:%M:%S NY")
    return tirana, ny


def format_ny_compact(ms: int) -> str:
    dt = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return f"{dt.astimezone(TIRANA):%Y-%m-%d %H:%M:%S} Tiranë ({dt.astimezone(NY):%H:%M:%S} NY)"


def _minute_of_day(dt_ny: datetime) -> int:
    return dt_ny.hour * 60 + dt_ny.minute


# Module 00 Session, Kill Zone, Macro, Silver Bullet, and Opening Range definitions (NY ET).
KILL_ZONES = (
    ("LONDON_OPEN_KZ", 2 * 60, 5 * 60),
    ("NY_PRE_MARKET_KZ", 7 * 60, 8 * 60),
    ("NY_PRE_OPEN_KZ", 8 * 60, 9 * 60 + 30),
    ("NY_RTH_OPEN_KZ", 9 * 60 + 30, 10 * 60),
    ("NY_AM_KZ", 7 * 60, 11 * 60),
    ("PM_SESSION_KZ", 13 * 60 + 30, 16 * 60),
    ("LONDON_SB", 3 * 60, 4 * 60),
    ("AM_SB", 10 * 60, 11 * 60),
    ("PM_SB", 14 * 60, 15 * 60),
)

SILVER_BULLETS = (
    ("LONDON_OPEN_SB", 3 * 60, 4 * 60),
    ("AM_SB", 10 * 60, 11 * 60),
    ("PM_SB", 14 * 60, 15 * 60),
)

# Module 00 Section 3.8 exact Macro windows (±10 min)
MACROS = (
    ("LONDON_OPEN_MACRO", 2 * 60 + 23, 2 * 60 + 43),
    ("LONDON_CONTINUATION_MACRO", 3 * 60 + 53, 4 * 60 + 13),
    ("PRE_NY_OPEN_MACRO", 7 * 60 + 50, 8 * 60 + 10),
    ("PRE_OPEN_MACRO", 8 * 60 + 50, 9 * 60 + 10),
    ("NY_OPEN_MACRO", 9 * 60 + 50, 10 * 60 + 10),
    ("LONDON_CLOSE_MACRO", 10 * 60 + 50, 11 * 60 + 10),
    ("NY_LUNCH_MACRO", 11 * 60 + 50, 12 * 60 + 10),
    ("PM_SESSION_START_MACRO", 13 * 60 + 10, 13 * 60 + 30),
    ("PM_MACRO", 14 * 60 + 50, 15 * 60 + 10),
    ("LAST_HOUR_1515_MACRO", 15 * 60 + 5, 15 * 60 + 25),
    ("LAST_HOUR_1540_MACRO", 15 * 60 + 30, 15 * 60 + 50),
    ("LAST_HOUR_1550_MACRO", 15 * 60 + 40, 16 * 60),
    ("LAST_HOUR_1600_MACRO", 15 * 60 + 50, 16 * 60 + 10),
)

OPENING_RANGES = (
    ("LONDON_OR", 1 * 60 + 30, 2 * 60),
    ("NY_KZ_OR", 7 * 60, 7 * 60 + 30),
    ("EQUITIES_OR", 9 * 60 + 30, 10 * 60),
    ("PM_OR", 13 * 60 + 30, 14 * 60),
)


@dataclass(frozen=True)
class SessionState:
    ny_time: str
    tirana_time: str
    weekday: int  # Mon=0 .. Sun=6
    is_ny_lunch: bool
    is_late_ny: bool
    is_weekend_closed: bool
    active_kill_zones: tuple[str, ...]
    active_silver_bullets: tuple[str, ...]
    active_macros: tuple[str, ...]
    active_opening_ranges: tuple[str, ...]


def session_state(ms: int, symbol: str = "XAUUSD") -> SessionState:
    """Compute DST-aware session status in America/New_York with Europe/Tirane display."""
    dt_utc = datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(NY)
    dt_ti = dt_utc.astimezone(TIRANA)
    m = _minute_of_day(dt_utc)
    wd = dt_utc.weekday()
    is_crypto = symbol.upper().startswith(("BTC", "ETH"))
    weekend = False if is_crypto else (wd == 5 or (wd == 4 and m >= 17 * 60) or (wd == 6 and m < 17 * 60))
    kzs = tuple(name for name, a, b in KILL_ZONES if a <= m < b)
    sbs = tuple(name for name, a, b in SILVER_BULLETS if a <= m < b)
    macros = tuple(name for name, a, b in MACROS if a <= m < b)
    ors = tuple(name for name, a, b in OPENING_RANGES if a <= m < b)
    return SessionState(
        ny_time=dt_utc.strftime("%Y-%m-%d %H:%M:%S %Z"),
        tirana_time=dt_ti.strftime("%Y-%m-%d %H:%M:%S %Z"),
        weekday=wd,
        is_ny_lunch=(12 * 60 <= m < 13 * 60),
        is_late_ny=(15 * 60 + 30 <= m < 16 * 60),
        is_weekend_closed=weekend,
        active_kill_zones=kzs,
        active_silver_bullets=sbs,
        active_macros=macros,
        active_opening_ranges=ors,
    )


def ny_midnight_open_ms(ms: int) -> int:
    dt_ny = datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(NY)
    midnight = dt_ny.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp() * 1000)


@dataclass(frozen=True)
class DataHealthReport:
    reliable: bool
    issues: tuple[str, ...]
    tick_age_ms: int | None
    last_closed_m1_lag_ms: int | None
    spread: Decimal | None
    details: dict = field(default_factory=dict)


def _is_expected_market_break(prev_close_ms: int, next_open_ms: int, symbol: str) -> bool:
    """Allow daily 17:00-18:00 NY FX/metals rollover break and weekend closure."""
    if symbol.upper().startswith(("BTC", "ETH")):
        return False
    gap = next_open_ms - prev_close_ms
    if gap >= 40 * 60 * MIN_MS:  # weekend break
        return True
    prev_ny = datetime.fromtimestamp(prev_close_ms / 1000, timezone.utc).astimezone(NY)
    next_ny = datetime.fromtimestamp(next_open_ms / 1000, timezone.utc).astimezone(NY)
    return prev_ny.hour == 17 and next_ny.hour in (17, 18) and gap <= 90 * MIN_MS


def check_data_health(
    symbol: str,
    connected: bool,
    tick: Tick | None,
    bars_by_tf: dict[str, list[Bar]],
    now_ms: int,
    *,
    last_tick_ms: int | None = None,
    last_tick_seq: int | None = None,
    max_tick_age_ms: int = 30_000,
    max_candle_lag_ms: int = 180_000,
    max_clock_skew_ms: int = 5_000,
    required_tfs: tuple[str, ...] = ("M1", "M5"),
    spec: SymbolSpec | None = None,
    wall_now_ms: int | None = None,
) -> DataHealthReport:
    """Verify broker feed reliability. Any issue sets reliable=False (entry blocked).

    `wall_now_ms` (live path only) is the real wall clock. `now_ms` is the evaluation clock,
    which lags behind the wall clock while queued ticks are being processed; a backlog must
    fail closed here instead of judging tick age against the lagging clock."""
    issues: list[str] = []
    metadata_notes: list[str] = []
    if not connected:
        issues.append("FEED_DISCONNECTED")
    if wall_now_ms is not None:
        eval_lag_ms = int(wall_now_ms) - int(now_ms)
        if eval_lag_ms > max_tick_age_ms:
            issues.append(f"EVAL_BEHIND_WALL_CLOCK({eval_lag_ms}ms>{max_tick_age_ms}ms)")
    tick_age = None
    spread = None
    if tick is None:
        issues.append("MISSING_TICK")
    else:
        if tick.bid <= 0 or tick.ask <= 0:
            issues.append("INVALID_QUOTE_PRICE")
        if tick.ask < tick.bid:
            issues.append("CROSSED_QUOTE")
        spread = tick.spread
        if tick.timestamp_ms is None:
            # Unavailable broker-timestamp METADATA is not stale data: never invent a broker
            # timestamp and never relabel receive time as broker time. Freshness is judged on
            # the local receive time (truthful arrival evidence) below; genuine staleness still
            # fails closed via STALE_TICK. The metadata absence is recorded as a non-blocking note.
            tick_age = now_ms - tick.received_ms
            metadata_notes.append("MISSING_TICK_TIMESTAMP(metadata only; freshness judged on receive time)")
        else:
            tick_age = now_ms - tick.timestamp_ms
            if tick_age < -max_clock_skew_ms:
                issues.append("TICK_TIMESTAMP_IN_FUTURE")
            if last_tick_ms is not None and tick.timestamp_ms < last_tick_ms:
                issues.append("OUT_OF_ORDER_TICK")
            if last_tick_seq is not None and tick.sequence and tick.sequence < last_tick_seq:
                issues.append("OUT_OF_ORDER_TICK_SEQUENCE")
        if tick_age is not None and tick_age > max_tick_age_ms:
            issues.append(f"STALE_TICK({tick_age}ms>{max_tick_age_ms}ms)")
        if spec is not None and tick.bid > 0 and tick.ask > 0:
            if tick.spread < 0:
                issues.append("NEGATIVE_SPREAD")
        # Independent per-side freshness & validity checks (Phase 5B.3)
        if tick.quote_validity in ("MISSING_SIDE", "INVALID_PRICE", "CROSSED_QUOTE", "STALE_OPPOSITE_SIDE"):
            issues.append(f"QUOTE_INVALID({tick.quote_validity})")
        if tick.quote_pair_skew_ms is not None and tick.quote_pair_skew_ms > max_tick_age_ms:
            issues.append(f"STALE_OPPOSITE_QUOTE_SIDE(skew={tick.quote_pair_skew_ms}ms>{max_tick_age_ms}ms)")
        b_age = tick.bid_age_ms(now_ms)
        a_age = tick.ask_age_ms(now_ms)
        if b_age is not None and b_age > max_tick_age_ms:
            issues.append(f"STALE_BID_SIDE({b_age}ms>{max_tick_age_ms}ms)")
        if a_age is not None and a_age > max_tick_age_ms:
            issues.append(f"STALE_ASK_SIDE({a_age}ms>{max_tick_age_ms}ms)")

    m1_lag = None
    for tf in required_tfs:
        raw = bars_by_tf.get(tf) or []
        closed = closed_only(raw, now_ms)
        if not closed:
            issues.append(f"MISSING_CLOSED_CANDLES({tf})")
            continue
        # Out-of-order / duplicate check (structural: anywhere in the window is corrupt)
        for a, b in zip(closed, closed[1:]):
            if b.open_ms < a.open_ms:
                issues.append(f"OUT_OF_ORDER_CANDLES({tf})")
                break
            if b.open_ms == a.open_ms:
                issues.append(f"DUPLICATE_CANDLE({tf}:{b.open_ms})")
                break
        # Gap check RESTART-AWARE: a missing candle deep in history (e.g. from the
        # deploy/restart that warmed this cache) must not veto entries forever. The
        # warm path only fetches a bounded window (120 M1 / 100 M5 / 64 M15), so one
        # absent bar near its start permanently poisoned U05/FEED_UNRELIABLE for a
        # live 24/7 symbol like BTCUSD. Only gaps in the RECENT tail are safety
        # evidence of a broken live feed; older gaps are recorded as notes.
        boundary = max(0, len(closed) - 21)  # pairs before this are historical
        for i, (a, b) in enumerate(zip(closed, closed[1:])):
            if b.open_ms > a.close_ms and not _is_expected_market_break(a.close_ms, b.open_ms, symbol):
                if i >= boundary:
                    issues.append(f"MISSING_CANDLE_GAP({tf}:{a.close_ms}->{b.open_ms})")
                    break
                if not any(n.startswith("HISTORICAL_CANDLE_GAP_IGNORED") for n in metadata_notes):
                    metadata_notes.append(
                        f"HISTORICAL_CANDLE_GAP_IGNORED({tf}:{a.close_ms}->{b.open_ms})")
                # keep scanning: a recent gap may still follow the historical one
        if tf == "M1":
            m1_lag = now_ms - closed[-1].close_ms
            if m1_lag > max_candle_lag_ms:
                issues.append(f"STALE_M1_CANDLES({m1_lag}ms>{max_candle_lag_ms}ms)")

    return DataHealthReport(
        reliable=not issues,
        issues=tuple(dict.fromkeys(issues)),
        tick_age_ms=tick_age,
        last_closed_m1_lag_ms=m1_lag,
        spread=spread,
        details={"spread": fmt_price(spread, spec.digits) if (spread is not None and spec) else None,
                 "metadata_notes": metadata_notes},
    )
