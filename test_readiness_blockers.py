"""Task 14 STEP 2 focused regression suite: truthful tick freshness + fail-closed cache readiness.

Blocker 1 (MISSING_TICK_TIMESTAMP / STALE_TICK): unavailable broker-timestamp METADATA is not
stale data. Freshness is judged on the truthful clock (broker timestamp when supplied, else
local receive time — never invented, never relabelled). Genuine staleness must still fail closed.

Blocker 2 (MISSING_CLOSED_CANDLES): partial/empty history is NOT ready. `warm_from_bars` only
marks a symbol warmed when every requested timeframe holds closed bars; the health gate keeps
rejecting empty history.

Interpreter: local CPython 3.11.2 (Python 3.13 runs in CI).
"""
import asyncio
from decimal import Decimal

from zf_v6.db import ZFDatabase
from zf_v6.event_stream import EventMarketCache
from zf_v6.market_feed import Bar, Tick, check_data_health
from zf_v6.config import ZFConfig
from zf_v6.outbox import OutboxDispatcher
from zf_v6.unified_authority import UnifiedV6Pipeline

import test_unified_v6 as tu

T0 = tu.T0
MIN = 60_000


def _mk_bar(tf, open_ms, close_ms, o, h, lo, c):
    return Bar(tf=tf, open_ms=open_ms, close_ms=close_ms,
               open=Decimal(o), high=Decimal(h), low=Decimal(lo), close=Decimal(c),
               volume=Decimal("1"), closed=True)


def _bars(tf, n=3, step=60_000, base=None):
    base = base if base is not None else T0 - n * step
    return [_mk_bar(tf, base + i * step, base + (i + 1) * step, "1", "2", "0", "1") for i in range(n)]


def check_missing_broker_ts_is_metadata_not_stale():
    now = T0 + 10 * MIN
    t = Tick.from_raw("BTCUSD", "46500.00", "46500.20", None, now - 2_000, 1)  # no broker timestamp
    rep = check_data_health("BTCUSD", True, t, {"M1": _bars("M1"), "M5": _bars("M5")}, now,
                            required_tfs=())
    assert "MISSING_TICK_TIMESTAMP" not in rep.issues, rep.issues
    assert not any(i.startswith("STALE_TICK") for i in rep.issues), rep.issues
    assert rep.reliable is True, rep.issues
    assert rep.tick_age_ms == 2_000, rep.tick_age_ms  # freshness judged on receive time
    assert any(n.startswith("MISSING_TICK_TIMESTAMP") for n in rep.details.get("metadata_notes", [])), rep.details
    print("PASS check_missing_broker_ts_is_metadata_not_stale")


def check_missing_broker_ts_genuine_stale_still_blocks():
    now = T0 + 10 * MIN
    t = Tick.from_raw("BTCUSD", "46500.00", "46500.20", None, now - 60_000, 1)  # 60s-old receive
    rep = check_data_health("BTCUSD", True, t, {"M1": _bars("M1"), "M5": _bars("M5")}, now,
                            required_tfs=(), max_tick_age_ms=30_000)
    assert any(i.startswith("STALE_TICK") for i in rep.issues), rep.issues
    assert rep.reliable is False
    print("PASS check_missing_broker_ts_genuine_stale_still_blocks")


def check_genuine_broker_ts_checks_unchanged():
    now = T0 + 10 * MIN
    stale = Tick.from_raw("BTCUSD", "46500.00", "46500.20", now - 60_000, now - 60_000, 1)
    rep = check_data_health("BTCUSD", True, stale, {"M1": _bars("M1"), "M5": _bars("M5")}, now,
                            required_tfs=(), max_tick_age_ms=30_000)
    assert any(i.startswith("STALE_TICK") for i in rep.issues), rep.issues
    assert rep.reliable is False
    fut = Tick.from_raw("BTCUSD", "46500.00", "46500.20", now + 60_000, now, 1)
    rep2 = check_data_health("BTCUSD", True, fut, {"M1": _bars("M1"), "M5": _bars("M5")}, now,
                             required_tfs=(), max_tick_age_ms=30_000)
    assert "TICK_TIMESTAMP_IN_FUTURE" in rep2.issues, rep2.issues
    assert rep2.reliable is False
    print("PASS check_genuine_broker_ts_checks_unchanged")


def check_empty_history_still_fail_closed_in_health():
    now = T0 + 10 * MIN
    t = Tick.from_raw("BTCUSD", "46500.00", "46500.20", now, now, 1)
    rep = check_data_health("BTCUSD", True, t, {}, now)  # default required_tfs ("M1","M5")
    assert "MISSING_CLOSED_CANDLES(M1)" in rep.issues and "MISSING_CLOSED_CANDLES(M5)" in rep.issues, rep.issues
    assert rep.reliable is False  # partial/empty history is never accepted as ready
    print("PASS check_empty_history_still_fail_closed_in_health")


def check_dispatch_staleness_uses_truthful_clock():
    async def _run():
        now = T0 + 10 * MIN
        db = ZFDatabase(":memory:")
        cfg = ZFConfig(mode="live", live_enter_now_enabled=True)
        c = tu.scenario_a_short(setup_id="BTC-READY-1")
        UnifiedV6Pipeline(db, cfg).register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
        assert db.enqueue_outbox({
            "outbox_id": "OBX:READY-1", "dedup_key": "K1", "setup_id": "BTC-READY-1",
            "setup_version": 1, "symbol": "BTCUSD", "side": "SHORT", "mode": "live",
            "state": "PENDING", "attempts": 0, "telegram_text": "CARD",
            "valid_entry_low": "46490.00", "valid_entry_high": "46510.00",
            "candidate_exec_price": "46500.00", "quote_side": "BID",
            "confirmation_ts_ms": now - 60_000, "first_eligible_event_ts_ms": now - 60_000,
            "dispatch_ts_ms": None, "last_error": None, "created_at_ms": now, "updated_at_ms": now,
        }), "outbox insert failed"
        outbox = OutboxDispatcher(db, cfg)
        sent = []

        async def _send(text):
            sent.append(text)
            return True

        # Stale by receive time (broker ts metadata missing) must abort at dispatch —
        # previously the staleness check was skipped entirely when timestamp_ms was None.
        stale_tick = Tick.from_raw("BTCUSD", "46500.00", "46500.20", None, now - 60_000, 1)
        res = await outbox.dispatch_pending(
            send_fn=_send, latest_tick_fn=lambda s: stale_tick,
            safety_ok_fn=lambda *a: (True, "ok"), now_ms_fn=lambda: now)
        assert res[0]["state"] == "FAILED_EXPIRED" and "stale" in res[0]["reason"], res
        assert sent == [] and db.get_outbox("OBX:READY-1")["state"] == "FAILED_EXPIRED"
        db.close()

        # Fresh receive time with no broker timestamp: staleness gate passes truthfully.
        db = ZFDatabase(":memory:")
        UnifiedV6Pipeline(db, cfg).register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
        assert db.enqueue_outbox({
            "outbox_id": "OBX:READY-2", "dedup_key": "K2", "setup_id": "BTC-READY-1",
            "setup_version": 1, "symbol": "BTCUSD", "side": "SHORT", "mode": "live",
            "state": "PENDING", "attempts": 0, "telegram_text": "CARD",
            "valid_entry_low": "46490.00", "valid_entry_high": "46510.00",
            "candidate_exec_price": "46500.00", "quote_side": "BID",
            "confirmation_ts_ms": now - 60_000, "first_eligible_event_ts_ms": now - 60_000,
            "dispatch_ts_ms": None, "last_error": None, "created_at_ms": now, "updated_at_ms": now,
        })
        outbox = OutboxDispatcher(db, cfg)
        fresh_tick = Tick.from_raw("BTCUSD", "46500.00", "46500.20", None, now - 500, 1)
        res2 = await outbox.dispatch_pending(
            send_fn=_send, latest_tick_fn=lambda s: fresh_tick,
            safety_ok_fn=lambda *a: (True, "ok"), now_ms_fn=lambda: now)
        assert res2[0]["state"] == "SENT" and res2[0]["dispatch_state"] == "DELIVERY_ACKNOWLEDGED", res2
        assert sent == ["CARD"]
        db.close()

    asyncio.run(_run())
    print("PASS check_dispatch_staleness_uses_truthful_clock")


def check_warm_requires_full_closed_history():
    cache = EventMarketCache()
    # Empty warm is NOT ready
    cache.warm_from_bars("BTCUSD", {}, T0)
    assert cache.is_warmed("BTCUSD") is False
    # Partial warm (one TF) is NOT ready when the other requested TF stayed empty
    cache.warm_from_bars("BTCUSD", {"M1": _bars("M1"), "M5": []}, T0 + MIN)
    assert cache.is_warmed("BTCUSD") is False
    # Complete warm for every requested TF -> ready
    cache.warm_from_bars("BTCUSD", {"M1": _bars("M1"), "M5": _bars("M5", step=5 * MIN)}, T0 + 2 * MIN)
    assert cache.is_warmed("BTCUSD") is True
    # Re-warm with an empty requested TF that holds no prior closed bars -> not ready again
    cache2 = EventMarketCache()
    cache2.warm_from_bars("BTCUSD", {"M1": _bars("M1"), "M5": _bars("M5", step=5 * MIN)}, T0)
    assert cache2.is_warmed("BTCUSD") is True
    cache2.warm_from_bars("BTCUSD", {"M1": [], "M5": []}, T0 + MIN)  # wipe-free empty re-warm
    # prior closed bars still exist in the cache -> readiness truthfully retained
    assert cache2.is_warmed("BTCUSD") is True
    print("PASS check_warm_requires_full_closed_history")


if __name__ == "__main__":
    check_missing_broker_ts_is_metadata_not_stale()
    check_missing_broker_ts_genuine_stale_still_blocks()
    check_genuine_broker_ts_checks_unchanged()
    check_empty_history_still_fail_closed_in_health()
    check_dispatch_staleness_uses_truthful_clock()
    check_warm_requires_full_closed_history()
    print("ALL READINESS-BLOCKER CHECKS PASSED (CPython 3.11.2 local)")
