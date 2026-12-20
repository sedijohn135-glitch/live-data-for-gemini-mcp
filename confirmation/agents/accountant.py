"""Accountant: one process, the books. Tracks dispatched ENTER NOW alert price paths and hypothetical no-entry price
outcomes in Tirana-time books. These are candle-based models, not verified broker fills or real P&L."""
from datetime import datetime
from zoneinfo import ZoneInfo

from ..contract import NEVER, Spec, report

TIRANA = ZoneInfo("Europe/Tirane")
SPEC = Spec(
    name="AccountantAgent", key="accountant",
    role="One process, the books: pays each worker's ledger and counts total, daily and monthly results (Tirana time).",
    prompt="""You are the Accountant Agent. Track the candle-based price path after a dispatched ENTER NOW alert using the
alert quote, and keep separate no-entry price-path outcomes in the all-time, daily and monthly books on Tirana time
(Europe/Tirane). A dispatched alert is not a verified broker fill: none of these modeled paths are actual trades or
real P/L. A later TP1 on a no-entry path does not by itself make WAIT wrong or prove entry eligibility. Attribute worker
accuracy only to dispatched ENTER NOW alert outcomes. Never judge a setup before the market answers, change a decision,
or touch an order.""",
    inputs=("box", "now"),
    forbidden=NEVER + ("judge a setup before the market answers", "change a worker's past stance"),
    scoring="No opinion on setups: counts dispatched ENTER NOW alert-path outcomes from the alert quote and separate "
            "hypothetical no-entry price outcomes. These are modeled candle paths, not verified broker fills or real P/L. "
            "A no-entry TP1/SL outcome cannot alone prove WAIT wrong or entry eligibility; worker attribution requires a "
            "dispatched ENTER NOW alert. Daily key "
            "YYYY-MM-DD and monthly key YYYY-MM in Europe/Tirane. Production per month: setups registered, ENTER "
            "NOW sent. At the Tirana month change the closed month's report goes to the owner once.",
    output={"day": "YYYY-MM-DD (Europe/Tirane)", "month": "YYYY-MM (Europe/Tirane)",
            "today": "{ENTER NOW alert outcomes, no-entry paths, modeled R, closed alert paths}",
            "thisMonth": "{ENTER NOW alert outcomes, no-entry paths, modeled R, closed alert paths}",
            "total": "{ENTER NOW alert outcomes, no-entry paths, modeled R, closed alert paths}",
            "winRatePct": "modeled alert-path percentage or null",
            "excursion": "{n, mae, maeP90, mfe} or null"},
    recommendations=("NO_OPINION",),
)


def new_score():
    """`entered` means a dispatched ENTER NOW alert, not a confirmed fill; `r`/`closed` track its modeled price path.
    `skipped` records no-entry outcomes only: it proves neither entry eligibility, worker error, nor real P/L."""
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
    """Record an outcome once; attribute worker stances only when ENTER NOW was dispatched."""
    if rec.get("paid"):
        return
    rec["paid"] = True
    t = rec.get("updated") or rec["setup"]["timestamp"] if now is None else now
    bucket = "entered" if rec.get("enterSent") else "skipped"
    for sc in _books(box, t):
        sc[bucket][not worked] += 1
    if rec.get("enterSent"):
        for k, stance in (rec.get("board") or {}).items():
            if stance != "NEUTRAL":
                box.setdefault("ledger", {}).setdefault(k, [0, 0])[(stance == "SUPPORT") != worked] += 1


def losses_today(box, now):
    """How many modeled ENTER NOW alert paths hit SL today (Tirana date); not verified user losses or broker fills."""
    return ((box.get("daily") or {}).get(day_key(now)) or new_score())["entered"][1]


def daily_guard(box, now):
    """After 2+ modeled alert paths hit SL today, add a caution to the next ENTER NOW alert."""
    lost = losses_today(box, now)
    if lost < 2:
        return ""
    return (f"\n\n⚠️ ROJA DITORE: rruga e modeluar e çmimit pas {lost} alarmeve ENTER NOW arriti SL. "
            "Kjo nuk verifikon mbushje ose humbje reale; kujdes me rrezikun, vendimi është yti.")


def excursion(box, mae, mfe, mode="-"):
    """MAE/MFE of the modeled price path after an ENTER NOW alert, measured from its alert quote, not a broker fill."""
    store = box.setdefault("mm", {})
    for k in {mode or "-", "all"}:
        row = store.setdefault(k, {"n": 0, "mae": [], "mfe": []})
        row["n"] += 1
        row["mae"] = (row["mae"] + [round(min(0.0, float(mae)), 2)])[-200:]
        row["mfe"] = (row["mfe"] + [round(max(0.0, float(mfe)), 2)])[-200:]


def _pct(xs, q):
    """The q-quantile of a small sample (nearest rank), 0.0 when empty."""
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))]


def excursion_stats(box, key="all"):
    """(n, mean MAE, p90 MAE, mean MFE) of modeled alert paths, or None when none closed."""
    row = (box.get("mm") or {}).get(key)
    if not row or not row["n"]:
        return None
    mae, mfe = row["mae"], row["mfe"]
    return row["n"], round(sum(mae) / len(mae), 2), round(_pct(mae, 0.1), 2), round(sum(mfe) / len(mfe), 2)


def excursion_line(box):
    """Modeled MAE/MFE from alert quotes; never claim the human's actual fill or drawdown."""
    total = excursion_stats(box)
    if total is None:
        return ""
    n, mae, p90, mfe = total
    out = (f"📉 Rruga e modeluar pas alarmit ENTER NOW (jo mbushje brokeri/P&L real): MAE {mae:+.2f}R "
           f"mesatarisht (p90 {p90:+.2f}R), MFE {mfe:+.2f}R — {n} rrugë të mbyllura.")
    parts = []
    for mode, name in (("A", "Hyrje A"), ("B", "Hyrje B")):
        got = excursion_stats(box, mode)
        if got:
            parts.append(f"{name}: {got[1]:+.2f}R / {got[3]:+.2f}R ({got[0]})")
    return out + (" " + " · ".join(parts) + "." if parts else "")


def close_trade(box, r_val, now):
    """Close a modeled alert-price path and add its estimated R (not realized broker P/L) to the books."""
    for sc in _books(box, now):
        sc.update(r=round(sc["r"] + r_val, 2), closed=sc["closed"] + 1)


def made(box, what, now):
    """Production: registered, touched, enter or other terminal decisions, in this month's book (Tirana time)."""
    store = box.setdefault("made", {})
    row = store.setdefault(month_key(now), {"registered": 0, "touched": 0, "enter": 0, "other": 0})
    row[what] = row.get(what, 0) + 1
    for old in sorted(store)[:-24]:
        del store[old]


def month_report(box, month, money_per_r=0.0, costs=0.0, bench=(), now=None):
    """The owner's monthly report (Albanian): production, results, R, money, staff salaries, gate costs, proposals."""
    from . import supervisor
    sc = (box.get("monthly") or {}).get(month) or new_score()
    mk = (box.get("made") or {}).get(month) or {}
    reg, tch, ent, oth = mk.get("registered", 0), mk.get("touched", 0), mk.get("enter", 0), mk.get("other", 0)
    extra = (f", {tch} të prekura" if tch else "") + (f", {oth} vendime të tjera" if oth else "")
    (won, lost), (missed, avoided) = sc["entered"], sc["skipped"]
    lines = [f"📒 RAPORTI I MUAJIT {month}",
             f"Prodhimi: {reg} setupe të regjistruara{extra}, {ent} alarme ENTER NOW të dërguara.",
             f"ENTER NOW (rrugë e modeluar nga kuota e alarmit; jo mbushje e verifikuar): "
             f"TP1 para SL-së {won}, SL-ja e para {lost}"
             + (f", hit-rate i modeluar {round(100 * won / (won + lost))}%." if won + lost else "."),
             f"Pa hyrje (rrugë çmimi hipotetike; jo trade/P&L real): TP1 {missed}, SL {avoided}; "
             "nuk provon se hyrja ishte e vlefshme ose se WAIT ishte gabim.",
             f"Rrugë alarmi të mbyllura: {sc['closed']}; R e modeluar {sc['r']:+.2f} (jo P&L real)."]
    line = excursion_line(box)
    if line:
        lines.append(line)
    if money_per_r:
        gross = sc["r"] * money_per_r
        lines.append(f"Vlerë orientuese e rrugës së modeluar (jo P&L real): {sc['r']:+.2f}R × {money_per_r:g} = {gross:+.2f}"
                     + (f"; kostot e supozuara {costs:g}; diferenca orientuese {gross - costs:+.2f}." if costs else "."))
    led = sorted(((k, r, w) for k, (r, w) in (box.get("ledger") or {}).items() if r + w >= 5),
                 key=lambda x: -x[1] / (x[1] + x[2]))
    best = led[:3]
    for title, xs in (("Punëtorët më të saktë", best),
                      ("Punëtorët më të dobët", [x for x in led[::-1][:3] if x not in best])):
        if xs:
            lines.append(f"{title} (gjithsej): " + ", ".join(f"{k} {r}/{r + w}" for k, r, w in xs) + ".")
    files = supervisor.sheet(box, bench, now)
    salaries = [f"{k} {f['right']}/{f['cases']} ×{f['weight']:g} {f['status']}"
                + (f" ({f['warnings']} paralajmërime)" if f["warnings"] else "")
                for k, f in sorted(files.items())
                if f["cases"] >= 5 or f["warnings"] or f["status"] != "ACTIVE" or f["weight"] != 1]
    if salaries:
        lines.append("Fleta e stafit (rekordi, pesha, statusi): " + ", ".join(salaries) + ".")
    gates = sorted(((k, w, lo) for k, (w, lo) in (box.get("gates") or {}).items() if w or lo),
                   key=lambda x: (-x[1], -x[2]))[:5]
    if gates:
        lines.append("Portat që mbajtën jashtë më shumë fitues (gjithsej): "
                     + ", ".join(f"{k} {w} fitues / {lo} humbës" for k, w, lo in gates) + ".")
    props = sorted(k for k, n in (box.get("staffNotes") or {}).items()
                   if isinstance(n, dict) and n.get("proposed") and k not in bench)
    if props:
        lines.append("Propozime për pronarin: shqyrto heqjen e " + ", ".join(props)
                     + " (CONFIRMATION_BENCH në Railway).")
    return "\n".join(lines)


def month_end(box, now, cfg):
    """At the Tirana month change the closed month's report is due, once. -> its text or None."""
    month, last = month_key(now), box.get("bookMonth")
    box["bookMonth"] = month
    if last is None or last == month:
        return None
    return month_report(box, last, cfg.money_per_r, cfg.monthly_costs, cfg.bench, now)


def run(ctx):
    box, now = ctx["box"], ctx["now"]
    day, month = day_key(now), month_key(now)
    total = box.get("score") or new_score()
    today = (box.get("daily") or {}).get(day) or new_score()
    this_month = (box.get("monthly") or {}).get(month) or new_score()
    won, lost = total["entered"]
    wr = round(100 * won / (won + lost)) if won + lost else None
    summary = (f"{day} ({month} Tiranë): ENTER NOW alert paths {won}/{won + lost}"
               + (f" ({wr}% modeled)" if wr is not None else "")
               + f", {total['r']:+.2f}R modeled from alert quotes (not broker P&L)")
    got = excursion_stats(box)
    return report(SPEC, "PASS", 100, 100, evidence_for=[summary], summary=summary, recommendation="NO_OPINION",
                  day=day, month=month, today=today, thisMonth=this_month, total=total, winRatePct=wr,
                  excursion=None if got is None else {"n": got[0], "mae": got[1], "maeP90": got[2], "mfe": got[3]})
