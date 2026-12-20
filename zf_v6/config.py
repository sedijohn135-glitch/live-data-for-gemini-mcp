"""Runtime settings for the MULTISNIPER07 v6.0 Zero Float Live Execution Engine.

By default:
- ZF_V6_MODE=paper (NO live ENTER NOW Telegram alerts until tests and paper validation complete)
- ZF_V6_LIVE_ENTER_NOW=false (explicit second guard for live Telegram delivery)
- Unresolved strategy conflicts default to FAIL_CLOSED.
"""
import os
from dataclasses import dataclass
from pathlib import Path


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, "").strip().strip("\"'").strip() or default


def _bool(key: str, default: bool = False) -> bool:
    raw = _env(key).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _int(key: str, default: int, lo: int, hi: int) -> int:
    raw = _env(key)
    try:
        val = int(raw) if raw else default
    except ValueError:
        return default
    return min(hi, max(lo, val))


@dataclass(frozen=True)
class ZFConfig:
    mode: str = "paper"                  # "paper" | "live"
    live_enter_now_enabled: bool = False # double guard: BOTH mode=="live" AND this True required to emit Telegram
    db_path: str = "data/zf_v6.db"
    max_tick_age_ms: int = 30_000        # 30s max tick staleness before blocking entry
    max_candle_lag_ms: int = 180_000     # 3m max lag since last expected M1 close
    max_clock_skew_ms: int = 5_000       # 5s allowed future timestamp tolerance
    shadow_compare_legacy_05r: bool = True  # record shadow comparison in DB only; NEVER triggers alerts
    allow_legacy_watch_enter_now: bool = False  # ALWAYS False in production; legacy payloads cannot emit ENTER NOW
    daily_loss_cooldown_enabled: bool = True    # Server-controlled risk policy (separate from strategy logic)
    daily_loss_cooldown_after: int = 2          # Existing policy default preserved unless operator changes
    paper_dev_profile: str = ""                 # Optional provisional PAPER-only profile (e.g. "paper_c01_c14"); IGNORED in live!
    require_news_calendar: bool = True          # Missing/stale news calendar != PASS
    require_spread_baseline: bool = False       # Optional strict gate when baseline <30 samples (still logs BASELINE_PENDING)
    spread_anomaly_multiple: float = 4.0        # Relative spread spike veto (>=4x median)
    event_queue_maxsize: int = 1024             # OrderedEventQueue capacity (overflow fails closed!)


def load_config(data_dir: Path | None = None) -> ZFConfig:
    mode = _env("ZF_V6_MODE", "paper").lower()
    if mode not in ("paper", "live"):
        mode = "paper"
    default_db = str((data_dir or Path(_env("DATA_DIR", "data"))) / "zf_v6.db")
    return ZFConfig(
        mode=mode,
        live_enter_now_enabled=_bool("ZF_V6_LIVE_ENTER_NOW", False),
        db_path=_env("ZF_V6_DB_PATH", default_db),
        max_tick_age_ms=_int("ZF_V6_MAX_TICK_AGE_MS", 30_000, 1_000, 300_000),
        max_candle_lag_ms=_int("ZF_V6_MAX_CANDLE_LAG_MS", 180_000, 60_000, 900_000),
        max_clock_skew_ms=_int("ZF_V6_MAX_CLOCK_SKEW_MS", 5_000, 0, 60_000),
        shadow_compare_legacy_05r=_bool("ZF_V6_SHADOW_LEGACY_COMPARE", True),
        allow_legacy_watch_enter_now=False,  # Hard policy: legacy watch scenarios never emit REAL CONFIRMATION
        daily_loss_cooldown_enabled=_bool("ZF_V6_DAILY_LOSS_COOLDOWN_ENABLED", True),
        daily_loss_cooldown_after=_int("ZF_V6_DAILY_LOSS_COOLDOWN_AFTER", 2, 1, 20),
        paper_dev_profile=_env("ZF_V6_PAPER_DEV_PROFILE", ""),
        require_news_calendar=_bool("ZF_V6_REQUIRE_NEWS_CALENDAR", True),
        require_spread_baseline=_bool("ZF_V6_REQUIRE_SPREAD_BASELINE", False),
        spread_anomaly_multiple=float(_env("ZF_V6_SPREAD_ANOMALY_MULT", "4.0") or "4.0"),
        event_queue_maxsize=_int("ZF_V6_EVENT_QUEUE_MAXSIZE", 1024, 16, 65536),
    )
