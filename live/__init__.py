"""Hybrid mode (docs/TASK_bot.md §6H), a background task of the MCP server: on every M5 close strategy v1 runs on the
cached XAUUSD candles. A new candidate (the limit order the rules place) that passes the pre-filters wakes the
operator's Claude scheduled task (CLAUDE_TASK_URL / CLAUDE_TASK_TOKEN) with the candidate and a get_sniper_context
snapshot; Claude answers in Telegram through the send_telegram tool. Every candidate, fire, answer and outcome is a
line of hybrid.jsonl. It never places an order: there is no order code, and config trading.enabled stays false."""
import asyncio
import bisect
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import fields
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

import core
import strategy
from backtest.engine import simulate

log = logging.getLogger("hybrid")
CONFIG = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text())
TIRANA = ZoneInfo("Europe/Tirane")
BETA = "experimental-cc-routine-2026-04-01"
FINAL = {"expired", "first test missed", "tp touched", "fill outside the time filter", "news excluded", "SL", "BE", "TP"}
RULES = ("Strategy v1 (deterministic): a liquidity pool is swept, an M5 close breaks the last opposing swing before "
         "the sweep extreme X (CHoCH) within 12 M5 candles, with a displacement candle (range >= 2 ATR10); the "
         "limit sits at the near edge of the first unfilled FVG the move left. SL beyond the FVG far edge + spread "
         "+ 0.25 ATR14(M15); TP 2R. Cancel at expiry, or when price comes within 0.2 ATR14(M15) of the entry and "
         "then moves 0.5 ATR14(M15) away without filling (first test only). Prices are MT5 order prices as they are: "
         "a BUY limit fills when the Ask reaches it, BUY SL/TP on the Bid, SELL SL/TP on the Ask.")


def params(cfg=None):
    """strategy.Params from config.yaml's strategy section."""
    cfg = CONFIG["strategy"] if cfg is None else cfg
    return strategy.Params(**{f.name: cfg[f.name] for f in fields(strategy.Params) if f.name in cfg})


def tirana(ms):
    return datetime.fromtimestamp(ms / 1000, TIRANA).strftime("%H:%M")


def record(path, event):
    """One line of hybrid.jsonl."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"at": core.when(int(time.time() * 1000)), **event}, ensure_ascii=False) + "\n")


def candidate(o, symbol, spread):
    """The order as the scheduled task reads it: MT5 times (and Tirana), MT5 order prices."""
    w = core.when
    return {"symbol": symbol, "side": o["side"], "type": f"{o['side']} LIMIT", "pools": o["pools"],
            "sweep": {"first_breach": w(o["breach_t"]), "X": round(o["x"], 2), "X_time": w(o["x_t"])},
            "choch": {"time": w(o["choch_t"]), "level": round(o["choch_level"], 2)}, "displacement": w(o["disp_t"]),
            "fvg": {"tf": o["fvg"]["tf"], "zone": [round(o["fvg"]["lo"], 2), round(o["fvg"]["hi"], 2)],
                    "c1": w(o["fvg"]["c1_t"])},
            "entry": round(o["entry"], 2), "sl": round(o["sl"], 2), "tp": round(o["tp"], 2),
            "tp1_half": o["tp1"] and round(o["tp1"], 2), "risk_points": round(o["risk"], 2),
            "atr14_m15": round(o["a"], 2), "spread": round(spread, 2), "day_bias": o["bias"],
            "placed": f"{w(o['placed_t'])} MT5 ({tirana(o['placed_t'])} Tirana)",
            "expires": f"{w(o['expiry_t'])} MT5 ({tirana(o['expiry_t'])} Tirana)",
            "price_basis": "MT5 order prices: use them as they are"}


def prefilter(o, now, news, fires, sweeps, cfg, p):
    """Why the candidate is not sent to Claude, or None (§6H pre-filters)."""
    if 19 <= core.server_time(now).hour < 20:
        return "NY lunch"
    windows = strategy.TIME_FILTERS[p.time_filter]
    if not any(strategy.in_windows(t, windows) for t in range(o["placed_t"], o["expiry_t"], 5 * core.MIN)):
        return "it cannot fill inside a trading window before it expires"
    span = cfg["news_window_min"] * core.MIN
    for e in news.get("events", []):
        if abs(e["ms"] - now) <= span:
            return f"news within {cfg['news_window_min']} min: {e['title']}"
    day = core.bucket(now, "D1")
    today = [f for f in fires if core.bucket(f, "D1") == day]
    if len(today) >= cfg["max_fires_per_day"]:
        return f"{cfg['max_fires_per_day']} fires today already"
    if fires and now - max(fires) < cfg["cooldown_min"] * core.MIN:
        return f"cooldown: last fire {round((now - max(fires)) / core.MIN)} min ago"
    if o["id"] in sweeps:
        return "this sweep was sent already"
    return None


def post(url, token, text):
    request = urllib.request.Request(url, json.dumps({"text": text}).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "anthropic-version": "2023-06-01", "anthropic-beta": BETA,
        "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


async def fire(url, token, text):
    """Wake the scheduled task. Every successful call starts a new session and there is no idempotency key, so it
    retries only on 429 (after Retry-After) and 503; any other failure, a timeout too, is not retried."""
    for attempt in range(3):
        try:
            res = await asyncio.to_thread(post, url, token, text)
            return {"ok": True, "session_id": res.get("claude_code_session_id"),
                    "session_url": res.get("claude_code_session_url")}
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < 2:
                await asyncio.sleep(min(float(e.headers.get("Retry-After") or 30), 300))
                continue
            return {"ok": False, "error": f"HTTP {e.code}: {e.read()[:300].decode(errors='replace')}"}
        except Exception as e:
            return {"ok": False, "error": str(e)[:300]}
    return {"ok": False, "error": "still busy after 3 tries"}


def payload(cid, cand, context, limit=65_536):
    """The text for the task: the candidate, the rules and the get_sniper_context snapshot, within the limit."""
    body = {"candidate_id": cid, "candidate": cand, "rules": RULES, "context": context}
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    for key in ("pdas", "pools", "runs_today", "displacement", "strong_zones"):  # trim the snapshot if too long
        if len(text) <= limit:
            break
        context.pop(key, None)
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return text[:limit]


async def step(d, now):
    """One M5 close. d: the server's helpers (candles, quote, snapshot, news, env, state, save, log_path)."""
    cfg, p = CONFIG["hybrid"], params()
    symbol = cfg["symbol"]
    st = d.state.setdefault("hybrid", {"seen": {}, "fires": [], "sweeps": [], "open": []})
    digits, bid, ask = await d.quote(symbol)
    spread = (ask - bid) if bid and ask else p.spread
    if bid and ask:  # the hour-of-day spread table for the backtest costs
        cell = d.state.setdefault("spreads", {}).setdefault(str(core.server_time(now).hour), [0.0, 0])
        cell[0], cell[1] = cell[0] + spread, cell[1] + 1
    bars = {}
    for tf, count, minutes in (("M5", 1500, 5), ("M15", 600, 15), ("H1", 240, 60), ("M1", 3000, 1)):
        bars[tf] = [b for b in await d.candles(symbol, tf, count) if b[0] + minutes * core.MIN <= now]
    for o in strategy.detect(bars["M5"], bars["M15"], bars["H1"], p, spread=spread):
        if o["id"] in st["seen"] or o["placed_t"] < now - 10 * core.MIN:
            continue
        st["seen"][o["id"]] = o["placed_t"]
        cid = f"{symbol}-{core.server_time(o['placed_t']):%m%d-%H%M}-{o['side']}"
        cand = candidate(o, symbol, spread)
        lo, hi = o["fvg"]["lo"], o["fvg"]["hi"]
        reason = "price inside the zone" if bid and lo <= bid <= hi else None
        news = await d.news(now)
        reason = reason or prefilter(o, now, news, st["fires"], st["sweeps"], cfg, p)
        if news.get("news_status") != "ok":
            cand["news_status"] = "unavailable: check the news yourself"
        record(d.log_path, {"event": "candidate", "candidate_id": cid, "candidate": cand, "skip": reason})
        st["open"].append({"cid": cid, "order": o})
        if reason:
            continue
        url, token = d.env("CLAUDE_TASK_URL"), d.env("CLAUDE_TASK_TOKEN")
        if not (url and token):
            record(d.log_path, {"event": "not fired", "candidate_id": cid, "why": "CLAUDE_TASK_URL / CLAUDE_TASK_TOKEN not set"})
            continue
        context = await d.snapshot(symbol)
        res = await fire(url, token, payload(cid, cand, context))
        record(d.log_path, {"event": "fire", "candidate_id": cid, **res})
        if res["ok"]:
            st["fires"].append(now)
            st["sweeps"].append(o["id"])
    t1 = [b[0] for b in bars["M1"]]
    for item in list(st["open"]):  # what price did: the same engine as the backtest
        o = item["order"]
        res = simulate(o, bars["M1"], bisect.bisect_left(t1, o["placed_t"]), p) if t1 and t1[0] <= o["placed_t"] else None
        if res and res["status"] in FINAL or now - o["placed_t"] > 3 * 86_400_000:
            item_res = res or {"status": "no M1 history"}
            record(d.log_path, {"event": "outcome", "candidate_id": item["cid"], "status": item_res["status"],
                                "r": item_res.get("r") and round(item_res["r"], 3),
                                "fill": item_res.get("fill_t") and core.when(item_res["fill_t"]),
                                "mae_points": item_res.get("mae") and round(item_res["mae"], 2)})
            st["open"].remove(item)
    week = now - 7 * 86_400_000
    st["seen"] = {k: v for k, v in st["seen"].items() if v > week}
    st["fires"] = [f for f in st["fires"] if f > week]
    st["sweeps"] = st["sweeps"][-50:]
    d.save()


async def run(d):
    """Every M5 close (+3 s), while the cTrader connection is up."""
    if CONFIG["trading"]["enabled"]:
        log.error("config trading.enabled is true, but this build has no order code: nothing is traded")
    if not CONFIG["hybrid"]["enabled"]:
        return
    if not (d.env("CLAUDE_TASK_URL") and d.env("CLAUDE_TASK_TOKEN")):
        log.warning("CLAUDE_TASK_URL / CLAUDE_TASK_TOKEN not set: candidates are logged, Claude is not woken")
    while True:
        await asyncio.sleep(300 - time.time() % 300 + 3)
        if not d.ready():
            continue
        try:
            await step(d, int(time.time() * 1000))
        except Exception as e:
            log.warning("hybrid step failed: %s", e)
