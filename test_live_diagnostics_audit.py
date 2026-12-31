"""Regression tests for the live-diagnostics audit (status desync, wall-clock feed lag,
last_eval quote, riskReward vs U21). Diagnostic/fail-closed only: no strategy rule changes.

Run: python -m pytest -o asyncio_mode=auto test_live_diagnostics_audit.py
"""
import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest

import main
from test_unified_v6 import BTC_SPEC, T0 as T_START, scenario_a_short, synth_btc_short_bars
from zf_v6 import agent_bridge, eval_diag
from zf_v6.agent_bridge import run_unified_agents
from zf_v6.contract import parse_and_validate_contract
from zf_v6.lir import lir_rr_gate
from zf_v6.market_feed import Tick, check_data_health
from zf_v6.shared_facts import build_shared_facts

T_ACTIVE = T_START + 14 * 60_000


# ---------------------------------------------------------------- #1 confirmation status
class _FakeDB:
    def __init__(self, rows):
        self._rows = rows

    def list_setups(self, symbol=None, active_only=False):
        assert active_only is True
        return list(self._rows)


def _confirmation_status(monkeypatch, feed_ready: bool, rows: list[dict],
                         legacy_records: dict | None = None) -> str:
    # Isolate from the real local legacy_v0 store: stub it with a known, empty (or given) box.
    box = {"records": legacy_records or {}}
    monkeypatch.setattr(main.confirmation, "ensure_state", lambda root: box)
    # The trailing per-record detail block needs full legacy records; these tests only check counts.
    monkeypatch.setattr(main.confirmation, "status_text", lambda root: "(legacy detail stubbed)")
    monkeypatch.setenv("CONFIRMATION_SYSTEM_ENABLED", "true")
    monkeypatch.setenv("CONFIRMATION_MODE", "live")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-chat")
    main.confirmation.config.settings.cache_clear()
    monkeypatch.setattr(main, "_get_zf", lambda: (_FakeDB(rows), None))
    monkeypatch.setattr(main.ct, "ready", SimpleNamespace(is_set=lambda: feed_ready))
    try:
        return asyncio.run(main._run_confirmation_status())
    finally:
        main.confirmation.config.settings.cache_clear()


def test_confirmation_status_counts_v6_setups_and_reads_live_feed_flag(monkeypatch):
    rows = [{"engine_status": "WATCHING"}] * 2 + [{"engine_status": "NEEDS_REANALYSIS"}]
    text = _confirmation_status(monkeypatch, True, rows)
    assert "cTrader market feed connected: True" in text
    assert "MULTISNIPER07 v6.0 active setups: 3 (NEEDS_REANALYSIS=1, WATCHING=2)" in text
    assert "legacy_v0 confirmation records active: 0" in text
    assert "Next step: setups are being evaluated" in text
    assert "ask Gemini to call watch_v6" not in text  # never tells the user to register setups


def test_confirmation_status_counts_legacy_v0_separately(monkeypatch):
    rows = [{"engine_status": "WATCHING"}]
    legacy = {
        "BTC-OLD:v1": {"state": "WAITING_FOR_ZONE_TOUCH"},  # active legacy record
        "BTC-DONE:v1": {"state": "CONFIRMED_ENTRY"},         # terminal: not counted
    }
    text = _confirmation_status(monkeypatch, True, rows, legacy_records=legacy)
    assert "MULTISNIPER07 v6.0 active setups: 1 (WATCHING=1)" in text
    assert "legacy_v0 confirmation records active: 1" in text


def test_confirmation_status_reports_disconnect_and_zero_v6_setups(monkeypatch):
    text = _confirmation_status(monkeypatch, False, [])
    assert "cTrader market feed connected: False" in text
    assert "MULTISNIPER07 v6.0 active setups: 0 (none)" in text
    assert "Next step: restore the cTrader connection" in text


# ---------------------------------------------------------------- #2 wall-clock feed lag
def _tick(ts: int) -> Tick:
    return Tick.from_raw("BTCUSD", "47034.00", "47036.00", ts, ts, 1, event_id="WC1")


def test_u05_fails_when_evaluation_clock_lags_wall_clock():
    eval_now = T_ACTIVE
    tick = _tick(eval_now)
    lagging = check_data_health("BTCUSD", True, tick, {}, eval_now, required_tfs=(),
                                max_tick_age_ms=30_000, wall_now_ms=eval_now + 110_000)
    assert lagging.reliable is False
    assert any(i.startswith("EVAL_BEHIND_WALL_CLOCK(110000ms>30000ms)") for i in lagging.issues)

    fresh = check_data_health("BTCUSD", True, tick, {}, eval_now, required_tfs=(),
                              max_tick_age_ms=30_000, wall_now_ms=eval_now + 5_000)
    assert not any(i.startswith("EVAL_BEHIND_WALL_CLOCK") for i in fresh.issues)


def test_wall_clock_check_is_off_without_wall_clock():
    # Replay / unit callers pass no wall clock: their historical clock must not be judged.
    report = check_data_health("BTCUSD", True, _tick(T_ACTIVE), {}, T_ACTIVE, required_tfs=())
    assert not any(i.startswith("EVAL_BEHIND_WALL_CLOCK") for i in report.issues)


# ---------------------------------------------------------------- #3 last_eval bid/ask
def _outcome(setup_id="BTC-TEST", version=1):
    return SimpleNamespace(
        setup_id=setup_id, setup_version=version, symbol="BTCUSD", side="SHORT",
        final_decision="WAIT", engine_status="WATCHING", setup_valid=False,
        confirmation_complete=False, execution_valid=False, zero_float_status="DENIED",
        should_enqueue_outbox=False, gate_matrix={}, blocking_reasons=[], evidence={},
        agent_summary=None, inspector_result=None,
    )


def test_last_eval_bid_ask_are_the_quote_the_evaluation_used():
    tick = Tick.from_raw("BTCUSD", "50907.74", "50909.74", T_ACTIVE, T_ACTIVE, 1, event_id="Q1")
    eval_diag.record_evaluation(SimpleNamespace(config=None), _outcome("BTC-LASTEVAL"), T_ACTIVE, tick=tick)
    snap = eval_diag.latest("BTC-LASTEVAL", 1)
    assert snap is not None
    assert snap["bid"] == 50907.74 and snap["ask"] == 50909.74
    assert snap["bid"] is not None and snap["ask"] is not None


def test_last_eval_quote_is_null_only_without_a_tick():
    eval_diag.record_evaluation(SimpleNamespace(config=None), _outcome("BTC-NOTICK"), T_ACTIVE, tick=None)
    snap = eval_diag.latest("BTC-NOTICK", 1)
    assert snap["bid"] is None and snap["ask"] is None


# ---------------------------------------------------------------- #5 riskReward vs U21
@pytest.mark.parametrize("tick_present,spread_ok,expected", [
    (True, True, "PASS"),
    (True, False, "FAIL"),
    (False, False, "PASS"),  # U21 never failed without a tick, the agent must match it
])
def test_lir_rr_gate_truth_table(tick_present, spread_ok, expected):
    status, _ = lir_rr_gate({"spread_ok": spread_ok, "spread": "1.0"}, object() if tick_present else None)
    assert status == expected


def _shared_btc(now_ms=T_ACTIVE):
    contract = parse_and_validate_contract(
        scenario_a_short(created_at="2026-12-16T08:00:00-05:00", valid_until="2026-12-16T17:00:00-05:00"),
        BTC_SPEC)
    tick = Tick.from_raw("BTCUSD", "47034.00", "47036.00", now_ms, now_ms, 1, event_id="RR1")
    return build_shared_facts(contract=contract, spec=BTC_SPEC, tick=tick,
                              raw_bars_by_tf=synth_btc_short_bars(T_START), connected=True,
                              now_ms=now_ms, mode="paper")


@pytest.mark.parametrize("lir_on", [True, False])
def test_riskreward_agent_agrees_with_u21_gate(monkeypatch, lir_on):
    monkeypatch.setattr(agent_bridge, "lir_active", lambda: lir_on)
    shared = _shared_btc()
    # The bug: the canonical RR/SL check says FAIL (RR/SL limits, removed in /lir) while the
    # spread is within the contract maximum. U21 under /lir passes; the agent must not say FAIL.
    shared["risk"] = {**shared["risk"], "status": "FAIL", "reason": "canonical RR/SL check failed",
                      "spread_ok": True}
    res = run_unified_agents(shared)
    agent_status = res["reconciled"]["riskReward"]["effective_status"]
    if lir_on:
        assert agent_status == "PASS"
        assert agent_status == lir_rr_gate(shared["risk"], shared["tick"])[0]  # == U21 gate
    else:
        assert agent_status == "FAIL"  # outside /lir the canonical RR/SL check is unchanged


# ---------------------------------------------------------------- #2 tick coalescing (batch)
class _FakeCache:
    def __init__(self):
        self.ingested = []
        self.bars = []
        self.latest = {}

    def ingest_tick(self, tick):
        self.ingested.append(tick)
        self.latest[tick.symbol] = tick

    def ingest_closed_bar(self, symbol, bar):
        self.bars.append((symbol, bar))

    def latest_tick(self, symbol):
        return self.latest.get(symbol)


def _ev(kind, symbol, tick=None, bar=None, ts=0):
    return SimpleNamespace(kind=kind, symbol=symbol, tick=tick, bar=bar, receive_ts_ms=ts)


def _mk_tick(symbol, n):
    return SimpleNamespace(symbol=symbol, bid=100.0 + n, ask=100.1 + n, timestamp_ms=n, received_ms=n)


def _run_batch(monkeypatch, events):
    calls = []  # ("eval", symbol, tick_bid) or ("lir", symbol, tick_bid)
    cache = _FakeCache()

    async def fake_eval(symbol, now, tick=None, allow_dispatch=True, ingest_tick=True, run_ab=True, **kw):
        calls.append(("eval", symbol, tick.bid if tick else None, run_ab, ingest_tick))

    def fake_lir(symbol, tick, now, bars_by_tf=None):
        calls.append(("lir", symbol, tick.bid if tick else None))

    monkeypatch.setitem(main._ZF_RUNTIME, "cache", cache)
    monkeypatch.setattr(main, "_zf_evaluate_symbol", fake_eval)
    monkeypatch.setattr(main, "_lir_ab_tick", fake_lir)
    monkeypatch.setattr(main, "_zf_notify_dispatch", lambda: None)
    asyncio.run(main._zf_process_event_batch(events, 0))
    return calls


def test_batch_runs_zone_models_per_tick_but_engine_once_per_symbol(monkeypatch):
    events = [_ev("TICK", "BTCUSD", _mk_tick("BTCUSD", i), ts=i) for i in range(1, 6)]
    events += [_ev("TICK", "XAUUSD", _mk_tick("XAUUSD", i), ts=i) for i in range(1, 3)]
    calls = _run_batch(monkeypatch, events)

    lir = [c for c in calls if c[0] == "lir"]
    assert [c[1:] for c in lir if c[1] == "BTCUSD"] == [("BTCUSD", 101.0 + i) for i in range(5)]  # every tick, in order
    assert len([c for c in lir if c[1] == "XAUUSD"]) == 2

    evals = [c for c in calls if c[0] == "eval"]
    assert len(evals) == 2  # one full evaluation per symbol per batch, not per tick
    by_sym = {c[1]: c for c in evals}
    assert by_sym["BTCUSD"][2] == 105.0  # on the LATEST btc tick
    assert by_sym["XAUUSD"][2] == 102.0
    assert all(c[3] is False for c in evals)  # zone models not run twice
    assert all(c[4] is False for c in evals)  # tick already ingested, not re-ingested


def test_bar_close_flushes_pending_tick_before_it_is_applied(monkeypatch):
    bar = SimpleNamespace(tf="M1", close=1.0)
    events = [
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 1), ts=1),
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 2), ts=2),
        _ev("BAR_CLOSE", "BTCUSD", bar=bar, ts=3),
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 4), ts=4),
    ]
    calls = _run_batch(monkeypatch, events)
    # exact order: tick1 lir, tick2 lir, BAR flushes pending tick2 then evaluates the bar,
    # tick4 lir, end-of-batch flush of tick4.
    assert [c[0] for c in calls] == ["lir", "lir", "eval", "eval", "lir", "eval"]
    evals = [c for c in calls if c[0] == "eval"]
    assert [c[2] for c in evals] == [102.0, 102.0, 104.0]


def test_disconnect_flushes_all_pending_symbols(monkeypatch):
    events = [
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 1), ts=1),
        _ev("TICK", "XAUUSD", _mk_tick("XAUUSD", 1), ts=1),
        _ev("DISCONNECT", "BTCUSD", ts=2),
    ]
    calls = _run_batch(monkeypatch, events)
    evals = [c for c in calls if c[0] == "eval"]
    assert sorted(c[1] for c in evals) == ["BTCUSD", "XAUUSD"]
    # both were flushed before the batch ended, i.e. before anything after the disconnect
    assert all(c[3] is False for c in evals)


# ---------------------------------------------------------------- #4 U18 fact wiring / registration validation
import copy
import json as _json

from test_zf_v6 import XAU_SPEC, base_short_contract, make_clean_short_bars, run_eval
from zf_v6 import fact_registry
from zf_v6.contract import export_json_schema


def _contract_with_pda_condition(cond: dict) -> dict:
    c = base_short_contract(setup_id="FACT-REG")
    c["pda_context"]["pda_validity_conditions"] = cond
    return c


def _register_error(contract: dict) -> str:
    with pytest.raises(ValueError) as exc:
        parse_and_validate_contract(_json.dumps(contract), XAU_SPEC)
    return str(exc.value)


def test_permanent_invalidation_is_rejected_at_registration():
    # SQLite lifecycle column, not a condition fact. Used as a FACT it could only ever be UNKNOWN.
    msg = _register_error(_contract_with_pda_condition({"op": "FACT", "key": "permanent_invalidation"}))
    assert "permanent_invalidation" in msg and "lifecycle" in msg


def test_thesis_matches_side_is_rejected_in_pda_slot_with_correct_slot_named():
    msg = _register_error(_contract_with_pda_condition({"op": "FACT", "key": "thesis_matches_side"}))
    assert "not available in pda_validity_conditions" in msg
    assert "relevant_htf_conditions" in msg  # tells the author where it belongs


def test_unknown_and_aliased_keys_are_rejected_no_loose_aliases():
    for bad in ("d1_bias", "opposing_fvg_cleared_alias", "pending_obj_collection"):
        msg = _register_error(_contract_with_pda_condition({"op": "FACT", "key": bad}))
        assert "unknown fact key" in msg and "no aliases" in msg, bad


def test_canonical_key_in_its_own_slot_is_accepted():
    c = _contract_with_pda_condition({"op": "FACT", "key": "pda_touched"})
    parse_and_validate_contract(_json.dumps(c), XAU_SPEC)  # must not raise
    c2 = base_short_contract(setup_id="FACT-REG-2")
    c2["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "thesis_matches_side"}
    parse_and_validate_contract(_json.dumps(c2), XAU_SPEC)  # must not raise


def test_sentinel_never_triggered_only_in_thesis_invalidation():
    c = base_short_contract(setup_id="FACT-SENT")
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "never_triggered"}
    parse_and_validate_contract(_json.dumps(c), XAU_SPEC)  # allowed here
    msg = _register_error(_contract_with_pda_condition({"op": "FACT", "key": "never_triggered"}))
    assert "not available in pda_validity_conditions" in msg


def test_schema_exposes_closed_enum_with_polarity_and_slots():
    key = export_json_schema()["$defs"]["condition"]["properties"]["key"]
    assert key["enum"] == sorted(fact_registry.FACT_CATALOG)
    assert "permanent_invalidation" not in key["enum"] and "thesis_matches_side" in key["enum"]
    cat = key["x-fact_catalog"]
    assert cat["pda_touched"]["true_means"] and cat["pda_touched"]["false_means"]  # boolean polarity
    assert "pda_validity_conditions" in key["x-slot_fact_keys"]
    assert "thesis_matches_side" not in key["x-slot_fact_keys"]["pda_validity_conditions"]


def test_pda_slot_matches_what_evaluate_pda_actually_supplies(monkeypatch):
    """Drift guard: the PDA slot must list exactly the keys the real PDA producer emits."""
    import zf_v6.pda as pda_mod
    seen: list[set] = []
    real = pda_mod.evaluate_condition

    def spy(node, facts):
        seen.append(set(facts))
        return real(node, facts)

    monkeypatch.setattr(pda_mod, "evaluate_condition", spy)
    run_eval(base_short_contract(setup_id="FACT-DRIFT"), make_clean_short_bars())
    assert seen, "PDA evaluation did not run"
    assert seen[0] == set(fact_registry.SLOT_KEYS["pda_validity_conditions"])


def test_stored_legacy_unknown_key_stays_fail_closed_at_evaluation():
    """A setup registered BEFORE the rule keeps its key. It must still never pass."""
    from test_zf_v6 import run_eval_legacy
    c = base_short_contract(setup_id="FACT-LEGACY")
    c["pda_context"]["pda_validity_conditions"] = {"op": "FACT", "key": "permanent_invalidation"}
    out, _engine, _db = run_eval_legacy(c, make_clean_short_bars())
    assert out.evidence["pda"]["status"] != "PASS"
    assert out.setup_valid is False


def test_active_macros_rejected_in_final_gates_with_replacement_hint():
    c = base_short_contract(setup_id="FACT-MACROS")
    c["final_gates"]["macro_conditions"] = {"op": "FACT", "key": "active_macros"}
    msg = _register_error(c)
    assert "active_macros" in msg and "active_macro_any" in msg


# ---------------------------------------------------------------- #7 option A + U22 diagnostics
from zf_v6 import unified_authority as ua
from zf_v6.conditions import EvalResult


@pytest.fixture
def clean_missed_throttle():
    main._ZF_MISSED_LAST_EVAL.clear()
    yield
    main._ZF_MISSED_LAST_EVAL.clear()


def _outcome_with_u23(status: str, detail: str):
    return SimpleNamespace(gate_matrix={"U23_MODEL_TRIGGER_AND_PRICE": {"status": status, "detail": detail}})


def test_u23_marker_only_for_missed_entry_fail(clean_missed_throttle):
    assert main._zf_u23_missed_entry(_outcome_with_u23("FAIL", "MISSED_ENTRY: price ran beyond TP1 (never chase)"))
    assert not main._zf_u23_missed_entry(_outcome_with_u23("PENDING", "Model #1 awaiting sweep"))
    assert not main._zf_u23_missed_entry(_outcome_with_u23("FAIL", "wrong direction"))
    assert not main._zf_u23_missed_entry(SimpleNamespace(gate_matrix={}))


def test_missed_entry_throttle_skips_only_within_interval(clean_missed_throttle):
    key = ("BTCUSD_V6_X_L2", 1)
    t0 = 1_000_000
    assert main._zf_skip_missed_entry(key, t0, force=False) is False  # never evaluated: run
    main._zf_note_missed_entry(key, _outcome_with_u23("FAIL", "MISSED_ENTRY: beyond TP1"), t0)
    assert main._zf_skip_missed_entry(key, t0 + 1_000, force=False) is True   # inside interval: skip
    assert main._zf_skip_missed_entry(key, t0 + main.MISSED_ENTRY_EVAL_INTERVAL_MS, force=False) is False
    assert main._zf_skip_missed_entry(key, t0 + 1_000, force=True) is False   # bar close / non-tick: never skip
    assert main._zf_skip_missed_entry(key, t0 - 5_000, force=False) is False  # clock went backwards: never skip


def test_throttle_is_lifted_as_soon_as_u23_is_no_longer_missed(clean_missed_throttle):
    key = ("XAUUSD_V6_X_S2", 1)
    main._zf_note_missed_entry(key, _outcome_with_u23("FAIL", "MISSED_ENTRY: beyond TP1"), 0)
    assert main._zf_skip_missed_entry(key, 1_000, force=False) is True
    # price came back: U23 is PENDING again -> the setup is evaluated on every tick, no delay
    main._zf_note_missed_entry(key, _outcome_with_u23("PENDING", "Model #1 awaiting sweep"), 1_000)
    assert key not in main._ZF_MISSED_LAST_EVAL
    assert main._zf_skip_missed_entry(key, 1_100, force=False) is False


def test_batch_forces_evaluation_on_bar_close_but_not_on_ticks(monkeypatch):
    calls = []
    cache = _FakeCache()

    async def fake_eval(symbol, now, tick=None, *, allow_dispatch=True, ingest_tick=True,
                        run_ab=True, force_eval=False, **kw):
        calls.append(("eval", symbol, force_eval))

    monkeypatch.setitem(main._ZF_RUNTIME, "cache", cache)
    monkeypatch.setattr(main, "_zf_evaluate_symbol", fake_eval)
    monkeypatch.setattr(main, "_lir_ab_tick", lambda *a, **k: None)
    monkeypatch.setattr(main, "_zf_notify_dispatch", lambda: None)
    events = [
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 1), ts=1),
        _ev("BAR_CLOSE", "BTCUSD", bar=SimpleNamespace(tf="M1"), ts=2),
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 3), ts=3),
        _ev("DISCONNECT", "BTCUSD", ts=4),
        _ev("TICK", "BTCUSD", _mk_tick("BTCUSD", 5), ts=5),
    ]
    asyncio.run(main._zf_process_event_batch(events, 0))
    # pre-bar flush (forced), bar close (forced), disconnect flush (forced), final tick flush (throttle-eligible)
    assert [c[2] for c in calls] == [True, True, True, False]


def test_u22_detail_names_failing_subgate_and_reason_and_keeps_pass_terse():
    m = EvalResult("UNKNOWN", None, "missing fact 'active_macros'")
    r = EvalResult("PASS", 1, "ok")
    md = EvalResult("UNKNOWN", None, "missing fact 'pda_valid'")
    fb = EvalResult("PASS", None, "no forbidden condition")
    text = ua._u22_detail(m, r, md, fb, fb_st="PASS")
    assert "macro=UNKNOWN (missing fact 'active_macros')" in text
    assert "reeval=PASS, " in text and "reeval=PASS (" not in text
    assert "mand=UNKNOWN (missing fact 'pda_valid')" in text
    assert text.endswith("forb=PASS")
