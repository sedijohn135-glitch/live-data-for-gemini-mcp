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
            "YYYY-MM-DD and monthly key YYYY-MM in Europe/Tirane. Production per month: setups registered, ENTER "
            "NOW sent. At the Tirana month change the closed month's report goes to the owner once.",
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


def daily_guard(box, now):
    """The daily guard: 2+ ENTER NOW lost today (Tirana date) -> a risk note for the next ENTER NOW. Never a block."""
    lost = ((box.get("daily") or {}).get(day_key(now)) or new_score())["entered"][1]
    if lost < 2:
        return ""
    return f"\n\n⚠️ ROJA DITORE: sot kanë humbur {lost} ENTER NOW. Kujdes me rrezikun; vendimi është yti."


def close_trade(box, r_val, now):
    """A followed trade closed: add its realised R to the all-time, daily and monthly books."""
    for sc in _books(box, now):
        sc.update(r=round(sc["r"] + r_val, 2), closed=sc["closed"] + 1)


def made(box, what, now):
    """Production: a registered setup or a sent ENTER NOW, in this month's book (Tirana time)."""
    store = box.setdefault("made", {})
    store.setdefault(month_key(now), {"registered": 0, "enter": 0})[what] += 1
    for old in sorted(store)[:-24]:
        del store[old]


def month_report(box, month, money_per_r=0.0, costs=0.0):
    """The owner's monthly report (Albanian): production, the market's answer, R, money, the workers' record."""
    sc = (box.get("monthly") or {}).get(month) or new_score()
    mk = (box.get("made") or {}).get(month) or {"registered": 0, "enter": 0}
    (won, lost), (missed, avoided) = sc["entered"], sc["skipped"]
    lines = [f"📒 RAPORTI I MUAJIT {month}",
             f"Prodhimi: {mk['registered']} setupe të regjistruara, {mk['enter']} ENTER NOW të dërguara.",
             f"ENTER NOW: {won} fituan (TP1 para SL-së), {lost} humbën (SL-ja e para)"
             + (f", {round(100 * won / (won + lost))}% fitore." if won + lost else "."),
             f"Pa hyrje: {missed} fitues të humbur, {avoided} humbës të shmangur.",
             f"Tregtime të mbyllura: {sc['closed']}, gjithsej {sc['r']:+.2f}R."]
    if money_per_r:
        gross = sc["r"] * money_per_r
        lines.append(f"Paratë: {sc['r']:+.2f}R × {money_per_r:g} = {gross:+.2f}"
                     + (f"; kostot e muajit {costs:g}; fitimi {gross - costs:+.2f}." if costs else "."))
    led = sorted(((k, r, w) for k, (r, w) in (box.get("ledger") or {}).items() if r + w >= 5),
                 key=lambda x: -x[1] / (x[1] + x[2]))
    best = led[:3]
    for title, xs in (("Punëtorët më të saktë", best),
                      ("Punëtorët më të dobët", [x for x in led[::-1][:3] if x not in best])):
        if xs:
            lines.append(f"{title} (gjithsej): " + ", ".join(f"{k} {r}/{r + w}" for k, r, w in xs) + ".")
    gates = sorted(((k, w, lo) for k, (w, lo) in (box.get("gates") or {}).items() if w), key=lambda x: -x[1])[:3]
    if gates:
        lines.append("Portat që mbajtën jashtë më shumë fitues (gjithsej): "
                     + ", ".join(f"{k} {w} fitues / {lo} humbës" for k, w, lo in gates) + ".")
    return "\n".join(lines)


def month_end(box, now, cfg):
    """At the Tirana month change the closed month's report is due, once. -> its text or None."""
    month, last = month_key(now), box.get("bookMonth")
    box["bookMonth"] = month
    if last is None or last == month:
        return None
    return month_report(box, last, cfg.money_per_r, cfg.monthly_costs)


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
