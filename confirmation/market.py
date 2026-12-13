"""Market snapshots for the agents, built from main.py's own read-only helpers: the live cTrader quote, the candle
cache (history), the H4 trend (v6_trend) and the news calendar. Candles are fetched only when one should have
closed; the spread baseline is this process's own median; a failing symbol backs off (2 s doubling to 60 s) so
cTrader's history limit is never hammered and a dead feed never stops the other symbols. cTrader reconnects by
itself (ctrader.py); while it is down the loop waits."""
import logging
from collections import deque
from statistics import median

from .contract import MIN

log = logging.getLogger("confirmation")


def snapshot(symbol, now, digits, bid, ask, m1, m5, h4_up, news, spreads=(), h1=()):
    """The one market dict every evaluation reads (the simulation builds it the same way). m1 / m5 / h1: closed
    candles, oldest first (H4 and D1 are built from H1 as on the MT5 charts); news: [{'ms', 'title'}] or None when the
    calendar is unavailable."""
    return {"symbol": symbol, "now": now, "digits": digits, "bid": bid, "ask": ask,
            "spread": ask - bid if bid and ask else None, "m1": m1, "m5": m5, "h1": list(h1), "h4Up": h4_up,
            "news": news,
            "spreadBaseline": median(spreads) if len(spreads) >= 30 else None,
            "dataAgeMs": now - (m1[-1][0] + MIN) if m1 else None}


class Market:
    def __init__(self, deps, max_age_min):
        self.deps = deps
        self.count = min(2000, max_age_min + 150)  # M1 back to the registration, plus context
        self.cache = {}

    async def snapshot(self, symbol, now):
        """-> the snapshot, or None while the symbol backs off after a failure."""
        c = self.cache.setdefault(symbol, {"m1": [], "m5": [], "h1": [], "t1": 0, "t5": 0, "t60": 0, "h4": None,
                                           "h4_at": 0, "news": None, "news_at": 0, "spreads": deque(maxlen=720),
                                           "spread_at": 0, "fails": 0, "retry": 0})
        if now < c["retry"]:
            return None
        try:
            digits, bid, ask = await self.deps.quote(symbol)
            for tf, key, at, period, count in (("M1", "m1", "t1", MIN, self.count),
                                               ("M5", "m5", "t5", 5 * MIN, 2000),  # ~1 week for the Historian
                                               ("H1", "h1", "t60", 60 * MIN, 300)):  # H1: ~2.5 weeks of HTF context
                due = now // period * period - period  # the last candle that should have closed
                if (not c[key] or c[key][-1][0] < due) and now - c[at] >= 10_000:
                    c[at] = now
                    c[key] = [b for b in await self.deps.history(symbol, tf, count, bid, now) if b[0] + period <= now]
            if now - c["h4_at"] >= 15 * MIN:
                c["h4"], c["h4_at"] = await self.deps.trend(symbol, "LONG", bid, now), now
            if now - c["news_at"] >= MIN:
                got = await self.deps.news(now)
                c["news"], c["news_at"] = (got.get("events") if got.get("news_status") == "ok" else None), now
            if bid and ask and now - c["spread_at"] >= 10_000:
                c["spreads"].append(ask - bid)
                c["spread_at"] = now
            c["fails"] = 0
        except Exception as e:
            c["fails"] += 1
            c["retry"] = now + min(60_000, 1000 * 2 ** c["fails"])
            log.warning("confirmation market data %s (attempt %d, retry in %ds): %s", symbol, c["fails"],
                        (c["retry"] - now) // 1000, e)
            return None
        return snapshot(symbol, now, digits, bid, ask, c["m1"], c["m5"], c["h4"], c["news"], c["spreads"], c["h1"])
