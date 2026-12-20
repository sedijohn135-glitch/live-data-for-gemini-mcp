"""Agent 8 · Invalidation: hard-invalidates only at the setup's explicit scenario boundary."""
from ..contract import MIN, NEVER, Spec, fmt, hm, report

SPEC = Spec(
    name="InvalidationAgent", key="invalidation",
    role="Detects a closed M5/M15 body breach of the explicit scenario invalidation, expiry, and non-terminal risk warnings.",
    prompt="""You are the Invalidation Agent. The scenario's explicit `invalidation` level has priority. Permanently
invalidate only after a CLOSED M5 or M15 candle body closes strictly beyond that explicit level after registration.
A wick, a close beyond the zone edge but still inside the explicit invalidation, repeated zone visits, opposite
momentum, or a forming candle is not permanent invalidation. A protective SL touch before any valid entry is not thesis invalidation, but it is a durable pre-entry risk fact:
record it and keep the setup active as CAUTION / WAIT. The Final Decision gate must block ENTER NOW for this setup;
do not set invalidated=true. If uncertain, return CAUTION / WAIT.
Expiry is EXPIRED, not a candle invalidation.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "m15", "bid", "now", "maxAgeMin"),
    forbidden=NEVER + ("invalidate from zone-edge close alone", "invalidate from a wick or forming candle",
                       "treat a protective SL touch as permanent thesis invalidation", "support an entry"),
    scoring="Hard BLOCK / INVALIDATE (95): first closed M5 or M15 body close strictly beyond the explicit scenario "
            "invalidation after registration; price between zone far edge and explicit invalidation is degradation / "
            "CAUTION only. Protective SL reached by a closed pre-entry M1 candle -> record preEntrySLTouched=true; "
            "Final must block ENTER NOW for this setup without setting invalidated=true. Expired at "
            "CONFIRMATION_MAX_SETUP_AGE_MINUTES "
            "-> EXPIRED. Soft: one M5 close beyond the zone edge but not the explicit invalidation, or price within "
            "0.25R of invalidation; no hard judgment from M1 wick/forming candles. Else PASS.",
    output={"invalidated": "bool", "invalidationType": "CLOSE_BEYOND_INVALIDATION | EXPIRED | null", "reason": "str",
            "invalidationTs": "closed-candle close timestamp or null", "invalidationTimeframe": "M5 | M15 | null",
            "preEntrySLTouched": "bool", "preEntrySLTs": "closed M1 close timestamp or null", "evidence": "[str]"},
    recommendations=("INVALIDATE", "WAIT", "NO_INVALIDATION"),
)


def hard(g, m1, m5, m15, d, created, now):
    """Return explicit permanent invalidation, if any; zone edges and protective SL are not hard invalidation."""
    breaches = []
    for tf, bars, span in (("M5", m5, 5 * MIN), ("M15", m15, 15 * MIN)):
        for b in bars:
            close_ms = b[0] + span
            if close_ms > created and close_ms <= now and b[4] < g.inv:
                breaches.append((close_ms, tf, b[4]))
    if breaches:
        close_ms, tf, close = min(breaches, key=lambda x: x[0])
        return ("CLOSE_BEYOND_INVALIDATION",
                f"{tf} closed at {hm(close_ms)} ({fmt(g.px(close), d)}) beyond the explicit invalidation "
                f"{fmt(g.px(g.inv), d)}",
                95, close_ms, tf)
    return None


def run(ctx):
    st, g, t, now = ctx["setup"], ctx["geo"], ctx["touch"], ctx["now"]
    d, created = st["digits"], st["timestamp"]
    # Defense in depth: only fully closed, post-registration observations are eligible, even in offline replays.
    # An M1 candle that opened before registration can contain a pre-registration SL wick; do not infer a
    # post-registration touch from its OHLC. M5/M15 invalidation is close-based, so a close after registration is usable.
    m1 = [b for b in ctx["m1"] if b[0] >= created and b[0] + MIN <= now]
    m5 = [b for b in ctx["m5"] if b[0] + 5 * MIN > created and b[0] + 5 * MIN <= now]
    m15 = [b for b in (ctx.get("m15") or ()) if b[0] + 15 * MIN > created and b[0] + 15 * MIN <= now]

    sl_bar = next((b for b in m1 if b[3] <= g.sl), None)
    sl_ts = sl_bar[0] + MIN if sl_bar else None
    found = hard(g, m1, m5, m15, d, created, now)
    age = (now - created) / MIN
    if found:
        kind, reason, conf, event_ms, event_tf = found
        evidence = [reason]
        flags = [kind]
        if sl_bar:
            sl_evidence = f"protective SL {fmt(g.px(g.sl), d)} was touched before a valid entry at {hm(sl_ts)}"
            evidence.append(sl_evidence)
            flags.append("PRE_ENTRY_SL_TOUCHED")
        return report(SPEC, "BLOCK", 0, conf, evidence_against=evidence, flags=flags, hard_block=True,
                      summary=f"INVALIDATED: {reason}", recommendation="INVALIDATE", invalidated=True,
                      invalidationType=kind, reason=reason, invalidationTs=event_ms, invalidationTimeframe=event_tf,
                      preEntrySLTouched=bool(sl_bar), preEntrySLTs=sl_ts, evidence=evidence)
    if age >= ctx["maxAgeMin"]:
        reason = f"no confirmed entry within {ctx['maxAgeMin']} min of the analysis"
        evidence = [reason]
        flags = ["EXPIRED"]
        if sl_bar:
            sl_evidence = f"protective SL {fmt(g.px(g.sl), d)} was touched before a valid entry at {hm(sl_ts)}"
            evidence.append(sl_evidence)
            flags.append("PRE_ENTRY_SL_TOUCHED")
        return report(SPEC, "BLOCK", 0, 100, evidence_against=evidence, flags=flags, hard_block=True,
                      summary=f"EXPIRED: {reason}", recommendation="INVALIDATE", invalidated=True,
                      invalidationType="EXPIRED", reason=reason, invalidationTs=now, invalidationTimeframe=None,
                      preEntrySLTouched=bool(sl_bar), preEntrySLTs=sl_ts, evidence=evidence)
    soft, score = [], 100
    after = [b for b in m5 if t.get("touched") and b[0] + 5 * MIN > (t.get("touchTime") or created)]
    if any(b[4] < g.far for b in after):
        soft.append("an M5 candle closed beyond the zone's far edge but not beyond the explicit invalidation")
        score = min(score, 60)
    if sl_bar:
        soft.append(f"protective SL {fmt(g.px(g.sl), d)} was touched before a valid entry; this is not permanent invalidation")
        score = min(score, 60)
    p = g.px(ctx["bid"])
    if p is not None and (p - g.inv) / g.risk < 0.25:
        soft.append(f"price within 0.25R of the explicit invalidation {fmt(g.px(g.inv), d)}")
        score = min(score, 80)
    if soft:
        return report(SPEC, "CAUTION", score, 70, evidence_against=soft,
                      flags=["PRE_ENTRY_SL_TOUCHED"] if sl_bar else ["INVALIDATION_RISK"],
                      summary="not permanently invalidated, but: " + "; ".join(soft), recommendation="WAIT",
                      invalidated=False, invalidationType=None, reason="; ".join(soft), invalidationTs=None,
                      invalidationTimeframe=None, preEntrySLTouched=bool(sl_bar), preEntrySLTs=sl_ts, evidence=soft)
    return report(SPEC, "PASS", 100, 85,
                  evidence_for=[f"explicit invalidation {fmt(g.px(g.inv), d)} intact; zone edge alone is not permanent"],
                  summary="no explicit hard invalidation", recommendation="NO_INVALIDATION", invalidated=False,
                  invalidationType=None, reason="", invalidationTs=None, invalidationTimeframe=None,
                  preEntrySLTouched=False, preEntrySLTs=None, evidence=[])
