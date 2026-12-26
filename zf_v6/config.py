"""Runtime settings for the MULTISNIPER07 v6.0 Zero Float Live Execution Engine.

Operating Modes (server-controlled via OPERATING_MODE):
- LEGACY_COMPATIBILITY (default when OPERATING_MODE and ZF_V6_MODE are both unset):
    Preserves existing PR #35 production watch_v6 -> confirmation pipeline behavior on merge.
    Unified zf_v6 stays in paper mode with live_enter_now_enabled=False.
- UNIFIED_SHADOW:
    Preserves the existing configured production confirmation route AND runs the unified Zero Float
    engine in parallel strictly in paper/shadow mode on the shared cTrader connection (zero duplicate
    broker subscriptions, zero duplicate ENTER NOW, zero live delivery from shadow engine).
    Incomplete legacy flat watch_v6 calls log SHADOW_CONTRACT_INCOMPLETE without fabricating rules.
- UNIFIED_PAPER:
    Disables legacy V6 entry delivery; unified Zero Float engine runs in paper mode only.
- UNIFIED_LIVE:
    Unified Zero Float engine becomes the sole V6 entry & Telegram delivery authority; legacy V6
    entry delivery is strictly disabled. Requires ALL approved live policies (C01-C14),
    ZF_V6_MODE=live, ZF_V6_LIVE_ENTER_NOW=true, and verified broker metadata — else fails closed.
"""
import os
from dataclasses import dataclass
from pathlib import Path

from .agent_policy_registry import CONSOLIDATED_VALUE, LEGACY_VALUE, resolve_policy_mode
from .conflicts import APPROVED_LIVE_POLICIES, STRATEGY_CONFLICTS
from .decimal_utils import XAUUSD_SL_PIP_SIZE, to_decimal

OPERATING_MODES = (
    "LEGACY_COMPATIBILITY",
    "UNIFIED_SHADOW",
    "UNIFIED_PAPER",
    "UNIFIED_LIVE",
)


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


def effective_operating_mode() -> str:
    """Resolve explicit server-controlled OPERATING_MODE safely.

    If neither OPERATING_MODE nor ZF_V6_MODE is set (existing Railway env vars on PR #35 merge),
    defaults to LEGACY_COMPATIBILITY so existing live confirmation alerts are NOT silently broken.
    """
    raw = _env("OPERATING_MODE", "").upper()
    if raw in OPERATING_MODES:
        return raw
    zf_mode = _env("ZF_V6_MODE", "").lower()
    if zf_mode == "live":
        return "UNIFIED_LIVE"
    if zf_mode == "paper":
        return "UNIFIED_PAPER"
    return "LEGACY_COMPATIBILITY"


def consolidated_policy_enabled() -> bool:
    """Whether independent legacy V6 entry delivery must be fail-closed right now.

    This is intentionally separate from OPERATING_MODE: the consolidation flag is the rollback
    boundary requested for the 33-role policy, and legacy/shadow retain their prior send paths.
    Unknown values resolve to legacy through the same parser used by ``load_config``.
    """
    return resolve_policy_mode(_env("ZF_V6_AGENT_POLICY", LEGACY_VALUE)) == CONSOLIDATED_VALUE


@dataclass(frozen=True)
class ZFConfig:
    mode: str = "paper"                  # "paper" | "live"
    live_enter_now_enabled: bool = False # double guard: BOTH mode=="live" AND this True required to emit Telegram
    operating_mode: str = "UNIFIED_PAPER" # LEGACY_COMPATIBILITY | UNIFIED_SHADOW | UNIFIED_PAPER | UNIFIED_LIVE
    db_path: str = "data/zf_v6.db"
    db_path_source: str = "DATA_DIR"     # "ZF_V6_DB_PATH" | "DATA_DIR" | "default"
    max_tick_age_ms: int = 30_000        # 30s max tick staleness before blocking entry
    max_candle_lag_ms: int = 180_000     # 3m max lag since last expected M1 close
    max_clock_skew_ms: int = 5_000       # 5s allowed future timestamp tolerance
    shadow_compare_legacy_05r: bool = True  # record shadow comparison in DB only; NEVER triggers alerts
    allow_legacy_watch_enter_now: bool = False  # ALWAYS False in unified engine; legacy handled only by compat mode
    daily_loss_cooldown_enabled: bool = True    # Server-controlled risk policy (separate from strategy logic)
    daily_loss_cooldown_after: int = 2          # Existing policy default preserved unless operator changes
    paper_dev_profile: str = ""                 # Optional provisional PAPER-only profile (e.g. "paper_c01_c14"); IGNORED in live!
    require_news_calendar: bool = True          # Missing/stale news calendar != PASS
    require_spread_baseline: bool = False       # Optional strict gate when baseline <30 samples (still logs BASELINE_PENDING)
    spread_anomaly_multiple: float = 4.0        # Relative spread spike veto (>=4x median)
    event_queue_maxsize: int = 1024             # OrderedEventQueue capacity (overflow fails closed!)
    # Agent Policy Consolidation cutover/rollback flag (single flag, default legacy = champion unchanged):
    #   legacy       -> champion decision only (no policy shadow rows)
    #   shadow       -> champion decides; proposed consolidated verdict recorded in zf_agent_policy_shadow (zero sends)
    #   consolidated -> proposed consolidated verdict applies, but can only ever be equal or stricter than champion
    agent_policy: str = LEGACY_VALUE


def check_unified_live_readiness(
    cfg: ZFConfig,
    broker_specs: dict[str, dict] | None = None,
    critical_symbols: tuple[str, ...] = ("XAUUSD", "BTCUSD"),
) -> dict:
    """Validate EVERY prerequisite for UNIFIED_LIVE cutover. Fails closed on ANY missing item."""
    blockers: list[str] = []
    if cfg.operating_mode != "UNIFIED_LIVE":
        blockers.append(f"OPERATING_MODE={cfg.operating_mode} (must be UNIFIED_LIVE)")
    if cfg.mode != "live":
        blockers.append(f"ZF_V6_MODE={cfg.mode} (must be live)")
    if not cfg.live_enter_now_enabled:
        blockers.append("ZF_V6_LIVE_ENTER_NOW=false (must be true)")
    missing_policies = sorted(cid for cid in STRATEGY_CONFLICTS if not APPROVED_LIVE_POLICIES.get(cid))
    if missing_policies:
        blockers.append(f"APPROVED_LIVE_POLICIES missing {len(missing_policies)}/14 conflict approvals: {','.join(missing_policies[:5])}{'...' if len(missing_policies) > 5 else ''}")
    specs = broker_specs or {}
    unverified_syms = [s for s in critical_symbols if not (specs.get(s) or {}).get("tick_size_verified")]
    if unverified_syms:
        blockers.append(f"broker tick_size_verified=False for: {','.join(unverified_syms)}")
    if "XAUUSD" in critical_symbols:
        # Readiness may receive an explicit effective_sl_pip_size assertion from
        # deployment diagnostics. It defaults to the authorized fixed policy and
        # NEVER derives SL pip from broker pip_position/pip_size.
        raw_sl_pip = (specs.get("XAUUSD") or {}).get(
            "effective_sl_pip_size", XAUUSD_SL_PIP_SIZE
        )
        try:
            effective_sl_pip = to_decimal(raw_sl_pip)
        except ValueError:
            effective_sl_pip = None
        if effective_sl_pip != XAUUSD_SL_PIP_SIZE:
            blockers.append(
                "XAUUSD effective_sl_pip_size="
                f"{raw_sl_pip!r} (must be exactly {XAUUSD_SL_PIP_SIZE})"
            )
    return {"ready": not blockers, "blockers": blockers}


def load_config(data_dir: Path | None = None) -> ZFConfig:
    op_mode = effective_operating_mode()
    raw_zf_mode = _env("ZF_V6_MODE", "paper").lower()
    if raw_zf_mode not in ("paper", "live"):
        raw_zf_mode = "paper"
    raw_live_flag = _bool("ZF_V6_LIVE_ENTER_NOW", False)

    # In LEGACY_COMPATIBILITY, UNIFIED_SHADOW, and UNIFIED_PAPER the unified zf_v6 engine
    # MUST NEVER emit live Telegram alerts (only UNIFIED_LIVE can ever enable unified live mode).
    if op_mode == "UNIFIED_LIVE":
        mode = "live" if raw_zf_mode == "live" else "paper"
        live_enabled = raw_live_flag and mode == "live"
    else:
        mode = "paper"
        live_enabled = False

    env_data_dir = _env("DATA_DIR", "")
    override_db = _env("ZF_V6_DB_PATH", "")
    if override_db:
        db_path = override_db
        db_source = "ZF_V6_DB_PATH"
    elif data_dir is not None:
        db_path = str(data_dir / "zf_v6.db")
        db_source = "DATA_DIR" if env_data_dir else "default"
    elif env_data_dir:
        db_path = str(Path(env_data_dir) / "zf_v6.db")
        db_source = "DATA_DIR"
    else:
        db_path = "data/zf_v6.db"
        db_source = "default"

    cfg = ZFConfig(
        mode=mode,
        live_enter_now_enabled=live_enabled,
        operating_mode=op_mode,
        db_path=db_path,
        db_path_source=db_source,
        max_tick_age_ms=_int("ZF_V6_MAX_TICK_AGE_MS", 30_000, 1_000, 300_000),
        max_candle_lag_ms=_int("ZF_V6_MAX_CANDLE_LAG_MS", 180_000, 60_000, 900_000),
        max_clock_skew_ms=_int("ZF_V6_MAX_CLOCK_SKEW_MS", 5_000, 0, 60_000),
        shadow_compare_legacy_05r=_bool("ZF_V6_SHADOW_LEGACY_COMPARE", True),
        allow_legacy_watch_enter_now=False,
        daily_loss_cooldown_enabled=_bool("ZF_V6_DAILY_LOSS_COOLDOWN_ENABLED", True),
        daily_loss_cooldown_after=_int("ZF_V6_DAILY_LOSS_COOLDOWN_AFTER", 2, 1, 20),
        paper_dev_profile=_env("ZF_V6_PAPER_DEV_PROFILE", ""),
        require_news_calendar=_bool("ZF_V6_REQUIRE_NEWS_CALENDAR", True),
        require_spread_baseline=_bool("ZF_V6_REQUIRE_SPREAD_BASELINE", False),
        spread_anomaly_multiple=float(_env("ZF_V6_SPREAD_ANOMALY_MULT", "4.0") or "4.0"),
        event_queue_maxsize=_int("ZF_V6_EVENT_QUEUE_MAXSIZE", 1024, 16, 65536),
        agent_policy=resolve_policy_mode(_env("ZF_V6_AGENT_POLICY", LEGACY_VALUE)),
    )

    # Hard fail-closed guard: even if someone sets OPERATING_MODE=UNIFIED_LIVE, ZF_V6_MODE=live,
    # and ZF_V6_LIVE_ENTER_NOW=true, refuse live delivery if C01-C14 policy approvals are missing.
    if cfg.operating_mode == "UNIFIED_LIVE" and cfg.live_enter_now_enabled:
        check = check_unified_live_readiness(cfg)
        if not check["ready"]:
            # Note: broker tick_size_verified is also checked live at runtime in main.py/dispatch.
            policy_blockers = [b for b in check["blockers"] if "APPROVED_LIVE_POLICIES" in b]
            if policy_blockers:
                return ZFConfig(**{**cfg.__dict__, "mode": "paper", "live_enter_now_enabled": False})
    return cfg
