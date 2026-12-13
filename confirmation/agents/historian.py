"""Agent 21 · Historian: what this market (gold, BTC, any symbol: its own live history) did before after turns like
this one: how far the move usually ran, how often the TP1 distance came before the SL distance, how long it took, and
in which hours the real moves usually start."""
from datetime import datetime
from statistics import median

from core import atr, swings

from ..contract import NEVER, NY, Spec, fmt, not_applicable, report

SPEC = Spec(
    name="HistorianAgent", key="historian",
    role="Measures on the symbol's own recent history how far turns like this one ran, how often the TP1 distance "
         "came before the SL distance (against a random-walk baseline), how long it took, and when moves start.",
    prompt="""You are the Historian Agent. Your responsibility is the market's memory, measured on its own recent
candles (the live M5 and H1 history of this symbol, gold or BTC or any other), never a guess: every confirmed turn of
the setup's side in that history (a swing low for a BUY, a swing high for a SELL, entered at the close that confirms
it) and what followed: whether price travelled the TP1 distance before the SL distance (both in ATR, as the setup has
them now), how far it ran at most, how long it took. You compare the hit rate with a random walk's, you give the
typical move and the hours in which this market usually moves. You never decide the entry and you never promise an
outcome: history is a base rate, not a forecast.""",
    inputs=("setup", "geo", "m5h", "h1", "bid", "ask", "now"),
    forbidden=NEVER + ("promise an outcome", "judge the current candles' reaction"),
    scoring="BUY terms. The setup now in ATR: TP1 distance and SL distance from the live entry price (Ask BUY / Bid "
            "SELL), on M5 (TP1 <= 8 ATR M5) else on H1. Analogs: every swing low (2 candles each side) of the history, "
            "entered at the close of the candle confirming it; inside 72 M5 / 48 H1 candles the SL distance first "
            "(within one candle the SL counts first) is a loss, the TP1 distance first a win. Random-walk baseline = "
            "SL / (SL + TP1). Score 50 + 100 x (hit rate - baseline) + 10 when the median run >= the TP1 distance. "
            "PASS (SUPPORT_ENTRY) with hit rate >= max(50%, baseline + 10) on 8+ decided analogs; FAIL (AVOID) with "
            "hit rate < baseline - 10 and a median run < half the TP1 distance; else CAUTION. Fewer than 8: needs "
            "data (also without a live quote). Hours: the mean H1 range per New York hour (48+ H1 candles, else "
            "HOURS_UNKNOWN); QUIET_HOURS when the current hour moves < 0.7x the average.",
    output={"timeframe": "M5 | H1", "analogs": "int", "hitRateTP1": "float", "randomBaseline": "float",
            "medianRunAtr": "float", "expectedMove": "float (price)", "medianMinutesToTP1": "int",
            "activeHoursNY": "[int]", "hourNowRatio": "float"},
    recommendations=("SUPPORT_ENTRY", "WAIT", "AVOID", "NO_OPINION"),
)
HORIZON = {"M5": 72, "H1": 48}
SPAN = {"M5": 5, "H1": 60}


def analogs(bars, tp_atr, sl_atr, horizon):
    """Every confirmed swing low of the history: (win True / False / None undecided, max run in ATR, candles)."""
    out = []
    for i in swings(bars)[1]:
        e = i + 2
        a = atr(bars, 14, e) if e >= 14 else 0
        if not a or e + 1 >= len(bars):
            continue
        entry = bars[e][4]
        tp, sl, win, n, top = entry + tp_atr * a, entry - sl_atr * a, None, None, entry
        for j in range(e + 1, min(len(bars), e + 1 + horizon)):
            if bars[j][3] <= sl:
                win, n = False, j - e
                break
            top = max(top, bars[j][2])
            if bars[j][2] >= tp:
                win, n = True, j - e
                break
        out.append((win, (top - entry) / a, n))
    return out


def hours(h1):
    """Mean H1 range per New York hour, relative to the mean of all hours: {hour: ratio}."""
    by = {}
    for b in h1:
        by.setdefault(datetime.fromtimestamp(b[0] / 1000, NY).hour, []).append(b[2] - b[3])
    mean = sum(sum(v) for v in by.values()) / max(1, sum(len(v) for v in by.values()))
    return {h: (sum(v) / len(v)) / mean for h, v in by.items() if mean}


def run(ctx):
    g, m5, h1, st, now = ctx["geo"], ctx["m5h"], ctx["h1"], ctx["setup"], ctx["now"]
    base = dict(timeframe="M5", analogs=0, hitRateTP1=None, randomBaseline=None, medianRunAtr=None,
                expectedMove=None, medianMinutesToTP1=None, activeHoursNY=[], hourNowRatio=None)
    if not g.tps:
        return not_applicable(SPEC, "no TP1 to measure", **base)
    d = st["digits"]
    bid, ask = ctx["bid"], ctx["ask"]
    entry = g.px(ask if g.s > 0 and ask else bid) if bid is not None else g.entry
    if entry <= g.sl or g.tps[0] <= entry:
        return not_applicable(SPEC, "price is beyond the SL or TP1: nothing to measure", **base)
    tf, bars = ("M5", m5) if m5 and (g.tps[0] - entry) / (atr(m5) or 1e-9) <= 8 else ("H1", h1)
    a = atr(bars) if len(bars) > 14 else 0
    prof = hours(h1) if len(h1) >= 48 else {}
    hour_now = datetime.fromtimestamp(now / 1000, NY).hour
    ratio = prof.get(hour_now)
    active = sorted((h for h, r in prof.items() if r >= 1.3), key=lambda h: -prof[h])[:3]
    base.update(timeframe=tf, activeHoursNY=sorted(active), hourNowRatio=ratio and round(ratio, 2))
    known = [] if prof else ["HOURS_UNKNOWN"]  # the hours profile needs 48 H1 candles
    if not a:
        return report(SPEC, "CAUTION", 50, 30, needs_more_data=True, recommendation="NO_OPINION", flags=known,
                      evidence_against=[f"only {len(bars)} {tf} candles of history"], summary="no history yet", **base)
    tp_atr, sl_atr = (g.tps[0] - entry) / a, (entry - g.sl) / a
    found = analogs(bars, tp_atr, sl_atr, HORIZON[tf])
    decided = [x for x in found if x[0] is not None]
    wins = [x for x in decided if x[0]]
    randomness = sl_atr / (sl_atr + tp_atr)
    runs = [x[1] for x in found]
    run_med = median(runs) if runs else None
    expected = g.px(entry + run_med * a) if run_med is not None else None
    mins = int(median(x[2] for x in wins) * SPAN[tf]) if wins else None
    when = (f"; this market moves most at {', '.join(f'{h:02d}:00' for h in sorted(active))} NY"
            + (f" (now {ratio:.1f}x the average hour)" if ratio is not None else "")) if active else ""
    flags = known + (["QUIET_HOURS"] if ratio is not None and ratio < 0.7 else [])
    base.update(analogs=len(decided), randomBaseline=round(randomness, 2), medianRunAtr=run_med and round(run_med, 2),
                expectedMove=expected and round(expected, d), medianMinutesToTP1=mins)
    if len(decided) < 8:
        return report(SPEC, "CAUTION", 50, 35, needs_more_data=True, recommendation="NO_OPINION", flags=flags,
                      evidence_against=[f"only {len(decided)} decided {tf} turns in the history: too few to measure"
                                        + when], summary=f"{len(decided)} {tf} analogs: too few", **base)
    rate = len(wins) / len(decided)
    score = 50 + 100 * (rate - randomness) + 10 * (run_med >= tp_atr)
    fact = (f"{len(decided)} past {tf} turns of this side: {len(wins)} ({rate:.0%}) ran the TP1 distance "
            f"({tp_atr:.1f} ATR) before the SL distance ({sl_atr:.1f} ATR); a random walk gives {randomness:.0%}")
    move = f"the median turn ran {run_med:.1f} ATR (from here ~{fmt(expected, d)})" \
        + (f", TP1 typically in {mins} min" if mins else "") + when
    if run_med < 0.6 * tp_atr:
        flags.append("TP1_BEYOND_TYPICAL_MOVE")
    good = rate >= max(0.5, randomness + 0.1)
    bad = rate < randomness - 0.1 and run_med < 0.5 * tp_atr
    status = "PASS" if good else "FAIL" if bad else "CAUTION"
    return report(SPEC, status, score, 70 if len(decided) >= 20 else 55, needs_more_data=bid is None,
                  evidence_for=[fact, move] if good else [move], evidence_against=[] if good else [fact], flags=flags,
                  summary=f"{tf}: TP1 before SL in {rate:.0%} of {len(decided)} past turns (random {randomness:.0%}), "
                          f"median run {run_med:.1f} ATR",
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT", "FAIL": "AVOID"}[status],
                  **dict(base, hitRateTP1=round(rate, 2)))
