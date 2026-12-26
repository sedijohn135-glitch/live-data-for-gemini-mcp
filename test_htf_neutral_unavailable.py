"""Regression coverage for HTF NEUTRAL/non-directional and unavailable facts.

Runtime alignment is tri-state: True = aligned, False = genuinely opposed, and
None = UNKNOWN (missing, NEUTRAL, UNCLEAR, or UNKNOWN evidence).  None must not
become affirmative opposition, authorize entry, or terminally park a setup.

All market data is deterministic synthetic data.  This script only uses in-memory
or temporary SQLite databases and never dispatches Telegram or broker orders.
Run directly: python test_htf_neutral_unavailable.py (also listed in Python 3.13 CI).
"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import test_unified_v6 as tu
from zf_v6.agent_policy import _thaw, build_shared_feature_snapshot
from zf_v6.agent_policy_consolidated import (
    CONSOLIDATED_VERSION,
    REQUIRED_GATE_NAMES as CONSOLIDATED_GATE_NAMES,
    _g25_live_htf,
    _live_conviction as consolidated_conviction,
)
from zf_v6.collection import evaluate_collection
from zf_v6.conditions import FAIL, PASS, PENDING, UNKNOWN, evaluate_condition
from zf_v6.contract import parse_and_validate_contract
from zf_v6.db import ZFDatabase
from zf_v6.emission_authority import validate_consolidated_provenance
from zf_v6.engine import _compute_live_conviction as engine_conviction
from zf_v6.engine import _evaluate_ilos as engine_evaluate_ilos
from zf_v6.htf_facts import aggregate_alignment, bias_alignment
from zf_v6.market_feed import Tick
from zf_v6.pda import evaluate_pda
from zf_v6.shared_facts import compute_live_htf_context, evaluate_ilos_v2
from zf_v6.unified_authority import (
    UnifiedV6Pipeline,
    _compute_live_conviction as unified_conviction,
    _consolidated_wait_promotion_reasons,
)

T0 = tu.T0
MIN_MS = tu.MIN_MS
HTF_TFS = ("D1", "H4", "H1")


def _flat_bars(tf: str, price: str) -> list:
    """Three closed, equal-close bars exercise _tf_bias's NEUTRAL fallback."""
    span = {"D1": 1440, "H4": 240, "H1": 60}[tf]
    return [
        tu.mk_bar(tf, T0, -(i + 1) * span, price, price, price, price)
        for i in range(3)
    ]


def _full_bars(side: str) -> dict:
    return tu.synth_btc_short_bars() if side == "SHORT" else tu.synth_btc_long_bars()


def _engine_contract(side: str, setup_id: str) -> dict:
    if side == "SHORT":
        raw = tu.scenario_a_short(setup_id=setup_id)
    else:
        raw = tu.scenario_b_long(setup_id=setup_id, thesis_dir="LONG")
    raw["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "d1_aligned"}
    raw["ilos_context"]["thesis_invalidation_conditions"] = {
        "op": "FACT", "key": "d1_aligned", "equals": False,
    }
    return parse_and_validate_contract(raw, tu.BTC_SPEC)


def _valid_long_contract(setup_id: str) -> dict:
    # This is the already-valid Scenario B transition fixture from test_unified_v6.
    return tu.scenario_b_long(
        setup_id=setup_id,
        thesis_dir="SHORT",
        obj_col_req={"level": "44520.00", "side": "SSL"},
        transition_ast={"op": "ALL_OF", "conditions": [
            {"op": "FACT", "key": "objective_collected"},
            {"op": "FACT", "key": "sweep_confirmed"},
            {"op": "FACT", "key": "shift_confirmed"},
        ]},
    )


def _case(side: str, setup_id: str) -> tuple[dict, dict, str, str, str]:
    if side == "SHORT":
        return (
            tu.scenario_a_short(setup_id=setup_id, primary_model=4),
            _full_bars(side), "47062.41", "47072.41", "47000",
        )
    return (
        _valid_long_contract(setup_id), _full_bars(side), "44640.00", "44650.00", "44600",
    )


def _evaluate(pipe, contract, bars, bid, ask, now_ms, sequence):
    tick = Tick.from_raw("BTCUSD", bid, ask, now_ms, now_ms, sequence)
    return pipe.evaluate(
        contract["identity"]["setup_id"], 1,
        tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now_ms,
        news_events=(), spread_baseline=10.0, persist=True,
    )


def _entry_rows(db) -> list[dict]:
    # Unified entry rows use OBX:; REG:/NOTIF: rows are informational lifecycle
    # evidence and are intentionally not treated as entry authorization.
    return [row for row in db.list_outbox() if str(row.get("outbox_id", "")).startswith("OBX:")]


def _outbox_ids(db) -> list[str]:
    return [str(row["outbox_id"]) for row in db.list_outbox()]


# ---------------------------------------------------------------------------
# Producer and shared primitive matrix
# ---------------------------------------------------------------------------

def check_bias_and_aggregate_matrix():
    for side, wanted, opposed in (("LONG", "BULLISH", "BEARISH"), ("SHORT", "BEARISH", "BULLISH")):
        assert bias_alignment(wanted, side) is True
        assert bias_alignment(opposed, side) is False
        for value in ("NEUTRAL", "UNCLEAR", "UNKNOWN", "UNAVAILABLE", None, "not-a-bias"):
            assert bias_alignment(value, side) is None, (side, value)
        assert bias_alignment(wanted, side, available=False) is None

    # Extension of the legacy (D1 OR H4) AND NOT H4-opposed rule.  Unknowns
    # prevent True; genuine H4 opposition remains False.  H1 remains a separate
    # fact and an unknown-blocker, not a newly invented directional veto.
    cases = {
        (True, True, True): True,
        (False, False, False): False,
        (True, None, True): None,
        (None, True, True): None,
        (True, True, None): None,
        (False, True, True): True,       # legacy D1/H4 OR behavior retained
        (True, False, True): False,      # genuine H4 opposition retained
        (False, None, True): None,
        (None, False, True): False,
        (False, True, None): None,
        (True, True, False): True,       # no new H1 aggregate veto
    }
    for values, expected in cases.items():
        actual = aggregate_alignment(*values)
        assert actual is expected, (values, expected, actual)
    print("PASS bias and mixed True/False/None aggregate matrix")


def check_producer_neutral_missing_and_opposing_bars():
    for side in ("LONG", "SHORT"):
        full = _full_bars(side)
        aligned = compute_live_htf_context(full, side)
        assert aligned["live_htf_aligned"] is True
        assert all(aligned[f"{tf.lower()}_aligned"] is True for tf in HTF_TFS)

        neutral_price = "47000" if side == "SHORT" else "44600"
        all_neutral = dict(full)
        for tf in HTF_TFS:
            all_neutral[tf] = _flat_bars(tf, neutral_price)
        h = compute_live_htf_context(all_neutral, side)
        assert h["htf_available"] is True
        assert h["alignment_status"] == "UNKNOWN"
        assert h["live_htf_aligned"] is None
        assert all(h[f"{tf.lower()}_aligned"] is None for tf in HTF_TFS)
        # Declared/live non-directional bias remains distinguishable from the
        # runtime unavailable marker even though both alignment facts are None.
        assert all(h[tf.lower()]["bias"] == "NEUTRAL" for tf in HTF_TFS)

        # One neutral timeframe cannot be masked by two aligned timeframes.
        for tf in HTF_TFS:
            mixed = dict(full)
            mixed[tf] = _flat_bars(tf, neutral_price)
            h = compute_live_htf_context(mixed, side)
            assert h[f"{tf.lower()}_aligned"] is None, (side, tf, h)
            assert h["live_htf_aligned"] is None, (side, tf, h)
            assert h["alignment_status"] == "UNKNOWN"

        # Missing D1/H4/H1 likewise cannot be masked by the remaining alignment.
        for dropped in (("D1",), ("H4",), ("H1",), ("D1", "H4"), HTF_TFS):
            missing = {k: v for k, v in full.items() if k not in dropped}
            h = compute_live_htf_context(missing, side)
            assert h["live_htf_aligned"] is None, (side, dropped, h)
            for tf in dropped:
                assert h[f"{tf.lower()}_aligned"] is None
                assert h[tf.lower()]["bias"] == "UNAVAILABLE"
            if "D1" in dropped and "H4" in dropped:
                assert h["htf_available"] is False
                assert h["alignment_status"] == "UNAVAILABLE"
            else:
                assert h["htf_available"] is True
                assert h["alignment_status"] == "UNKNOWN"

        opposing_side = "LONG" if side == "SHORT" else "SHORT"
        opposed = compute_live_htf_context(full, opposing_side)
        assert opposed["live_htf_aligned"] is False
        assert all(opposed[f"{tf.lower()}_aligned"] is False for tf in HTF_TFS)
    print("PASS producer NEUTRAL/missing/opposing bars for LONG and SHORT")


def check_none_is_unknown_not_false_in_ast():
    for expected in (True, False):
        result = evaluate_condition(
            {"op": "FACT", "key": "d1_aligned", "equals": expected},
            {"d1_aligned": {"value": None, "timestamp_ms": None}},
        )
        assert result.status == UNKNOWN, (expected, result)
    opposed = evaluate_condition(
        {"op": "FACT", "key": "d1_aligned", "equals": False},
        {"d1_aligned": {"value": False, "timestamp_ms": None}},
    )
    assert opposed.status == PASS
    print("PASS AST expected=True/False with actual=None remains UNKNOWN")


# ---------------------------------------------------------------------------
# Duplicate engine, shared ILOS/PDA handoff, and consumer boundaries
# ---------------------------------------------------------------------------

def check_declared_biases_in_duplicate_engine():
    for side, wanted, opposed in (("LONG", "BULLISH", "BEARISH"), ("SHORT", "BEARISH", "BULLISH")):
        for declared in ("NEUTRAL", "UNCLEAR", "UNKNOWN"):
            c = _engine_contract(side, f"ENGINE-{side}-{declared}")
            for tf in HTF_TFS:
                c["ilos_context"][f"{tf.lower()}_bias"] = declared
            result = engine_evaluate_ilos(c, {})
            assert result["htf_aligned"] is None, (side, declared, result)
            assert result["status"] == UNKNOWN, (side, declared, result)
            assert result["thesis_inv_ast"]["status"] == UNKNOWN
            assert result["needs_reanalysis"] is False

        # A genuinely opposing declared bias still invalidates through equals:false.
        c = _engine_contract(side, f"ENGINE-{side}-OPPOSED")
        for tf in HTF_TFS:
            c["ilos_context"][f"{tf.lower()}_bias"] = opposed
        result = engine_evaluate_ilos(c, {})
        assert result["htf_aligned"] is False
        assert result["thesis_inv_ast"]["status"] == PASS
        assert result["needs_reanalysis"] is True

        # Neutral D1 does not become opposition even when H4/H1 are aligned.
        c = _engine_contract(side, f"ENGINE-{side}-MIXED")
        c["ilos_context"]["d1_bias"] = "NEUTRAL"
        c["ilos_context"]["h4_bias"] = wanted
        c["ilos_context"]["h1_bias"] = wanted
        result = engine_evaluate_ilos(c, {})
        assert result["htf_aligned"] is None
        assert result["thesis_inv_ast"]["status"] == UNKNOWN
        assert result["needs_reanalysis"] is False
    print("PASS duplicate engine declared NEUTRAL/UNCLEAR/UNKNOWN and opposing LONG/SHORT")


def check_shared_ilos_pda_handoff_preserves_none():
    c = _engine_contract("SHORT", "SHARED-HANDOFF")
    for available in (True, False):
        live = {
            "htf_available": available,
            "d1_aligned": None, "h4_aligned": None, "h1_aligned": None,
            # Deliberately stale legacy aggregate: the per-TF facts must win.
            "live_htf_aligned": False,
        }
        result = evaluate_ilos_v2(c, {}, live)
        assert result["htf_aligned"] is None, result
        assert result["status"] == UNKNOWN and result["needs_reanalysis"] is False
        pda = evaluate_pda(c, {}, ilos_status=result["status"], opposing_fvg_status=PASS)
        assert pda["status"] == PENDING and pda["needs_reanalysis"] is False

    partial = {
        "htf_available": True,
        "d1_aligned": None, "h4_aligned": True, "h1_aligned": True,
        "live_htf_aligned": True,
    }
    result = evaluate_ilos_v2(c, {}, partial)
    assert result["htf_aligned"] is None and result["status"] == UNKNOWN

    opposed = {
        "htf_available": True,
        "d1_aligned": False, "h4_aligned": False, "h1_aligned": False,
        "live_htf_aligned": False,
    }
    result = evaluate_ilos_v2(c, {}, opposed)
    assert result["htf_aligned"] is False and result["needs_reanalysis"] is True
    pda = evaluate_pda(c, {}, ilos_status=result["status"], opposing_fvg_status=PASS)
    assert pda["status"] == FAIL and pda["needs_reanalysis"] is True
    print("PASS shared ILOS/PDA None propagation and genuine False behavior")


def check_snapshot_g25_collection_and_conviction():
    snap = build_shared_feature_snapshot({
        "snapshot_id": "S-HTF-NULL", "snapshot_ts_ms": T0, "bars_by_tf": {},
        "live_htf": {"htf_available": True, "live_htf_aligned": None},
    })
    assert snap["canonical"]["live_htf"]["live_htf_aligned"] is None
    restored = json.loads(json.dumps(_thaw(snap), sort_keys=True))
    assert restored["canonical"]["live_htf"]["live_htf_aligned"] is None

    for aligned, expected in ((True, PASS), (False, FAIL), (None, UNKNOWN)):
        status, _ = _g25_live_htf(
            {"live_htf": {"htf_available": True, "live_htf_aligned": aligned}},
            {"agent_res": {"missing_required": [], "reconciled": {"htf": {"effective_status": "PASS"}}}},
        )
        assert status == expected, (aligned, status, expected)

    raw = tu.scenario_a_short(setup_id="COLLECTION-TRISTATE")
    c = parse_and_validate_contract(raw, tu.BTC_SPEC)
    bars = tu.synth_btc_short_bars()
    assert evaluate_collection(c, bars, htf_aligned=True)["status"] == PASS
    assert evaluate_collection(c, bars, htf_aligned=False)["status"] == FAIL
    unknown = evaluate_collection(c, bars, htf_aligned=None)
    assert unknown["status"] == UNKNOWN and unknown["authorized"] is False

    raw["conflict_resolutions"]["C09_CONVICTION_B_HTF_ALIGNMENT"] = "ALLOW_CONFLICTED_HTF_WITH_GRADE_B"
    allowed = parse_and_validate_contract(raw, tu.BTC_SPEC)
    assert evaluate_collection(allowed, bars, htf_aligned=False)["status"] == PASS
    unknown_allowed = evaluate_collection(allowed, bars, htf_aligned=None)
    assert unknown_allowed["status"] == UNKNOWN and unknown_allowed["authorized"] is False

    for fn in (engine_conviction, unified_conviction, consolidated_conviction):
        assert fn("C", "A", 1, None, True) == "C"
        assert fn("C", "A", 1, False, True) == "C"
        assert fn("C", "A", 1, True, True) == "A"
        assert fn("B", "A", 1, None, False) == "B"
    print("PASS JSON snapshot, G25, C09 and conviction None boundaries")


def check_consolidated_promotion_rejects_unknown_htf():
    gates = {name: {"status": PASS, "required": True} for name in CONSOLIDATED_GATE_NAMES}
    gates["G25_LIVE_HTF_CONTEXT"] = {"status": UNKNOWN, "required": True}
    ce = {
        "version": CONSOLIDATED_VERSION,
        "decision": "WAIT",
        "required_hard_gates_ok": False,
        "gates": gates,
        "failed_required": [],
        "unknown_required": ["G25_LIVE_HTF_CONTEXT"],
        "required_gates_total": 28,
        "required_gates_passed": 27,
    }
    reasons = _consolidated_wait_promotion_reasons(
        legacy_decision="WAIT", legacy_eng_status="CONFIRMED_AWAITING_ENTRY",
        gates={"U25_MOMENTUM_CONTEXT": {"status": FAIL, "hard": True}},
        blocking=["U25_MOMENTUM_CONTEXT=FAIL: advisory"],
        shadow={"unexplained_differences": [], "consolidated_evaluation": ce},
        setup_valid=True, confirmation_complete=True, execution_valid=True,
        is_duplicate=False, tick_present=True, final_invariants_valid=True,
    )
    assert "consolidated_required_gates_not_all_pass" in reasons, reasons
    print("PASS consolidated WAIT promotion cannot bypass UNKNOWN G25")


# ---------------------------------------------------------------------------
# End-to-end restart, re-evaluation, notification and emission behavior
# ---------------------------------------------------------------------------

def _assert_waiting_without_entry(out, db, setup_id: str):
    assert out.final_decision != "ENTER NOW", out.blocking_reasons
    assert out.engine_status == "WATCHING", out.engine_status
    assert out.confirmation_complete is False
    assert out.execution_valid is False
    assert out.should_enqueue_outbox is False and out.should_emit_live is False
    assert out.evidence["live_htf"]["live_htf_aligned"] is None
    assert out.evidence["collection"]["status"] == UNKNOWN
    assert out.evidence.get("emission_provenance") is None
    ce = out.evidence["agent_policy_shadow"]["consolidated_evaluation"]
    assert ce["gates"]["G25_LIVE_HTF_CONTEXT"]["status"] == UNKNOWN
    assert _entry_rows(db) == []
    row = db.get_setup(setup_id, 1)
    assert row["engine_status"] == "WATCHING" and not row["needs_reanalysis_reason"]
    assert setup_id in [r["setup_id"] for r in db.list_setups("BTCUSD", active_only=True)]
    ids = _outbox_ids(db)
    assert not any("NEEDS_REANALYSIS" in value or "CANCEL" in value for value in ids), ids


def check_restart_reevaluation_and_notifications():
    for side in ("LONG", "SHORT"):
        for mode in ("neutral", "missing"):
            setup_id = f"RESTART-{side}-{mode}"
            contract, full, bid, ask, neutral_price = _case(side, setup_id)
            bad = dict(full)
            if mode == "neutral":
                for tf in HTF_TFS:
                    bad[tf] = _flat_bars(tf, neutral_price)
            else:
                # Exercise different missing facts on the two contract shapes.
                bad.pop("D1" if side == "SHORT" else "H4", None)
            cfg = dataclasses.replace(tu.PAPER_CFG, agent_policy="consolidated")
            with tempfile.TemporaryDirectory(prefix="htf-tristate-") as directory:
                path = os.path.join(directory, "restart.db")
                db = ZFDatabase(path)
                pipe = UnifiedV6Pipeline(db, cfg)
                pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
                db.close()

                # First unavailable/neutral evaluation.
                db = ZFDatabase(path)
                pipe = UnifiedV6Pipeline(db, cfg)
                first = _evaluate(pipe, contract, bad, bid, ask, T0 + 15 * MIN_MS, 1)
                _assert_waiting_without_entry(first, db, setup_id)
                first_ids = _outbox_ids(db)
                db.close()

                # Restart with the same unavailable/neutral evidence: still active,
                # still no entry/terminal notification, and no informational dup.
                db = ZFDatabase(path)
                pipe = UnifiedV6Pipeline(db, cfg)
                second = _evaluate(pipe, contract, bad, bid, ask, T0 + 15 * MIN_MS + 1000, 2)
                _assert_waiting_without_entry(second, db, setup_id)
                assert _outbox_ids(db) == first_ids, (side, mode, first_ids, _outbox_ids(db))
                shadow_rows = db.list_agent_policy_shadow(setup_id=setup_id)
                assert shadow_rows
                snapshot = json.loads(shadow_rows[0]["feature_snapshot_json"])
                assert snapshot["canonical"]["live_htf"]["live_htf_aligned"] is None
                db.close()

                # Data returns: the same persisted setup is genuinely re-evaluated.
                db = ZFDatabase(path)
                pipe = UnifiedV6Pipeline(db, cfg)
                returned = _evaluate(pipe, contract, full, bid, ask, T0 + 15 * MIN_MS + 2000, 3)
                assert returned.final_decision == "ENTER NOW", (side, mode, returned.blocking_reasons)
                assert returned.engine_status == "EXECUTABLE_ALERTED"
                assert returned.confirmation_complete and returned.execution_valid
                assert returned.evidence["live_htf"]["live_htf_aligned"] is True
                ce = returned.evidence["agent_policy_shadow"]["consolidated_evaluation"]
                assert ce["gates"]["G25_LIVE_HTF_CONTEXT"]["status"] == PASS
                entries = _entry_rows(db)
                assert len(entries) == 1, entries
                proof = returned.evidence.get("emission_provenance")
                assert proof is not None
                valid, reason = validate_consolidated_provenance(
                    proof, setup_id=setup_id, setup_version=1,
                    dedup_key=entries[0]["dedup_key"], symbol="BTCUSD", side=side,
                    mode="paper", telegram_text=returned.telegram_text,
                )
                assert valid, reason
                returned_ids = _outbox_ids(db)
                db.close()

                # Restart after entry cannot regenerate the entry or notifications.
                db = ZFDatabase(path)
                pipe = UnifiedV6Pipeline(db, cfg)
                duplicate = _evaluate(pipe, contract, full, bid, ask, T0 + 15 * MIN_MS + 3000, 4)
                assert duplicate.should_enqueue_outbox is False
                assert len(_entry_rows(db)) == 1
                assert _outbox_ids(db) == returned_ids
                db.close()
    print("PASS LONG/SHORT neutral+missing SQLite restart, re-evaluation, outbox and provenance")


if __name__ == "__main__":
    check_bias_and_aggregate_matrix()
    check_producer_neutral_missing_and_opposing_bars()
    check_none_is_unknown_not_false_in_ast()
    check_declared_biases_in_duplicate_engine()
    check_shared_ilos_pda_handoff_preserves_none()
    check_snapshot_g25_collection_and_conviction()
    check_consolidated_promotion_rejects_unknown_htf()
    check_restart_reevaluation_and_notifications()
    print("ALL HTF NEUTRAL/UNAVAILABLE TRI-STATE CHECKS PASSED")
