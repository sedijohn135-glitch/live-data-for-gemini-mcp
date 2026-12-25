"""Regression test: _zf_warm_symbol_cache must convert core.aggregate() H4/D1 bucket
datetimes to epoch milliseconds before building ZFBar objects.

Production symptom (Railway, 2026-12-25): every cache sync failed with
`int() argument must be a string, a bytes-like object or a real number, not
'datetime.datetime'`, so EventMarketCache was never warmed and unified evaluations
ran without multi-timeframe history.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main
from zf_v6.event_stream import EventMarketCache

HOUR_MS = 3_600_000
MIN_MS = 60_000


def test_warm_symbol_cache_aggregates_h4_d1_with_epoch_ms():
    now = main.now_ms()
    current_h4_ms = main.ny_ms(main.bucket(now, "H4"))
    start = current_h4_ms - 72 * HOUR_MS
    h1_raw = [
        (start + i * HOUR_MS, 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i, 10 + i)
        for i in range(72)
    ]

    rows_by_tf = {
        "M1": [(now - 5 * MIN_MS + i * MIN_MS, 1.0, 1.1, 0.9, 1.0, 1) for i in range(3)],
        "M5": [(now - 25 * MIN_MS + i * 5 * MIN_MS, 1.0, 1.1, 0.9, 1.0, 1) for i in range(3)],
        "M15": [(now - 65 * MIN_MS + i * 15 * MIN_MS, 1.0, 1.1, 0.9, 1.0, 1) for i in range(3)],
        "H1": h1_raw,
    }

    async def fake_history(symbol, tf, count, bid, now_):
        return rows_by_tf[tf][-count:]

    runtime = {
        "cache": EventMarketCache(),
        "queue": SimpleNamespace(mark_resynced=lambda sym: None),
        "last_cache_sync_ms": {},
        "cache_sync_backoff_until_ms": {},
    }
    original_runtime = main._ZF_RUNTIME
    main._ZF_RUNTIME = runtime
    try:
        with patch.object(main, "_get_zf", return_value=(None, SimpleNamespace(config=None))), \
                patch.object(main, "history", new=AsyncMock(side_effect=fake_history)), \
                patch.object(main, "news", new=AsyncMock(return_value={"news_status": "unavailable"})):
            asyncio.run(main._zf_warm_symbol_cache("BTCUSD", 100.5, now))
    finally:
        main._ZF_RUNTIME = original_runtime

    cache = runtime["cache"]
    assert cache.is_warmed("BTCUSD")
    bars = cache.bars_by_tf("BTCUSD", now)
    for tf in ("M1", "M5", "M15", "H1", "H4", "D1"):
        assert bars[tf], f"missing warmed bars for {tf}"
        assert all(isinstance(b.open_ms, int) for b in bars[tf]), f"non-int open_ms in {tf}"
    assert len(bars["H4"]) >= 2
    assert len(bars["D1"]) >= 1
    assert all(b.closed and b.close_ms <= now for tf in bars for b in bars[tf])


def test_bar_from_tuple_accepts_aggregate_bucket_datetime():
    from datetime import datetime

    import core
    from zf_v6.market_feed import Bar

    now = main.now_ms()
    h1 = [(now - i * HOUR_MS, 1.0, 1.0, 1.0, 1.0, 1) for i in range(1, 80)]
    agg = core.aggregate(list(reversed(h1)), "H4")
    assert isinstance(agg[0][0], datetime)
    bar = Bar.from_tuple("H4", agg[0], now)
    assert isinstance(bar.open_ms, int)
    assert bar.open_ms == main.ny_ms(agg[0][0])
