"""Accountant: one process, the books. Pays each worker's ledger (right / wrong against the market's answer), counts
the setup scoreboard (won, lost, missed, avoided, realised R, closed trades) and keeps daily and monthly books in
Tirana time (Europe/Tirane)."""
from datetime import datetime
from zoneinfo import ZoneInfo

from ..contract import NEVER, Spec, report

TIRANA = ZoneInfo("Europe/Tirane")
SPEC = Spec(
    name="AccountantAgent", key="accountant",
    role="One process, the books: pays each worker's ledger and counts total, daily and monthly results (Tirana time).",
    prompt="""You are the Accountant Agent. Your one process is keeping the factory's books once the market answers:
for every setup whose outcome is known (TP1 before the SL, or the SL first) you credit or debit each worker's ledger
from the stance it took at the decision, and you count the entered winners and losers, the missed winners, the avoided
losers, and the realised R of closed trades in the all-time scoreboard and in the daily and monthly books on Tirana
time (Europe/Tirane). You never judge a setup before the market answers and you never touch a decision or an order.""",
    inputs=("box", "now"),
    forbidden=NEVER + ("judge a setup before the market answers", "change a worker's past stance"),
    scoring="No opinion on setups: counts exact pieces. Entered: [TP1 before SL, SL first]; skipped (touched without "
            "an entry): [TP1 first (missed), SL first (avoided)]; r = realised R of closed trades, closed = count. "
            "Ledger per worker: [right, wrong] where SUPPORT on a winner or AGAINST on a loser is right. Daily key "
            "YYYY-MM-DD and monthly key YYYY-MM in Europe/Tirane.",
    output={"day": "YYYY-MM-DD (Europe/Tirane)", "month": "YYYY-MM (Europe/Tirane)",
            "today": "{entered, skipped, r, closed}", "thisMonth": "{entered, skipped, r, closed}",
            "total": "{entered, skipped, r, closed}", "winRatePct": "int or null"},
    recommendations=("NO_OPINION",),
)


def new_score():
    """What the market answered, per setup: entered = ENTER NOW [TP1 before the SL, the SL first], skipped = touched
    without an entry [TP1 first (a missed winner), the SL first (an avoided loser)]; r = the realised R of the closed
    trades (1/n at each TP, the rest at the stop), closed = how many."""
    return {"entered": [0, 0], "skipped": [0, 0], "r": 0.0, "closed": 0}


def day_key(ms):
    return f"{datetime.fromtimestamp(ms / 1000, TIRANA):%Y-%m-%d}"


def month_key(ms):
    return f"{datetime.fromtimestamp(ms / 1000, TIRANA):%Y-%m}"


def _books(box, ms):
    day, month = day_key(ms), month_key(ms)
    daily, monthly = box.setdefault("daily", {}), box.setdefault("monthly", {})
    d_sc = daily.setdefault(day, new_score())
    m_sc = monthly.setdefault(month, new_score())
    for store, cap in ((daily, 90), (monthly, 24)):
        for old in sorted(store)[:-cap]:
            del store[old]
    return box.setdefault("score", new_score()), d_sc, m_sc


def pay(box, rec, worked, now=None):
    """The market answered: each worker's stance at the decision is right or wrong (once per setup)."""
    if rec.get("paid"):
        return
    rec["paid"] = True
    t = rec.get("updated") or rec["setup"]["timestamp"] if now is None else now
    bucket = "entered" if rec.get("enterSent") else "skipped"
    for sc in _books(box, t):
        sc[bucket][not worked] += 1
    for k, stance in (rec.get("board") or {}).items():
        if stance != "NEUTRAL":
            box.setdefault("ledger", {}).setdefault(k, [0, 0])[(stance == "SUPPORT") != worked] += 1


def close_trade(box, r_val, now):
    """A followed trade closed: add its realised R to the all-time, daily and monthly books."""
    for sc in _books(box, now):
        sc.update(r=round(sc["r"] + r_val, 2), closed=sc["closed"] + 1)


def run(ctx):
    box, now = ctx["box"], ctx["now"]
    day, month = day_key(now), month_key(now)
    total = box.get("score") or new_score()
    today = (box.get("daily") or {}).get(day) or new_score()
    this_month = (box.get("monthly") or {}).get(month) or new_score()
    won, lost = total["entered"]
    wr = round(100 * won / (won + lost)) if won + lost else None
    summary = (f"{day} ({month} Tiranë): ENTER NOW {won}/{won + lost}"
               + (f" ({wr}%)" if wr is not None else "") + f", {total['r']:+.2f}R")
    return report(SPEC, "PASS", 100, 100, evidence_for=[summary], summary=summary, recommendation="NO_OPINION",
                  day=day, month=month, today=today, thisMonth=this_month, total=total, winRatePct=wr)
