"""The /vjeter ↔ /lir switch, stored in DATA_DIR (no deploy, no new env variables).

Modes (owner-selectable only, via the private Telegram commands /vjeter, /lir, /mes, /modi):
- "vjeter" (default): the bot works exactly as it does today (commit e7bceb1), with today's
  messages, WITHOUT the zone models A and B.
- "lir": everything of the /lir spec — the removed checks (clock/session/news/HTF/RR/SL-limits/
  touch-limit/PDA-consumed/shadow-delta), the relaxed contract acceptance, the Albanian emoji
  messages and the independent zone models A and B.
- "mes": everything of /lir (lir_active() stays True) PLUS the closed-candle confirmation
  models R (refuzim me bisht) and T (thyerje strukture) with their own sanity guards
  (min RR, news window, anti-chase cap). Switching back to /lir simply stops R/T.

The choice is a small JSON file inside DATA_DIR (mode.json). After a merge/deploy it starts as
"vjeter" (missing/corrupt file -> default). Switching never deletes anything: the SQLite zones,
the outbox and every state row stay untouched. A 1-second read cache keeps the per-tick hot path
cheap; the file is written atomically (tmp + replace).
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("prices")

MODE_VJETER = "vjeter"
MODE_LIR = "lir"
MODE_MES = "mes"
MODES = (MODE_VJETER, MODE_LIR, MODE_MES)
DEFAULT_MODE = MODE_VJETER
MODE_FILENAME = "mode.json"
_CACHE_TTL_MS = 1000

# Optional owner override of the module's DATA_DIR (main.py configures it at startup so the
# mode file always lands in the same DATA_DIR the bot already uses).
_override_dir: Path | None = None
_cache: dict = {"mode": None, "read_at": 0.0}


def _env_dir() -> Path:
    raw = (os.environ.get("DATA_DIR") or "").strip().strip("\"'").strip()
    return Path(raw) if raw else Path("data")


def resolve_dir() -> Path:
    return (_override_dir or _env_dir())


def configure(data_dir: Path | str | None) -> None:
    """Pin the DATA_DIR used for mode.json (called once from main.py with its own DATA)."""
    global _override_dir
    _override_dir = Path(data_dir) if data_dir is not None else None
    _cache["mode"], _cache["read_at"] = None, 0.0


def mode_file() -> Path:
    return resolve_dir() / MODE_FILENAME


def _read_file() -> dict:
    try:
        loaded = json.loads(mode_file().read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError, ValueError) as e:
        log.warning("mode.json unreadable (%s): staying in default mode '%s'", type(e).__name__, DEFAULT_MODE)
        return {}


def _normalize(mode) -> str:
    raw = str(mode or "").strip().lower()
    return raw if raw in MODES else DEFAULT_MODE


def current_mode() -> str:
    """The active mode with a 1s cache; a missing/corrupt file is the default ('vjeter')."""
    now = time.monotonic()
    if _cache["mode"] is not None and (now - _cache["read_at"]) < _CACHE_TTL_MS / 1000:
        return _cache["mode"]
    payload = _read_file()
    mode = _normalize(payload.get("mode"))
    _cache["mode"], _cache["read_at"] = mode, now
    return mode


def lir_active() -> bool:
    """True in /lir AND /mes (mes = lir + the R/T models). Checked on every evaluation."""
    return current_mode() in (MODE_LIR, MODE_MES)


def mes_active() -> bool:
    """True only in /mes — gates the closed-candle models R and T, nothing else."""
    return current_mode() == MODE_MES


def mode_info() -> dict:
    payload = _read_file()
    mode = _normalize(payload.get("mode"))
    return {
        "mode": mode,
        "lir": mode in (MODE_LIR, MODE_MES),
        "mes": mode == MODE_MES,
        "updated_at_ms": payload.get("updated_at_ms"),
        "updated_at": payload.get("updated_at"),
        "file": str(mode_file()),
        "settings": payload.get("settings") or {},
    }


def set_mode(mode: str, now_ms: int, *, updated_at: str | None = None) -> dict:
    """Persist the owner's choice atomically; keeps any custom settings block. Nothing else
    in DATA_DIR is touched — zones, outbox and history all stay as they are."""
    wanted = _normalize(mode)
    payload = _read_file()
    payload["mode"] = wanted
    payload["updated_at_ms"] = int(now_ms)
    if updated_at:
        payload["updated_at"] = str(updated_at)
    path = mode_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    _cache["mode"], _cache["read_at"] = wanted, time.monotonic()
    log.info("mode switched to '%s' (%s)", wanted, path)
    return mode_info()
