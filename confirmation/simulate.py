"""Offline replay: the same agents, state machine and dedup rules on recorded M1 candles; no network, no Telegram.
The default is 4 Dec 2026 (fixtures/XAUUSD_M1_2026-12-04.csv) with the operator's v6 Scenario A (it worked) and B
(price ran through its SL), the day test_v6.py replays.

    python -m confirmation.simulate
    python -m confirmation.simulate --csv day.csv --start 14:30 --trend down \\
        --setup '{"side": "LONG", "zone_low": 3708, "zone_high": 3715, "entry": 3712, "sl": 3695, "tps": [3745, 3779]}'

The candles are Bid M1 rows t,open,high,low,close,volume (t = UTC ms), as GET /raw/<secret>/history serves them. The
live Bid of the replay is the last closed M1 close, the Ask Bid + --spread; the news calendar is unavailable."""
import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import v13
import v6

from . import from_v6, from_v13, register, state, step
from .config import Config
from .contract import MIN, group, hm
from .market import snapshot

REPO = Path(__file__).resolve().parent.parent
DEMO_CSV = REPO / "fixtures" / "XAUUSD_M1_2026-12-04.csv"
DEMO = [("A", dict(side="LONG", zone_low=3708, zone_high=3715, entry=3712, sl=3695, tps=[3745, 3779], invalidation=0,
                   name="")),
        ("B", dict(side="SHORT", zone_low=3779, zone_high=3787, entry=3783, sl=3792, tps=[3745, 3712],
                   invalidation=0, name=""))]
DEMO_V13 = dict(side="LONG", kurthi_extreme=3706, entry_zone_low=3708, entry_zone_high=3715, sl=3700,
                tps=[3745, 3779, 3790], invalidation=3706, bsl_levels=[3760], ssl_levels=[3702.4, 3698])


def load(path):
    return [(int(float(r["t"])), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
             float(r["volume"])) for r in csv.DictReader(open(path))]


def _loop(m1, box, start, end, step_s, trend, spread, cfg, symbol, digits):
    closed = lambda t: [b for b in m1 if b[0] + MIN <= t]  # noqa: E731
    timeline, t = [], start
    while t < end and any(r["state"] not in state.TERMINAL or r.get("follow") for r in box["records"].values()):
        bars = closed(t)
        m5 = [b for b in group(bars, 5) if b[0] + 5 * MIN <= t]
        h1 = [b for b in group(bars, 60) if b[0] + 60 * MIN <= t]
        snap = snapshot(symbol, t, digits, bars[-1][4], bars[-1][4] + spread, bars[-2000:], m5[-2000:], trend, None,
                        [spread] * 30, h1)
        before = {k: (r["state"], r["decision"]) for k, r in box["records"].items()}
        step(box, {symbol: snap}, cfg, t)
        timeline += [(t, k, r["state"], r["decision"], r["score"]) for k, r in box["records"].items()
                     if before.get(k) != (r["state"], r["decision"])]
        t += step_s * 1000
    return timeline


def replay(m1, scenarios, start, end, step_s=10, trend=True, spread=0.25, cfg=None, symbol="XAUUSD", digits=2):
    """Registers the scenarios through v6.register (the watch_v6 checks) at `start`, then runs the confirmation every
    step_s seconds until `end` or until every setup is finished and nothing is followed any more.
    -> (box, [(ms, setupId, state, decision, score)], v6's text)."""
    cfg = cfg or Config(enabled=True, mode="simulation")
    root, box = {}, {"records": {}, "outbox": []}
    bid = [b for b in m1 if b[0] + MIN <= start][-1][4]
    watch_text = v6.register(root, symbol, digits, bid, scenarios, start)
    watch = root["v6"]["watches"][symbol]
    for sc in watch["scenarios"]:
        rec, rep = register(box, from_v6(symbol, watch, sc), start, cfg)
        if rec is None:
            raise ValueError(f"{sc['slot']}: {rep['summary']}")
    return box, _loop(m1, box, start, end, step_s, trend, spread, cfg, symbol, digits), watch_text


def replay_v13(m1, setup, start, end, step_s=10, trend=True, spread=0.25, cfg=None, symbol="XAUUSD", digits=2):
    """Registers a V13 Zero Float setup through v13.register (the watch_v13 checks) at `start`, then runs the
    confirmation every step_s seconds until `end` or until finished. -> (box, timeline, v13's text)."""
    cfg = cfg or Config(enabled=True, mode="simulation")
    root, box = {}, {"records": {}, "outbox": []}
    bid = [b for b in m1 if b[0] + MIN <= start][-1][4]
    kw = dict({"invalidation": setup["kurthi_extreme"], "bsl_levels": [], "ssl_levels": []}, **setup)
    watch_text = v13.register(root, symbol, digits, bid, start, **kw)
    st = root["v13"]["setups"][-1]
    rec, rep = register(box, from_v13(symbol, st), start, cfg)
    if rec is None:
        raise ValueError(f"V13: {rep['summary']}")
    return box, _loop(m1, box, start, end, step_s, trend, spread, cfg, symbol, digits), watch_text


def main():
    p = argparse.ArgumentParser(description="Replay the multi-agent confirmation on recorded M1 candles (no Telegram).")
    p.add_argument("--csv", default=str(DEMO_CSV), help="M1 Bid candles: t,open,high,low,close,volume (t = UTC ms)")
    p.add_argument("--setup", action="append", help="a v6 scenario as JSON (watch_v6 fields: side, zone_low, "
                   "zone_high, entry, sl, tps, invalidation); repeat for B. Default: the 4 Dec 2026 Scenario A and B")
    p.add_argument("--v13", nargs="?", const="demo", help="replay a V13 setup as JSON (watch_v13 fields), or 'demo'")
    p.add_argument("--start", default="15:11", help="registration time HH:MM UTC on the file's first day")
    p.add_argument("--step", type=int, default=10, help="seconds between evaluations (live: 1)")
    p.add_argument("--trend", choices=("up", "down", "none"), default="up", help="the H4 trend during the replay")
    p.add_argument("--spread", type=float, default=0.25)
    p.add_argument("--symbol", default="XAUUSD")
    a = p.parse_args()
    m1 = load(a.csv)
    day = datetime.fromtimestamp(m1[0][0] / 1000, timezone.utc)
    h, m = map(int, a.start.split(":"))
    start = int(day.replace(hour=h, minute=m, second=0).timestamp() * 1000)
    trend = {"up": True, "down": False, "none": None}[a.trend]
    if a.v13:
        v13_setup = DEMO_V13 if a.v13 == "demo" else json.loads(a.v13)
        box, timeline, watch_text = replay_v13(m1, v13_setup, start, m1[-1][0] + MIN, a.step, trend, a.spread,
                                               symbol=a.symbol)
    else:
        scenarios = [(slot, dict({"invalidation": 0, "name": ""}, **json.loads(s)))
                     for slot, s in zip("AB", a.setup)] if a.setup else DEMO
        box, timeline, watch_text = replay(m1, scenarios, start, m1[-1][0] + MIN, a.step, trend, a.spread,
                                           symbol=a.symbol)
    print(watch_text, "\n\nTimeline (state changes):")
    for t, k, st, d, score in timeline:
        label = k.split(":")[-1]
        print(f"  {hm(t)}  {label}  {st:<26} {d or '':<12} score {score}")
    pending = list(box["outbox"]) + list(box.get(state.CONSOLIDATED_V13_OUTBOX) or [])
    print(f"\n{len(pending)} Telegram message(s) (simulation: not sent):")
    for t, text in pending:
        print(f"\n--- queued {hm(t)} ---\n{text}")


if __name__ == "__main__":
    main()
