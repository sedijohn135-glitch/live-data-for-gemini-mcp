"""Agent 9 · Session / News / Spread: external conditions that lower signal quality. Never invents news: without a
calendar it says no data."""
from datetime import datetime

from ..contract import MIN, NEVER, NY, Spec, report

SPEC = Spec(
    name="SessionNewsSpreadAgent", key="session",
    role="Detects external risk: session context, rollover, high-impact news (when a calendar exists), spread, "
         "stale data.",
    prompt="""You are the Session, News and Spread Agent. Your responsibility is to detect external risk conditions
that can reduce signal quality. If no news API exists, do not hallucinate news. Return NOT_APPLICABLE or CAUTION only
based on available data.
Check the session, a high-impact news window if the calendar is available, the spread against its own recent
baseline, abnormal market conditions (stale candles) and rollover / low-liquidity hours. Do not invent news: with no
data, say no data. The session is context only: this repo uses no trading-hours filter for XAU and BTC.""",
    inputs=("setup", "now", "news", "spread", "spreadBaseline", "dataAgeMs"),
    forbidden=NEVER + ("invent or assume news events", "filter by trading hours"),
    scoring="Start 100. BLOCK (WAIT): no closed M1 for 3+ min (MARKET_STALE); high-impact USD news within 30 min "
            "(HIGH_IMPACT_NEWS, the config.yaml rule); spread >= 4x its baseline (ABNORMAL_SPREAD). Penalties: news "
            "30-90 min ahead 25; spread >= 2.5x baseline 20; rollover 16:55-18:05 NY 20; Friday after 16:00 NY 10; "
            "Sunday open 18:00-19:00 NY 10. No calendar -> NEWS_DATA_UNAVAILABLE, not checked, no penalty; a "
            "non-USD symbol -> news not applicable. PASS >= 80, CAUTION below.",
    output={"session": "Asia | London | New York | rollover", "newsStatus": "CLEAR | SOON | BLOCKED | NO_DATA | "
            "NOT_APPLICABLE", "spreadRatio": "float or null"},
    recommendations=("WAIT", "NO_OPINION"),
)


def session_of(t):
    h = t.hour + t.minute / 60
    return "rollover" if 17 <= h < 18 else "New York" if 8 <= h < 17 else "London" if 3 <= h < 8 else "Asia"


def run(ctx):
    now, sym = ctx["now"], ctx["setup"]["symbol"]
    t = datetime.fromtimestamp(now / 1000, NY)
    score, ev_for, ev_against, flags, block, conf = 100, [], [], [], False, 80
    age = ctx["dataAgeMs"]
    if age is None or age > 3 * MIN:
        block = True
        ev_against.append("no closed M1 candle for 3+ minutes: market closed or feed lag" if age is not None
                          else "no candles at all")
        flags.append("MARKET_STALE")
    name = session_of(t)
    ev_for.append(f"{name} session ({t:%a %H:%M} NY): context only")
    minute = t.hour * 60 + t.minute
    windows = ((16 * 60 + 55 <= minute < 18 * 60 + 5, 20, "ROLLOVER", "daily rollover: thin liquidity"),
               (t.weekday() == 4 and t.hour >= 16, 10, "FRIDAY_CLOSE", "Friday close approaching"),
               (t.weekday() == 6 and 18 <= t.hour < 19, 10, "WEEKLY_OPEN", "weekly open: thin market"))
    for hit, pts, flag, text in windows:
        if hit:
            score -= pts
            ev_against.append(text)
            flags.append(flag)
    news = ctx["news"]
    if not ("USD" in sym or sym.startswith(("XAU", "BTC"))):
        status = "NOT_APPLICABLE"
        ev_for.append("news: the calendar covers USD events only, not this symbol")
    elif news is None:
        status = "NO_DATA"
        ev_against.append("news: no calendar data, not checked")
        flags.append("NEWS_DATA_UNAVAILABLE")
    else:
        conf += 10
        near = [e for e in news if abs(e["ms"] - now) <= 30 * MIN]
        soon = [e for e in news if 30 * MIN < e["ms"] - now <= 90 * MIN]
        if near:
            status, block = "BLOCKED", True
            ev_against.append(f"high-impact USD news within 30 min: {near[0]['title']}")
            flags.append("HIGH_IMPACT_NEWS")
        elif soon:
            status, score = "SOON", score - 25
            ev_against.append(f"high-impact USD news in {(soon[0]['ms'] - now) // MIN} min: {soon[0]['title']}")
            flags.append("NEWS_SOON")
        else:
            status = "CLEAR"
            ev_for.append("no high-impact USD news within 90 min")
    spread, base, ratio = ctx["spread"], ctx["spreadBaseline"], None
    if spread is None or not base:
        ev_against.append("spread: " + ("no quote" if spread is None else "baseline not ready yet, not judged"))
        flags.append("SPREAD_NOT_JUDGED")
    else:
        conf += 5
        ratio = spread / base
        if ratio >= 4:
            block = True
            ev_against.append(f"spread {ratio:.1f}x its baseline: abnormal")
            flags.append("ABNORMAL_SPREAD")
        elif ratio >= 2.5:
            score -= 20
            ev_against.append(f"spread {ratio:.1f}x its baseline: wide")
            flags.append("WIDE_SPREAD")
        else:
            ev_for.append(f"spread normal ({ratio:.1f}x baseline)")
    st = "BLOCK" if block else "PASS" if score >= 80 else "CAUTION"
    return report(SPEC, st, score if not block else min(score, 30), conf, evidence_for=ev_for,
                  evidence_against=ev_against, flags=flags, hard_block=block,
                  summary=f"{name}; news {status.lower().replace('_', ' ')}"
                          + (f"; spread x{ratio:.1f}" if ratio else ""),
                  recommendation="NO_OPINION" if st == "PASS" else "WAIT", session=name, newsStatus=status,
                  spreadRatio=None if ratio is None else round(ratio, 2))
