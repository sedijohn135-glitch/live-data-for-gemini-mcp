"""A delivered REAL CONFIRMATION must be followed to its TPs / SL."""
import asyncio

import main

MIN = 60_000


class DB:
    def __init__(self, side):
        lv = ("99", "102", "104") if side == "LONG" else ("101", "98", "96")
        self.row = {"dedup_key": "k1", "sl": lv[0], "tp1": lv[1], "tp2": lv[2], "tp3": None, "spread": "0.2",
                    "primary_model_name": "m", "conviction": "A"}

    def list_signals(self, setup_id):
        return [self.row]


def run(monkeypatch, side, candles):
    sent = []

    async def tg(text):
        sent.append(text)

    async def bars(symbol, tf, n):
        return [(MIN * (i + 1), o, h, lo, c, 1) for i, (o, h, lo, c) in enumerate(candles)]

    async def quote(symbol):
        return 2, 100.0, 100.2

    monkeypatch.setitem(main.state, "journal", [])
    monkeypatch.setattr(main, "telegram", tg)
    monkeypatch.setattr(main, "quote", quote)
    monkeypatch.setattr(main.ct, "bars", bars)
    monkeypatch.setattr(main, "save", lambda: None)
    item = {"dedup_key": "k1", "setup_id": "s", "symbol": "XAUUSD", "side": side, "candidate_exec_price": "100"}
    main.follow_unified_entry(DB(side), item, {"dispatch_quote": "100"}, 1000)
    main.follow_unified_entry(DB(side), item, None, 1000)  # never twice
    assert len(main.state["journal"]) == 1
    e = main.state["journal"][0]
    asyncio.run(main.follow(e, MIN * (len(candles) + 1)))
    return e, sent


def test_long_hits_both_targets(monkeypatch):
    e, sent = run(monkeypatch, "LONG", [(100, 102.5, 100, 102), (102, 104.5, 101, 104)])
    assert e["status"] == "closed" and len(sent) == 2 and "TP1" in sent[0] and "TP2" in sent[1]


def test_long_stop(monkeypatch):
    e, sent = run(monkeypatch, "LONG", [(100, 100.5, 98.9, 99)])
    assert e["status"] == "closed" and len(sent) == 1 and "SL u prek" in sent[0]


def test_short_stop_counts_the_ask(monkeypatch):
    e, sent = run(monkeypatch, "SHORT", [(100, 100.85, 99.5, 100)])  # Bid high + spread 0.2 >= SL 101
    assert e["status"] == "closed" and "SL u prek" in sent[0]


def test_short_target_needs_the_ask(monkeypatch):
    e, sent = run(monkeypatch, "SHORT", [(100, 100.2, 97.9, 98)])  # Bid low 97.9, Ask 98.1 > TP1 98
    assert sent == [] and e["status"] == "entered"


def test_dispatch_spread_wins(monkeypatch):
    monkeypatch.setitem(main.state, "journal", [])
    monkeypatch.setattr(main, "save", lambda: None)
    item = {"dedup_key": "k1", "setup_id": "s", "symbol": "XAUUSD", "side": "SHORT", "candidate_exec_price": "100"}
    main.follow_unified_entry(DB("SHORT"), item, {"dispatch_quote": "100", "dispatch_spread": "0.5"}, 1000)
    assert main.state["journal"][0]["spread"] == 0.5


def test_setup_ages():
    col = {"sweep": {"sweep_ts_ms": 0}, "structure_shift": {"timestamp_ms": 10 * MIN}}
    assert main.setup_ages_min(col, 13 * MIN) == {"sweep_mss": 10.0, "mss_entry": 3.0}
    assert main.setup_ages_min(None, 0) is None
