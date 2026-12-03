"""Runnable check of strategy v1, the backtest engine and the hybrid mode (docs/TASK_bot.md): python test_bot.py"""
import asyncio
import bisect
import json
import tempfile
import urllib.error
from datetime import datetime
from pathlib import Path
from dataclasses import replace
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
    # (a test candle counts once it has closed, i.e. when the next candle starts)
    assert sim(order(), [(101, 100.5), (102.5, 100.6), (102, 101.5)])["status"] == "first test missed"
    assert sim(order(), [(103, 101), (101, 100.5), (102.5, 101), (102, 101.5)])["status"] == "first test missed"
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
    night = core.ny_ms(datetime(2026, 12, 2, 23, 10))  # v1.1 all_day: 23:00-01:00 is off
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

    async def telegram(text):
        alerts.append(text)
        return True

    alerts = []
    live.fire = fire
    d = SimpleNamespace(quote=quote, candles=candles, snapshot=snapshot, news=news, state={}, save=lambda: None,
                        log_path=log_path, env={"CLAUDE_TASK_URL": "https://api", "CLAUDE_TASK_TOKEN": "tok"}.get,
                        telegram=telegram)
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 15, 50))))
    status = live.status(d, core.ny_ms(datetime(2026, 12, 2, 15, 52)))  # bot_status
    assert (status["last_step"], status["minutes_since_last_step"], status["calls_left_today"]) == \
        ("12-02 15:50 MT5 (14:50 Tirana)", 2.0, 5), status
    assert status["candidates_today"] == [{"candidate_id": "XAUUSD-1202-1545-BUY", "placed": "12-02 15:45 MT5 (14:45 Tirana)",
                                           "side": "BUY", "skip": None, "claude": "sent"}], status
    assert status["claude_calls_today"] == [{"candidate_id": "XAUUSD-1202-1545-BUY", "at": "12-02 15:50 MT5 (14:50 Tirana)",
                                             "ok": True, "session_url": "https://claude.ai/code/s"}] and alerts == []
    assert len(sent) == 1, sent
    body = sent[0][2]
    assert body["candidate_id"] == "XAUUSD-1202-1545-BUY" and body["context"] == {"meta": {"symbol": "XAUUSD"}}
    cand = body["candidate"]
    assert cand["strategy_version"] == "1.1" and cand["fvg"]["zone"] == [3639.91, 3645.42]
    assert cand["placed"] == "12-02 15:45 MT5 (14:45 Tirana)" and cand["expires"] == "12-02 17:45 MT5 (16:45 Tirana)"
    bid, mt5 = cand["bid_levels"], cand["mt5"]
    assert 3646.1 < bid["entry"] < 3646.4, bid  # 0.10 ATR14(M15) before the zone top 3645.42
    assert abs(mt5["entry"] - (bid["entry"] + 0.30)) <= 0.011 and (mt5["sl"], mt5["tp"]) == (bid["sl"], bid["tp"])  # BUY: entry + spread
    assert "NY KZ" in cand["windows"] and "ICT macro 16:00" in cand["windows_until_expiry"] and cand["news_blackout"] == []
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 15, 55))))
    assert len(sent) == 1  # never twice
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 17, 30))))
    events = [json.loads(x) for x in log_path.read_text().splitlines()]
    assert [e["event"] for e in events if e["candidate_id"] == "XAUUSD-1202-1545-BUY"] == ["candidate", "fire", "outcome"]
    outcome = events[-1]
    assert (outcome["status"], outcome["fill"]) == ("TP", "12-02 16:20"), outcome
    assert {e["strategy_version"] for e in events} == {"1.1"} and all("ms" in e for e in events)
    total, samples = d.state["spreads"]["15"]  # the hour-of-day spread table: 15:50 and 15:55
    assert samples == 2 and round(total, 6) == 0.6


def check_failed_call():
    """A call to Claude that fails (HTTP error, timeout): a Telegram alert, and bot_status shows the error."""
    m5, m15, h1 = tc.load("M5"), tc.load("M15"), tc.load("H1")
    alerts = []

    async def candles(symbol, tf, count):
        return {"M5": m5, "M15": m15, "H1": h1, "M1": m5}[tf]

    async def quote(symbol):
        return 2, 3650.10, 3650.40

    async def snapshot(symbol):
        return {}

    async def news(now):
        return {"news_status": "ok", "events": []}

    async def telegram(text):
        alerts.append(text)
        return True

    async def failing(url, token, text):
        return {"ok": False, "error": "HTTP 500: boom"}

    live.fire = failing
    d = SimpleNamespace(quote=quote, candles=candles, snapshot=snapshot, news=news, state={}, save=lambda: None,
                        log_path=Path(tempfile.mkdtemp()) / "hybrid.jsonl", telegram=telegram,
                        env={"CLAUDE_TASK_URL": "https://api", "CLAUDE_TASK_TOKEN": "tok"}.get)
    asyncio.run(live.step(d, core.ny_ms(datetime(2026, 12, 2, 15, 50))))
    assert alerts == ["Boti: thirrja e Opus-it dështoi – HTTP 500: boom"], alerts
    status = live.status(d, core.ny_ms(datetime(2026, 12, 2, 15, 55)))
    assert status["candidates_today"][0]["claude"] == "call failed: HTTP 500: boom"
    assert status["claude_calls_today"] == [{"candidate_id": "XAUUSD-1202-1545-BUY", "at": "12-02 15:50 MT5 (14:50 Tirana)",
                                             "ok": False, "error": "HTTP 500: boom"}]
    assert status["calls_left_today"] == 6 and status["claude_configured"] and not status["trading_enabled"]


def check_v11_pricing():
    """v1.1: every level in Bid for both sides; the spread is paid once in the price, so BUY and SELL are mirrors."""
    p11 = strategy.Params(spread=0.2, commission=0.0, slippage=0.05, bid_levels=True, first_test_tf="M5")
    assert sim(order(), [(101, 100.5), (101, 100.0), (105, 101)], p11)["fill_t"] == T0 + core.MIN  # the Bid at 100
    assert sim(order(), [(101, 100.5), (101, 100.01)], p11)["fill_t"] is None
    assert sim(order(), [(101, 100.5), (101, 100.0)])["fill_t"] is None  # v1: the BUY needed the Bid at 99.8
    sell = order("SELL", 100, 102, 96)
    assert sim(sell, [(99.5, 99), (100, 99.5)], p11)["fill_t"] == T0 + core.MIN
    assert round(sim(order(), [(101, 100.5), (100.5, 97.9)], p11)["r"], 6) == -1.0  # a stop = 1R on both sides
    assert round(sim(sell, [(99.5, 99), (102.1, 99.5)], p11)["r"], 6) == -1.0
    assert sim(sell, [(99.5, 99), (100, 99.5), (101.9, 100)], p11)["status"] == "open at data end"  # SL 102 on the Bid
    assert sim(sell, [(99.5, 99), (100, 99.5), (101.9, 100)])["status"] == "SL"  # v1: on the Ask, 101.9 + 0.2
    buy_r = sim(order(), [(101, 99.9), (102, 100.5), (104, 101)], p11)["r"]
    sell_r = sim(sell, [(100.1, 99), (99.5, 98), (99, 96)], p11)["r"]
    assert round(buy_r, 6) == round(sell_r, 6) == round(3.8 / 2.25, 6), (buy_r, sell_r)  # 2R minus the spread
    assert live.mt5_prices(sell, 0.2, p11) == {"entry": 100.0, "sl": 102.2, "tp": 96.2, "tp1_half": None, "spread_used": 0.2}
    assert live.mt5_prices(order(), 0.2, p11)["entry"] == 100.2


def check_first_test_m5():
    """v1.1: the first test is judged on closed M5 candles; v1 judged every M1 candle."""
    p11 = strategy.Params(spread=0.2, commission=0.0, bid_levels=True, first_test_tf="M5")
    near_and_away = [(101, 100.6), (102.5, 101)] + [(101.5, 101)] * 3 + [(101, 99.9)]  # one M5 candle, then a fill
    assert sim(order(), near_and_away, p11)["fill_t"] == T0 + 5 * core.MIN
    assert sim(order(), near_and_away)["status"] == "first test missed"  # v1 on M1
    later = [(101, 100.6)] + [(101.5, 101)] * 4 + [(102.5, 101)] + [(101.5, 101)] * 4 + [(101, 99.9)]
    r = sim(order(), later, p11)  # near in the 1st M5 candle, 0.5 A away in the 2nd: cancelled at its close
    assert (r["status"], r["exit_t"]) == ("first test missed", T0 + 10 * core.MIN), r
    # the operator's example c (v1 reference setup, first test on M5): the 3645.42 limit fills 16:20, TP 3660.79 at 16:45
    m5, m15, h1 = tc.load("M5"), tc.load("M15"), tc.load("H1")
    p = strategy.Params(fvg_tf="M15", time_filter="kz+07-09", first_test_tf="M5")
    c = {o["id"]: o for o in strategy.detect(m5, m15, h1, p)}["BUY-12-02 15:05"]
    r = simulate(c, m5, bisect.bisect_left([b[0] for b in m5], c["placed_t"]), p)  # M5 stands in for M1
    assert (round(c["tp"], 2), r["status"], core.when(r["fill_t"]), core.when(r["exit_t"])) == \
        (3660.79, "TP", "12-02 16:20", "12-02 16:45"), r


def check_weekly():
    """Monday's Telegram summary from hybrid.jsonl: accepted / rejected / all, and by window."""
    start, end = T0 - 86_400_000, T0 + 86_400_000
    nykz = {"windows": ["NY KZ"]}
    lines = [{"event": "candidate", "candidate_id": c, "ms": T0, "strategy_version": "1.1", "candidate": nykz} for c in "abcd"]
    lines += [{"event": "candidate", "candidate_id": "old", "ms": T0 - 5 * 86_400_000, "candidate": nykz},  # weeks before
              {"event": "fire", "candidate_id": "a", "ok": True}, {"event": "fire", "candidate_id": "b", "ok": True},
              {"event": "fire", "candidate_id": "c", "ok": True},
              {"event": "claude answer", "candidate_id": "a", "text": "ORDER: BUY LIMIT · ENTRY 3646.53"},
              {"event": "claude answer", "candidate_id": "b", "text": "NO TRADE: lajme"},
              {"event": "outcome", "candidate_id": "a", "r": 1.9}, {"event": "outcome", "candidate_id": "b", "r": -1.0},
              {"event": "outcome", "candidate_id": "d", "r": 1.0}, {"event": "outcome", "candidate_id": "old", "r": 5}]
    text = live.weekly_text(lines, start, end)
    for want in ("raporti javor (v1.1)", "Kandidatë: 4 · te Claude: 3 · të ndalur nga boti: 1",
                 "Claude: pranoi 1 · refuzoi 1 · pa përgjigje 1", "Pa rezultat ende: 1",
                 "✅ Të pranuarit: 1 kandidatë · 1 trade · +1.9R · fitore 100%",
                 "❌ Të refuzuarit: 1 kandidatë · 1 trade · -1.0R · fitore 0%",
                 "Σ Të gjithë: 4 kandidatë · 3 trade · +1.9R · fitore 67%",
                 "• NY KZ: 4 · pranuar +1.9R · refuzuar -1.0R · të gjithë +1.9R"):
        assert want in text, (want, text)
    sent, state = [], {}
    log_path = Path(tempfile.mkdtemp()) / "hybrid.jsonl"
    log_path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")

    async def telegram(msg):
        sent.append(msg)
        return True

    d = SimpleNamespace(state=state, save=lambda: None, log_path=log_path, telegram=telegram)
    wednesday = int(datetime(2026, 12, 2, 12, 0, tzinfo=live.TIRANA).timestamp() * 1000)
    asyncio.run(live.weekly(d, wednesday))  # just deployed: the first report waits for Monday
    monday = int(datetime(2026, 12, 7, 8, 5, tzinfo=live.TIRANA).timestamp() * 1000)
    asyncio.run(live.weekly(d, monday - 10 * core.MIN))  # Monday 07:55: not yet
    assert sent == []
    asyncio.run(live.weekly(d, monday))
    asyncio.run(live.weekly(d, monday + 5 * core.MIN))  # once
    assert len(sent) == 1 and "30.11 08:00 → 07.12 08:00" in sent[0] and "Kandidatë: 4" in sent[0], sent


def check_hypotheses():
    """H5 / H6 / H7: options off by default, so v1.1 is unchanged."""
    m5, m15, h1 = tc.load("M5"), tc.load("M15"), tc.load("H1")
    p = live.params()
    base = strategy.detect(m5, m15, h1, p)
    h5 = strategy.detect(m5, m15, h1, replace(p, leg_half=True))

    def in_half(o):  # H5: the FVG bottom <= 50% of the leg X -> highest high before the order (SELL mirror)
        leg = [b for b in m5 if o["x_t"] <= b[0] < o["placed_t"]]
        if o["side"] == "BUY":
            return o["fvg"]["lo"] <= (o["x"] + max(b[2] for b in leg)) / 2
        return o["fvg"]["hi"] >= (o["x"] + min(b[3] for b in leg)) / 2

    assert [o["id"] for o in h5] == [o["id"] for o in base if in_half(o)], ([o["id"] for o in base], [o["id"] for o in h5])
    assert "BUY-12-02 15:05" in {o["id"] for o in h5}  # c): FVG 3639.91 below the leg's middle (3630.48 -> 3679.85)
    # H6: Asian range 02-07 H 105 / L 95; 09-12 traded above 105 AND below 95 on day 1, only above on day 2
    day1, day2 = datetime(2026, 12, 1), datetime(2026, 12, 2)
    bars = []
    for day, london in ((day1, [(100, 106, 99, 100), (100, 101, 94, 95)]), (day2, [(100, 106, 99, 100), (100, 101, 96, 97)])):
        bars += tc.candles([(100, 105, 95, 100)], 60, day.replace(hour=3))
        bars += tc.candles(london, 60, day.replace(hour=9))
    assert strategy.seek_destroy_blackouts(bars) == [(core.ny_ms(day1.replace(hour=14)), core.ny_ms(day1.replace(hour=18)))]
    blocked = [(T0 - 60 * core.MIN, T0 + 3 * 60 * core.MIN)]  # 14:00-18:00 around T0 = 15:00
    assert sim(order(), [(101, 99.7), (104.5, 101)])["status"] == "TP"
    assert simulate(order(), m1([(101, 99.7), (104.5, 101)]), 0, P, blackouts=blocked)["status"] == "seek & destroy: no fills 14-18"
    # H7: the lunch widened to 18:00-20:30
    at = lambda h, m: core.ny_ms(datetime(2026, 12, 2, h, m))  # noqa: E731
    wide, plain = strategy.TIME_FILTERS["all_day_lunch_18_2030"], strategy.TIME_FILTERS["all_day"]
    assert [strategy.in_windows(at(h, m), wide) for h, m in ((17, 59), (18, 30), (20, 15), (20, 30))] == [True, False, False, True]
    assert [strategy.in_windows(at(h, m), plain) for h, m in ((18, 30), (19, 30), (20, 15))] == [True, False, True]


def check_calendar_hypotheses():
    """v1.1-cal (the news calendar) and H1a / H1b / H2 / H3 / H4."""
    events = sorted([T0 + 20 * core.MIN, T0 - 5 * 86_400_000])  # a news 20 min after the fill time T0
    excl = replace(P, news="exclude")
    assert simulate(order(), m1([(101, 99.7), (104.5, 101)]), 0, excl, events)["status"] == "news excluded"
    assert simulate(order(), m1([(101, 99.7), (104.5, 101)]), 0, excl, [T0 + 31 * core.MIN])["status"] == "TP"
    # H3: yesterday against the day before, as (high, low)
    assert strategy.crt_side((110, 95), (112, 100), 105) == "BUY"  # took the low, closed back above it
    assert strategy.crt_side((110, 95), (112, 100), 98) == "SELL"  # took the low, closed below it
    assert strategy.crt_side((115, 101), (112, 100), 111) == "SELL" and strategy.crt_side((115, 101), (112, 100), 114) == "BUY"
    assert strategy.crt_side((115, 95), (112, 100), 105) is None  # both taken, they disagree
    assert strategy.crt_side((111, 101), (112, 100), 105) is None  # nothing taken
    m5, m15, h1 = tc.load("M5"), tc.load("M15"), tc.load("H1")
    p = live.params()
    t5 = [b[0] for b in m5]
    base = {o["id"]: o for o in strategy.detect(m5, m15, h1, p)}
    for kind in ("wick", "tbs"):  # H1a / H1b: the breaching M5 candle (and the next one)
        for o in strategy.detect(m5, m15, h1, replace(p, sweep_type=kind)):
            level, j = float(o["pools"][0].rsplit(" ", 1)[1]), t5.index(o["breach_t"])
            back = lambda c: c > level if o["side"] == "BUY" else c < level  # noqa: E731  closed back inside
            assert back(m5[j][4]) if kind == "wick" else (not back(m5[j][4]) and back(m5[j + 1][4])), (kind, o["id"])
    walls = strategy.htf_gaps(h1)

    def wall(o):  # H2: an untouched opposite H1/H4 FVG between the entry and the TP when the order was placed
        lo, hi, buy = min(o["entry"], o["tp"]), max(o["entry"], o["tp"]), o["side"] == "BUY"
        j = t5.index(o["placed_t"] - 5 * core.MIN)
        return any(side != (1 if buy else -1) and glo < hi and ghi > lo and
                   all((b[2] <= glo) if buy else (b[3] >= ghi) for b in m5[bisect.bisect_left(t5, c3):j + 1])
                   for c3, side, glo, ghi in walls if c3 <= o["placed_t"])

    kept = {o["id"] for o in strategy.detect(m5, m15, h1, replace(p, no_wall=True))}
    assert kept <= set(base) and all(wall(o) == (i not in kept) for i, o in base.items()), kept
    assert {o["id"] for o in strategy.detect(m5, m15, h1, replace(p, crt_bias=True))} <= set(base)
    # H4 on a synthetic 12-02: flat M1 candles (range 0.4) from 13:00; ATR14(M15) = 3
    day = datetime(2026, 12, 2)
    flat = [(100, 100.2, 99.8, 100)] * 90
    big = flat[:65] + [(100.1, 101.5, 100.1, 101.4), (101.4, 101.8, 100.6, 101.6)] + flat[67:]  # FVG 100.2-100.6 at 14:04
    small = big[:61] + [(100.1, 100.5, 100.1, 100.3), (100.3, 100.6, 100.3, 100.5)] + big[63:]  # an earlier weak FVG 14:00
    m15s = tc.candles([(100, 101.5, 98.5, 100)] * 16, 15, day.replace(hour=10))
    h1s = tc.candles([(100, 101, 99, 100)], 60, day.replace(hour=13))
    pdl = [(core.ny_ms(day.replace(hour=13, minute=30)), "SSL", "PDL", 99.0)]
    run_fp = lambda rows, taken: strategy.first_presented(tc.candles(rows, 1, day.replace(hour=13)), m15s, h1s, taken, p)  # noqa: E731
    (o,) = run_fp(big, pdl)
    assert (o["side"], o["fvg"]["lo"], o["fvg"]["hi"], core.when(o["placed_t"])) == ("BUY", 100.2, 100.6, "12-02 14:07")
    assert (round(o["entry"], 2), round(o["sl"], 2), round(o["tp"], 2)) == (100.9, 99.3, 104.1)  # e -0.10, SL +0.25 ATR, 2R
    assert run_fp(big, []) == [] and run_fp(big, [(pdl[0][0] - 40 * core.MIN, *pdl[0][1:])]) == []  # no pool in 60 min
    assert run_fp(small, pdl) == []  # the FIRST FVG of the window had a small middle body: no trade


if __name__ == "__main__":
    check_engine()
    check_daily_limits()
    check_reference_examples()
    check_prefilter()
    check_fire()
    check_step()
    check_failed_call()
    check_v11_pricing()
    check_first_test_m5()
    check_weekly()
    check_hypotheses()
    check_calendar_hypotheses()
    print("bot checks passed")
