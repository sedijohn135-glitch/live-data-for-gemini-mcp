"""HTF NEUTRAL/missing regression and old-vs-new ENTER NOW parity.

The only intended lifecycle change from f7567db is that an HTF failure caused
solely by NEUTRAL/missing evidence becomes WATCHING instead of terminal
NEEDS_REANALYSIS. Aggregate, collection, conviction, G25, agent bridge and
execution retain their legacy entry behavior.

The differential check runs the actual f7567db source and this working tree in
isolated subprocesses. It covers 4^3 D1/H4/H1 states × LONG/SHORT × unified
legacy/consolidated, plus the duplicate engine with declared UNKNOWN for missing.

Run directly: python test_htf_neutral_unavailable.py
"""
from __future__ import annotations

import dataclasses
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
TEST_FILE = Path(__file__).resolve()
OLD_COMMIT = "f7567db4b6f6814308fa6033ca48ee454c1aed70"
TFS = ("D1", "H4", "H1")
STATES = ("ALIGNED", "OPPOSED", "NEUTRAL", "MISSING")
DUPLICATE_STATES = ("ALIGNED", "OPPOSED", "NEUTRAL", "UNKNOWN")
PROFILES = ("aggregate", "all_htf", "invalidation")
POLICIES = ("legacy", "consolidated")


# ---------------------------------------------------------------------------
# Shared deterministic fixtures (import-free so old source can execute them)
# ---------------------------------------------------------------------------


def _flat_bars(tu, tf, price):
    span = {"D1": 1440, "H4": 240, "H1": 60}[tf]
    return [
        tu.mk_bar(tf, tu.T0, -(i + 1) * span, price, price, price, price)
        for i in range(3)
    ]


def _contract_for(tu, side, setup_id, profile):
    if side == "SHORT":
        raw = tu.scenario_a_short(setup_id=setup_id, primary_model=4)
        independent_fact = "objective_locked"
    else:
        raw = tu.scenario_b_long(
            setup_id=setup_id,
            thesis_dir="SHORT",
            obj_col_req={"level": "44520.00", "side": "SSL"},
            transition_ast={"op": "ALL_OF", "conditions": [
                {"op": "FACT", "key": "objective_collected"},
                {"op": "FACT", "key": "sweep_confirmed"},
                {"op": "FACT", "key": "shift_confirmed"},
            ]},
        )
        independent_fact = "objective_collected"
    ilos = raw["ilos_context"]
    ilos["relevant_htf_conditions"] = {"op": "FACT", "key": independent_fact}
    ilos["thesis_invalidation_conditions"] = {"op": "FACT", "key": "never_triggered"}
    if profile == "all_htf":
        ilos["relevant_htf_conditions"] = {"op": "ALL_OF", "conditions": [
            {"op": "FACT", "key": f"{tf.lower()}_aligned"} for tf in TFS
        ]}
    elif profile == "invalidation":
        ilos["thesis_invalidation_conditions"] = {"op": "ANY_OF", "conditions": [
            {"op": "FACT", "key": f"{tf.lower()}_aligned", "equals": False} for tf in TFS
        ]}
    return raw


def _bars_for(tu, side, states):
    bars = dict(tu.synth_btc_short_bars() if side == "SHORT" else tu.synth_btc_long_bars())
    wanted = "BEARISH" if side == "SHORT" else "BULLISH"
    opposing = "BULLISH" if side == "SHORT" else "BEARISH"
    directional = {
        "ALIGNED": tu.htf_bars(tu.T0, wanted),
        "OPPOSED": tu.htf_bars(tu.T0, opposing),
    }
    neutral_price = "47000" if side == "SHORT" else "44600"
    for tf, state in zip(TFS, states):
        if state == "MISSING":
            bars.pop(tf, None)
        elif state == "NEUTRAL":
            bars[tf] = _flat_bars(tu, tf, neutral_price)
        else:
            bars[tf] = directional[state][tf]
    return bars


def _quotes(side):
    return ("47062.41", "47072.41") if side == "SHORT" else ("44640.00", "44650.00")


def _source_metadata(zf_v6, tu, suite):
    return {"suite": suite, "source": zf_v6.__file__, "fixtures": tu.__file__}


# ---------------------------------------------------------------------------
# Subprocess probes: imports resolve against either old or new source root
# ---------------------------------------------------------------------------


def _run_unified_probe():
    import test_unified_v6 as tu
    import zf_v6
    from zf_v6.db import ZFDatabase
    from zf_v6.market_feed import Tick
    from zf_v6.unified_authority import UnifiedV6Pipeline

    rows = []
    index = 0
    combinations = itertools.product(
        PROFILES, ("LONG", "SHORT"), POLICIES, itertools.product(STATES, repeat=3),
    )
    for profile, side, policy, states in combinations:
        setup_id = f"DIFF-{profile}-{policy}-{side}-{index}"
        index += 1
        raw = _contract_for(tu, side, setup_id, profile)
        bars = _bars_for(tu, side, states)
        cfg = dataclasses.replace(tu.PAPER_CFG, agent_policy=policy)
        db = ZFDatabase(":memory:")
        try:
            pipe = UnifiedV6Pipeline(db, cfg)
            pipe.register_contract(raw, tu.BTC_SPEC, tu.contract_created_ms(raw))
            bid, ask = _quotes(side)
            now = tu.T0 + 15 * tu.MIN_MS
            tick = Tick.from_raw("BTCUSD", bid, ask, now, now, 1)
            out = pipe.evaluate(
                setup_id, 1, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                news_events=(), spread_baseline=10.0, persist=True,
            )
            live = out.evidence["live_htf"]
            shadow = out.evidence.get("agent_policy_shadow") or {}
            consolidated = shadow.get("consolidated_evaluation") or {}
            gates = consolidated.get("gates") or {}
            rows.append({
                **_source_metadata(zf_v6, tu, "unified"),
                "profile": profile, "policy": policy, "side": side, "states": states,
                "decision": out.final_decision, "engine_status": out.engine_status,
                "setup_valid": out.setup_valid,
                "confirmation_complete": out.confirmation_complete,
                "execution_valid": out.execution_valid,
                "ilos_status": out.evidence["ilos"]["status"],
                "ilos_needs_reanalysis": out.evidence["ilos"]["needs_reanalysis"],
                "thesis_inv_status": out.evidence["ilos"].get("thesis_inv_ast", {}).get("status"),
                "relevant_status": out.evidence["ilos"].get("htf_ast", {}).get("status"),
                "pda_needs_reanalysis": out.evidence["pda"]["needs_reanalysis"],
                "live_aligned": live["live_htf_aligned"],
                "per_tf": [live[f"{tf.lower()}_aligned"] for tf in TFS],
                "collection_status": out.evidence["collection"]["status"],
                "collection_grade": out.evidence["collection"]["grade"],
                "g25_status": gates.get("G25_LIVE_HTF_CONTEXT", {}).get("status"),
                "blocking_reasons": out.blocking_reasons[:4],
            })
        finally:
            db.close()
    _write_probe_rows(rows)


def _duplicate_contract(tu, side, setup_id, profile, states):
    raw = _contract_for(tu, side, setup_id, profile)
    if side == "LONG":
        # Same-direction Scenario A with an unhit objective; Scenario B's
        # opposite-thesis path is specific to the shared/unified evaluator.
        objective = {"level": "47452.93", "side": "BSL"}
        ilos = raw["ilos_context"]
        ilos["thesis_direction"] = "LONG"
        ilos["primary_liquidity_objective"] = dict(objective)
        ilos["original_primary_objective"] = dict(objective)
        ilos["scenario_objective"] = dict(objective)
        ilos["current_dol"] = dict(objective)
        ilos["objective_collection_required"] = None
        ilos["objective_transition_conditions"] = None
        raw["identity"]["scenario_priority"] = 1
        if profile != "all_htf":
            ilos["relevant_htf_conditions"] = {"op": "FACT", "key": "objective_locked"}
    wanted = "BEARISH" if side == "SHORT" else "BULLISH"
    opposing = "BULLISH" if side == "SHORT" else "BEARISH"
    for tf, state in zip(TFS, states):
        raw["ilos_context"][f"{tf.lower()}_bias"] = {
            "ALIGNED": wanted, "OPPOSED": opposing,
            "NEUTRAL": "NEUTRAL", "UNKNOWN": "UNKNOWN",
        }[state]
    return raw


def _run_duplicate_probe():
    import test_unified_v6 as tu
    import zf_v6
    from zf_v6.db import ZFDatabase
    from zf_v6.engine import ZeroFloatEngine
    from zf_v6.market_feed import Tick

    rows = []
    index = 0
    combinations = itertools.product(
        PROFILES, ("LONG", "SHORT"), itertools.product(DUPLICATE_STATES, repeat=3),
    )
    for profile, side, states in combinations:
        setup_id = f"DUP-DIFF-{profile}-{side}-{index}"
        index += 1
        raw = _duplicate_contract(tu, side, setup_id, profile, states)
        bars = tu.synth_btc_short_bars() if side == "SHORT" else tu.synth_btc_long_bars()
        cfg = dataclasses.replace(tu.PAPER_CFG, agent_policy="legacy")
        db = ZFDatabase(":memory:")
        try:
            engine = ZeroFloatEngine(db, cfg)
            engine.register_contract(raw, tu.BTC_SPEC, tu.contract_created_ms(raw))
            bid, ask = _quotes(side)
            now = tu.T0 + 15 * tu.MIN_MS
            tick = Tick.from_raw("BTCUSD", bid, ask, now, now, 1)
            out = engine.evaluate_setup(
                setup_id, 1, tick=tick, raw_bars_by_tf=bars,
                connected=True, now_ms=now, persist=True,
            )
            rows.append({
                **_source_metadata(zf_v6, tu, "duplicate"),
                "profile": profile, "policy": "duplicate", "side": side, "states": states,
                "decision": "ENTER NOW" if out.zero_float_status == "PASS" else "WAIT",
                "engine_status": out.engine_status,
                "setup_valid": out.setup_valid,
                "confirmation_complete": out.confirmation_complete,
                "execution_valid": out.execution_valid,
                "ilos_status": out.evidence["ilos"]["status"],
                "ilos_needs_reanalysis": out.evidence["ilos"]["needs_reanalysis"],
                "thesis_inv_status": out.evidence["ilos"].get("thesis_inv_ast", {}).get("status"),
                "relevant_status": out.evidence["ilos"].get("htf_ast", {}).get("status"),
                "pda_needs_reanalysis": out.evidence["pda"]["needs_reanalysis"],
                "live_aligned": out.evidence["ilos"].get("htf_aligned"),
                "collection_status": out.evidence["collection"]["status"],
                "collection_grade": out.evidence["collection"]["grade"],
                "blocking_reasons": out.blocking_reasons[:4],
            })
        finally:
            db.close()
    _write_probe_rows(rows)


def _write_probe_rows(rows):
    with open(os.environ["PROBE_OUT"], "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
    print(json.dumps({"rows": len(rows), "out": os.environ["PROBE_OUT"]}))


# ---------------------------------------------------------------------------
# Focused legacy-consumer checks
# ---------------------------------------------------------------------------


def check_legacy_primitives_and_consumers():
    import test_unified_v6 as tu
    from zf_v6.agent_policy import build_shared_feature_snapshot
    from zf_v6.agent_policy_consolidated import _g25_live_htf
    from zf_v6.agent_policy_consolidated import _live_conviction as consolidated_conviction
    from zf_v6.collection import evaluate_collection
    from zf_v6.conditions import PASS, UNKNOWN
    from zf_v6.contract import parse_and_validate_contract
    from zf_v6.engine import _compute_live_conviction as engine_conviction
    from zf_v6.htf_facts import aggregate_alignment, bias_alignment
    from zf_v6.unified_authority import _compute_live_conviction as unified_conviction

    for side, wanted, opposed in (("LONG", "BULLISH", "BEARISH"), ("SHORT", "BEARISH", "BULLISH")):
        assert bias_alignment(wanted, side) is True
        assert bias_alignment(opposed, side) is False
        for value in ("NEUTRAL", "UNCLEAR", "UNKNOWN", "UNAVAILABLE", None):
            assert bias_alignment(value, side) is None
        assert bias_alignment(wanted, side, available=False) is None

    for d1, h4, h1 in itertools.product((True, False, None), repeat=3):
        expected = (d1 or h4) and h4 is not False
        actual = aggregate_alignment(d1, h4, h1)
        assert actual is expected, (d1, h4, h1, expected, actual)
    assert aggregate_alignment(None, True, None) is True   # D1/H1 neutral do not block
    assert aggregate_alignment(True, None, False) is True  # H4 neutral/H1 opposed do not veto
    assert aggregate_alignment(True, False, True) is False # genuine H4 opposition remains

    ctx = {"agent_res": {"missing_required": [], "reconciled": {"htf": {"effective_status": "PASS"}}}}
    for aligned in (True, False, None):
        status, _ = _g25_live_htf(
            {"live_htf": {"htf_available": True, "live_htf_aligned": aligned}}, ctx,
        )
        assert status == PASS, (aligned, status)
    status, _ = _g25_live_htf(
        {"live_htf": {"htf_available": False, "live_htf_aligned": False}}, ctx,
    )
    assert status == UNKNOWN

    raw = tu.scenario_a_short(setup_id="COLLECTION-LEGACY-PARITY")
    contract = parse_and_validate_contract(raw, tu.BTC_SPEC)
    bars = tu.synth_btc_short_bars()
    false_result = evaluate_collection(contract, bars, htf_aligned=False)
    none_result = evaluate_collection(contract, bars, htf_aligned=None)
    for key in ("status", "grade", "authorized", "reason"):
        assert none_result[key] == false_result[key], (key, none_result, false_result)
    raw["conflict_resolutions"]["C09_CONVICTION_B_HTF_ALIGNMENT"] = "ALLOW_CONFLICTED_HTF_WITH_GRADE_B"
    allowed = parse_and_validate_contract(raw, tu.BTC_SPEC)
    assert evaluate_collection(allowed, bars, htf_aligned=False)["status"] == PASS
    assert evaluate_collection(allowed, bars, htf_aligned=None)["status"] == PASS

    for fn in (engine_conviction, unified_conviction, consolidated_conviction):
        assert fn("C", "A", 1, False, True) == "C"
        assert fn("C", "A", 1, None, True) == "C"
        assert fn("C", "A", 1, True, True) == "A"

    snap = build_shared_feature_snapshot({
        "snapshot_id": "S-LEGACY-HTF", "snapshot_ts_ms": tu.T0, "bars_by_tf": {},
        "live_htf": {"htf_available": True, "live_htf_aligned": None},
    })
    assert snap["canonical"]["live_htf"]["live_htf_aligned"] is False

    for relative in ("zf_v6/engine.py", "zf_v6/unified_authority.py"):
        source = (ROOT / relative).read_text(encoding="utf-8")
        assert 'ilos_res["htf_aligned"] is not None' not in source, relative
    print("PASS legacy aggregate, G25, C09, conviction, snapshot and execution boundaries")


# ---------------------------------------------------------------------------
# Persistent WATCHING -> data return -> ENTER NOW, without duplicate emission
# ---------------------------------------------------------------------------


def _evaluate_persistent(pipe, tu, setup_id, bars, side, sequence, offset_ms=0):
    from zf_v6.market_feed import Tick

    bid, ask = _quotes(side)
    now = tu.T0 + 15 * tu.MIN_MS + offset_ms
    tick = Tick.from_raw("BTCUSD", bid, ask, now, now, sequence)
    return pipe.evaluate(
        setup_id, 1, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
        news_events=(), spread_baseline=10.0, persist=True,
    )


def check_neutral_wait_restart_and_return():
    import test_unified_v6 as tu
    from zf_v6.db import ZFDatabase
    from zf_v6.unified_authority import UnifiedV6Pipeline

    for side, policy in itertools.product(("LONG", "SHORT"), POLICIES):
        setup_id = f"RESTART-PARITY-{side}-{policy}"
        raw = _contract_for(tu, side, setup_id, "invalidation")
        neutral = _bars_for(tu, side, ("ALIGNED", "ALIGNED", "NEUTRAL"))
        returned = _bars_for(tu, side, ("ALIGNED", "ALIGNED", "ALIGNED"))
        cfg = dataclasses.replace(tu.PAPER_CFG, agent_policy=policy)
        with tempfile.TemporaryDirectory(prefix="htf-parity-restart-") as directory:
            path = os.path.join(directory, "restart.db")
            db = ZFDatabase(path)
            pipe = UnifiedV6Pipeline(db, cfg)
            pipe.register_contract(raw, tu.BTC_SPEC, tu.contract_created_ms(raw))
            db.close()

            db = ZFDatabase(path)
            pipe = UnifiedV6Pipeline(db, cfg)
            first = _evaluate_persistent(pipe, tu, setup_id, neutral, side, 1)
            assert first.final_decision == "WAIT" and first.engine_status == "WATCHING"
            assert first.evidence["ilos"]["status"] == "UNKNOWN"
            assert first.evidence["ilos"]["needs_reanalysis"] is False
            assert first.evidence["pda"]["needs_reanalysis"] is False
            first_ids = [row["outbox_id"] for row in db.list_outbox()]
            assert not any(str(value).startswith("OBX:") for value in first_ids)
            assert db.get_setup(setup_id, 1)["engine_status"] == "WATCHING"
            db.close()

            db = ZFDatabase(path)
            pipe = UnifiedV6Pipeline(db, cfg)
            second = _evaluate_persistent(pipe, tu, setup_id, neutral, side, 2, 1000)
            assert second.final_decision == "WAIT" and second.engine_status == "WATCHING"
            assert [row["outbox_id"] for row in db.list_outbox()] == first_ids
            db.close()

            db = ZFDatabase(path)
            pipe = UnifiedV6Pipeline(db, cfg)
            entered = _evaluate_persistent(pipe, tu, setup_id, returned, side, 3, 2000)
            assert entered.final_decision == "ENTER NOW", entered.blocking_reasons
            entered_ids = [row["outbox_id"] for row in db.list_outbox()]
            assert sum(str(value).startswith("OBX:") for value in entered_ids) == 1
            db.close()

            db = ZFDatabase(path)
            pipe = UnifiedV6Pipeline(db, cfg)
            duplicate = _evaluate_persistent(pipe, tu, setup_id, returned, side, 4, 3000)
            assert duplicate.should_enqueue_outbox is False
            assert [row["outbox_id"] for row in db.list_outbox()] == entered_ids
            db.close()
    print("PASS LONG/SHORT × legacy/consolidated WATCHING restart and data-return parity")


# ---------------------------------------------------------------------------
# Actual f7567db-vs-working-tree differential driver
# ---------------------------------------------------------------------------


def _load_probe(path):
    rows = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            key = (
                row["suite"], row["profile"], row["policy"], row["side"], tuple(row["states"]),
            )
            assert key not in rows, key
            rows[key] = row
    return rows


def _execute_probe(source_root, suite, output_path):
    env = os.environ.copy()
    env.update({
        "HTF_DIFF_PROBE": suite,
        "PROBE_OUT": str(output_path),
        "PYTHONPATH": str(source_root),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TELEGRAM_BOT_TOKEN": "test-token",
        "TELEGRAM_CHAT_ID": "1",
    })
    command = f"import runpy; runpy.run_path({str(TEST_FILE)!r}, run_name='__main__')"
    result = subprocess.run(
        [sys.executable, "-c", command], cwd=source_root, env=env,
        text=True, capture_output=True, timeout=240,
    )
    if result.returncode:
        raise AssertionError(
            f"probe failed for {source_root} / {suite}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    rows = _load_probe(output_path)
    for row in rows.values():
        assert Path(row["source"]).is_relative_to(source_root), (source_root, row["source"])
        assert Path(row["fixtures"]).is_relative_to(source_root), (source_root, row["fixtures"])
    return rows


def check_actual_old_vs_new_differential():
    with tempfile.TemporaryDirectory(prefix="htf-old-new-parity-") as directory:
        temporary = Path(directory)
        old_root = temporary / "old"
        old_root.mkdir()
        archive = subprocess.run(
            ["git", "archive", OLD_COMMIT], cwd=ROOT, capture_output=True, check=False,
        )
        assert archive.returncode == 0, archive.stderr.decode(errors="replace")
        extracted = subprocess.run(
            ["tar", "-x", "-C", str(old_root)], input=archive.stdout, capture_output=True, check=False,
        )
        assert extracted.returncode == 0, extracted.stderr.decode(errors="replace")

        old_rows = {}
        new_rows = {}
        for suite in ("unified", "duplicate"):
            old_rows.update(_execute_probe(old_root, suite, temporary / f"old-{suite}.jsonl"))
            new_rows.update(_execute_probe(ROOT, suite, temporary / f"new-{suite}.jsonl"))

    assert len(old_rows) == 1152, len(old_rows)
    assert old_rows.keys() == new_rows.keys()
    assert sum(key[0] == "unified" for key in old_rows) == 768
    assert sum(key[0] == "duplicate" for key in old_rows) == 384

    differences = []
    entry_mismatches = []
    for key, old in old_rows.items():
        new = new_rows[key]
        old_entry = old["decision"] == "ENTER NOW"
        new_entry = new["decision"] == "ENTER NOW"
        if old_entry != new_entry:
            entry_mismatches.append((key, old, new))
        old_shape = (old["decision"], old["engine_status"])
        new_shape = (new["decision"], new["engine_status"])
        if old_shape != new_shape:
            differences.append((key, old, new))

    assert not entry_mismatches, [
        (key, old["decision"], old["engine_status"], new["decision"], new["engine_status"])
        for key, old, new in entry_mismatches[:10]
    ]
    for key, old, new in differences:
        states = key[4]
        allowed = (
            old["engine_status"] == "NEEDS_REANALYSIS"
            and old["ilos_needs_reanalysis"] is True
            and new["decision"] == "WAIT"
            and new["engine_status"] == "WATCHING"
            and new["ilos_needs_reanalysis"] is False
            and new["pda_needs_reanalysis"] is False
            and "OPPOSED" not in states
            and any(state in ("NEUTRAL", "MISSING", "UNKNOWN") for state in states)
        )
        assert allowed, (key, old, new)

    counts = {profile: 0 for profile in PROFILES}
    for key, _, _ in differences:
        counts[key[1]] += 1
    assert counts == {"aggregate": 0, "all_htf": 114, "invalidation": 114}, counts
    assert len(differences) == 228, len(differences)
    print("PASS actual f7567db differential: 1152 cases; ENTER NOW differences = 0")
    print("PASS allowed differences = 228 (114 ALL_OF + 114 invalidation), all NEEDS_REANALYSIS -> WATCHING; aggregate = 0")


def main():
    probe = os.environ.get("HTF_DIFF_PROBE")
    if probe == "unified":
        _run_unified_probe()
        return
    if probe == "duplicate":
        _run_duplicate_probe()
        return
    assert probe is None, probe
    check_legacy_primitives_and_consumers()
    check_neutral_wait_restart_and_return()
    check_actual_old_vs_new_differential()
    print("ALL HTF NEUTRAL/MISSING PARITY CHECKS PASSED")


if __name__ == "__main__":
    main()
