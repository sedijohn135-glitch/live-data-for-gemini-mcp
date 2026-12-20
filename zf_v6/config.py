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
    )
