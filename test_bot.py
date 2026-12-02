"""Runnable check of strategy v1, the backtest engine and the hybrid mode (docs/TASK_bot.md): python test_bot.py"""
import asyncio
import bisect
import json
import tempfile
import urllib.error
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import core
import live
import strategy
import test_core as tc
from backtest.engine import run, simulate

P = strategy.Params(spread=0.2, commission=0.0, slippage=0.05)
T0 = core.ny_ms(datetime(2026, 12, 2, 15, 0))  # inside NY KZ, a weekday


def m1(rows):
    """(high, low) per minute from T0 -> M1 candles (open = close = mid)."""
    return [(T0 + i * core.MIN, (h + l) / 2, h, l, (h + l) / 2, 1) for i, (h, l) in enumerate(rows)]


def order(side="BUY", entry=100.0, sl=98.0, tp=104.0, tp1=None, a=4.0, expiry=60):
    return {"id": "x", "side": side, "entry": entry, "sl": sl, "tp": tp, "tp1": tp1, "a": a, "risk": abs(entry - sl),
            "placed_t": T0, "expiry_t": T0 + expiry * core.MIN}


def sim(o, rows, p=P):
    return simulate(o, m1(rows), 0, p)


def check_engine():
    # BUY fills when the Ask (Bid + spread) reaches the entry: Bid low 99.8 + 0.2 = 100.0
    assert sim(order(), [(101, 100.5), (101, 99.8), (105, 101)])["fill_t"] == T0 + core.MIN
    assert sim(order(), [(101, 100.5), (101, 99.81)])["status"] == "pending at data end"
    # a fill and the SL in one candle: a loss of exactly 1R (costs inside R)
    r = sim(order(), [(101, 100.5), (100.5, 97.9)])
    assert (r["status"], round(r["r"], 6)) == ("SL", -1.0), r
    # no TP in the fill candle, even when its high is past the TP
    r = sim(order(), [(104.5, 99.7), (103, 101), (104.1, 102)])
    assert (r["status"], r["exit_t"]) == ("TP", T0 + 2 * core.MIN), r
    # SL and TP in one candle after the fill: SL first
    assert sim(order(), [(101, 99.7), (104.5, 97.5)])["status"] == "SL"
    r = sim(order(), [(101, 99.7), (102, 100.5), (104, 101)])  # TP 2R = 4 points, risk 2 + slippage 0.05
    assert r["status"] == "TP" and round(r["r"], 4) == round(4 / 2.05, 4), r
    # SELL: fills on the Bid, stops on the Ask (Bid high + spread)
    s = order("SELL", 100, 102, 96)
    assert sim(s, [(99.9, 99), (100, 99.5), (101.85, 100)])["status"] == "SL"  # 101.85 + 0.2 >= 102
    assert sim(s, [(99.9, 99), (100, 99.5), (101.7, 100), (99, 95.7)])["status"] == "TP"  # Ask 95.9 <= 96
    # first test only: within 0.2 A (0.8) of the entry, then 0.5 A (2) away without filling -> cancel
    assert sim(order(), [(101, 100.5), (102.5, 100.6)])["status"] == "first test missed"
    assert sim(order(), [(103, 101), (101, 100.5), (102.5, 101)])["status"] == "first test missed"
    assert sim(order(), [(105, 101), (102.1, 101.5)])["status"] == "pending at data end"  # never came near
    two = strategy.Params(spread=0.2, expiry_min=2)  # the expiry comes from the params (detections are cached)
    assert sim(order(), [(101, 100.9), (101, 100.9), (101, 99)], two)["status"] == "expired"
    assert sim(order(), [(101, 100.9), (101, 100.9), (101, 99)])["fill_t"] == T0 + 2 * core.MIN  # 120 min: it fills
    tp_cancel = strategy.Params(spread=0.2, tp_touch_cancel=True)
    assert sim(order(tp=101), [(101.2, 100.6), (101, 99)], tp_cancel)["status"] == "tp touched"
    # exit B: half at 1R, the rest to break-even; TP1 and back to the entry in one candle = BE (worst case)
    b = order(tp=106, tp1=102)
    r = sim(b, [(101, 99.7), (102.5, 100.5), (101, 99.9)])
    assert r["status"] == "BE" and round(r["r"], 4) == round((0.5 * 2 + 0.5 * -0.05) / 2.05, 4), r
    assert sim(b, [(101, 99.7), (102.5, 99.95)])["status"] == "BE"
    assert sim(b, [(101, 99.7), (102.5, 100.5), (106, 101)])["status"] == "TP"
    # the fill must be inside the time filter: 13:00 MT5 is not a kill zone
    late = {**order(), "placed_t": T0 - 2 * 60 * core.MIN}
    assert simulate(late, [(late["placed_t"], 100, 100.5, 99.7, 100, 1)], 0, P)["status"] == "fill outside the time filter"
    # MAE: the deepest Bid against a BUY while it was open
    assert round(sim(order(), [(101, 99.7), (100.5, 98.6), (104.5, 101)])["mae"], 2) == 1.4


def check_daily_limits():
    day = lambda ms: core.bucket(ms, "D1")  # noqa: E731
    bars = m1([(101, 99.7), (100.5, 97.5)] * 10)
    losers = [{**order(), "id": f"o{i}", "placed_t": T0 + 2 * i * core.MIN, "expiry_t": T0 + 99 * core.MIN} for i in range(4)]
    out = run(losers, bars, P, day)  # 2 losses (-2R) -> the 3rd and 4th are not placed
    assert [x["status"] for x in out] == ["SL", "SL", "daily limit", "daily limit"], out


def check_reference_examples():
    """§5: FVG M15, SL beyond the FVG far edge, fills KZ + 07:00-09:00, on the real candles of 12-01 / 12-02."""
    m5, m15, h1 = tc.load("M5"), tc.load("M15"), tc.load("H1")
    p = strategy.Params(fvg_tf="M15", time_filter="kz+07-09")
    orders = {o["id"]: o for o in strategy.detect(m5, m15, h1, p)}
    c = orders["BUY-12-02 15:05"]  # c) NY EQL 3631.39/3631.53, X 3630.48, M15 FVG 3639.91-3645.42
    assert c["pools"] == ["EQL 3631.39"] and c["x"] == 3630.48 and core.when(c["x_t"]) == "12-02 15:10"
    assert (c["fvg"]["lo"], c["fvg"]["hi"], c["entry"]) == (3639.91, 3645.42, 3645.42)
    t5 = [b[0] for b in m5]
    r = simulate(c, m5, bisect.bisect_left(t5, c["placed_t"]), p)
    assert (r["status"], core.when(r["fill_t"])) == ("TP", "12-02 16:20"), r  # the first retest, then +2R
    # b) the sweep is found (X 3570.77 at 05:15) but the first unfilled M15 FVG after the CHoCH is 3582.30-3586.57,
    # not the reference zone 3588.30-3594.07; one order per sweep, so that zone is never used
    b = orders["BUY-12-02 05:15"]
    assert b["x"] == 3570.77 and (b["fvg"]["lo"], b["fvg"]["hi"]) == (3582.3, 3586.57), b
    # causality: the same orders from candles cut at any time (the live detector sees only closed candles)
    cut = c["placed_t"]
    early = strategy.detect([x for x in m5 if x[0] + 5 * core.MIN <= cut], [x for x in m15 if x[0] + 15 * core.MIN <= cut],
                            [x for x in h1 if x[0] + 60 * core.MIN <= cut], p)
    assert {o["id"]: o["entry"] for o in early}.get(c["id"]) == c["entry"]


def check_prefilter():
    cfg = live.CONFIG["hybrid"]
    p = live.params()
    o = {"id": "BUY-12-02 15:05", "placed_t": T0, "expiry_t": T0 + 120 * core.MIN}
    assert live.prefilter(o, T0, {"events": []}, [], [], cfg, p) is None
    assert "news" in live.prefilter(o, T0, {"events": [{"ms": T0 + 20 * core.MIN, "title": "CPI"}]}, [], [], cfg, p)
    assert "cooldown" in live.prefilter(o, T0, {"events": []}, [T0 - 10 * core.MIN], [], cfg, p)
    assert "fires today" in live.prefilter(o, T0, {"events": []}, [T0 - (i + 1) * 30 * core.MIN for i in range(6)], [], cfg, p)
    assert "sent already" in live.prefilter(o, T0, {"events": []}, [], [o["id"]], cfg, p)
    lunch = core.ny_ms(datetime(2026, 12, 2, 19, 10))
    assert live.prefilter({**o, "placed_t": lunch, "expiry_t": lunch + 120 * core.MIN}, lunch, {"events": []}, [], [], cfg, p) == "NY lunch"
    night = core.ny_ms(datetime(2026, 12, 2, 22, 0))
    assert "window" in live.prefilter({**o, "placed_t": night, "expiry_t": night + 60 * core.MIN}, night, {"events": []}, [], [], cfg, p)
    text = live.payload("c1", {"entry": 1}, {"meta": {}, "pdas": {"M1": ["x" * 70_000]}})
    assert len(text) <= 65_536 and json.loads(text)["context"] == {"meta": {}}


def check_fire():
    calls = []

    def post(url, token, text):
        calls.append(text)
        if len(calls) == 1:
            raise urllib.error.HTTPError(url, 429, "busy", {"Retry-After": "0"}, None)
        return {"claude_code_session_id": "s1", "claude_code_session_url": "https://claude.ai/code/s1"}

    live.post = post
    res = asyncio.run(live.fire("u", "t", "{}"))
    assert res == {"ok": True, "session_id": "s1", "session_url": "https://claude.ai/code/s1"} and len(calls) == 2

    def broken(url, token, text):
        calls.append(text)
        raise TimeoutError("timed out")  # the session may exist: never retried

    calls.clear()
    live.post = broken
    assert not asyncio.run(live.fire("u", "t", "{}"))["ok"] and len(calls) == 1


def check_step():
    """One M5 close in hybrid mode on the real candles: candidate c) is found at 15:45 and sent, then its outcome."""
    m5, m15, h1 = tc.load("M5"), tc.load("M15"), tc.load("H1")
    log_path = Path(tempfile.mkdtemp()) / "hybrid.jsonl"
    sent = []

    async def candles(symbol, tf, count):
        return {"M5": m5, "M15": m15, "H1": h1, "M1": m5}[tf]  # M5 stands in for M1 here

    async def quote(symbol):
        return 2, 3650.10, 3650.40

    async def snapshot(symbol):
        return {"meta": {"symbol": symbol}}

    async def news(now):
        return {"news_status": "ok", "events": []}

    async def fire(url, token, text):
        sent.append((url, token, json.loads(text)))
        return {"ok": True, "session_id": "s", "session_url": "https://claude.ai/code/s"}

    live.fire = fire
    d = SimpleNamespace(quote=quote, candles=candles, snapshot=snapshot, news=news, state={}, save=lambda: None,
                        log_path=log_path, env={"CLAUDE_TASK_URL": "https://api", "CLAUDE_TASK_TOKEN": "tok"}.get)
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 15, 50))))
    assert len(sent) == 1, sent
    body = sent[0][2]
    assert body["candidate_id"] == "XAUUSD-1202-1545-BUY" and body["context"] == {"meta": {"symbol": "XAUUSD"}}
    cand = body["candidate"]
    assert (cand["entry"], cand["fvg"]["zone"], cand["placed"]) == (3645.42, [3639.91, 3645.42], "12-02 15:45 MT5 (14:45 Tirana)")
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 15, 55))))
    assert len(sent) == 1  # never twice
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 17, 30))))
    events = [json.loads(x) for x in log_path.read_text().splitlines()]
    assert [e["event"] for e in events if e["candidate_id"] == "XAUUSD-1202-1545-BUY"] == ["candidate", "fire", "outcome"]
    outcome = events[-1]
    assert (outcome["status"], outcome["fill"]) == ("TP", "12-02 16:20"), outcome
    total, samples = d.state["spreads"]["15"]  # the hour-of-day spread table: 15:50 and 15:55
    assert samples == 2 and round(total, 6) == 0.6


if __name__ == "__main__":
    check_engine()
    check_daily_limits()
    check_reference_examples()
    check_prefilter()
    check_fire()
    check_step()
    print("bot checks passed")
