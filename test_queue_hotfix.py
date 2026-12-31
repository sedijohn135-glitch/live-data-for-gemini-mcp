import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main


def test_batch_does_not_wait_for_dispatch_and_ingests_once():
    calls = []
    original_cache = main._ZF_RUNTIME.get("cache")
    original_eval = main._zf_evaluate_symbol
    original_wakeup = main._ZF_RUNTIME.get("dispatch_wakeup")

    class Cache:
        def __init__(self):
            self.ticks = []
            self.bars = []

        def ingest_tick(self, tick):
            self.ticks.append(tick)

        def ingest_closed_bar(self, symbol, bar):
            self.bars.append((symbol, bar))

        def latest_tick(self, symbol):
            return self.ticks[-1] if self.ticks else None

    cache = Cache()
    tick = SimpleNamespace(event_id="t1")
    bar = SimpleNamespace(closed=True)
    events = [
        SimpleNamespace(kind="TICK", symbol="BTCUSD", tick=tick,
                        receive_ts_ms=1, event_id="t1"),
        SimpleNamespace(kind="BAR_CLOSE", symbol="BTCUSD", tick=None,
                        bar=bar, receive_ts_ms=2, event_id="b1"),
    ]

    async def fake_eval(symbol, now, tick=None, *, allow_dispatch=True,
                        partner_bars=None, ingest_tick=True, run_ab=True, force_eval=False):
        calls.append({
            "symbol": symbol,
            "tick": tick,
            "allow_dispatch": allow_dispatch,
            "ingest_tick": ingest_tick,
        })

    wakeup = asyncio.Event()
    async def run():
        main._ZF_RUNTIME["cache"] = cache
        main._ZF_RUNTIME["dispatch_wakeup"] = wakeup
        main._zf_evaluate_symbol = fake_eval
        result = await main._zf_process_event_batch(events, 2)
        assert result == []
        assert wakeup.is_set()

    try:
        asyncio.run(run())
        assert len(cache.ticks) == 1
        assert len(cache.bars) == 1
        assert len(calls) == 2
        assert all(call["allow_dispatch"] is False for call in calls)
        assert all(call["ingest_tick"] is False for call in calls)
        assert calls[1]["tick"] is tick
    finally:
        main._zf_evaluate_symbol = original_eval
        main._ZF_RUNTIME["cache"] = original_cache
        main._ZF_RUNTIME["dispatch_wakeup"] = original_wakeup


def test_evaluate_symbol_has_no_external_quote_wait():
    source = open("main.py", encoding="utf-8").read()
    start = source.index("async def _zf_evaluate_symbol(")
    end = source.index("async def _zf_dispatch_outbox(", start)
    body = source[start:end]
    assert "await quote(" not in body
    assert "_zf_notify_dispatch()" in body


def test_dispatch_worker_runs_independently():
    # The worker must be a separate task in main(), not the market batch path.
    source = open("main.py", encoding="utf-8").read()
    assert "zf_v6_dispatch_worker()" in source
    batch_start = source.index("async def _zf_process_event_batch(")
    batch_end = source.index("async def zf_v6_dispatch_worker(", batch_start)
    batch_body = source[batch_start:batch_end]
    assert "await _zf_dispatch_outbox" not in batch_body



def test_cache_sync_backoff_and_recovery():
    async def run():
        original_runtime = main._ZF_RUNTIME
        main._ZF_RUNTIME = {"cache_sync_backoff_until_ms": {}}
        try:
            with patch.object(
                main, "quote",
                new=AsyncMock(return_value=(None, 47000.0, None)),
            ) as quote_mock, patch.object(
                main, "_zf_warm_symbol_cache",
                new=AsyncMock(side_effect=RuntimeError("rate limited")),
            ) as warm_mock:
                try:
                    await main._zf_sync_symbol_cache("BTCUSD", 1_000)
                except RuntimeError as exc:
                    assert "rate limited" in str(exc)
                else:
                    raise AssertionError("cache sync failure was not propagated")

                # Immediate hot-path/event-loop retries make no broker calls.
                assert await main._zf_sync_symbol_cache("BTCUSD", 1_001) is False
                assert quote_mock.await_count == 1
                assert warm_mock.await_count == 1

                warm_mock.side_effect = None
                warm_mock.return_value = None
                assert await main._zf_sync_symbol_cache("BTCUSD", 31_000) is True
                assert quote_mock.await_count == 2
                assert warm_mock.await_count == 2
                assert main._ZF_RUNTIME["cache_sync_backoff_until_ms"] == {}
        finally:
            main._ZF_RUNTIME = original_runtime

    asyncio.run(run())


def test_cache_sync_plan_includes_inactive_fault_symbol():
    from zf_v6.event_stream import OrderedEventQueue

    queue = OrderedEventQueue(maxsize=1)
    queue.push_tick(
        "BTCUSD", "47000.00", "47001.00", None, 1, 1,
        event_id="first",
    )
    accepted, reason = queue.push_tick(
        "BTCUSD", "47002.00", "47003.00", None, 2, 2,
        event_id="overflow",
    )
    assert not accepted and reason == "QUEUE_OVERFLOW"

    original_runtime = main._ZF_RUNTIME
    main._ZF_RUNTIME = {
        "queue": queue,
        "last_cache_sync_ms": {"XAUUSD": 10_000},
        "cache_sync_backoff_until_ms": {},
    }
    try:
        # XAUUSD is active but fresh; inactive BTCUSD still requires resync.
        assert main._zf_cache_sync_plan({"XAUUSD"}, 10_000) == ["BTCUSD"]

        main._ZF_RUNTIME["cache_sync_backoff_until_ms"]["BTCUSD"] = 40_000
        assert main._zf_cache_sync_plan({"XAUUSD"}, 10_000) == []
        assert main._zf_cache_sync_plan({"XAUUSD"}, 40_000) == ["BTCUSD"]
    finally:
        main._ZF_RUNTIME = original_runtime


if __name__ == "__main__":
    test_batch_does_not_wait_for_dispatch_and_ingests_once()
    test_evaluate_symbol_has_no_external_quote_wait()
    test_dispatch_worker_runs_independently()
    test_cache_sync_backoff_and_recovery()
    test_cache_sync_plan_includes_inactive_fault_symbol()
    print("test_queue_hotfix: 5 tests passed")
