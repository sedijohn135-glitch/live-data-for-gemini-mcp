"""What every confirmation agent shares: its SPEC, the one report it returns, the checks of that report, and the
setup's geometry in BUY terms (a SELL's prices negated, as old.flip does for candles, so one code serves both sides).

Read-only by construction: nothing in this package can place, change or close an order. It has no broker code and
never imports ctrader.py (test_confirmation.py checks both). The human decides and enters manually in MT5 Mobile."""
import bisect
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MIN = 60_000
NY = ZoneInfo("America/New_York")
STATUSES = ("PASS", "CAUTION", "FAIL", "BLOCK", "NOT_APPLICABLE")
RECOMMENDATIONS = ("SUPPORT_ENTRY", "WAIT", "AVOID", "INVALIDATE", "NO_OPINION")
DECISIONS = ("ENTER NOW", "WAIT", "AVOID", "INVALIDATED", "CANCELLED", "EXPIRED", "MISSED_MOVE")
CORE = ("priceAction", "marketStructure", "liquidity", "momentum", "riskReward")  # the agents an entry needs
NEVER = ("place, modify or close an order or a position", "use MT5 / cTrader for execution",
         "decide the final entry (only the Final Decision Agent decides)", "send Telegram messages")
FIELDS = {"agentName": str, "status": str, "score": int, "confidence": int, "evidenceFor": list,
          "evidenceAgainst": list, "riskFlags": list, "hardBlock": bool, "needsMoreData": bool, "summary": str,
          "recommendation": str}
# Flags that stop an ENTER NOW whoever raises them; the text is what the human reads on Telegram.
SEVERE = {
    "HIGH_IMPACT_NEWS": "high-impact USD news within 30 minutes",
    "ABNORMAL_SPREAD": "the spread is abnormally wide",
    "EXTREME_VOLATILITY": "extreme volatility / spike",
    "MARKET_STALE": "no fresh candles (market closed or feed lag)",
    "PRICE_AT_OR_BEYOND_SL": "price is at or beyond the SL",
    "PRICE_TOO_FAR_FROM_ZONE": "price is too far from the zone (late entry)",
    "RR_BELOW_1": "reward below 1R from here",
    "ZONE_BROKEN": "an M5 candle closed through the zone",
    "AGENT_ERROR": "an agent failed: its data could not be judged",
    "STRONG_OPPOSITE_PATTERN": "a strong opposite candlestick pattern just closed",
    "LTF_ALL_AGAINST": "M15, M5 and M1 all move against the setup",
    "LIQUIDITY_TRAP_CONFIRMED": "a liquidity trap is proven (fake reclaim, new extreme beyond the sweep)",
    "STOP_RUN_BOTH_SIDES": "a stop run on both sides (manipulation candle)",
    "FALSE_CONFIRMATION": "the confirmation is proven fake (the push was erased / rejected)",
}


@dataclass(frozen=True)
class Spec:
    """An agent's charter. `prompt` is its internal prompt (the rules its code enforces), `inputs` the only data it
    may read (the orchestrator hands it nothing else), `forbidden` what it must never do, `scoring` its rules,
    `output` its fields beyond the common report, `recommendations` the only recommendations it may give."""
    name: str
    key: str
    role: str
    prompt: str
    inputs: tuple
    forbidden: tuple
    scoring: str
    output: dict = field(default_factory=dict)
    recommendations: tuple = ("SUPPORT_ENTRY", "WAIT", "AVOID", "NO_OPINION")


def clamp(x, lo=0, hi=100):
    return int(round(min(hi, max(lo, x))))


def report(spec, status, score, confidence, *, evidence_for=(), evidence_against=(), flags=(), hard_block=False,
           needs_more_data=False, summary="", recommendation="NO_OPINION", **extra):
    """The common agent report: {agentName, status, score, confidence, evidenceFor, evidenceAgainst, riskFlags,
    hardBlock, needsMoreData, summary, recommendation} plus the agent's own fields."""
    return {"agentName": spec.name, "status": status, "score": clamp(score), "confidence": clamp(confidence),
            "evidenceFor": list(evidence_for), "evidenceAgainst": list(evidence_against),
            "riskFlags": sorted(set(flags)), "hardBlock": bool(hard_block), "needsMoreData": bool(needs_more_data),
            "summary": summary, "recommendation": recommendation, **extra}


def not_applicable(spec, why, **extra):
    return report(spec, "NOT_APPLICABLE", 0, 0, summary=why,
                  recommendation="NO_OPINION" if "NO_OPINION" in spec.recommendations else spec.recommendations[-1],
                  **extra)


def validate(r, spec):
    """Schema and role violations of a report (empty list = valid)."""
    issues = [f"missing {k}" for k in (*FIELDS, *spec.output) if k not in r]
    issues += [f"{k} is not {t.__name__}" for k, t in FIELDS.items()
               if k in r and (not isinstance(r[k], t) or (t is int and isinstance(r[k], bool)))]
    if r.get("agentName") != spec.name:
        issues.append(f"agentName {r.get('agentName')!r} is not {spec.name}")
    if r.get("status") not in STATUSES:
        issues.append(f"status {r.get('status')!r} unknown")
    for k in ("score", "confidence"):
        if isinstance(r.get(k), int) and not 0 <= r[k] <= 100:
            issues.append(f"{k} {r[k]} outside 0-100")
    if r.get("recommendation") not in spec.recommendations:
        issues.append(f"recommendation {r.get('recommendation')!r} is not allowed for {spec.name}")
    if r.get("hardBlock") and r.get("status") != "BLOCK":
        issues.append("hardBlock without status BLOCK")
    if "finalDecision" in r and spec.key != "final":
        issues.append("only the Final Decision Agent may set finalDecision")
    if r.get("invalidated") and spec.key != "invalidation":
        issues.append("only the Invalidation Agent may invalidate a setup")
    return issues


@dataclass(frozen=True)
class Geo:
    """The setup in BUY terms: price comes down into the zone from above; near = the edge touched first, far = the
    edge beyond which the zone is broken; sl < far < near < tps. px() converts a price either way."""
    s: int
    far: float
    near: float
    width: float
    sl: float
    entry: float
    inv: float
    tps: tuple
    trigger: float | None
    risk: float  # plan R: entry - SL

    def px(self, x):
        return None if x is None else x * self.s


def geo(setup):
    s = 1 if setup["direction"] == "BUY" else -1
    far, near = sorted(z * s for z in (setup["zoneLow"], setup["zoneHigh"]))
    trig = setup.get("momentumTrigger")
    return Geo(s, far, near, near - far, setup["stopLoss"] * s, setup["entry"] * s, setup["invalidation"] * s,
               tuple(t * s for t in setup["takeProfits"]), trig * s if trig else None,
               (setup["entry"] - setup["stopLoss"]) * s)


def since(bars, t):
    """Index of the first candle that opens at or after t."""
    return bisect.bisect_left(bars, (t,))


def rng(b):
    return b[2] - b[3]


def body(b):
    return abs(b[4] - b[1])


def up(b):
    return b[4] > b[1]


def lower(b):
    return min(b[1], b[4]) - b[3]


def upper(b):
    return b[2] - max(b[1], b[4])


def group(bars, minutes):
    """Candles of a higher timeframe built from lower ones by time (the last group may still be forming)."""
    out, span = [], minutes * MIN
    for t, o, h, lo, c, v in bars:
        k = t // span * span
        if out and out[-1][0] == k:
            p = out[-1]
            out[-1] = (k, p[1], max(p[2], h), min(p[3], lo), c, p[5] + v)
        else:
            out.append((k, o, h, lo, c, v))
    return out


DERIVED = ("-SH", "-RT")  # setups born from a stop hunt / a retest: followed, never derived again
HUNT = ("CLOSE_BEYOND_INVALIDATION",)  # only an explicit scenario-boundary close may start a hunt follow-up


def follow_mode(decision, inv_type, setup_id, touched):
    """What the agents keep following after a decision that ends a setup: 'trade' (after ENTER NOW), 'hunt' (price
    went beyond: a stop hunt or a dead setup?), 'retest' (the move left: a new setup on the same zone), 'outcome' (did
    TP1 or the SL come first after the decision?) or None."""
    derived = setup_id.endswith(DERIVED)
    if decision == "ENTER NOW":
        return "trade"
    if decision == "INVALIDATED" and inv_type in HUNT and not derived:
        return "hunt"
    if decision == "MISSED_MOVE":
        return None if derived else "retest"
    if touched and decision in ("INVALIDATED", "EXPIRED") and inv_type != "SL_TOUCHED":
        return "outcome"
    return None


def is_v13(x):
    """True when a record, setup dict or setupId belongs to V13 (including its -SH / -RT derived setups)."""
    if isinstance(x, dict):
        sid = x.get("id") or x.get("setupId") or (x.get("setup") or {}).get("setupId") or ""
        src = x.get("source") or (x.get("setup") or {}).get("source") or ""
        return str(sid).startswith("V13-") or src == "V13"
    return str(x).startswith("V13-")


def source_tag(x):
    """Short source name shown to the owner on Telegram headers: 'V13' or 'V6'."""
    return "V13" if is_v13(x) else "V6"


def fmt(x, digits):
    return "n/a" if x is None else f"{x:.{digits}f}"


def hm(ms):
    return f"{datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(NY):%H:%M} NY"
