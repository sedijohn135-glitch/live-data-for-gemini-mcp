"""Live per-evaluation diagnostics for Unified v6.1 (Railway logs + get_v6_status MCP tool).

Installed read-only from zf_v6/__init__.py (no edits to main.py / unified_authority.py needed):

* Every UnifiedV6Pipeline.evaluate() call is recorded. One compact line is logged to the
  "prices" logger (Railway logs), for example:

      v6 eval <setup_id> v<ver> <SYMBOL> <SIDE> now=<ms> n=<count> decision=WAIT status=WATCHING
      enter_now=False outbox=False setup_valid=0 conf=0 exec=0 zf=DENIED inspector=VETO:1:...
      gates=33(pass=20,pending=8,fail=5,na=0) failed=[U08_SESSION_KILL_ZONE=FAIL: ...]
      blockers=[...] agents=[zoneTouch=PASS, ...] score=0 suppressed=0

  A line is emitted immediately whenever the decision / gate statuses / blockers / inspector /
  agent statuses change, when ENTER NOW fires, and at least every ZF_EVAL_LOG_REPEAT_S seconds
  (default 5) while they stay identical, so Railway stays readable. `n=` counts ALL evaluations
  (every evaluation updates the snapshot below, even when its log line is coalesced).
* The latest snapshot per setup is returned as `last_eval` from status_summary(), so the
  get_v6_status MCP tool shows the live gate matrix (U01..U33), the agent statuses and the
  blocking reasons at the moment it is called. If no evaluation happened since boot, the
  DB-persisted gate matrix is shown instead.

The wrappers never change an outcome, a gate or a decision: the original return value is
always passed through untouched.
"""
from __future__ import annotations

import functools
import json
import logging
import os
import threading
import time

log = logging.getLogger("prices")

_LOCK = threading.Lock()
_LATEST: dict[tuple[str, int], dict] = {}
_LOG_STATE: dict[tuple[str, int], dict] = {}
_MAX_SETUPS = 64
_INSTALLED = False

_PASS = "PASS"
_NA = "NOT_APPLICABLE"
_FAIL_STATUSES = ("FAIL", "CONFLICT_UNRESOLVED", "UNSUPPORTED")
_PENDING_STATUSES = ("PENDING", "WAIT", "NOT_READY", "ADVISORY", "UNKNOWN")


def _clip(value, limit: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: max(0, limit - 3)] + "..."


def _repeat_ms() -> int:
    try:
        return max(0, int(float(os.environ.get("ZF_EVAL_LOG_REPEAT_S", "5")) * 1000))
    except Exception:
        return 5000


def _tick_price(value):
    """Exact quote as a JSON number (None when absent); Decimal is kept exact via str()."""
    if value is None:
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _build_snapshot(outcome, config, now_ms, wall_ms: int, count: int, tick=None) -> dict:
    gates = dict(getattr(outcome, "gate_matrix", None) or {})
    gate_status: dict[str, str] = {}
    counts = {"pass": 0, "pending": 0, "fail": 0, "na": 0}
    failed: list[dict] = []
    for key, g in gates.items():
        g = g or {}
        st = str(g.get("status", "UNKNOWN"))
        gate_status[str(key)] = st
        if st == _PASS:
            counts["pass"] += 1
        elif st == _NA:
            counts["na"] += 1
        elif st in _FAIL_STATUSES:
            counts["fail"] += 1
        else:
            counts["pending"] += 1
        if st != _PASS:
            failed.append({
                "gate": str(key),
                "status": st,
                "detail": _clip(g.get("detail", ""), 200),
                "hard": bool(g.get("hard", True)),
            })
    failed.sort(key=lambda f: (f["hard"] is False, f["status"] not in _FAIL_STATUSES, f["gate"]))

    insp = getattr(outcome, "inspector_result", None) or {}
    summary = getattr(outcome, "agent_summary", None) or {}
    rec = summary.get("reconciled") if isinstance(summary.get("reconciled"), dict) else {}
    agents: dict[str, str] = {}
    for k, v in rec.items():
        v = v or {}
        agents[str(k)] = str(v.get("effective_status", v.get("canonical_status", "UNKNOWN")))
    ev = getattr(outcome, "evidence", None) or {}
    trap = ev.get("trap") if isinstance(ev.get("trap"), dict) else {}
    quote = ev.get("quote") if isinstance(ev.get("quote"), dict) else {}
    # The quote this evaluation pass actually used (the tick passed into evaluate). The
    # evidence dict has no "quote" key, so reading it always returned null.
    if tick is not None:
        bid_v, ask_v = _tick_price(getattr(tick, "bid", None)), _tick_price(getattr(tick, "ask", None))
    else:
        bid_v, ask_v = quote.get("bid"), quote.get("ask")
    return {
        "source": "live_eval",
        "ts_ms": int(wall_ms),
        "eval_now_ms": int(now_ms) if isinstance(now_ms, (int, float)) else None,
        "eval_count": int(count),
        "decision": str(getattr(outcome, "final_decision", "")),
        "engine_status": str(getattr(outcome, "engine_status", "")),
        "enter_now": getattr(outcome, "final_decision", "") == "ENTER NOW",
        "outbox_enqueued": bool(getattr(outcome, "should_enqueue_outbox", False)),
        "setup_valid": bool(getattr(outcome, "setup_valid", False)),
        "confirmation_complete": bool(getattr(outcome, "confirmation_complete", False)),
        "execution_valid": bool(getattr(outcome, "execution_valid", False)),
        "zero_float_status": str(getattr(outcome, "zero_float_status", "")),
        "inspector": {
            "approved": bool(insp.get("approved")),
            "defects": [_clip(d, 240) for d in (insp.get("defects") or [])][:8],
        },
        "gate_counts": counts,
        "gates": gate_status,
        "failed_gates": failed,
        "blocking_reasons": [_clip(r, 300) for r in (getattr(outcome, "blocking_reasons", None) or [])][:12],
        "agents": agents,
        "agents_total": summary.get("total_modules_accounted"),
        "advisory_score": summary.get("advisory_score"),
        "safety_blocks": [_clip(x, 200) for x in (summary.get("safety_blocks") or [])][:8],
        "missing_required": [_clip(x, 200) for x in (summary.get("missing_required") or [])][:8],
        "supervisor_stuck": summary.get("supervisor_stuck") or None,
        "trap_phase": trap.get("phase"),
        "bid": bid_v,
        "ask": ask_v,
        "config_mode": getattr(config, "mode", None),
        "live_enter_now_enabled": getattr(config, "live_enter_now_enabled", None),
    }


def _signature(snap: dict) -> tuple:
    return (
        snap["decision"], snap["engine_status"], snap["enter_now"], snap["outbox_enqueued"],
        snap["setup_valid"], snap["confirmation_complete"], snap["execution_valid"],
        snap["zero_float_status"], snap["trap_phase"], snap["bid"], snap["ask"],
        tuple(sorted(snap["gates"].items())),
        tuple(snap["blocking_reasons"][:6]),
        tuple(snap["inspector"]["defects"]),
        tuple(sorted(snap["agents"].items())),
    )


def _format_line(setup_id: str, version: int, symbol: str, side: str, snap: dict,
                 suppressed: int, inspected: bool) -> str:
    c = snap["gate_counts"]
    failed_items = snap["failed_gates"]
    failed = "; ".join(
        f"{f['gate']}={f['status']}: {_clip(f['detail'], 110)}" for f in failed_items[:7]
    )
    if len(failed_items) > 7:
        failed += f"; +{len(failed_items) - 7} more"
    blockers = " | ".join(snap["blocking_reasons"][:4])
    insp = snap["inspector"]
    insp_txt = "approved" if insp["approved"] else (
        f"VETO:{len(insp['defects'])}:" + "; ".join(_clip(d, 120) for d in insp["defects"][:2])
    )
    agents = ",".join(f"{k}={v}" for k, v in sorted(snap["agents"].items()))
    return (
        f"v6 eval {setup_id} v{version} {symbol} {side} now={snap.get('eval_now_ms')} n={snap['eval_count']} "
        f"decision={snap['decision']} status={snap['engine_status']} enter_now={snap['enter_now']} "
        f"outbox={snap['outbox_enqueued']} setup_valid={int(snap['setup_valid'])} "
        f"conf={int(snap['confirmation_complete'])} exec={int(snap['execution_valid'])} "
        f"zf={snap['zero_float_status']} inspector={insp_txt} "
        f"gates={len(snap['gates'])}(pass={c['pass']},pending={c['pending']},fail={c['fail']},na={c['na']}) "
        f"failed=[{failed}] blockers=[{blockers}] agents=[{agents}] "
        f"score={snap.get('advisory_score')} suppressed={suppressed}"
        + (" dispatch_revalidation" if inspected else "")
    )


def _fallback_db_snapshot(db, setup_id: str, version: int) -> dict | None:
    """DB-persisted gate matrix for setups not evaluated since boot (survives restarts)."""
    try:
        row = db.get_setup(setup_id, version)
    except Exception:
        return None
    if not row:
        return None
    try:
        st = json.loads(row.get("state_json") or "{}")
    except Exception:
        st = {}
    gates = st.get("gate_matrix") or {}
    if not gates:
        return None
    gate_status = {str(k): str((g or {}).get("status", "UNKNOWN")) for k, g in gates.items()}
    counts = {"pass": 0, "pending": 0, "fail": 0, "na": 0}
    failed = []
    for key, g in gates.items():
        g = g or {}
        status = str(g.get("status", "UNKNOWN"))
        if status == _PASS:
            counts["pass"] += 1
        elif status == _NA:
            counts["na"] += 1
        elif status in _FAIL_STATUSES:
            counts["fail"] += 1
        else:
            counts["pending"] += 1
        if status != _PASS:
            failed.append({
                "gate": str(key), "status": status,
                "detail": _clip(g.get("detail", ""), 200), "hard": bool(g.get("hard", True)),
            })
    return {
        "source": "db_state",
        "ts_ms": row.get("updated_at_ms"),
        "eval_now_ms": row.get("last_tick_ms"),
        "eval_count": None,
        "decision": None,
        "engine_status": row.get("engine_status"),
        "gate_counts": counts,
        "gates": gate_status,
        "failed_gates": failed,
        "blocking_reasons": [_clip(r, 300) for r in (st.get("blocking_reasons") or [])][:12],
        "inspector": None,
        "agents": {},
        "trap_phase": st.get("last_trap_phase"),
        "note": "No evaluation since process start; showing DB-persisted gate matrix.",
    }


def record_evaluation(pipeline, outcome, now_ms=None, tick=None) -> None:
    """Store the latest snapshot and emit the (coalesced) log line. Never raises."""
    try:
        setup_id = str(getattr(outcome, "setup_id", "?"))
        version = int(getattr(outcome, "setup_version", 0) or 0)
        symbol = str(getattr(outcome, "symbol", "?"))
        side = str(getattr(outcome, "side", "?"))
        key = (setup_id, version)
        wall_ms = int(time.time() * 1000)
        with _LOCK:
            prev = _LATEST.get(key)
            count = (prev["eval_count"] + 1) if prev and prev.get("eval_count") is not None else 1
            snap = _build_snapshot(outcome, getattr(pipeline, "config", None), now_ms, wall_ms, count,
                                   tick=tick)
            _LATEST[key] = snap
            if len(_LATEST) > _MAX_SETUPS:
                oldest = sorted(_LATEST, key=lambda k: _LATEST[k]["ts_ms"])[: len(_LATEST) - _MAX_SETUPS]
                for old in oldest:
                    if old != key:
                        _LATEST.pop(old, None)
                        _LOG_STATE.pop(old, None)
            state = _LOG_STATE.get(key) or {"sig": None, "ts": 0, "suppressed": 0}
            sig = _signature(snap)
            changed = sig != state["sig"]
            due = (wall_ms - state["ts"]) >= _repeat_ms()
            if changed or due or snap["enter_now"]:
                suppressed = state["suppressed"]
                state = {"sig": sig, "ts": wall_ms, "suppressed": 0}
                _LOG_STATE[key] = state
                line = _format_line(setup_id, version, symbol, side, snap, suppressed,
                                    inspected=bool(outcome.should_enqueue_outbox and outcome.final_decision != "ENTER NOW"))
                log.info("%s", line)
            else:
                state["suppressed"] = state["suppressed"] + 1
                _LOG_STATE[key] = state
    except Exception:  # diagnostics must never break an evaluation
        log.debug("v6 eval diagnostics failed", exc_info=True)


def latest(setup_id: str | None = None, version: int | None = None) -> dict | None:
    """Latest recorded snapshot (a copy) for one setup, or for all when setup_id is None."""
    with _LOCK:
        if setup_id is None:
            return {f"{k[0]}:v{k[1]}": json.loads(json.dumps(v)) for k, v in _LATEST.items()}
        snap = _LATEST.get((str(setup_id), int(version or 0)))
        return json.loads(json.dumps(snap)) if snap else None


def _wrap_evaluate(cls) -> None:
    orig = cls.evaluate
    if getattr(orig, "_v6_eval_diag", False):
        return

    @functools.wraps(orig)
    def evaluate(self, *args, **kwargs):
        outcome = orig(self, *args, **kwargs)
        record_evaluation(self, outcome, kwargs.get("now_ms"), tick=kwargs.get("tick"))
        return outcome

    evaluate._v6_eval_diag = True
    cls.evaluate = evaluate


def _wrap_status_summary(cls) -> None:
    orig = getattr(cls, "status_summary", None)
    if orig is None or getattr(orig, "_v6_eval_diag", False):
        return

    @functools.wraps(orig)
    def status_summary(self, symbol=None):
        summary = orig(self, symbol)
        try:
            for item in summary.get("setups") or []:
                sid = item.get("setup_id")
                ver = item.get("setup_version")
                snap = latest(sid, ver)
                if snap is None and self.db is not None:
                    snap = _fallback_db_snapshot(self.db, sid, ver)
                item["last_eval"] = snap
        except Exception:
            log.debug("v6 status_summary diagnostics failed", exc_info=True)
        return summary

    status_summary._v6_eval_diag = True
    cls.status_summary = status_summary


def install() -> None:
    """Idempotently wrap UnifiedV6Pipeline.evaluate + both status_summary twins."""
    global _INSTALLED
    if _INSTALLED:
        return
    try:
        from .unified_authority import UnifiedV6Pipeline
        _wrap_evaluate(UnifiedV6Pipeline)
        _wrap_status_summary(UnifiedV6Pipeline)
    except Exception:
        log.debug("v6 eval_diag: UnifiedV6Pipeline wrap failed", exc_info=True)
    try:
        from .engine import ZeroFloatEngine
        _wrap_status_summary(ZeroFloatEngine)
    except Exception:
        log.debug("v6 eval_diag: ZeroFloatEngine wrap failed", exc_info=True)
    _INSTALLED = True
