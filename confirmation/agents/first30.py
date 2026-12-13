"""First 30 Minutes Guard: one process, the first 30 minutes after ENTER NOW. Checks closed M5 candles for proof that
the entry confirmation collapsed right after entry."""
from core import displacement

from ..contract import MIN, NEVER, Spec, body, fmt, hm, report, rng, up
from .false_confirm import engulfs

SPEC = Spec(
    name="First30MinAgent", key="first30",
    role="One process, the first 30 minutes after ENTER NOW: detects an entry confirmation that collapses right away.",
    prompt="""You are the First 30 Minutes Agent. Your one process begins right after an ENTER NOW and lasts 30
minutes: on every closed M5 candle you check whether the entry confirmation just collapsed — an M5 close back inside
the zone together with an opposite engulfing candle or a strong displacement candle against the trade. When both hold,
you flag FALSE_CONFIRMATION with the candle proofs so the human can protect or exit manually in MT5. You never judge
pre-entry setups and you never touch a position.""",
    inputs=("setup", "geo", "trade", "m5"),
    forbidden=NEVER + ("judge pre-entry confirmations", "invent a proof the candles do not show"),
    scoring="BUY terms, closed M5 candles after the entry (first 30 min). Failed = an M5 close back inside the zone "
            "(<= near edge) plus at least one of: an opposite M5 engulfing the candle before it, or an opposite M5 "
            "displacement (>= 1.8 ATR10, body >= 60%). FAIL 15 (AVOID, FALSE_CONFIRMATION) when failed, else PASS 80.",
    output={"proofs": "[str]", "points": "int", "falseConfirmation": "bool"},
    recommendations=("AVOID", "NO_OPINION"),
)
AFTER_MS = 30 * MIN


def run(ctx):
    """The first 30 min after ENTER NOW: did the confirmation collapse? ctx['trade']: the followed trade (real
    prices: entry {px, t}). -> a report with falseConfirmation True when it failed."""
    g, m5, tr, st = ctx["geo"], ctx["m5"], ctx["trade"], ctx["setup"]
    d, e_t = st["digits"], tr["entry"]["t"]
    post = [j for j in range(len(m5)) if m5[j][0] + 5 * MIN > e_t]
    back = next((m5[j] for j in post if m5[j][4] <= g.near), None)
    hits = []
    for j in post:
        b = m5[j]
        if j and engulfs(m5[j - 1], b):
            hits.append(f"M5 {hm(b[0])} engulfed the candle before it, against the trade")
        if j >= 10 and not up(b) and body(b) >= 0.6 * rng(b) and displacement(m5, j) >= 1.8:
            hits.append(f"M5 {hm(b[0])} displacement against the trade ({displacement(m5, j):.1f}x ATR)")
    failed = back is not None and bool(hits)
    proofs = ([f"M5 {hm(back[0])} closed {fmt(g.px(back[4]), d)} back inside the zone"] if back else []) + hits[:2]
    return report(SPEC, "FAIL" if failed else "PASS", 15 if failed else 80, 75,
                  evidence_for=[] if failed else ["the confirmation holds after the entry"],
                  evidence_against=proofs if failed else [], flags=["FALSE_CONFIRMATION"] * failed,
                  summary="the confirmation failed after the entry" if failed else "the confirmation holds",
                  recommendation="AVOID" if failed else "NO_OPINION", proofs=proofs, points=2 * len(proofs),
                  falseConfirmation=failed)
