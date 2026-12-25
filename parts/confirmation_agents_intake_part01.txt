"""Agent 1 · Setup Intake: validates and normalizes a Master V6 or V13 setup before live confirmation."""
import math
import re

from ..contract import MIN, NEVER, Spec, report

SPEC = Spec(
    name="SetupIntakeAgent", key="intake",
    role="Data-quality gate for incoming Master V6 and V13 setups: complete, consistent and normalized, or rejected.",
    prompt="""You are the Setup Intake Agent. Your only responsibility is to validate and normalize incoming setups
from Master V6 or V13. You do not analyze live price reaction. You do not confirm entries. You do not invalidate from
market movement. You only check data quality and logical consistency.
Check setupId, pair, direction, zoneLow, zoneHigh, stopLoss, take profits if available, timestamp, timeframe or
source; that the BUY/SELL logic is right and the stop loss is on the correct side of the zone. An incomplete or
illogical setup is rejected and never passed to live confirmation.""",
    inputs=("raw", "now", "maxAgeMin"),
    forbidden=NEVER + ("read prices or candles", "judge or invalidate a setup from market movement"),
    scoring="100 for a complete, consistent setup, -10 per warning (entry outside the zone, explicit invalidation "
            "beyond the protective SL, no TP, no timeframe/source, SL buffer > 3x the zone width). Invalidation is "
            "required; explicit 0 means use the SL. Never silently substitute or clamp an explicit invalidation. "
            "Rejected (BLOCK, AVOID) when a required field is missing or a level is on the wrong side, or the timestamp "
            "is in the future or older than CONFIRMATION_MAX_SETUP_AGE_MINUTES.",
    output={"valid": "bool", "rejected": "bool", "warnings": "[str]", "missingFields": "[str]",
            "normalizedSymbol": "str", "setup": "the normalized setup, null when rejected"},
    recommendations=("NO_OPINION", "AVOID"),
)
REQUIRED = ("setupId", "pair", "direction", "zoneLow", "zoneHigh", "stopLoss", "timestamp")
SIDES = {"BUY": "BUY", "LONG": "BUY", "SELL": "SELL", "SHORT": "SELL"}
ALIASES = {"GOLD": "XAUUSD", "XAU": "XAUUSD", "BTC": "BTCUSD", "BITCOIN": "BTCUSD", "XBTUSD": "BTCUSD"}


def normalize_symbol(name):
    """'xau/usd', 'XAUUSD.r', 'gold' -> XAUUSD (display and matching only: data calls keep the account's name)."""
    k = re.split(r"[._]", re.sub(r"[\s/-]", "", str(name).upper()))[0]
    return ALIASES.get(k, k)


def run(ctx):
    raw, now = ctx["raw"], ctx["now"]
    missing = [k for k in REQUIRED if raw.get(k) in (None, "", [], 0)]
    if raw.get("invalidation") in (None, ""):
        missing.append("invalidation")
    problems, warnings = [], []
    side = SIDES.get(str(raw.get("direction", "")).strip().upper())
    if raw.get("direction") and not side:
        problems.append(f"direction {raw['direction']!r} is not BUY or SELL")
    num = {}
    for k in ("zoneLow", "zoneHigh", "stopLoss", "entry", "invalidation", "momentumTrigger"):
        v = raw.get(k)
        if v in (None, "") or (v == 0 and k != "invalidation"):
            continue
        if isinstance(v, bool):
            problems.append(f"{k} {v!r} is not a number")
            continue
        try:
            num[k] = float(v)
        except (TypeError, ValueError, OverflowError):
            problems.append(f"{k} {v!r} is not a finite number")
            continue
        if not math.isfinite(num[k]):
            problems.append(f"{k} must be finite")
            continue
        if num[k] < 0 or (num[k] == 0 and k != "invalidation"):
            problems.append(f"{k} must be > 0")
    raw_tps = raw.get("takeProfits") or []
    tps = []
    if not isinstance(raw_tps, (list, tuple)):
        problems.append("takeProfits must be a list of prices")
    else:
        for i, value in enumerate(raw_tps, 1):
            if isinstance(value, bool):
                problems.append(f"takeProfits[{i}] must be a finite positive price, not a boolean")
                continue
            if value in (None, "", 0):  # zero is the legacy 'no further TP' placeholder
                continue
            try:
                tp = float(value)
            except (TypeError, ValueError, OverflowError):
                problems.append(f"takeProfits[{i}] must be numeric")
                continue
            if not math.isfinite(tp) or tp <= 0:
                problems.append(f"takeProfits[{i}] must be finite and > 0")
                continue
            tps.append(tp)
    if not missing and not problems:
        s = 1 if side == "BUY" else -1
        lo, hi, sl = num["zoneLow"], num["zoneHigh"], num["stopLoss"]
        if lo >= hi:
            problems.append("zoneLow must be below zoneHigh")
        elif (sl - (lo if s > 0 else hi)) * s >= 0:
            problems.append(f"{side} needs the stop loss {'below' if s > 0 else 'above'} the zone")
        entry = num.get("entry", (lo + hi) / 2)
        if not num.get("entry"):
            warnings.append("no entry given: the zone middle is used")
        elif not lo <= entry <= hi:
            warnings.append("entry outside the zone")
        if (entry - sl) * s <= 0:
            problems.append(f"{side} needs the entry on the profit side of the stop loss")
        if any((t - hi if s > 0 else lo - t) <= 0 for t in tps):
            problems.append(f"{side} take profits must be {'above' if s > 0 else 'below'} the zone")
        elif any((b - a) * s <= 0 for a, b in zip(tps, tps[1:])):
            problems.append("take profits must run away from the entry (TP1, TP2, TP3)")
        if not tps:
            warnings.append("no take profit: RR cannot be measured")
        invalidation_input = raw.get("invalidationInput")
        if invalidation_input is None:
            invalidation_input = raw.get("invalidation")
        invalidation_source = raw.get("invalidationSource") or (
            "SL_DEFAULT" if num["invalidation"] == 0 else "EXPLICIT"
        )
        inv = sl if num["invalidation"] == 0 else num["invalidation"]
        if (inv - sl) * s < 0:
            warnings.append("explicit invalidation is beyond the protective SL; a pre-entry SL touch still blocks entry")
        if (entry - inv) * s <= 0:
            problems.append("invalidation must be on the stop-loss side of the entry")
        if lo < hi and abs((lo if s > 0 else hi) - sl) > 3 * (hi - lo):
            warnings.append("very wide SL buffer (> 3x the zone width)")
        if not (raw.get("timeframe") or raw.get("source")):
            warnings.append("no timeframe or source")
        age = (now - int(raw["timestamp"])) / MIN
        if age < -1:
            problems.append("timestamp is in the future")
        elif age > ctx["maxAgeMin"]:
            problems.append(f"setup is {age:.0f} min old (max {ctx['maxAgeMin']})")
    rejected = bool(missing or problems)
    symbol = normalize_symbol(raw.get("pair", ""))
    if rejected:
        why = (["missing " + ", ".join(missing)] if missing else []) + problems
        return report(SPEC, "BLOCK", 0, 100, evidence_against=why, flags=["SETUP_REJECTED"], hard_block=True,
                      summary="rejected: " + "; ".join(why), recommendation="AVOID", valid=False, rejected=True,
                      warnings=warnings, missingFields=missing, normalizedSymbol=symbol, setup=None)
    setup = {"setupId": str(raw["setupId"]), "source": raw.get("source") or "MASTER_V6", "pair": str(raw["pair"]),
             "symbol": symbol, "direction": side, "zoneLow": lo, "zoneHigh": hi, "entry": entry, "stopLoss": sl,
             "takeProfits": tps, "invalidation": inv, "momentumTrigger": num.get("momentumTrigger"),
             "invalidationInput": invalidation_input, "invalidationSource": invalidation_source,
             "legacyContract": bool(raw.get("legacyContract", False)),
             "notBefore": raw.get("notBefore"), "notAfter": raw.get("notAfter"),
             "requireMss": bool(raw.get("requireMss", False)), "requiredSweep": raw.get("requiredSweep"),
             "requiredIfvgLevel": raw.get("requiredIfvgLevel"),
             "timestamp": int(raw["timestamp"]), "timeframe": raw.get("timeframe") or "", "name": raw.get("name") or "",
             "digits": int(raw.get("digits") or 2)}
    return report(SPEC, "CAUTION" if warnings else "PASS", 100 - 10 * len(warnings), 100,
                  evidence_for=[f"{side} zone {lo:g}-{hi:g}, SL {sl:g} beyond the zone, {len(tps)} TP(s)"],
                  evidence_against=warnings, flags=["SETUP_WARNINGS"] if warnings else [],
                  summary="valid" + (" with warnings: " + "; ".join(warnings) if warnings else ""),
                  valid=True, rejected=False, warnings=warnings, missingFields=[], normalizedSymbol=symbol,
                  setup=setup)
