"""Consolidated confirmation wiring — integration tests (fake DB/outbox, ZERO real Telegram).

Covers the missing wiring of the consolidated agent policy:
  * feature providers read ONLY from ONE immutable shared feature snapshot (cached, frozen);
  * required hard gates G01..G28 consume real provider outputs + real reconciled agent outputs;
  * measure-only / disabled / soft-watch / merged / post-signal / delegated roles have NO veto
    and are NEVER reported as a success (no fake PASS for a stub);
  * legacy mode is unchanged (no shadow row, no consolidated evaluation);
  * consolidated really executes (not a no-op) and a valid candidate reaches final evaluation:
    ENTER NOW + FinalInspector approved + one PENDING outbox item (paper mode, no live send);
  * a FAIL or UNKNOWN required hard gate never produces a confirmation in consolidated mode;
  * a duplicate evaluation never produces a duplicate confirmation.
"""
import copy
import dataclasses
import inspect
import json
from types import MappingProxyType

import pytest

import test_unified_v6 as tu
from zf_v6 import agent_policy, agent_policy_consolidated as apc
from zf_v6.agent_policy import (
    build_shared_feature_snapshot,
    consolidated_decision_or_fail_closed,
    evaluate_shadow,
)
from zf_v6.agent_policy_registry import AGENT_POLICY_BY_NAME
from zf_v6.conditions import PASS as PASS_STATUS
from zf_v6.config import ZFConfig
from zf_v6.db import ZFDatabase
from zf_v6.market_feed import Tick
from zf_v6.unified_authority import UnifiedV6Pipeline

T0, MIN = tu.T0, tu.MIN_MS
ENTER_BID, ENTER_ASK = "47062.41", "47072.41"


def _cfg(mode: str, **over) -> ZFConfig:
    return dataclasses.replace(tu.PAPER_CFG, agent_policy=mode, **over)


def _enter_now_inputs():
    contract = tu.scenario_a_short(dynamic_opp_fvg=True)
    bars = tu.synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True)
    return contract, bars


def _eval(contract, bars, *, mode="consolidated", bid=ENTER_BID, ask=ENTER_ASK,
          news_events=None, connected=True, spread_baseline=10.0, db=None, now_ms=None):
    db = db if db is not None else ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, _cfg(mode))
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    now = now_ms if now_ms is not None else T0 + 15 * MIN
    tick = Tick.from_raw(contract["identity"]["symbol"], bid, ask, now, now, 1)
    out = pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=connected, now_ms=now,
        news_events=[] if news_events is None else news_events,
        spread_baseline=spread_baseline, persist=True,
    )
    return out, db, pipe


def _ce(out) -> dict:
    return out.evidence["agent_policy_shadow"]["consolidated_evaluation"]


def _confirmations(db) -> list:
    """Real ENTER NOW confirmation outbox items (OBX:*); lifecycle NOTIF:* rows are separate."""
    return [o for o in db.list_outbox() if str(o.get("outbox_id") or "").startswith("OBX:")]


# ----------------------------------------------------------------------------------------
# 1. Legacy unchanged
# ----------------------------------------------------------------------------------------

def test_legacy_mode_has_no_consolidated_evaluation_and_writes_no_shadow_row():
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="legacy")
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    assert out.evidence["agent_policy_mode"] == "legacy"
    assert out.evidence["agent_policy_shadow"] is None
    assert db.count_agent_policy_shadow() == 0
    assert len(db.list_outbox()) == 1 and len(db.list_signals()) == 1
    db.close()


# ----------------------------------------------------------------------------------------
# 2. Feature providers: ONE immutable snapshot, cached, real values
# ----------------------------------------------------------------------------------------

def test_feature_providers_read_only_from_the_single_immutable_snapshot(monkeypatch):
    import zf_v6.unified_authority as ua
    captured = {}
    real_facts = ua.build_shared_facts

    def capturing(**kw):
        shared = real_facts(**kw)
        captured["shared"] = shared
        return shared

    monkeypatch.setattr(ua, "build_shared_facts", capturing)
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="shadow")
    db.close()

    snap = build_shared_feature_snapshot(captured["shared"])
    # every provider takes exactly the snapshot as its single input and is cached per snapshot
    for name, fn in apc.FEATURE_PROVIDERS:
        assert list(inspect.signature(fn).parameters) == ["f"], name
    prov = apc.run_feature_providers(snap)
    assert apc.run_feature_providers(snap) is prov  # one provider pass per immutable snapshot
    assert set(apc.FEATURE_PROVIDER_NAMES) <= set(prov.keys())
    assert len(apc.FEATURE_PROVIDER_NAMES) == len(apc.FEATURE_PROVIDERS) >= 20
    assert isinstance(prov, MappingProxyType) and isinstance(prov["session"], MappingProxyType)
    # provider values equal the frozen snapshot values (no second market read, no globals)
    assert prov["sweep"]["status"] == snap["sweep"]["status"] == "PASS"
    assert prov["mss"]["status"] == snap["mss"]["status"] == "PASS"
    assert prov["session"]["kz_ok"] == snap["canonical"]["session"]["kz_ok"] is True
    assert prov["contract"]["pda_rank"] == snap["canonical"]["contract"]["pda_rank"] == 1
    assert prov["timing"]["quote_ts_ms"] == snap["canonical"]["quote_ts_ms"]
    assert prov["timing"]["confirmation_ts_ms"] == snap["canonical"]["confirmation_ts_ms"]
    # the consolidated evaluation source snapshot is the exact snapshot built for this evaluation
    ce = _ce(out)
    assert ce["source_snapshot_id"] == out.evidence["agent_policy_shadow"]["feature_snapshot_id"]
    assert snap["canonical"]["feed_reliable"] is True and snap["canonical"]["connected"] is True
    with pytest.raises(TypeError):
        snap["canonical"]["connected"] = False  # type: ignore[index]
    with pytest.raises(TypeError):
        snap["canonical"]["session"]["kz_ok"] = False  # type: ignore[index]


# ----------------------------------------------------------------------------------------
# 3. Consolidated really executes (not a no-op) and reaches final confirmation
# ----------------------------------------------------------------------------------------

def test_consolidated_mode_executes_real_gates_roles_and_reaches_final_confirmation():
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="consolidated")
    shadow = out.evidence["agent_policy_shadow"]
    ce = shadow["consolidated_evaluation"]

    # real evaluation: 28 required hard gates + 33 role outcomes, all from the snapshot
    assert ce["version"] == apc.CONSOLIDATED_VERSION
    assert ce["required_gates_total"] == len(apc.REQUIRED_HARD_GATES) == 28
    assert tuple(ce["gates"].keys()) == apc.REQUIRED_GATE_NAMES
    assert all(g["status"] == "PASS" and g["required"] is True for g in ce["gates"].values())
    assert ce["required_gates_passed"] == 28 and ce["failed_required"] == [] and ce["unknown_required"] == []
    assert ce["required_hard_gates_ok"] is True and ce["decision"] == "ENTER NOW"
    assert ce["roles_total"] == 33
    assert {r["name"] for r in ce["roles"]} == set(AGENT_POLICY_BY_NAME)
    assert ce["emission_allowed"] is False and ce["telegram_sends"] == 0
    assert ce["weighted_scoring_enabled"] is False and ce["advisory_can_veto"] is False

    # the single final authority still owns the lifecycle: ENTER NOW + inspector + outbox
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    assert out.inspector_result["approved"] is True
    assert out.gate_matrix["U33_FINAL_INSPECTOR"]["status"] == "PASS"
    assert out.should_enqueue_outbox is True
    assert out.should_emit_live is False  # paper mode: no live Telegram send
    outbox = _confirmations(db)
    assert len(outbox) == 1
    assert outbox[0]["state"] == "SUPPRESSED_PAPER"  # paper mode never sends; no live Telegram
    assert outbox[0]["telegram_text"].startswith("🟢 REAL CONFIRMATION — ENTER NOW")
    assert len(db.list_signals()) == 1

    # shadow row: isolated diagnostics, zero Telegram, consolidated summary persisted in reasons_json
    rows = db.list_agent_policy_shadow()
    assert len(rows) == 1
    row = rows[0]
    assert row["policy_mode"] == "consolidated" and row["legacy_decision"] == "ENTER NOW"
    assert row["proposed_decision"] == "ENTER NOW" and row["decision_changed"] == 0
    assert row["emission_allowed"] == 0 and row["telegram_sends"] == 0
    assert json.loads(row["unexplained_json"]) == [] and json.loads(row["hard_blocks_lost_json"]) == []
    summary = [r for r in json.loads(row["reasons_json"]) if r.startswith("CONSOLIDATED:")]
    assert len(summary) == 1
    assert json.loads(summary[0].split("CONSOLIDATED:", 1)[1]) == {
        "version": apc.CONSOLIDATED_VERSION, "decision": "ENTER NOW",
        "required_hard_gates_ok": True, "required_gates_total": 28, "required_gates_passed": 28,
        "failed_required": [], "unknown_required": [], "roles_total": 33,
    }
    db.close()


def test_consolidated_verdict_consumes_real_outputs_not_the_legacy_decision(monkeypatch):
    import zf_v6.unified_authority as ua
    captured = {}
    real_facts, real_agents = ua.build_shared_facts, ua.run_unified_agents
    monkeypatch.setattr(ua, "build_shared_facts", lambda **kw: captured.setdefault("s", real_facts(**kw)))
    monkeypatch.setattr(ua, "run_unified_agents", lambda shared, **kw: captured.setdefault("a", real_agents(shared, **kw)))
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="shadow")
    db.close()
    shared, agent_res = captured["s"], captured["a"]

    base = evaluate_shadow(shared, agent_res, "ENTER NOW")
    assert base["consolidated_evaluation"]["decision"] == "ENTER NOW"
    assert base["consolidated_decision"] == "ENTER NOW"
    # same legacy decision argument, but a real safety block => consolidated verdict is WAIT
    res_blocked = copy.deepcopy(agent_res)
    res_blocked["safety_blocks"] = list(res_blocked.get("safety_blocks") or []) + [
        "HIGH_IMPACT_NEWS: high-impact USD news within ±30m"]
    sh_blocked = evaluate_shadow(shared, res_blocked, "ENTER NOW")
    assert sh_blocked["consolidated_evaluation"]["decision"] == "WAIT"
    assert "G06_HARD_SAFETY_NEWS_SPREAD" in sh_blocked["consolidated_evaluation"]["failed_required"]
    assert consolidated_decision_or_fail_closed("ENTER NOW", sh_blocked) == "WAIT"
    # real reconciled falseConfirm BLOCK => G19 FAIL => WAIT (even though legacy arg says ENTER NOW)
    res_fc = copy.deepcopy(agent_res)
    res_fc["reconciled"]["falseConfirm"]["effective_status"] = "BLOCK"
    sh_fc = evaluate_shadow(shared, res_fc, "ENTER NOW")
    assert sh_fc["consolidated_evaluation"]["decision"] == "WAIT"
    assert "G19_FALSE_CONFIRM_PROOF" in sh_fc["consolidated_evaluation"]["failed_required"]
    # real supervisor fault / qc BLOCK => G20 FAIL => WAIT
    res_qc = copy.deepcopy(agent_res)
    res_qc["reconciled"]["qc"]["effective_status"] = "BLOCK"
    sh_qc = evaluate_shadow(shared, res_qc, "ENTER NOW")
    assert "G20_QC_AND_SUPERVISOR_OK" in sh_qc["consolidated_evaluation"]["failed_required"]
    assert sh_qc["consolidated_evaluation"]["decision"] == "WAIT"
    # lifecycle states are never rewritten by the guard
    assert consolidated_decision_or_fail_closed("INVALIDATED", sh_fc) == "INVALIDATED"
    assert consolidated_decision_or_fail_closed("WAIT", base) == "WAIT"


# ----------------------------------------------------------------------------------------
# 4. FAIL / UNKNOWN required hard gate never produces a confirmation
# ----------------------------------------------------------------------------------------

def test_unknown_required_gate_blocks_confirmation_only_in_consolidated_mode():
    """With the spread baseline missing the legacy champion still decides ENTER NOW (baseline is
    optional by default). The consolidated verdict turns G06 UNKNOWN (missing != normal) and the
    cutover guard refuses the confirmation: zero outbox items, zero signals."""
    contract, bars = _enter_now_inputs()
    out_leg, db_leg, _ = _eval(contract, bars, mode="legacy", spread_baseline=None)
    assert out_leg.final_decision == "ENTER NOW" and len(db_leg.list_outbox()) == 1
    db_leg.close()

    out_sh, db_sh, _ = _eval(contract, bars, mode="shadow", spread_baseline=None)
    sh = out_sh.evidence["agent_policy_shadow"]
    assert out_sh.final_decision == "ENTER NOW"  # shadow: champion decides, unchanged
    assert sh["consolidated_evaluation"]["decision"] == "WAIT"
    assert "G06_HARD_SAFETY_NEWS_SPREAD" in sh["consolidated_evaluation"]["unknown_required"]
    assert sh["consolidated_decision"] == "WAIT"
    db_sh.close()

    out_c, db_c, _ = _eval(contract, bars, mode="consolidated", spread_baseline=None)
    ce = _ce(out_c)
    assert ce["decision"] == "WAIT" and ce["required_hard_gates_ok"] is False
    assert ce["unknown_required"] == ["G06_HARD_SAFETY_NEWS_SPREAD"] and ce["failed_required"] == []
    assert out_c.final_decision == "WAIT" and out_c.should_enqueue_outbox is False
    assert out_c.outbox_item is None and out_c.should_emit_live is False
    assert _confirmations(db_c) == [] and db_c.list_signals() == []
    assert db_c.count_agent_policy_shadow() == 1  # diagnostics only, never a confirmation
    db_c.close()


def test_failed_required_gate_blocks_confirmation_in_consolidated_mode():
    contract, bars = _enter_now_inputs()
    for kw, expected_gate in (
        (dict(connected=False), "G04_BROKER_CONNECTED"),
        (dict(news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}]), "G06_HARD_SAFETY_NEWS_SPREAD"),
        (dict(bid="46900.00", ask="47300.00"), "G06_HARD_SAFETY_NEWS_SPREAD"),
    ):
        out, db, _ = _eval(contract, bars, mode="consolidated", **kw)
        ce = _ce(out)
        assert ce["decision"] == "WAIT" and ce["required_hard_gates_ok"] is False
        assert expected_gate in ce["failed_required"], (kw, ce["failed_required"])
        assert out.final_decision != "ENTER NOW"
        assert out.should_enqueue_outbox is False and out.should_emit_live is False
        assert out.outbox_item is None
        assert _confirmations(db) == [] and db.list_signals() == []
        db.close()

    # touch-only candidate: no confirmation, many required gates FAIL/UNKNOWN
    touch = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    out, db, _ = _eval(tu.scenario_a_short(), touch, mode="consolidated", bid="46990.00", ask="47000.00")
    ce = _ce(out)
    assert ce["decision"] == "WAIT" and out.final_decision != "ENTER NOW"
    assert "G10_TRAP_CYCLE_COMPLETE" in ce["failed_required"]
    assert ce["unknown_required"], "missing data must be UNKNOWN (fail closed)"
    assert _confirmations(db) == []
    db.close()


def test_guard_requires_every_required_gate_pass_for_enter_now():
    failing_ce = {"version": apc.CONSOLIDATED_VERSION, "decision": "WAIT",
                  "required_hard_gates_ok": False, "failed_required": ["G05_FEED_AND_DATA_HEALTH"],
                  "unknown_required": []}
    passing_ce = {"version": apc.CONSOLIDATED_VERSION, "decision": "ENTER NOW",
                  "required_hard_gates_ok": True, "failed_required": [], "unknown_required": []}
    base = {"unexplained_differences": [], "proposed_decision": "ENTER NOW",
            "consolidated_evaluation": failing_ce}
    assert consolidated_decision_or_fail_closed("ENTER NOW", base) == "WAIT"
    # a WAIT can never be promoted, even when every consolidated gate is PASS
    assert consolidated_decision_or_fail_closed("WAIT", {**base, "consolidated_evaluation": passing_ce}) == "WAIT"
    # ENTER NOW passes only with the real consolidated verdict ENTER NOW + all gates PASS
    assert consolidated_decision_or_fail_closed("ENTER NOW", {**base, "consolidated_evaluation": passing_ce}) == "ENTER NOW"
    # unexplained safety differences always fail closed
    assert consolidated_decision_or_fail_closed(
        "ENTER NOW", {**base, "unexplained_differences": ["X"], "consolidated_evaluation": passing_ce}) == "WAIT"
    # Missing canonical data in the snapshot => UNKNOWN/FAIL => WAIT (never a default PASS).
    # `unexplained=[]` means the legacy-block classification DID run and found zero unmapped
    # blocks (the only realistic production input: evaluate_shadow always passes a list).
    empty = build_shared_feature_snapshot({"snapshot_id": "S-EMPTY", "snapshot_ts_ms": T0})
    empty_res = {"reconciled": {}, "safety_blocks": [], "missing_required": []}
    ce_empty = apc.evaluate_consolidated(empty, empty_res, unexplained=[])
    assert ce_empty["decision"] == "WAIT" and ce_empty["required_hard_gates_ok"] is False
    statuses = {k: g["status"] for k, g in ce_empty["gates"].items()}
    assert len(statuses) == 28
    # 28 -> 27, explained at code level:
    #  * G27_NO_UNEXPLAINED_SAFETY_BLOCK is the ONLY PASS because its input IS the classified
    #    legacy-block list, which was explicitly supplied as [] (all legacy blocks are owned by
    #    canonical gates; none is unmapped). It is not a data-presence gate: when the
    #    classification is NOT supplied (`unexplained=None`) G27 returns UNKNOWN (fail closed),
    #    and when any unmapped block exists it returns FAIL.
    #  * Every other gate needs its own input; on a blank snapshot missing data is UNKNOWN.
    #    G03/G17/G24 were fixed to fail closed instead of defaulting to PASS (see
    #    test_every_required_gate_g01_g28_has_explicit_fail_and_unknown_coverage).
    assert [k for k, st in statuses.items() if st == "PASS"] == ["G27_NO_UNEXPLAINED_SAFETY_BLOCK"]
    assert ce_empty["failed_required"] == []
    assert len(ce_empty["unknown_required"]) == 27
    assert len(ce_empty["failed_required"]) + len(ce_empty["unknown_required"]) == 27
    assert {"version", "decision", "required_hard_gates_ok", "source_snapshot_id"} <= set(ce_empty)

    # No classification supplied at all => even G27 is UNKNOWN => 28 gates blocked.
    ce_blank = apc.evaluate_consolidated(empty, empty_res)
    assert ce_blank["gates"]["G27_NO_UNEXPLAINED_SAFETY_BLOCK"]["status"] == "UNKNOWN"
    assert len(ce_blank["failed_required"]) + len(ce_blank["unknown_required"]) == 28
    assert ce_blank["decision"] == "WAIT"


# ----------------------------------------------------------------------------------------
# 5. No advisory / stub / delegated role is reported as a success
# ----------------------------------------------------------------------------------------

def test_no_measure_only_disabled_or_stub_role_is_reported_as_success():
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="consolidated")
    roles = {r["name"]: r for r in _ce(out)["roles"]}
    assert len(roles) == 33
    for name, r in roles.items():
        assert r["counted_as_veto"] is False, name  # nothing vetoed on the valid fixture
        if r["outcome"] != "HARD_GATE":
            assert r["success_claimed"] is False, name
            assert r["status"] not in ("PASS", True), name
    assert roles["risk"]["outcome"] == "HARD_GATE" and roles["risk"]["gate"] == "G21_SL_AND_LIVE_RR"
    assert roles["risk"]["success_claimed"] is True and roles["risk"]["status"] == "PASS"
    assert roles["supervisor"]["outcome"] == "HARD_GATE" and roles["supervisor"]["gate"] == "G20_QC_AND_SUPERVISOR_OK"
    # inspector stays owned by unified_authority and is NOT claimed as PASS by this module
    insp = roles["inspector"]
    assert insp["outcome"] == "DELEGATED_FINAL_AUTHORITY" and insp["gate"] == "U33_FINAL_INSPECTOR"
    assert insp["status"] == "NOT_OWNED_HERE" and insp["success_claimed"] is False
    assert insp["counted_as_veto"] is False
    # measure-only / disabled / soft-watch / post-signal / formatter are honestly labelled
    for name in ("momentum", "patterns", "volatility", "intermarket", "manipulation", "historian"):
        assert roles[name]["outcome"] == "MEASURE_ONLY" and roles[name]["success_claimed"] is False
    for name in ("institution", "consensus"):
        assert roles[name]["outcome"] == "DISABLED" and roles[name]["status"] == "DISABLED"
        assert roles[name]["success_claimed"] is False and roles[name]["counted_as_veto"] is False
    assert roles["quality"]["outcome"] == "WATCH_RANK_ONLY" and roles["quality"]["success_claimed"] is False
    for name in ("manager", "hunter", "first30", "accountant"):
        assert roles[name]["outcome"] == "POST_SIGNAL_ONLY" and roles[name]["success_claimed"] is False
    assert roles["reporter"]["outcome"] == "OUTPUT_FORMATTER" and roles["reporter"]["success_claimed"] is False
    assert roles["final"]["outcome"] == "DELEGATED_ORCHESTRATOR" and roles["final"]["success_claimed"] is False
    assert roles["intake"]["outcome"] == "MERGED_FEATURE" and roles["intake"]["success_claimed"] is False
    # a HARD_CANONICAL gate that fails is counted as the veto, never as a success
    out_news, db2, _ = _eval(contract, bars, mode="consolidated",
                             news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}])
    roles_news = {r["name"]: r for r in _ce(out_news)["roles"]}
    assert roles_news["news"]["status"] == "FAIL" and roles_news["news"]["success_claimed"] is False
    assert roles_news["news"]["counted_as_veto"] is True
    assert roles_news["institution"]["counted_as_veto"] is False
    db.close(); db2.close()


# ----------------------------------------------------------------------------------------
# 6. Duplicate evaluation => a single confirmation
# ----------------------------------------------------------------------------------------

def test_duplicate_evaluation_produces_no_duplicate_confirmation():
    contract, bars = _enter_now_inputs()
    out1, db, pipe = _eval(contract, bars, mode="consolidated")
    assert out1.final_decision == "ENTER NOW"
    assert len(_confirmations(db)) == 1 and len(db.list_signals()) == 1
    assert db.count_agent_policy_shadow() == 1

    now = T0 + 15 * MIN
    tick = Tick.from_raw(contract["identity"]["symbol"], ENTER_BID, ENTER_ASK, now, now, 1)
    out2 = pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
        news_events=[], spread_baseline=10.0, persist=True,
    )
    assert out2.final_decision == "WAIT"
    assert out2.blocking_reasons == ["already_alerted_deduplicated"]
    assert out2.trace_event["decision"] == "DEDUPLICATED_ALREADY_ALERTED"
    assert out2.should_enqueue_outbox is False and out2.should_emit_live is False
    assert len(_confirmations(db)) == 1 and len(db.list_signals()) == 1
    assert db.count_agent_policy_shadow() == 1  # the dedup guard short-circuits before shadow write
    db.close()


# ----------------------------------------------------------------------------------------
# 7. G01..G28 explicit FAIL + UNKNOWN coverage (code-level matrix, no assertion lowering)
# ----------------------------------------------------------------------------------------

_MISSING = object()


def _capture_valid_eval(monkeypatch):
    """Run the real ENTER NOW fixture once and capture its real shared facts + agent result."""
    import zf_v6.unified_authority as ua
    captured = {}
    real_facts, real_agents = ua.build_shared_facts, ua.run_unified_agents
    monkeypatch.setattr(ua, "build_shared_facts", lambda **kw: captured.setdefault("s", real_facts(**kw)))
    monkeypatch.setattr(ua, "run_unified_agents", lambda shared, **kw: captured.setdefault("a", real_agents(shared, **kw)))
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="consolidated")
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    db.close()
    snap = agent_policy._thaw(build_shared_feature_snapshot(captured["s"]))
    return snap, copy.deepcopy(captured["a"])


def _ce_with(snap, res, *, unexplained=()):
    kw = {} if unexplained is _MISSING else {"unexplained": list(unexplained)}
    return apc.evaluate_consolidated(apc._freeze(copy.deepcopy(snap)), copy.deepcopy(res), **kw)


def test_every_required_gate_g01_g28_has_explicit_fail_and_unknown_coverage(monkeypatch):
    """Each required gate G01..G28 is proven to return FAIL on its real failure input and
    UNKNOWN on its missing-data input. No assertion is relaxed: every gate must block."""
    base_snap, base_res = _capture_valid_eval(monkeypatch)
    base = _ce_with(base_snap, base_res)
    assert base["decision"] == "ENTER NOW"
    assert all(g["status"] == "PASS" for g in base["gates"].values())
    base_now = base_snap["canonical"]["now_ms"]

    def _upd(path, **kw):
        def mut(s, a):
            cur = s
            for k in path:
                cur = cur[k]
            cur.update(kw)
        return mut

    def _upd_res(path, **kw):
        # reconciled agent rows live in agent_res, not in the shared-feature snapshot
        def mut(s, a):
            cur = a
            for k in path:
                cur = cur[k]
            cur.update(kw)
        return mut

    cases = {
        "G01_CONTRACT_AND_REGISTRY_VALID": (
            _upd(("canonical", "contract"), has_final_gates=False),
            _upd(("canonical", "contract"), has_identity=False, has_final_gates=False, has_execution_model=False),
        ),
        "G02_SINGLE_PRIMARY_MODEL": (
            _upd(("canonical", "model"), support_status="UNSUPPORTED"),
            _upd(("canonical", "model"), support_status=None),
        ),
        "G03_SETUP_NOT_EXPIRED": (
            _upd(("canonical", "contract"), valid_until_ms=base_now - 1),
            lambda s, a: (s["canonical"]["contract"].update(valid_until_ms=base_now - 1),
                          s["canonical"].update(now_ms=None)),
        ),
        "G04_BROKER_CONNECTED": (
            _upd(("canonical",), connected=False),
            _upd(("canonical",), connected=None),
        ),
        "G05_FEED_AND_DATA_HEALTH": (
            _upd(("canonical",), feed_reliable=False),
            _upd(("canonical",), feed_reliable=None),
        ),
        "G06_HARD_SAFETY_NEWS_SPREAD": (
            lambda s, a: a["safety_blocks"].append("HIGH_IMPACT_NEWS: matrix"),
            lambda s, a: a["missing_required"].append("NEWS_CALENDAR_UNAVAILABLE"),
        ),
        "G07_PERMANENT_INVALIDATION": (
            _upd(("canonical", "invalidation"), invalidated=True),
            _upd(("canonical", "invalidation"), invalidated=False, status=None),
        ),
        "G08_SESSION_KILL_ZONE": (
            _upd(("canonical", "session"), kz_ok=False),
            _upd(("canonical", "session"), kz_ok=None, lunch=None, weekend=None),
        ),
        "G09_ILOS_THESIS_AND_OBJECTIVE": (
            _upd(("canonical", "ilos"), status="FAIL"),
            _upd(("canonical", "ilos"), status=None),
        ),
        "G10_TRAP_CYCLE_COMPLETE": (
            _upd(("canonical", "trap"), status="FAIL"),
            _upd(("canonical", "trap"), status=None),
        ),
        "G11_COLLECTION_SWEEP": (
            _upd(("canonical", "collection"), sweep_status="FAIL"),
            _upd(("canonical", "collection"), sweep_status=None),
        ),
        "G12_SHADOW_DELTA_CHECK": (
            _upd(("canonical", "collection"), shadow_delta_status="FAIL"),
            _upd(("canonical", "collection"), shadow_delta_status=None),
        ),
        "G13_COLLECTION_DISPLACEMENT_FVG": (
            _upd(("canonical", "collection"), displacement_status="FAIL"),
            _upd(("canonical", "collection"), displacement_status=None),
        ),
        "G14_COLLECTION_MSS": (
            _upd(("canonical", "collection"), shift_status="FAIL"),
            _upd(("canonical", "collection"), shift_status=None),
        ),
        "G15_COLLECTION_GRADE": (
            _upd(("canonical", "collection"), status="FAIL"),
            _upd(("canonical", "collection"), status=None),
        ),
        "G16_OPPOSING_FVG_IFVG": (
            _upd(("canonical", "ifvg"), status="FAIL"),
            _upd(("canonical", "ifvg"), status=None),
        ),
        "G17_MANIPULATION_TRAPS": (
            _upd(("canonical", "ifvg"), type4_trap_detected=True),
            _upd(("canonical", "ifvg"), type4_trap_detected=None),
        ),
        "G18_PDA_AND_ZONE_VALID": (
            _upd(("canonical", "pda"), status="FAIL"),
            _upd(("canonical", "pda"), status=None),
        ),
        "G19_FALSE_CONFIRM_PROOF": (
            _upd_res(("reconciled", "falseConfirm"), effective_status="BLOCK"),
            _upd_res(("reconciled", "falseConfirm"), effective_status=None),
        ),
        "G20_QC_AND_SUPERVISOR_OK": (
            _upd_res(("reconciled", "qc"), effective_status="BLOCK"),
            _upd_res(("reconciled", "qc"), effective_status=None),
        ),
        "G21_SL_AND_LIVE_RR": (
            _upd(("canonical", "risk"), status="FAIL"),
            _upd(("canonical", "risk"), status=None),
        ),
        "G22_CONTRACT_AST_GATES": (
            _upd(("canonical", "ast"), status="FAIL"),
            _upd(("canonical", "ast"), status=None),
        ),
        "G23_MODEL_TRIGGER_AND_PRICE": (
            _upd(("canonical", "model"), status="FAIL"),
            _upd(("canonical", "model"), model_trigger_verified=False),
        ),
        "G24_REQUIRED_MODEL_DEPENDENCIES": (
            lambda s, a: a["safety_blocks"].append("MODEL_REQUIRED_AGENT(momentum): matrix"),
            _upd(("canonical", "contract"), has_execution_model=False),
        ),
        "G25_LIVE_HTF_CONTEXT": (
            _upd_res(("reconciled", "htf"), effective_status="FAIL"),
            _upd(("canonical", "live_htf"), htf_available=False),
        ),
        "G26_QUOTE_AFTER_CONFIRMATION": (
            lambda s, a: s["canonical"].update(quote_ts_ms=s["canonical"]["confirmation_ts_ms"] - 1),
            _upd(("canonical",), quote_ts_ms=None),
        ),
        "G27_NO_UNEXPLAINED_SAFETY_BLOCK": (
            lambda s, a: None,   # FAIL is driven by the unexplained classification input
            lambda s, a: None,   # UNKNOWN is driven by unexplained=None (not supplied)
        ),
        "G28_CONVICTION_AUTHORIZED": (
            _upd(("canonical", "contract"), conviction_required=["C"]),
            _upd(("canonical", "contract"), original_conviction=None),
        ),
    }
    assert tuple(cases) == apc.REQUIRED_GATE_NAMES and len(cases) == 28

    for gate, (fail_mut, unk_mut) in cases.items():
        s_f, a_f = copy.deepcopy(base_snap), copy.deepcopy(base_res)
        fail_mut(s_f, a_f)
        unexp_f = ["UNKNOWN_LEGACY_BLOCK: matrix"] if gate.startswith("G27") else ()
        ce_f = _ce_with(s_f, a_f, unexplained=unexp_f)
        assert ce_f["gates"][gate]["status"] == "FAIL", (gate, "FAIL", ce_f["gates"][gate])
        assert gate in ce_f["failed_required"] and ce_f["decision"] == "WAIT"

        s_u, a_u = copy.deepcopy(base_snap), copy.deepcopy(base_res)
        unk_mut(s_u, a_u)
        unexp_u = _MISSING if gate.startswith("G27") else ()
        ce_u = _ce_with(s_u, a_u, unexplained=unexp_u)
        assert ce_u["gates"][gate]["status"] == "UNKNOWN", (gate, "UNKNOWN", ce_u["gates"][gate])
        assert gate in ce_u["unknown_required"] and ce_u["decision"] == "WAIT"


def test_g06_single_gate_reports_both_news_and_spread_sources(monkeypatch):
    """Legacy U06_HARD_SAFETY_BLOCKS is ONE combined hard-safety gate; the consolidated G06
    mirrors it, so news and spread failures are BOTH reported under G06 (detail names which)."""
    base_snap, base_res = _capture_valid_eval(monkeypatch)

    # news block (safety block string)
    s, a = copy.deepcopy(base_snap), copy.deepcopy(base_res)
    a["safety_blocks"].append("HIGH_IMPACT_NEWS: high-impact USD news within ±30m")
    g = _ce_with(s, a)["gates"]["G06_HARD_SAFETY_NEWS_SPREAD"]
    assert g["status"] == "FAIL" and "HIGH_IMPACT_NEWS" in g["detail"]

    # spread block (safety block string)
    s, a = copy.deepcopy(base_snap), copy.deepcopy(base_res)
    a["safety_blocks"].append("ABNORMAL_SPREAD: 400.00 > 25.00")
    g = _ce_with(s, a)["gates"]["G06_HARD_SAFETY_NEWS_SPREAD"]
    assert g["status"] == "FAIL" and "ABNORMAL_SPREAD" in g["detail"]

    # spread block via canonical risk.spread_ok=False (checked inside the same gate)
    s, a = copy.deepcopy(base_snap), copy.deepcopy(base_res)
    s["canonical"]["risk"]["spread_ok"] = False
    g = _ce_with(s, a)["gates"]["G06_HARD_SAFETY_NEWS_SPREAD"]
    assert g["status"] == "FAIL" and "risk.spread_ok=False" in g["detail"]

    # news unavailable -> UNKNOWN at G06 (missing calendar is never proof of no news)
    s, a = copy.deepcopy(base_snap), copy.deepcopy(base_res)
    a["missing_required"].append("NEWS_CALENDAR_UNAVAILABLE")
    g = _ce_with(s, a)["gates"]["G06_HARD_SAFETY_NEWS_SPREAD"]
    assert g["status"] == "UNKNOWN" and "NEWS_CALENDAR_UNAVAILABLE" in g["detail"]

    # spread baseline missing -> UNKNOWN at G06 (missing baseline is never NORMAL)
    s, a = copy.deepcopy(base_snap), copy.deepcopy(base_res)
    a["missing_required"].append("SPREAD_BASELINE_PENDING")
    g = _ce_with(s, a)["gates"]["G06_HARD_SAFETY_NEWS_SPREAD"]
    assert g["status"] == "UNKNOWN" and "SPREAD_BASELINE_PENDING" in g["detail"]

    # reconciled news/spread BLOCK also lands at G06
    s, a = copy.deepcopy(base_snap), copy.deepcopy(base_res)
    a["reconciled"]["spread"]["effective_status"] = "BLOCK"
    g = _ce_with(s, a)["gates"]["G06_HARD_SAFETY_NEWS_SPREAD"]
    assert g["status"] == "FAIL" and "spread=BLOCK" in g["detail"]


# ----------------------------------------------------------------------------------------
# 8. Public unified_authority entry point: WAIT -> ENTER NOW only for replaced policy gates
# ----------------------------------------------------------------------------------------

def _inject_legacy_policy_gate(monkeypatch, *, recon_key="momentum", status="FAIL"):
    """Simulate a legacy WAIT caused SOLELY by a legacy agent-policy advisory gate.

    The real bridge only raises FAIL for contract-required context agents, which also emit
    MODEL_REQUIRED_AGENT (retained as G24 and NEVER replaceable). An advisory policy verdict with
    no canonical safety block is therefore injected by wrapping the REAL agent run and changing
    only that reconciled row's effective_status (safety_blocks / missing_required untouched).
    Everything else is the real production path through UnifiedV6Pipeline.evaluate.
    """
    import zf_v6.unified_authority as ua
    real_agents = ua.run_unified_agents

    def wrapped(shared, **kw):
        res = real_agents(shared, **kw)
        rec = copy.deepcopy(res["reconciled"])
        rec[recon_key]["effective_status"] = status
        return {**res, "reconciled": rec}

    monkeypatch.setattr(ua, "run_unified_agents", wrapped)


def test_public_entry_replaceable_policy_wait_is_promoted_only_in_consolidated_mode(monkeypatch):
    from zf_v6.unified_authority import UPGRADEABLE_POLICY_WAIT_GATES

    _inject_legacy_policy_gate(monkeypatch, recon_key="momentum")
    contract, bars = _enter_now_inputs()

    # legacy: WAIT solely because of U25_MOMENTUM_CONTEXT=FAIL (the legacy agent-policy gate)
    out_l, db_l, _ = _eval(contract, bars, mode="legacy")
    assert out_l.final_decision == "WAIT" and out_l.engine_status == "CONFIRMED_AWAITING_ENTRY"
    assert [b.split("=", 1)[0] for b in out_l.blocking_reasons] == ["U25_MOMENTUM_CONTEXT"]
    assert out_l.gate_matrix["U25_MOMENTUM_CONTEXT"]["status"] == "FAIL"
    assert out_l.should_enqueue_outbox is False and out_l.telegram_text is None
    assert _confirmations(db_l) == [] and db_l.list_signals() == []
    db_l.close()

    # shadow: observes and records ONLY; baseline decision / outbox / signals unchanged
    out_s, db_s, _ = _eval(contract, bars, mode="shadow")
    assert out_s.final_decision == "WAIT" and out_s.blocking_reasons == out_l.blocking_reasons
    assert out_s.should_enqueue_outbox is False and _confirmations(db_s) == []
    assert db_s.list_signals() == []
    row_s = db_s.list_agent_policy_shadow()[0]
    assert row_s["policy_mode"] == "shadow" and row_s["legacy_decision"] == "WAIT"
    assert row_s["proposed_decision"] == "WAIT" and row_s["decision_changed"] == 0
    assert row_s["telegram_sends"] == 0 and row_s["emission_allowed"] == 0
    assert out_s.evidence["agent_policy_shadow"]["consolidated_evaluation"]["decision"] == "ENTER NOW"
    assert out_s.evidence["agent_policy_shadow"]["consolidated_promotion"] is None
    db_s.close()

    # consolidated: the real consolidated evaluation (28/28 PASS) becomes decision input; the
    # single final authority (unified_authority) authorizes ENTER NOW + inspector + one outbox.
    out_c, db_c, pipe = _eval(contract, bars, mode="consolidated")
    shadow = out_c.evidence["agent_policy_shadow"]
    ce = shadow["consolidated_evaluation"]
    assert ce["decision"] == "ENTER NOW" and ce["required_hard_gates_ok"] is True
    assert ce["required_gates_passed"] == 28 and len(ce["gates"]) == 28
    assert all(g["status"] == "PASS" for g in ce["gates"].values())
    assert out_c.final_decision == "ENTER NOW", out_c.blocking_reasons
    assert out_c.engine_status == "EXECUTABLE_ALERTED" and out_c.zero_float_status == PASS_STATUS
    assert out_c.blocking_reasons == []
    assert out_c.inspector_result["approved"] is True
    assert out_c.gate_matrix["U33_FINAL_INSPECTOR"]["status"] == "PASS"
    assert out_c.gate_matrix["U25_MOMENTUM_CONTEXT"]["status"] == "FAIL"  # legacy evidence preserved
    assert out_c.should_enqueue_outbox is True and out_c.should_emit_live is False
    assert out_c.telegram_text and "REAL CONFIRMATION — ENTER NOW" in out_c.telegram_text
    confs = _confirmations(db_c)
    assert len(confs) == 1 and confs[0]["state"] == "SUPPRESSED_PAPER"  # paper: never live
    assert len(db_c.list_outbox()) == 1 and len(db_c.list_signals()) == 1
    promo = shadow["consolidated_promotion"]
    assert promo["from"] == "WAIT" and promo["to"] == "ENTER NOW"
    assert promo["inspector_approved"] is True and promo["required_gates_passed"] == 28
    assert [b.split("=", 1)[0] for b in promo["overridden_blocking"]] == ["U25_MOMENTUM_CONTEXT"]
    assert set(UPGRADEABLE_POLICY_WAIT_GATES) == {
        "U25_MOMENTUM_CONTEXT", "U26_INSTITUTION_FOOTPRINT", "U27_MAGNETS_HYBRID_CONTEXT",
        "U29_ADVISORY_HISTORIAN", "U30_ADVISORY_CONSENSUS_SCORE",
    }
    rows = db_c.list_agent_policy_shadow()
    assert len(rows) == 1
    row = rows[0]
    assert row["policy_mode"] == "consolidated"
    assert row["legacy_decision"] == "WAIT" and row["proposed_decision"] == "ENTER NOW"
    assert row["decision_changed"] == 1
    assert row["telegram_sends"] == 0 and row["emission_allowed"] == 0
    reasons = json.loads(row["reasons_json"])
    assert any(r.startswith("PROMOTED:") for r in reasons)
    assert json.loads(row["unexplained_json"]) == [] and json.loads(row["hard_blocks_lost_json"]) == []

    # duplicate evaluation => zero duplicate confirmation (dedup guard)
    now = T0 + 15 * MIN
    tick = Tick.from_raw(contract["identity"]["symbol"], ENTER_BID, ENTER_ASK, now, now, 1)
    out_dup = pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
        news_events=[], spread_baseline=10.0, persist=True,
    )
    assert out_dup.final_decision == "WAIT"
    assert out_dup.trace_event["decision"] == "DEDUPLICATED_ALREADY_ALERTED"
    assert out_dup.should_enqueue_outbox is False and out_dup.should_emit_live is False
    assert len(_confirmations(db_c)) == 1 and len(db_c.list_signals()) == 1
    db_c.close()


def test_each_replaceable_policy_gate_can_promote_but_never_non_replaceable_failures(monkeypatch):
    """All 5 replaced gates promote when their legacy FAIL is the ONLY blocker; any
    non-replaceable legacy failure keeps WAIT (zero confirmation) even if all 28 consolidated
    gates pass on an injected policy-only failure."""
    from zf_v6.unified_authority import UPGRADEABLE_POLICY_WAIT_GATES, _consolidated_wait_promotion_reasons

    contract, bars = _enter_now_inputs()
    # every replaceable gate is truly able to block legacy (U29/U30 are advisory-only in the
    # current bridge, so their gate is hard only if the reconciled status is FAIL).
    mapping = {
        "U25_MOMENTUM_CONTEXT": "momentum",
        "U26_INSTITUTION_FOOTPRINT": "institution",
        "U27_MAGNETS_HYBRID_CONTEXT": "magnets",
        "U29_ADVISORY_HISTORIAN": "historian",
        "U30_ADVISORY_CONSENSUS_SCORE": "consensus",
    }
    assert set(mapping) == set(UPGRADEABLE_POLICY_WAIT_GATES)

    import zf_v6.unified_authority as ua
    for gate_key, recon_key in mapping.items():
        monkeypatch.undo()
        _inject_legacy_policy_gate(monkeypatch, recon_key=recon_key)
        out_l, db_l, _ = _eval(contract, bars, mode="legacy")
        if gate_key == "U30_ADVISORY_CONSENSUS_SCORE":
            # Legacy U30 is hard-coded "ADVISORY"/hard=False from the diagnostic score; the
            # reconciled consensus row is never a legacy blocking gate, so an injected consensus
            # FAIL does not produce a legacy WAIT and there is nothing to promote.
            assert out_l.final_decision == "ENTER NOW"
            db_l.close()
            out_c, db_c, _ = _eval(contract, bars, mode="consolidated")
            assert out_c.final_decision == "ENTER NOW", out_c.blocking_reasons
            assert out_c.evidence["agent_policy_shadow"]["consolidated_promotion"] is None
            assert len(_confirmations(db_c)) == 1
            db_c.close()
            continue
        # U25/U26/U27/U29: bridge row FAIL is a hard gate in legacy (is_hard = eff == "FAIL")
        assert out_l.final_decision == "WAIT"
        assert [b.split("=", 1)[0] for b in out_l.blocking_reasons] == [gate_key], out_l.blocking_reasons
        db_l.close()

        out_c, db_c, _ = _eval(contract, bars, mode="consolidated")
        assert out_c.final_decision == "ENTER NOW", (gate_key, out_c.blocking_reasons)
        assert len(_confirmations(db_c)) == 1
        assert _confirmations(db_c)[0]["state"] == "SUPPRESSED_PAPER"
        assert db_c.list_agent_policy_shadow()[0]["proposed_decision"] == "ENTER NOW"
        promo = out_c.evidence["agent_policy_shadow"]["consolidated_promotion"]
        assert promo is not None and [b.split("=", 1)[0] for b in promo["overridden_blocking"]] == [gate_key]
        db_c.close()

    monkeypatch.undo()
    # Non-replaceable legacy hard failures NEVER promote even with a replaceable gate FAIL + a
    # fabricated all-PASS consolidated evaluation (unit guard); U24/U28/U31B/U32/U33 excluded too.
    passing_ce = _ce_with(*_capture_valid_eval(monkeypatch))
    assert passing_ce["decision"] == "ENTER NOW"

    def _gates(**over):
        g = {"U01_CONTRACT_AND_REGISTRY_VALID": {"status": "PASS", "hard": True},
             "U21_SL_AND_LIVE_RR": {"status": "PASS", "hard": True},
             "U32_OUTBOX_DEDUP_FRESHNESS": {"status": "PASS", "hard": True},
             "U33_FINAL_INSPECTOR": {"status": "PASS", "hard": True},
             "U25_MOMENTUM_CONTEXT": {"status": "FAIL", "hard": True}}
        g.update(over)
        return g

    shadow_ok = {"unexplained_differences": [], "consolidated_evaluation": passing_ce}
    kw = dict(legacy_decision="WAIT", legacy_eng_status="CONFIRMED_AWAITING_ENTRY",
              setup_valid=True, confirmation_complete=True, execution_valid=True,
              is_duplicate=False, tick_present=True, final_invariants_valid=True,
              shadow=shadow_ok)
    blocking = ["U25_MOMENTUM_CONTEXT=FAIL: advisory"]
    assert _consolidated_wait_promotion_reasons(gates=_gates(), blocking=blocking, **kw) == []

    for bad_key, status in (
        ("U24_MODEL_LTF_CONTEXT", "FAIL"),
        ("U28_HTF_LIVE_CONTEXT", "FAIL"),
        ("U31B_LRLR_FILTER_MODEL_15", "FAIL"),
        ("U32_OUTBOX_DEDUP_FRESHNESS", "FAIL"),
        ("U33_FINAL_INSPECTOR", "FAIL"),
        ("U21_SL_AND_LIVE_RR", "FAIL"),
        ("U06_HARD_SAFETY_BLOCKS", "FAIL"),
        ("U05_FEED_AND_DATA_HEALTH", "FAIL"),
        ("U04_BROKER_CONNECTED", "FAIL"),
        ("U07_PERMANENT_INVALIDATION", "FAIL"),
        ("U22_CONTRACT_AST_GATES", "FAIL"),
        ("U31C_CONVICTION_AUTHORIZED", "FAIL"),
        ("U31_DAILY_LOSS_COOLDOWN_POLICY", "FAIL"),
    ):
        reasons = _consolidated_wait_promotion_reasons(
            gates=_gates(**{bad_key: {"status": status, "hard": True}}),
            blocking=blocking + [f"{bad_key}={status}: non-replaceable"], **kw)
        assert reasons, bad_key
        assert any("non_replaceable" in r for r in reasons), (bad_key, reasons)

    # invariants: duplicate / final-invariant / confirmation / execution / setup / tick /
    # unexplained differences / consolidated gates not all PASS / empty legacy blocking
    for override in (
        dict(is_duplicate=True), dict(final_invariants_valid=False),
        dict(confirmation_complete=False), dict(execution_valid=False), dict(setup_valid=False),
        dict(tick_present=False), dict(legacy_eng_status="WATCHING"),
        dict(shadow={"unexplained_differences": ["X"], "consolidated_evaluation": passing_ce}),
        dict(shadow={"unexplained_differences": []}),
    ):
        assert _consolidated_wait_promotion_reasons(
            gates=_gates(), blocking=blocking, **{**kw, **override}), override
    assert _consolidated_wait_promotion_reasons(gates=_gates(), blocking=[], **kw)
    # a replaceable gate whose legacy status is not FAIL cannot be the reason for promotion
    assert _consolidated_wait_promotion_reasons(
        gates=_gates(U25_MOMENTUM_CONTEXT={"status": "PENDING", "hard": True}),
        blocking=["U25_MOMENTUM_CONTEXT=PENDING: not fail"], **kw)


def test_public_entry_non_replaceable_failure_keeps_zero_confirmation(monkeypatch):
    """Injected replaceable gate FAIL + real non-replaceable failure (news / spread / risk /
    disconnected / stale feed) => consolidated stays WAIT and enqueues ZERO confirmations."""
    contract, bars = _enter_now_inputs()
    import zf_v6.unified_authority as ua

    blocked_inputs = (
        (dict(), dict(connected=False)),
        (dict(), dict(news_events=[{"ms": T0 + 20 * MIN, "title": "FOMC Rate Decision"}])),
        (dict(), dict(bid="46900.00", ask="47300.00")),
        (dict(), dict(spread_baseline=None)),
    )
    for gate_case, eval_kw in blocked_inputs:
        monkeypatch.undo()
        _inject_legacy_policy_gate(monkeypatch, recon_key="momentum")
        out, db, _ = _eval(contract, bars, mode="consolidated", **eval_kw)
        ce = _ce(out)
        assert out.final_decision != "ENTER NOW", eval_kw
        assert out.should_enqueue_outbox is False and out.should_emit_live is False
        assert out.outbox_item is None and _confirmations(db) == [] and db.list_signals() == []
        assert out.evidence["agent_policy_shadow"]["consolidated_promotion"] is None
        assert ce["decision"] == "WAIT" or "U25_MOMENTUM_CONTEXT" in out.blocking_reasons
        db.close()


# ----------------------------------------------------------------------------------------
# 9. Real production bridge: required_context_agents + MODEL_REQUIRED_AGENT (G24)
# ----------------------------------------------------------------------------------------

def test_real_bridge_required_context_agents_model_required_blocks_g24_no_promotion():
    """Real production bridge (no mocking of run_unified_agents) with non-empty
    required_context_agents=['intermarket'] emits MODEL_REQUIRED_AGENT(intermarket).
    Across legacy, shadow and consolidated modes G24 MUST FAIL, promotion MUST stay None,
    and ZERO confirmations/signals may be written."""
    contract = copy.deepcopy(tu.scenario_a_short(dynamic_opp_fvg=True))
    contract["execution_model"]["model_parameters"]["required_context_agents"] = ["intermarket"]
    bars = tu.synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True)

    for mode in ("legacy", "shadow", "consolidated"):
        out, db, _ = _eval(contract, bars, mode=mode)
        ar = out.agent_summary
        rec = ar["reconciled"]["intermarket"]
        assert rec["effective_status"] == "FAIL", (mode, rec)
        assert rec["blocking_effect"] == "MODEL_REQUIRED_BLOCK", (mode, rec)
        assert any(b.startswith("MODEL_REQUIRED_AGENT(intermarket):") for b in ar["safety_blocks"]), (
            mode, ar["safety_blocks"]
        )
        assert out.final_decision == "WAIT", (mode, out.final_decision, out.blocking_reasons)
        assert any(b.startswith("U06_HARD_SAFETY_BLOCKS=FAIL:") and "MODEL_REQUIRED_AGENT(intermarket)" in b
                   for b in out.blocking_reasons), (mode, out.blocking_reasons)
        assert out.should_enqueue_outbox is False and out.should_emit_live is False
        assert _confirmations(db) == [] and db.list_signals() == []

        if mode in ("shadow", "consolidated"):
            sh = out.evidence["agent_policy_shadow"]
            ce = sh["consolidated_evaluation"]
            assert sh["unexplained_differences"] == []
            assert sh["advisory_veto_removals"] == []
            assert any(
                c["classification"] == "RETAINED_MODEL_REQUIRED"
                and "MODEL_REQUIRED_AGENT(intermarket)" in c["block"]
                for c in sh["block_classifications"]
            ), sh["block_classifications"]
            assert ce["gates"]["G24_REQUIRED_MODEL_DEPENDENCIES"]["status"] == "FAIL"
            assert "G24_REQUIRED_MODEL_DEPENDENCIES" in ce["failed_required"]
            assert ce["decision"] == "WAIT" and ce["required_hard_gates_ok"] is False
            assert sh["consolidated_promotion"] is None
        db.close()

    # Non-failing required_context_agents (magnets PASSes on real bridge) still clears G24
    c_pass = copy.deepcopy(tu.scenario_a_short(dynamic_opp_fvg=True))
    c_pass["execution_model"]["model_parameters"]["required_context_agents"] = ["magnets"]
    out_ok, db_ok, _ = _eval(c_pass, bars, mode="consolidated")
    ce_ok = _ce(out_ok)
    assert out_ok.agent_summary["reconciled"]["magnets"]["effective_status"] == "PASS"
    assert ce_ok["gates"]["G24_REQUIRED_MODEL_DEPENDENCIES"]["status"] == "PASS"
    assert ce_ok["decision"] == "ENTER NOW" and ce_ok["required_gates_passed"] == 28
    assert out_ok.final_decision == "ENTER NOW" and len(_confirmations(db_ok)) == 1
    db_ok.close()


def test_real_bridge_model_required_agent_never_promoted_even_with_replaceable_gate(monkeypatch):
    """Even when a replaceable policy gate (U25) also fails, a real MODEL_REQUIRED_AGENT
    from the production bridge keeps consolidated mode at WAIT with zero promotion."""
    _inject_legacy_policy_gate(monkeypatch, recon_key="momentum")
    contract = copy.deepcopy(tu.scenario_a_short(dynamic_opp_fvg=True))
    contract["execution_model"]["model_parameters"]["required_context_agents"] = ["intermarket"]
    bars = tu.synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True)

    out, db, _ = _eval(contract, bars, mode="consolidated")
    ce = _ce(out)
    assert any(b.startswith("MODEL_REQUIRED_AGENT(intermarket):") for b in out.agent_summary["safety_blocks"])
    assert ce["gates"]["G24_REQUIRED_MODEL_DEPENDENCIES"]["status"] == "FAIL"
    assert ce["decision"] == "WAIT" and ce["required_hard_gates_ok"] is False
    assert out.evidence["agent_policy_shadow"]["consolidated_promotion"] is None
    assert out.final_decision == "WAIT" and out.should_enqueue_outbox is False
    assert _confirmations(db) == [] and db.list_signals() == []
    db.close()


# ----------------------------------------------------------------------------------------
# 10. G03 real contract schema vs absent field vs explicit null vs expired
# ----------------------------------------------------------------------------------------

def test_g03_schema_and_absent_valid_until_fails_closed():
    from zf_v6.contract import export_json_schema, parse_and_validate_contract

    schema = export_json_schema()
    ident_schema = schema["properties"]["identity"]
    assert "valid_until" in ident_schema["required"]
    assert ident_schema["properties"]["valid_until"]["type"] == ["string", "null"]

    # Absent valid_until key rejected by contract validator
    c_absent = copy.deepcopy(tu.scenario_a_short(dynamic_opp_fvg=True))
    del c_absent["identity"]["valid_until"]
    with pytest.raises(ValueError, match="identity.valid_until"):
        parse_and_validate_contract(c_absent, tu.BTC_SPEC)

    # Absent valid_until_ms key in snapshot (unvalidated identity dict) => G03 UNKNOWN (fail closed)
    snap_absent = build_shared_feature_snapshot({
        "snapshot_id": "S-G03-ABSENT",
        "snapshot_ts_ms": T0,
        "effective_contract": {"identity": {"setup_id": "X"}},
    })
    assert snap_absent["canonical"]["contract"]["has_identity"] is True
    assert snap_absent["canonical"]["contract"]["has_valid_until"] is False
    ce_absent = apc.evaluate_consolidated(
        snap_absent, {"reconciled": {}, "safety_blocks": [], "missing_required": []}, unexplained=[]
    )
    assert ce_absent["gates"]["G03_SETUP_NOT_EXPIRED"]["status"] == "UNKNOWN"
    assert "G03_SETUP_NOT_EXPIRED" in ce_absent["unknown_required"]

    # Explicit valid_until=null allowed by schema, sets valid_until_ms=None (key present) => PASS
    c_null = copy.deepcopy(tu.scenario_a_short(dynamic_opp_fvg=True))
    c_null["identity"]["valid_until"] = None
    parsed_null = parse_and_validate_contract(c_null, tu.BTC_SPEC)
    assert "valid_until_ms" in parsed_null["identity"] and parsed_null["identity"]["valid_until_ms"] is None
    bars = tu.synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True)
    out_null, db_null, _ = _eval(c_null, bars, mode="consolidated")
    assert _ce(out_null)["gates"]["G03_SETUP_NOT_EXPIRED"]["status"] == "PASS"
    assert out_null.gate_matrix["U03_SETUP_NOT_EXPIRED"]["status"] == "PASS"
    db_null.close()


def test_consolidated_exception_fails_closed(monkeypatch):
    """Any exception during consolidated evaluation forces WAIT / zero confirmation."""
    import zf_v6.unified_authority as ua

    def boom(*args, **kwargs):
        raise RuntimeError("synthetic consolidated failure")

    monkeypatch.setattr(ua, "evaluate_shadow", boom)
    contract, bars = _enter_now_inputs()
    out, db, _ = _eval(contract, bars, mode="consolidated")
    assert out.final_decision == "WAIT"
    assert out.engine_status == "WATCHING"
    assert out.should_enqueue_outbox is False and out.should_emit_live is False
    assert _confirmations(db) == [] and db.list_signals() == []
    db.close()

