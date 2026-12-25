"""Agent 9b · News: one process, the high-impact USD calendar around now. Never invents news: without a calendar it
says no data."""
from ..contract import MIN, NEVER, Spec, report

SPEC = Spec(
    name="NewsAgent", key="news",
    role="One process: high-impact USD news near now, from the calendar only (never invented).",
    prompt="""You are the News Agent. Your one process is the economic calendar: is a high-impact USD event close
enough to make the setup a gamble? If no news API exists, do not hallucinate news: with no calendar say no data, never
guess. The calendar covers USD events only, so a symbol without USD exposure is not applicable. You do not judge the
session, the spread, the candles or the setup; you never decide the entry.""",
    inputs=("setup", "now", "news"),
    forbidden=NEVER + ("invent or assume news events", "judge the session, the spread or the candles"),
    scoring="USD symbol (USD in the name, XAU*, BTC*): an event within 30 min before or after now -> BLOCK "
            "HIGH_IMPACT_NEWS (the config.yaml rule; a temporary block: WAIT); 30-90 min ahead -> NEWS_SOON, penalty "
            "25 (CAUTION, WAIT); none -> PASS. No calendar -> NEWS_DATA_UNAVAILABLE, not checked, no penalty. "
            "Another symbol -> NOT_APPLICABLE. Confidence 90 with a calendar on a USD symbol, else 80.",
    output={"newsStatus": "CLEAR | SOON | BLOCKED | NO_DATA | NOT_APPLICABLE", "penalty": "int: points this part "
            "takes off the old single Session/News/Spread voice"},
    recommendations=("WAIT", "NO_OPINION"),
)


def usd(symbol):
    return "USD" in symbol or symbol.startswith(("XAU", "BTC"))


def run(ctx):
    now, sym = ctx["now"], ctx["setup"]["symbol"]
    if not usd(sym):
        return report(SPEC, "NOT_APPLICABLE", 100, 80,
                      evidence_for=["news: the calendar covers USD events only, not this symbol"],
                      summary="news not applicable", newsStatus="NOT_APPLICABLE", penalty=0,
                      facts={"status": "NOT_APPLICABLE", "events": []})
    news = ctx["news"]
    if news is None:
        return report(SPEC, "PASS", 100, 80, evidence_against=["news: no calendar data, not checked"],
                      flags=["NEWS_DATA_UNAVAILABLE"], summary="news no data", newsStatus="NO_DATA", penalty=0,
                      facts={"status": "NO_DATA", "events": []})
    events = [{"ms": e["ms"], "title": e["title"]} for e in news]
    near = [e for e in events if abs(e["ms"] - now) <= 30 * MIN]
    soon = [e for e in events if 30 * MIN < e["ms"] - now <= 90 * MIN]
    if near:
        return report(SPEC, "BLOCK", 30, 90, evidence_against=[f"high-impact USD news within 30 min: "
                                                               f"{near[0]['title']}"],
                      flags=["HIGH_IMPACT_NEWS"], hard_block=True, summary="news blocked", recommendation="WAIT",
                      newsStatus="BLOCKED", penalty=0, facts={"status": "BLOCKED", "events": events})
    if soon:
        return report(SPEC, "CAUTION", 75, 90, evidence_against=[f"high-impact USD news in "
                                                                 f"{(soon[0]['ms'] - now) // MIN} min: "
                                                                 f"{soon[0]['title']}"],
                      flags=["NEWS_SOON"], summary="news soon", recommendation="WAIT", newsStatus="SOON", penalty=25,
                      facts={"status": "SOON", "events": events})
    return report(SPEC, "PASS", 100, 90, evidence_for=["no high-impact USD news within 90 min"], summary="news clear",
                  newsStatus="CLEAR", penalty=0, facts={"status": "CLEAR", "events": events})
