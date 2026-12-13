"""Agent 18 · Volatility Regime: the volatility the trade lives in: the ATR regime, the SL against normal noise, the
average daily range still left for TP1, compression and expansion against the setup."""
from core import atr, bucket

from ..contract import MIN, NEVER, Spec, fmt, not_applicable, report

SPEC = Spec(
    name="VolatilityRegimeAgent", key="volatility",
    role="Measures the volatility regime, whether the SL sits outside normal noise, whether TP1 fits in the day's "
         "remaining range, and compression / expansion against the setup.",
    prompt="""You are the Volatility Regime Agent. Your responsibility is the volatility the trade has to live in:
the M5 ATR against its own baseline (low, normal, high, extreme), the SL distance against the M5 ATR (an SL inside
normal noise is taken by an ordinary candle), the average daily range of the last days against what today already
moved and the distance to TP1, and whether the market is compressing (a break is building) or expanding against the
setup. You measure; you never decide the entry and you never judge the candle pattern or the structure.""",
    inputs=("setup", "geo", "touch", "m5h", "h1", "d1", "now", "bid"),
    forbidden=NEVER + ("judge structure, liquidity or patterns", "invalidate a setup"),
    scoring="BUY terms. Regime = ATR14 M5 / ATR M5 of up to 200 candles before them: LOW < 0.6 (-5), NORMAL (+5), "
            "HIGH >= 1.6, EXTREME >= 2.5 (-10; the Momentum Agent blocks a spike against). Base 75. SL / ATR M5 < 0.8: "
            "SL_INSIDE_NOISE -15; > 8: SL_VERY_WIDE -5. ADR = mean D1 range of up to 10 days (5+ needed, else "
            "ADR_UNKNOWN); today >= 80% of it and TP1 farther than the range left: ADR_EXHAUSTED -10. Last 6 M5 ranges "
            "< 0.5 ATR50: COMPRESSION (a note). Last 3 M5 ranges >= 1.8 ATR50 with their net against the setup: "
            "VOLATILITY_EXPANSION_AGAINST -10. PASS >= 70 (NO_OPINION: volatility is not a direction), CAUTION >= 50 "
            "(WAIT), FAIL below (AVOID). Fewer than 30 M5 candles: needs data.",
    output={"regime": "LOW | NORMAL | HIGH | EXTREME", "atrRatio": "float", "slInAtr": "float",
            "adr": "float", "todayRangePct": "int", "tp1InAdrLeft": "bool"},
)


def run(ctx):
    t, g, m5, h1, d1, now, st = (ctx[k] for k in ("touch", "geo", "m5h", "h1", "d1", "now", "setup"))
    base = dict(regime="NORMAL", atrRatio=None, slInAtr=None, adr=None, todayRangePct=None, tp1InAdrLeft=None)
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **base)
    if len(m5) < 30:
        return report(SPEC, "CAUTION", 60, 35, needs_more_data=True, recommendation="NO_OPINION",
                      evidence_against=[f"only {len(m5)} M5 candles: volatility not measured yet"],
                      summary="not enough M5 candles", **base)
    d = st["digits"]
    a5 = atr(m5, 14)
    ref = atr(m5, min(200, len(m5) - 14), len(m5) - 14) or a5
    ratio = a5 / ref if ref else 1.0
    regime = "LOW" if ratio < 0.6 else "NORMAL" if ratio < 1.6 else "HIGH" if ratio < 2.5 else "EXTREME"
    score, pro, con, flags = 75 + {"LOW": -5, "NORMAL": 5, "HIGH": 0, "EXTREME": -10}[regime], [], [], []
    (con if regime in ("LOW", "EXTREME") else pro).append(f"volatility {regime.lower()}: ATR M5 {fmt(a5, d)} is "
                                                          f"{ratio:.1f}x its baseline")
    noise = g.risk / a5 if a5 else None
    if noise is not None and noise < 0.8:
        score -= 15
        flags.append("SL_INSIDE_NOISE")
        con.append(f"the SL is only {noise:.1f}x ATR M5 from the entry: one ordinary M5 candle can reach it")
    elif noise is not None and noise > 8:
        score -= 5
        flags.append("SL_VERY_WIDE")
        con.append(f"the SL is {noise:.1f}x ATR M5 from the entry: a very wide stop")
    elif noise is not None:
        pro.append(f"the SL is {noise:.1f}x ATR M5 from the entry: outside normal M5 noise")
    adr = today_pct = fits = None
    days = d1[-10:]
    if len(days) >= 5 and ctx["bid"] is not None and g.tps:
        adr = sum(b[2] - b[3] for b in days) / len(days)
        day = bucket(now, "D1")
        last = h1[-1][0] + 60 * MIN if h1 else 0
        today = [b for b in h1 if bucket(b[0], "D1") == day] + [b for b in m5 if b[0] >= last and
                                                               bucket(b[0], "D1") == day]
        used = (max(b[2] for b in today) - min(b[3] for b in today)) if today else 0.0
        today_pct, left, dist = round(100 * used / adr), adr - used, g.tps[0] - g.px(ctx["bid"])
        fits = dist <= max(left, 0) or used < 0.8 * adr
        if not fits:
            score -= 10
            flags.append("ADR_EXHAUSTED")
            con.append(f"today already moved {today_pct}% of the {len(days)}-day average range {fmt(adr, d)}; TP1 is "
                       f"{fmt(dist, d)} away with {fmt(max(left, 0), d)} left: it may need another session")
        else:
            pro.append(f"TP1 fits in the day's range: today moved {today_pct}% of the average {fmt(adr, d)}")
    else:
        flags.append("ADR_UNKNOWN")
    a50 = atr(m5, 50, len(m5) - 6)
    last6 = sum(b[2] - b[3] for b in m5[-6:]) / 6
    if a50 and last6 < 0.5 * a50:
        flags.append("COMPRESSION")
        pro.append(f"compression: the last 6 M5 average {last6 / a50:.1f}x ATR50 (a break is building)")
    last3, a50b = sum(b[2] - b[3] for b in m5[-3:]) / 3, atr(m5, 50, len(m5) - 3)
    if a50b and last3 >= 1.8 * a50b and m5[-1][4] < m5[-4][4]:
        score -= 10
        flags.append("VOLATILITY_EXPANSION_AGAINST")
        con.append(f"expansion against the setup: the last 3 M5 average {last3 / a50b:.1f}x ATR50, net against")
    status = "PASS" if score >= 70 else "CAUTION" if score >= 50 else "FAIL"
    return report(SPEC, status, score, 75, evidence_for=pro, evidence_against=con, flags=flags,
                  summary=f"{regime.lower()} volatility ({ratio:.1f}x), SL {noise:.1f}x ATR M5" if noise is not None
                  else f"{regime.lower()} volatility ({ratio:.1f}x)",
                  recommendation={"PASS": "NO_OPINION", "CAUTION": "WAIT", "FAIL": "AVOID"}[status],
                  regime=regime, atrRatio=round(ratio, 2), slInAtr=noise and round(noise, 2),
                  adr=adr and round(adr, d), todayRangePct=today_pct, tp1InAdrLeft=fits,
                  facts={"regime": regime, "atrRatio": round(ratio, 2), "slInAtr": noise and round(noise, 2),
                         "spike": regime == "EXTREME", "compression": "COMPRESSION" in flags,
                         "expansionAgainst": "VOLATILITY_EXPANSION_AGAINST" in flags})
