"""CONFIRMATION_* settings from the environment (Railway variables, or the .env file main.py loads first).
A wrong value is logged and replaced by its default or clamped into range, never fatal."""
import functools
import logging
import os
from dataclasses import dataclass

log = logging.getLogger("confirmation")


@dataclass(frozen=True)
class Config:
    enabled: bool = False
    mode: str = "live"            # live: Telegram · simulation: the same analysis, messages only logged
    enter_score: int = 75
    wait_score: int = 60
    min_confidence: int = 60
    min_core_supporters: int = 2
    max_conflict: str = "MEDIUM"  # LOW | MEDIUM: the most conflict an ENTER NOW tolerates (HIGH never)
    live_acceptance: bool = True
    require_new_m1: bool = True
    no_chop_entry: bool = True    # away from the zone the reaction must be an impulse or a controlled pullback, never chop
    no_false_proof: bool = True   # a major false-confirmation proof (the push undone) vetoes ENTER NOW
    min_obstacle_r: float = 0.6   # no HTF obstacle closer than this to TP1 (0: off)
    min_hist_edge: float = 0.05   # the history's hit rate must beat the random walk by this much on MIN_ANALOGS+ turns (0: off)
    min_analogs: int = 30         # decided turns the Historian needs before its base rate can veto
    min_live_rr: float = 1.5      # an entry AT THIS PRICE still needs this RR to the last TP (0: off)
    min_footprints: int = 2       # the institutional weight the candles must show (a major counts 2, a minor 1; 0: off)
    profile: str = "zone"         # CONFIRMATION_PROFILE: zone (the bot as it is) | hybrid (the magnet map, entry A / B)
    min_retest_pct: float = 0.6   # CONFIRMATION_MIN_RETEST_PCT: share of the last push a pull-back must give back (0: off)
    min_resumption_vol: float = 1.5  # CONFIRMATION_MIN_RESUMPTION_VOL: the second leg's volume vs the M1 average
    cool_down_after: int = 2      # after this many lost ENTER NOWs today the next one needs a much stronger score (0: off)
    cool_down_score: int = 10     # the extra score the cool-down demands
    allow_legacy_v6: bool = True  # True in LEGACY_COMPATIBILITY/UNIFIED_SHADOW to preserve PR #35 alerts; forced False in UNIFIED_PAPER/UNIFIED_LIVE
    unified_single_authority: bool = False  # True in UNIFIED_PAPER/UNIFIED_LIVE: correlated legacy records send zero ENTER NOW (the Unified outbox is the sole sender)
    consolidated_single_authority: bool = False  # ZF_V6_AGENT_POLICY=consolidated: ALL independent V6 ENTER NOW sends are blocked; V13 is unchanged
    hold_ms: int = 60_000
    interval_ms: int = 1000
    max_age_min: int = 240
    money_per_r: float = 0.0      # CONFIRMATION_MONEY_PER_R: money per 1R, for the monthly report (0: R only)
    monthly_costs: float = 0.0    # CONFIRMATION_MONTHLY_COSTS: the month's costs (AI tools, Railway)
    smt_pairs: tuple = (("XAUUSD", "XAGUSD"), ("XAUUSD", "EURUSD"), ("BTCUSD", "ETHUSD"))  # CONFIRMATION_SMT_PAIRS
    bench: tuple = ()             # CONFIRMATION_BENCH: workers the owner took out of the vote (e.g. htf,ltf)


def _get(key):
    return os.environ.get(key, "").strip().strip("\"'").strip()


def _bool(key, default=True):
    raw = _get(key).lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    log.warning("%s=%r invalid: using %s", key, raw, default)
    return default


def _int(key, default, lo, hi):
    raw = _get(key)
    try:
        value = int(float(raw)) if raw else default
    except ValueError:
        log.warning("%s=%r is not a number: using %s", key, raw, default)
        value = default
    if not lo <= value <= hi:
        log.warning("%s=%s outside %s-%s: clamped", key, value, lo, hi)
        value = min(hi, max(lo, value))
    return value


def _float(key, default=0.0):
    raw = _get(key)
    try:
        return max(0.0, float(raw)) if raw else default
    except ValueError:
        log.warning("%s=%r is not a number: using %s", key, raw, default)
        return default


def _pairs(key):
    """SYMBOL:TWIN,SYMBOL:TWIN (a symbol may have several twins); off: no SMT check; wrong or empty: the default."""
    raw = _get(key)
    if raw.lower() in ("off", "none", "0"):
        return ()
    pairs = tuple(tuple(s.strip().upper() for s in x.split(":")) for x in raw.split(",") if x.strip())
    if pairs and all(len(p) == 2 and all(p) for p in pairs):
        return pairs
    if raw:
        log.warning("%s=%r: write SYMBOL:TWIN,SYMBOL:TWIN; using the default", key, raw)
    return Config.smt_pairs


@functools.cache
def settings():
    mode = _get("CONFIRMATION_MODE").lower() or "live"
    if mode not in ("live", "simulation"):
        log.warning("CONFIRMATION_MODE=%r unknown: using simulation (no Telegram)", mode)
        mode = "simulation"
    enter = _int("CONFIRMATION_ENTER_SCORE", 75, 50, 100)
    wait = _int("CONFIRMATION_WAIT_SCORE", 60, 0, 100)
    if wait >= enter:
        log.warning("CONFIRMATION_WAIT_SCORE %s >= ENTER %s: using %s", wait, enter, enter - 10)
        wait = enter - 10
    profile = _get("CONFIRMATION_PROFILE").lower() or "zone"
    if profile not in ("zone", "hybrid"):
        log.warning("CONFIRMATION_PROFILE=%r unknown: using zone (the bot as it is)", profile)
        profile = "zone"
    hybrid = profile == "hybrid"  # the magnet map: entry A on a free way, entry B after the pull-back is consumed
    conflict = _get("CONFIRMATION_MAX_CONFLICT_LEVEL").upper() or "MEDIUM"
    if conflict not in ("LOW", "MEDIUM"):
        log.warning("CONFIRMATION_MAX_CONFLICT_LEVEL=%r: HIGH conflict never allows ENTER NOW, using MEDIUM", conflict)
        conflict = "MEDIUM"
    raw_op_mode = _get("OPERATING_MODE").upper()
    raw_zf_mode = _get("ZF_V6_MODE").lower()
    if raw_op_mode in ("LEGACY_COMPATIBILITY", "UNIFIED_SHADOW", "UNIFIED_PAPER", "UNIFIED_LIVE"):
        op_mode = raw_op_mode
    elif raw_zf_mode == "live":
        op_mode = "UNIFIED_LIVE"
    elif raw_zf_mode == "paper":
        op_mode = "UNIFIED_PAPER"
    else:
        op_mode = "LEGACY_COMPATIBILITY"

    raw_allow_legacy = _get("CONFIRMATION_ALLOW_LEGACY_V6")
    if op_mode in ("UNIFIED_PAPER", "UNIFIED_LIVE"):
        allow_legacy_v6 = False
    elif raw_allow_legacy:
        allow_legacy_v6 = _bool("CONFIRMATION_ALLOW_LEGACY_V6", True)
        if not allow_legacy_v6:
            log.warning("CONFIRMATION_ALLOW_LEGACY_V6=false explicitly overrides %s: flat watch_v6 calls will NOT emit confirmation alerts!", op_mode)
    else:
        # Safe in-place upgrade: preserve existing PR #35 confirmation pipeline alerts
        # in LEGACY_COMPATIBILITY and UNIFIED_SHADOW unless explicitly switched off.
        allow_legacy_v6 = True

    return Config(enabled=_get("CONFIRMATION_SYSTEM_ENABLED").lower() in ("1", "true", "yes", "on"), mode=mode,
                  enter_score=enter, wait_score=wait, min_confidence=_int("CONFIRMATION_MIN_CONFIDENCE", 60, 0, 100),
                  min_core_supporters=_int("CONFIRMATION_MIN_CORE_SUPPORTERS", 2, 2, 5),
                  live_acceptance=_bool("CONFIRMATION_LIVE_ACCEPTANCE"),
                  require_new_m1=_bool("CONFIRMATION_REQUIRE_NEW_M1"),
                  no_chop_entry=_bool("CONFIRMATION_NO_CHOP_ENTRY"),
                  no_false_proof=_bool("CONFIRMATION_NO_FALSE_PROOF"),
                  min_obstacle_r=min(_float("CONFIRMATION_MIN_OBSTACLE_R", 0.6), 5.0),
                  min_hist_edge=min(_float("CONFIRMATION_MIN_HIST_EDGE", 0.05), 0.5),
                  min_analogs=_int("CONFIRMATION_MIN_ANALOGS", 30, 8, 1000),
                  min_live_rr=min(_float("CONFIRMATION_MIN_LIVE_RR", 1.0 if hybrid else 1.5), 10.0),
                  min_footprints=_int("CONFIRMATION_MIN_FOOTPRINTS", 1 if hybrid else 2, 0, 10),
                  profile=profile,
                  min_retest_pct=min(_float("CONFIRMATION_MIN_RETEST_PCT", 0.6), 1.0),
                  min_resumption_vol=min(_float("CONFIRMATION_MIN_RESUMPTION_VOL", 1.5), 10.0),
                  cool_down_after=_int("CONFIRMATION_COOL_DOWN_AFTER", 2, 0, 10),
                  cool_down_score=_int("CONFIRMATION_COOL_DOWN_SCORE", 10, 0, 30),
                  allow_legacy_v6=allow_legacy_v6,
                  unified_single_authority=op_mode in ("UNIFIED_PAPER", "UNIFIED_LIVE"),
                  # Keep confirmation independent of zf_v6 imports (enforced by test_no_execution).
                  # Only the exact normalized consolidated value activates this stricter boundary;
                  # empty/unknown values retain legacy behavior, matching resolve_policy_mode.
                  consolidated_single_authority=_get("ZF_V6_AGENT_POLICY").lower() == "consolidated",
                  hold_ms=_int("CONFIRMATION_HOLD_MS", 60_000, 2_000, 600_000),
                  max_conflict=conflict, interval_ms=_int("CONFIRMATION_AGENT_INTERVAL_MS", 1000, 250, 60_000),
                  max_age_min=_int("CONFIRMATION_MAX_SETUP_AGE_MINUTES", 240, 5, 1440),
                  money_per_r=_float("CONFIRMATION_MONEY_PER_R"), monthly_costs=_float("CONFIRMATION_MONTHLY_COSTS"),
                  smt_pairs=_pairs("CONFIRMATION_SMT_PAIRS"),
                  bench=tuple(x.strip() for x in _get("CONFIRMATION_BENCH").split(",") if x.strip()))
