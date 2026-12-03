"""Hybrid mode (docs/TASK_bot.md §6H), a background task of the MCP server: on every M5 close strategy v1.1 runs on the
cached XAUUSD candles. A new candidate (the limit order the rules place) that passes the pre-filters wakes the
operator's Claude scheduled task (CLAUDE_TASK_URL / CLAUDE_TASK_TOKEN) with the candidate and a get_sniper_context
snapshot; Claude answers in Telegram through the send_telegram tool. Every candidate, fire, answer and outcome is a
line of hybrid.jsonl (with strategy_version); every Monday 08:00 (Durrës) the week's summary goes to Telegram.
It never places an order: there is no order code, and config trading.enabled stays false."""
import asyncio
import bisect
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import fields
from datetime import datetime, timedelta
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
VERSION = str(CONFIG["strategy"].get("version", "1"))
RULES = ("Strategy v1.1 (deterministic): a liquidity pool is swept, an M5 close breaks the last opposing swing before "
         "the sweep extreme X (CHoCH) within 12 M5 candles, with a displacement candle (range >= 2 ATR10); the "
         "limit sits 0.10 ATR14(M15) before the near edge of the first unfilled FVG the move left, never deeper. SL "
         "beyond the FVG far edge + spread + 0.25 ATR14(M15); TP 2R. bid_levels are Bid prices for both sides; mt5 "
         "= the MT5 order prices (BUY entry + spread, SELL SL and TP + spread): copy those. Cancel at expiry; or when "
         "a closed M5 candle came within 0.2 ATR14(M15) of the entry and a later closed M5 candle went 0.5 ATR14(M15) "
         "away from it without a fill (first test only); no fills within 30 min of high-impact USD news (see "
         "news_blackout: cancel the limit before it). Time: any hour except NY lunch 19-20 and 23:00-01:00 MT5; the "
         "V17 windows are context, not a filter.")


def params(cfg=None):
    """strategy.Params from config.yaml's strategy section."""
    cfg = CONFIG["strategy"] if cfg is None else cfg
    return strategy.Params(**{f.name: cfg[f.name] for f in fields(strategy.Params) if f.name in cfg})


def tirana(ms):
    return datetime.fromtimestamp(ms / 1000, TIRANA).strftime("%H:%M")


def record(path, event, now=None):
    """One line of hybrid.jsonl: MT5 time, ms, the strategy version, the event."""
    now = int(time.time() * 1000) if now is None else now
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"at": core.when(now), "ms": now, "strategy_version": VERSION, **event}, ensure_ascii=False) + "\n")


def mt5_prices(o, spread, p):
    """The MT5 order prices. v1.1: every level is Bid for both sides, so BUY entry + spread, SELL SL / TP + spread."""
    add, buy = (spread if p.bid_levels else 0.0), o["side"] == "BUY"
    r = lambda x, plus: None if x is None else round(x + plus, 2)  # noqa: E731
    return {"entry": r(o["entry"], add if buy else 0), "sl": r(o["sl"], 0 if buy else add), "tp": r(o["tp"], 0 if buy else add),
            "tp1_half": r(o["tp1"], 0 if buy else add), "spread_used": round(spread, 2)}


def windows_between(start, end):
    """The V17 windows met from start to end (5-minute steps), in order."""
    seen = {}
    for t in range(start, end, 5 * core.MIN):
        for name in core.windows_at(t):
            seen.setdefault(name, None)
    return list(seen)


def candidate(o, symbol, spread, p=None, news=()):
    """The order as the scheduled task reads it: MT5 times (and Tirana), Bid levels and MT5 order prices, the V17
    windows, and the news blackouts (high-impact USD ±30 min) before it expires."""
    p = params() if p is None else p
    w = core.when
    blackout = [{"news": e["title"], "no fills": f"{w(e['ms'] - 30 * core.MIN)} → {w(e['ms'] + 30 * core.MIN)} MT5 "
                 f"({tirana(e['ms'] - 30 * core.MIN)} → {tirana(e['ms'] + 30 * core.MIN)} Tirana)"}
                for e in news if o["placed_t"] - 30 * core.MIN <= e["ms"] <= o["expiry_t"] + 30 * core.MIN]
    return {"strategy_version": VERSION, "symbol": symbol, "side": o["side"], "type": f"{o['side']} LIMIT", "pools": o["pools"],
            "sweep": {"first_breach": w(o["breach_t"]), "X": round(o["x"], 2), "X_time": w(o["x_t"])},
            "choch": {"time": w(o["choch_t"]), "level": round(o["choch_level"], 2)}, "displacement": w(o["disp_t"]),
            "fvg": {"tf": o["fvg"]["tf"], "zone": [round(o["fvg"]["lo"], 2), round(o["fvg"]["hi"], 2)],
                    "c1": w(o["fvg"]["c1_t"])},
            "bid_levels": {"entry": round(o["entry"], 2), "sl": round(o["sl"], 2), "tp": round(o["tp"], 2),
                           "tp1_half": o["tp1"] and round(o["tp1"], 2)},
            "mt5": mt5_prices(o, spread, p), "risk_points": round(o["risk"], 2),
            "atr14_m15": round(o["a"], 2), "day_bias": o["bias"],
            "placed": f"{w(o['placed_t'])} MT5 ({tirana(o['placed_t'])} Tirana)",
            "expires": f"{w(o['expiry_t'])} MT5 ({tirana(o['expiry_t'])} Tirana)",
            "windows": core.windows_at(o["placed_t"]), "windows_until_expiry": windows_between(o["placed_t"], o["expiry_t"]),
            "news_blackout": blackout, "price_basis": "mt5 = the MT5 order prices: copy them as they are"}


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
    news = await d.news(now)
    events = news.get("events", []) if news.get("news_status") == "ok" else []
    bars = {}
    for tf, count, minutes in (("M5", 1500, 5), ("M15", 600, 15), ("H1", 240, 60), ("M1", 3000, 1)):
        bars[tf] = [b for b in await d.candles(symbol, tf, count) if b[0] + minutes * core.MIN <= now]
    for o in strategy.detect(bars["M5"], bars["M15"], bars["H1"], p, spread=spread):
        if o["id"] in st["seen"] or o["placed_t"] < now - 10 * core.MIN:
            continue
        st["seen"][o["id"]] = o["placed_t"]
        cid = f"{symbol}-{core.server_time(o['placed_t']):%m%d-%H%M}-{o['side']}"
        cand = candidate(o, symbol, spread, p, events)
        lo, hi = o["fvg"]["lo"], o["fvg"]["hi"]
        reason = "price inside the zone" if bid and lo <= bid <= hi else None
        reason = reason or prefilter(o, now, news, st["fires"], st["sweeps"], cfg, p)
        if news.get("news_status") != "ok":
            cand["news_status"] = "unavailable: check the news yourself"
        record(d.log_path, {"event": "candidate", "candidate_id": cid, "candidate": cand, "skip": reason}, now)
        st["open"].append({"cid": cid, "order": o})
        if reason:
            continue
        url, token = d.env("CLAUDE_TASK_URL"), d.env("CLAUDE_TASK_TOKEN")
        if not (url and token):
            record(d.log_path, {"event": "not fired", "candidate_id": cid, "why": "CLAUDE_TASK_URL / CLAUDE_TASK_TOKEN not set"}, now)
            continue
        context = await d.snapshot(symbol)
        res = await fire(url, token, payload(cid, cand, context))
        record(d.log_path, {"event": "fire", "candidate_id": cid, **res}, now)
        if res["ok"]:
            st["fires"].append(now)
            st["sweeps"].append(o["id"])
        else:  # an HTTP error or a timeout: the operator must know Claude was not woken
            await d.telegram(f"Boti: thirrja e Opus-it dështoi – {res['error']}")
    t1 = [b[0] for b in bars["M1"]]
    for item in list(st["open"]):  # what price did: the same engine as the backtest
        o = item["order"]
        res = simulate(o, bars["M1"], bisect.bisect_left(t1, o["placed_t"]), p, sorted(e["ms"] for e in events) if events else None) \
            if t1 and t1[0] <= o["placed_t"] else None
        if res and res["status"] in FINAL or now - o["placed_t"] > 3 * 86_400_000:
            item_res = res or {"status": "no M1 history"}
            record(d.log_path, {"event": "outcome", "candidate_id": item["cid"], "status": item_res["status"],
                                "r": item_res.get("r") and round(item_res["r"], 3),
                                "fill": item_res.get("fill_t") and core.when(item_res["fill_t"]),
                                "mae_points": item_res.get("mae") and round(item_res["mae"], 2)}, now)
            st["open"].remove(item)
    week = now - 7 * 86_400_000
    st["seen"] = {k: v for k, v in st["seen"].items() if v > week}
    st["fires"] = [f for f in st["fires"] if f > week]
    st["sweeps"] = st["sweeps"][-50:]
    st["last_step"] = now
    d.save()


def status(d, now):
    """bot_status: the last M5 step, today's candidates and Claude calls (the MT5 trading day), the calls left today."""
    day = core.bucket(now, "D1")
    start = core.ny_ms(day)
    lines = []
    if d.log_path.exists():  # ponytail: reads the whole log; keep only the tail if it grows past a few MB
        for raw in d.log_path.read_text().splitlines():
            try:
                x = json.loads(raw)
            except ValueError:
                continue
            if x.get("ms", 0) >= start:
                lines.append(x)
    at = lambda ms: ms and f"{core.when(ms)} MT5 ({tirana(ms)} Tirana)"  # noqa: E731
    fires = {x["candidate_id"]: x for x in lines if x.get("event") == "fire"}
    unsent = {x["candidate_id"] for x in lines if x.get("event") == "not fired"}
    st, err = d.state.get("hybrid", {}), d.state.get("hybrid_error")
    last = st.get("last_step")

    def claude(cid, skip):
        if skip:
            return "not sent"
        if cid in unsent:
            return "not sent: CLAUDE_TASK_URL / CLAUDE_TASK_TOKEN not set"
        f = fires.get(cid)
        return "sent" if f and f.get("ok") else f"call failed: {f.get('error')}" if f else "pending"

    used = sum(core.bucket(f, "D1") == day for f in st.get("fires", []))
    return {
        "strategy_version": VERSION, "trading_enabled": CONFIG["trading"]["enabled"],
        "claude_configured": bool(d.env("CLAUDE_TASK_URL") and d.env("CLAUDE_TASK_TOKEN")),
        "now": at(now), "trading_day": f"{day:%m-%d}",
        "last_step": at(last), "minutes_since_last_step": last and round((now - last) / core.MIN, 1),
        "last_step_error": err and {"at": at(err["ms"]), "error": err["error"]},
        "candidates_today": [{"candidate_id": x["candidate_id"], "placed": x["candidate"].get("placed"),
                              "side": x["candidate"].get("side"), "skip": x.get("skip"),
                              "claude": claude(x["candidate_id"], x.get("skip"))}
                             for x in lines if x.get("event") == "candidate"],
        "claude_calls_today": [{"candidate_id": cid, "at": at(f["ms"]), "ok": f.get("ok"),
                                **({"session_url": f.get("session_url")} if f.get("ok") else {"error": f.get("error")})}
                               for cid, f in fires.items()],
        "calls_left_today": max(0, CONFIG["hybrid"]["max_fires_per_day"] - used),
    }


def last_monday_8(now):
    """The latest Monday 08:00 Durrës (Tirana) time at or before now."""
    local = datetime.fromtimestamp(now / 1000, TIRANA)
    monday = (local - timedelta(days=local.weekday())).replace(hour=8, minute=0, second=0, microsecond=0)
    return monday if local >= monday else monday - timedelta(days=7)


def verdict(text):
    """Claude's answer: rejected (NO TRADE ...), accepted (ORDER ...) or no answer."""
    text = (text or "").upper()
    return "rejected" if "NO TRADE" in text else "accepted" if "ORDER" in text else "no answer"


def weekly_text(lines, start, end):
    """The Telegram summary of the candidates placed in [start, end), from hybrid.jsonl lines. R = the candidate's
    own result under the bot's rules (filled limits only)."""
    cands, fired, answers, outcomes = {}, set(), {}, {}
    for x in lines:
        cid, ev = x.get("candidate_id"), x.get("event")
        if ev == "candidate" and start <= x.get("ms", 0) < end:
            cands[cid] = x
        elif ev == "fire" and x.get("ok"):
            fired.add(cid)
        elif ev == "claude answer":
            answers[cid] = x.get("text")
        elif ev == "outcome":
            outcomes[cid] = x
    group = {cid: (verdict(answers.get(cid)) if cid in fired else "not sent") for cid in cands}

    def line(ids):
        rs = [outcomes[c]["r"] for c in ids if outcomes.get(c, {}).get("r") is not None]
        text = f"{len(ids)} kandidatë · {len(rs)} trade · {sum(rs):+.1f}R"
        return text + (f" · fitore {100 * sum(r > 0 for r in rs) / len(rs):.0f}%" if rs else "")

    def r_of(ids):
        return sum(outcomes[c]["r"] for c in ids if outcomes.get(c, {}).get("r") is not None)

    fmt = lambda ms: datetime.fromtimestamp(ms / 1000, TIRANA).strftime("%d.%m %H:%M")  # noqa: E731
    versions = sorted({str(x.get("strategy_version", "?")) for x in cands.values()}) or [VERSION]
    by = {k: [c for c, g in group.items() if g == k] for k in ("accepted", "rejected", "no answer", "not sent")}
    out = [f"📊 Boti XAUUSD — raporti javor (v{', v'.join(versions)})",
           f"{fmt(start)} → {fmt(end)} (ora e Durrësit)", "",
           f"Kandidatë: {len(cands)} · te Claude: {len(cands) - len(by['not sent'])} · të ndalur nga boti: {len(by['not sent'])}",
           f"Claude: pranoi {len(by['accepted'])} · refuzoi {len(by['rejected'])} · pa përgjigje {len(by['no answer'])}",
           f"Pa rezultat ende: {sum(c not in outcomes for c in cands)}", "",
           "R sipas rregullave të botit (vetëm limit-et e mbushura):",
           f"✅ Të pranuarit: {line(by['accepted'])}", f"❌ Të refuzuarit: {line(by['rejected'])}",
           f"Σ Të gjithë: {line(list(cands))}"]
    windows = {}
    for cid, x in cands.items():
        for name in (x.get("candidate", {}).get("windows") or core.windows_at(x["ms"])) or ["jashtë dritareve V17"]:
            windows.setdefault(name, []).append(cid)
    if windows:
        out += ["", "Sipas dritareve (ora e vendosjes; një kandidat mund të jetë në disa):"]
        out += [f"• {name}: {len(ids)} · pranuar {r_of([c for c in ids if group[c] == 'accepted']):+.1f}R · refuzuar "
                f"{r_of([c for c in ids if group[c] == 'rejected']):+.1f}R · të gjithë {r_of(ids):+.1f}R"
                for name, ids in sorted(windows.items(), key=lambda kv: -len(kv[1]))]
    out += ["", "R-ja është e kandidatit të botit; nëse e ndryshove hyrjen në MT5, rezultati yt ndryshon."]
    return "\n".join(out)


async def weekly(d, now):
    """Every Monday 08:00 Durrës: the previous 7 days to Telegram. The first one comes on the Monday after deploy."""
    due = last_monday_8(now)
    key = due.isoformat()
    if d.state.get("hybrid_report") is None:
        d.state["hybrid_report"] = key
        d.save()
        return
    if d.state["hybrid_report"] == key:
        return
    lines = []
    if d.log_path.exists():
        for raw in d.log_path.read_text().splitlines():
            try:
                lines.append(json.loads(raw))
            except ValueError:
                continue
    end = int(due.timestamp() * 1000)
    if await d.telegram(weekly_text(lines, end - 7 * 86_400_000, end)):
        d.state["hybrid_report"] = key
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
        now = int(time.time() * 1000)
        try:
            await step(d, now)
        except Exception as e:
            log.warning("hybrid step failed: %s", e)
            d.state["hybrid_error"] = {"ms": now, "error": str(e)[:300]}
        try:
            await weekly(d, now)
        except Exception as e:
            log.warning("hybrid weekly report failed: %s", e)
