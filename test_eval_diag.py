"""Regression tests for the live per-evaluation diagnostics (zf_v6/eval_diag.py).

Every UnifiedV6Pipeline.evaluate() call must:
  - emit one compact "v6 eval ..." line to the "prices" logger (Railway logs) that names
    the failing gates, the blocking reasons, the 33-agent statuses and the inspector verdict;
  - be readable live from the get_v6_status MCP tool, which prints
    engine.status_summary()["setups"] as JSON, via a `last_eval` snapshot per setup.
The diagnostics are read-only: outcomes are returned unchanged.
"""
import json
import logging

from zf_v6 import eval_diag
from zf_v6.config import ZFConfig
from zf_v6.db import ZFDatabase
from zf_v6.engine import ZeroFloatEngine
from zf_v6.market_feed import Tick
from zf_v6.unified_authority import UnifiedV6Pipeline

import test_unified_v6 as tu

T0 = tu.T0
MIN = 60_000

NO_PROFILE_CFG = ZFConfig(
    mode="paper",
    live_enter_now_enabled=False,
    paper_dev_profile="",
    require_news_calendar=False,
    require_spread_baseline=False,
)


def _eval(pipe, cid, bars, bid, ask, now):
    t = Tick.from_raw("BTCUSD", bid, ask, now, now, 1)
    return pipe.evaluate(cid, 1, tick=t, raw_bars_by_tf=bars, connected=True, now_ms=now,
                         news_events=(), spread_baseline=10.0)


def _new_pipe_with_setup(setup_id="BTC-DIAG-1"):
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, NO_PROFILE_CFG)
    c = tu.scenario_a_short(setup_id=setup_id, conflict_resolutions={})
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    return db, pipe, setup_id


def test_evaluate_logs_line_and_exposes_last_eval(caplog):
    db, pipe, sid = _new_pipe_with_setup()
    try:
        caplog.set_level(logging.INFO, logger="prices")
        out = _eval(pipe, sid, tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                    "46500.00", "46501.00", T0 + 10 * MIN)
        lines = [r.getMessage() for r in caplog.records if r.name == "prices"
                 and r.getMessage().startswith("v6 eval ")]
        assert lines, "no 'v6 eval ...' line was logged"
        line = lines[-1]
        assert f"v6 eval {sid} v1 BTCUSD" in line, line
        assert "decision=" in line and "enter_now=" in line, line
        assert "gates=" in line and "failed=[" in line and "blockers=[" in line, line
        assert "agents=[" in line and "inspector=" in line and "zf=" in line, line

        # get_v6_status prints status_summary()["setups"] as JSON -> must be serializable
        summary = json.loads(json.dumps(pipe.status_summary(symbol="BTCUSD")))
        item = next(s for s in summary["setups"] if s["setup_id"] == sid)
        snap = item["last_eval"]
        assert snap and snap["source"] == "live_eval", snap
        assert len(snap["gates"]) >= 33, snap["gates"]  # U01..U33 (+ U31B)
        assert snap["decision"] == out.final_decision
        assert snap["engine_status"] == out.engine_status
        assert snap["enter_now"] is (out.final_decision == "ENTER NOW")
        assert snap["blocking_reasons"], snap
        assert len(snap["agents"]) == 33, "agent statuses missing from last_eval"
        non_pass = {k for k, v in snap["gates"].items() if v != "PASS"}
        assert {f["gate"] for f in snap["failed_gates"]} == non_pass
        assert snap["inspector"]["approved"] in (True, False)

        # the twin status_summary (ZeroFloatEngine) exposes the same snapshot
        twin = json.loads(json.dumps(ZeroFloatEngine(db, NO_PROFILE_CFG).status_summary(symbol="BTCUSD")))
        twin_item = next(s for s in twin["setups"] if s["setup_id"] == sid)
        assert twin_item["last_eval"]["gates"] == snap["gates"]
    finally:
        db.close()


def test_repeated_identical_evaluations_are_counted_and_coalesced(caplog, monkeypatch):
    monkeypatch.setenv("ZF_EVAL_LOG_REPEAT_S", "3600")
    db, pipe, sid = _new_pipe_with_setup("BTC-DIAG-2")
    try:
        caplog.set_level(logging.INFO, logger="prices")
        bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
        for _ in range(4):
            _eval(pipe, sid, bars, "46500.00", "46501.00", T0 + 10 * MIN)
        lines = [r.getMessage() for r in caplog.records if r.name == "prices"
                 and r.getMessage().startswith(f"v6 eval {sid}")]
        assert len(lines) == 1, lines  # identical repeats are counted, not spammed
        snap = eval_diag.latest(sid, 1)
        assert snap["eval_count"] == 4, snap["eval_count"]
    finally:
        db.close()


def test_status_summary_falls_back_to_db_gate_matrix_after_restart():
    db, pipe, sid = _new_pipe_with_setup("BTC-DIAG-3")
    try:
        _eval(pipe, sid, tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
              "46500.00", "46501.00", T0 + 10 * MIN)
        live = eval_diag.latest(sid, 1)
        eval_diag._LATEST.clear()  # simulate a process restart: memory snapshot gone
        try:
            summary = pipe.status_summary(symbol="BTCUSD")
            item = next(s for s in summary["setups"] if s["setup_id"] == sid)
            snap = item["last_eval"]
            assert snap["source"] == "db_state", snap
            assert snap["gates"] == live["gates"]
            assert snap["gate_counts"] == live["gate_counts"]
        finally:
            eval_diag._LATEST.clear()
    finally:
        db.close()
