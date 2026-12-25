"""Agent 9 · Session: one process, the clock. Which session it is and the hours that thin the market (rollover,
Friday close, weekly open). News, spread and stale data are the News, Spread and Feed workers' processes; the
Consensus Agent rebuilds their single old voice (consensus.voice) from the four parts' penalties."""
from datetime import datetime

from ..contract import NEVER, NY, Spec, report

SPEC = Spec(
    name="SessionAgent", key="session",
    role="One process, the clock: the session name and the thin-liquidity hours (rollover, Friday close, weekly "
         "open). Context only.",
    prompt="""You are the Session Agent. Your one process is the clock: you name the trading session of the current
New York time and you flag the hours that lower signal quality because liquidity is thin: the daily rollover, the
approach of the Friday close and the weekly open on Sunday evening. You do not read news, the spread or the candles;
the News, Spread and Feed workers own those processes. The session is context only: this repo uses no trading-hours
filter for XAU and BTC, so you never block, you only lower the score.""",
    inputs=("now",),
    forbidden=NEVER + ("invent or assume news events", "filter by trading hours", "judge the spread or the feed"),
    scoring="Penalty 0 plus: rollover 16:55-18:05 NY 20 (ROLLOVER); Friday after 16:00 NY 10 (FRIDAY_CLOSE); Sunday "
            "18:00-19:00 NY 10 (WEEKLY_OPEN). Score 100 - penalty; PASS without a penalty (NO_OPINION), CAUTION "
            "with one (WAIT). Confidence 80. Never a block.",
    output={"session": "Asia | London | New York | rollover", "penalty": "int: points this part takes off the old "
            "single Session/News/Spread voice"},
    recommendations=("WAIT", "NO_OPINION"),
)


def session_of(t):
    h = t.hour + t.minute / 60
    return "rollover" if 17 <= h < 18 else "New York" if 8 <= h < 17 else "London" if 3 <= h < 8 else "Asia"


def run(ctx):
    t = datetime.fromtimestamp(ctx["now"] / 1000, NY)
    name, penalty, ev_against, flags = session_of(t), 0, [], []
    minute = t.hour * 60 + t.minute
    windows = ((16 * 60 + 55 <= minute < 18 * 60 + 5, 20, "ROLLOVER", "daily rollover: thin liquidity"),
               (t.weekday() == 4 and t.hour >= 16, 10, "FRIDAY_CLOSE", "Friday close approaching"),
               (t.weekday() == 6 and 18 <= t.hour < 19, 10, "WEEKLY_OPEN", "weekly open: thin market"))
    for hit, pts, flag, text in windows:
        if hit:
            penalty += pts
            ev_against.append(text)
            flags.append(flag)
    st = "CAUTION" if penalty else "PASS"
    return report(SPEC, st, 100 - penalty, 80, evidence_for=[f"{name} session ({t:%a %H:%M} NY): context only"],
                  evidence_against=ev_against, flags=flags, summary=name + (f" (-{penalty})" if penalty else ""),
                  recommendation="NO_OPINION" if st == "PASS" else "WAIT", session=name, penalty=penalty)
