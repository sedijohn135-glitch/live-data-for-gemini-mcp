"""Agent 9d · Feed: one process, the freshness of the market data every other worker reads."""
from ..contract import MIN, NEVER, Spec, report

SPEC = Spec(
    name="FeedAgent", key="feed",
    role="One process: is the market data fresh (a closed M1 candle within the last 3 minutes)?",
    prompt="""You are the Feed Agent. Your one process is the freshness of the data the whole line reads: the age of
the last closed M1 candle. Without fresh candles (market closed, feed lag, a broken connection) every other worker
would judge yesterday's market, so you stop the entry until fresh data comes back. You do not judge the setup, the
news, the session or the spread; you never decide the entry.""",
    inputs=("dataAgeMs",),
    forbidden=NEVER + ("judge the setup, the news, the session or the spread", "assume the feed is fresh"),
    scoring="No candles at all, or the last closed M1 older than 3 min -> BLOCK MARKET_STALE (a temporary block: "
            "WAIT); else PASS. No penalty: a block caps the old single Session/News/Spread voice at 30. Confidence 80.",
    output={"dataAgeSec": "int or null", "penalty": "int: points this part takes off the old single "
            "Session/News/Spread voice (always 0)"},
    recommendations=("WAIT", "NO_OPINION"),
)


def run(ctx):
    age = ctx["dataAgeMs"]
    if age is None or age > 3 * MIN:
        why = ("no closed M1 candle for 3+ minutes: market closed or feed lag" if age is not None
               else "no candles at all")
        return report(SPEC, "BLOCK", 30, 80, evidence_against=[why], flags=["MARKET_STALE"], hard_block=True,
                      summary="feed stale", recommendation="WAIT",
                      dataAgeSec=None if age is None else age // 1000, penalty=0)
    return report(SPEC, "PASS", 100, 80, evidence_for=[f"fresh data: the last M1 closed {age // 1000} s ago"],
                  summary="feed fresh", dataAgeSec=age // 1000, penalty=0)
