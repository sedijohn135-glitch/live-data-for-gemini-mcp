"""Structured watch_v6 registration validation diagnostics (Task 22A).

Production failures being regression-tested (sanitized, deterministic fixtures; zero
production writes, zero real Telegram, zero live broker calls):

- Gemini's first structured registration attempts for XAUUSD model-1 contracts were rejected
  with real field errors (missing trap liquidity-event `side`; missing opposing-FVG `lower`),
  but the corrected retries returned ONLY a masked generic error because a non-ValueError
  exception (e.g. decimal.InvalidOperation from a non-numeric `final_gates.minimum_rr`) escaped
  the tool wrapper and the MCP SDK collapsed it to "Error executing tool watch_v6".

Required coverage:
(a) a missing nested trap `side` reports the exact dotted field path;
(b) a malformed opposing FVG reports the exact dotted field path;
(c) a second validation failure is never hidden behind the generic INVALID_REQUEST;
(d) failed validation creates no Unified row, no correlated legacy record, no outbox item and
    no Telegram acknowledgement (verified);
(e) valid model-1 and valid model-5 fixture contracts remain accepted through the real MCP tool;
(f) existing watch_v6 behavior remains green (asserted by the other suites; the registration
    success path is re-verified here).

Run: python test_watch_v6_validation_errors.py   (records interpreter; CI runs it on 3.13)
"""
import asyncio
import json
import os
import sys
import tempfile

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main                                       # noqa: E402
import test_main as tm                           # noqa: E402  (shared FakeCT harness)
from confirmation import state as cstate         # noqa: E402
from mcp import Client                           # noqa: E402
from zf_v6.contract import export_json_schema, parse_and_validate_contract  # noqa: E402
from zf_v6.db import ZFDatabase                  # noqa: E402
from zf_v6.decimal_utils import SymbolSpec       # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline  # noqa: E402

XAU = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")
GENERIC_MASK = "Error executing tool watch_v6"


def model1_xauusd_short():
    """Sanitized valid model-1 (ICT 2022) XAUUSD SHORT contract, built from the live schema."""
    return {
        "identity": {
            "setup_id": "XAUUSD-20261223-1001-A-SHORT",
            "setup_version": 1,
            "strategy_version": "MULTISNIPER07_v6.0",
            "contract_version": "6.1",
            "symbol": "XAUUSD",
            "side": "SHORT",
            "scenario_priority": 1,
            "created_at": "2026-12-23T04:01:00-05:00",
            "valid_until": "2026-12-23T17:00:00-05:00",
            "scenario_status": "ZERO_FLOAT",
            "original_conviction": "B",
            "failed_original_gates": [],
        },
        "original_levels": {
            "real_zone_low": "2648.00",
            "real_zone_high": "2654.00",
            "projected_entry": "2647.50",
            "structural_sl": "2658.00",
            "tp1": "2638.00",
            "tp2": "2630.00",
            "tp3": "2622.00",
            "invalidation_level": "2656.50",
            "invalidation_timeframes": ["M5", "M15"],
            "invalidation_operator": "ANY_OF",
        },
        "ilos_context": {
            "primary_liquidity_objective": {"level": "2638.00", "side": "SSL"},
            "current_dol": {"level": "2622.00", "side": "SSL"},
            "objective_lock_status": "LOCKED",
            "thesis_direction": "SHORT",
            "d1_bias": "BEARISH",
            "h4_bias": "BEARISH",
            "h1_bias": "BEARISH",
            "relevant_htf_conditions": {"op": "FACT", "key": "htf_available", "equals": True},
            "thesis_invalidation_conditions": {"op": "FACT", "key": "m15_close_above", "equals": "2656.50"},
        },
        "trap_context": {
            "trap_type": "TYPE_1_EQH_BREAKOUT_TRAP",
            "trap_location": {"low": "2654.00", "high": "2656.00"},
            "trap_phase": "ACTIVE",
            "trap_score": None,
            "required_trap_completion": {"op": "FACT", "key": "sweep_complete", "equals": True},
            "required_liquidity_events": [{"side": "BSL", "level": "2656.00", "tf": "M5", "event": "SWEEP"}],
        },
        "collection_requirements": {
            "required_sweep_levels": ["2656.00"],
            "sweep_side": "BSL",
            "sweep_sequence": ["BSL_SWEPT", "DISPLACEMENT", "MSS"],
            "sweep_timeframe": "M5",
            "rejection_definition": {"wick_ratio_min": "3.0"},
            # C08: documented operator-policy form (doji_policy="REJECT" -> numeric doji
            # thresholds are neither required nor used); timeframe == sweep_timeframe.
            "shadow_delta_requirement": {"required": True, "timeframe": "M5",
                                         "min_wick_to_body_ratio": "3.0", "doji_policy": "REJECT"},
            "displacement_definition": {
                "atr_period": 14, "min_atr_multiple": "1.5", "min_body_ratio": "0.5",
                "require_fvg": True, "min_fvg_size": "0.30", "fvg_boundary_mode": "BODY",
            },
            "displacement_timeframe": "M1",
            "displacement_candle_window": [1, 3],
            "structure_shift_definition": {"pivot_k": 2, "swing_mode": "EXPLICIT_LEVEL", "level": "2650.00"},
            "mss_reference_rule": {"pivot_k": 2, "swing_mode": "APPROACH_EXTREME_SWING"},
            "mss_timeframes": ["M1", "M5"],
            "mss_timeframe_operator": "ANY_OF",
        },
        "pda_context": {
            "pda_type": "FVG",
            "pda_low": "2648.00",
            "pda_high": "2654.00",
            "nested_subzone_authorized": False,
            "nested_subzone_reason": "",
            "pda_rank": 1,
            "pda_anchor": {"tf": "M15", "kind": "FVG", "level": "2651.00"},
            "pda_validity_conditions": {"op": "FACT", "key": "pda_valid", "equals": True},
            "breaker_precedence_conditions": {"enabled": True},
            "opposing_fvg_rules": {"enabled": True, "boundary_mode": "BODY"},
            "existing_opposing_fvgs": [{"lower": "2654.50", "upper": "2655.20"}],
            "dynamic_opposing_fvg_detection": True,
            "ifvg_confirmation_rules": {"enabled": True, "tf": "M1"},
        },
        "execution_model": {
            "primary_entry_model": 1,
            "confluence_models": [],
            "model_parameters": {"entry_level": "EDGE"},
            "execution_method": "FVG_ENTRY",
            "entry_anchor_rule": {"anchor": "POST_SWEEP_DISPLACEMENT_FVG"},
            "entry_price_formula": {"mode": "FVG_EDGE_OR_CE"},
            "post_confirmation_action": "WAIT_FOR_FVG_TOUCH",
            "retracement_required": True,
            "retracement_definition": {"target": "FVG_BODY"},
            "dynamic_entry_refinement_allowed": True,
            "authorized_execution_boundaries": {"low": "2646.00", "high": "2654.00"},
            "missed_entry_condition": {"max_chase_price": "2645.00"},
        },
        "final_gates": {
            "allowed_kill_zones": ["NY_AM_KZ"],
            "macro_conditions": {"op": "FACT", "key": "macro_clear", "equals": True},
            "collection_grade_required": ["A", "B"],
            "conviction_required": ["A", "B"],
            "minimum_rr": "2.0",
            "minimum_rr_target": "TP1",
            "maximum_spread": "0.50",
            "re_evaluation_conditions": {"op": "FACT", "key": "reeval", "equals": True},
            "mandatory_gates": {"op": "FACT", "key": "mandatory", "equals": True},
            "forbidden_conditions": {"op": "FACT", "key": "forbidden", "equals": False},
        },
        "conflict_resolutions": {
            "C01_MIN_RR": "DUAL_TP1_2_DOL_3",
            "C02_SINGLE_VS_MULTI_MODEL": "STRICT_SINGLE_PRIMARY_MODEL",
            "C03_MSS_TIMEFRAME_OP": "M1_OR_M5",
            "C04_INVALIDATION_TIMEFRAME_OP": "ANY_OF_LISTED_TFS",
            "C05_DISPLACEMENT_DEFINITION": "CONTRACT_EXPLICIT_PARAMS",
            "C06_MSS_SWING_DEFINITION": "CONTRACT_EXPLICIT_SWING_RULE",
            "C07_FVG_BOUNDARY_BODY_VS_WICK": "BODY_BOUNDARY",
            "C08_SHADOW_DELTA_TIMEFRAME": "CONTRACT_EXPLICIT_SHADOW_DELTA",
            "C09_CONVICTION_B_HTF_ALIGNMENT": "REQUIRE_HTF_ALIGNMENT_FOR_B",
            "C10_TRAP_SCORE_FORMULA": "DEACTIVATE_NUMERIC_TRAP_SCORE_GATE",
            "C11_SL_BEYOND_PDA_VS_SWEEP": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",
            "C12_KILL_ZONE_WINDOWS": "EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",
            "C13_XAUUSD_PIP_SIZE": "BROKER_PIP_POSITION",
            "C14_MODULE_03_VS_05_ORDER": "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",
        },
    }


def model5_xauusd_long():
    """Sanitized valid model-5 (Turtle Soup Deferred + Rejection) XAUUSD LONG contract."""
    c = model1_xauusd_short()
    c["identity"].update({"setup_id": "XAUUSD-20261223-1001-B-LONG", "side": "LONG", "scenario_priority": 2})
    c["original_levels"] = {
        "real_zone_low": "2636.00", "real_zone_high": "2642.00",
        "projected_entry": "2642.50", "structural_sl": "2632.00",
        "tp1": "2652.00", "tp2": "2660.00", "tp3": "2668.00",
        "invalidation_level": "2634.50",
        "invalidation_timeframes": ["M5", "M15"], "invalidation_operator": "ANY_OF",
    }
    c["ilos_context"].update({
        "primary_liquidity_objective": {"level": "2652.00", "side": "BSL"},
        "current_dol": {"level": "2668.00", "side": "BSL"},
        "thesis_direction": "LONG",
    })
    c["trap_context"].update({
        "trap_type": "TYPE_2_EQL_BREAKDOWN_TRAP",
        "trap_location": {"low": "2634.00", "high": "2636.00"},
        "required_liquidity_events": [{"side": "SSL", "level": "2634.00", "tf": "M5", "event": "SWEEP"}],
    })
    c["collection_requirements"].update({
        "required_sweep_levels": ["2634.00"], "sweep_side": "SSL",
        "displacement_definition": {"atr_period": 14, "min_atr_multiple": "1.5", "min_body_ratio": "0.5",
                                    "require_fvg": True, "min_fvg_size": "0.30", "fvg_boundary_mode": "WICK"},
    })
    c["pda_context"].update({
        "pda_low": "2636.00", "pda_high": "2642.00",
        "opposing_fvg_rules": {"enabled": True, "boundary_mode": "WICK"},
        "existing_opposing_fvgs": [{"lower": "2633.20", "upper": "2633.90"}],
    })
    c["execution_model"].update({
        "primary_entry_model": 5,
        "execution_method": "FIRST_VALID_RETRACEMENT",
        "post_confirmation_action": "WAIT_FOR_RETRACEMENT_TOUCH",
        "retracement_required": True,
        "retracement_definition": {"target": "PDA_EDGE"},
        "model_parameters": {},
    })
    c["final_gates"].update({"allowed_kill_zones": ["NY_AM_KZ"]})
    return c


class FakeCT2(tm.FakeCT):
    def symbol_spec(self, name):
        return None  # mirror the real CTrader client when broker precision is not yet fetched


def _fresh_main():
    """Fresh Unified DB + clean confirmation box; returns (client, db, telegram_calls)."""
    main.ct = FakeCT2()
    tmp = tempfile.mkdtemp()
    os.environ["ZF_V6_DB_PATH"] = os.path.join(tmp, "zf.db")
    main._ZF_RUNTIME.clear()
    main._ZF_RUNTIME.update({"db": None, "engine": None, "queue": None, "cache": None,
                             "outbox": None, "post_signal": None, "latency": None, "init_error": None})
    box = cstate.ensure_state(main.state)
    box["records"].clear()
    box["outbox"].clear()
    box.pop("unifiedCorrelationIds", None)
    sent = []
    orig_telegram = main.telegram

    async def _recording_telegram(txt):
        sent.append(txt)
        return True
    main.telegram = _recording_telegram
    return box, sent, orig_telegram


async def _with_client(fn):
    box, sent, orig_telegram = _fresh_main()
    path = "/mcp/test-secret-0123456789"
    import uvicorn
    app = main.build_app("test-secret-0123456789")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8783, log_level="critical"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with Client(f"http://127.0.0.1:8783{path}") as client:
            return await fn(client, box, sent)
    finally:
        server.should_exit = True
        await task
        main.telegram = orig_telegram


async def _call(client, contract):
    return await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(contract)})


def _payload(result):
    """The structured JSON report embedded in the MCP error text (after the SDK prefix)."""
    text = result.content[0].text
    start = text.find("{")
    assert start != -1, text
    return json.loads(text[start:])


# --------------------------------------------------------------------------------------
# (a) missing nested trap side reports the exact dotted field path
# --------------------------------------------------------------------------------------
def check_a_missing_trap_side_exact_path():
    async def scenario(client, box, sent):
        c = model1_xauusd_short()
        del c["trap_context"]["required_liquidity_events"][0]["side"]
        r = await _call(client, c)
        assert r.is_error
        text = r.content[0].text
        assert "trap_context.required_liquidity_events[0].side" in text, text      # exact dotted path
        rep = _payload(r)
        assert rep["code"] == "INVALID_REQUEST" and rep["stage"] == "contract_validation", rep
        assert rep["fields"] == ["trap_context.required_liquidity_events[0].side"], rep
        assert rep["setup_id"] == "XAUUSD-20261223-1001-A-SHORT" and rep["setup_version"] == 1, rep
        assert rep["registered"] is False, rep
    asyncio.run(_with_client(scenario))


# --------------------------------------------------------------------------------------
# (b) malformed opposing FVG reports the exact dotted field path (lower/upper, not low/high)
# --------------------------------------------------------------------------------------
def check_b_malformed_opposing_fvg_exact_path():
    async def scenario(client, box, sent):
        c = model1_xauusd_short()
        c["pda_context"]["existing_opposing_fvgs"][0] = {"low": 2654.50, "high": 2655.20}   # Gemini's shape
        r = await _call(client, c)
        assert r.is_error
        text = r.content[0].text
        assert "pda_context.existing_opposing_fvgs[0].lower" in text, text
        rep = _payload(r)
        assert rep["fields"] == ["pda_context.existing_opposing_fvgs[0].lower"], rep
        # the diagnostic scan names the low/high -> lower/upper correction explicitly
        extras = {p["field"]: p["message"] for p in rep.get("additional_problems", [])}
        assert "pda_context.existing_opposing_fvgs[0].upper" in extras, rep
        assert "'lower'/'upper'" in extras["pda_context.existing_opposing_fvgs[0].upper"], extras
        # a non-object FVG item also reports the exact path
        c2 = model1_xauusd_short()
        c2["pda_context"]["existing_opposing_fvgs"] = ["2654.50-2655.20"]
        r2 = await _call(client, c2)
        rep2 = _payload(r2)
        assert rep2["fields"] == ["pda_context.existing_opposing_fvgs[0]"], rep2
    asyncio.run(_with_client(scenario))


# --------------------------------------------------------------------------------------
# (c) a second validation failure is never hidden behind the generic INVALID_REQUEST
# --------------------------------------------------------------------------------------
def check_c_second_failure_never_masked():
    async def scenario(client, box, sent):
        # The EXACT production masking trigger: a schema-PERMITTED non-numeric minimum_rr string.
        c = model1_xauusd_short()
        c["final_gates"]["minimum_rr"] = "2.0R"
        r = await _call(client, c)
        assert r.is_error
        text = r.content[0].text
        assert text.strip() != GENERIC_MASK, text                       # never the masked generic text
        assert "final_gates.minimum_rr" in text and "2.0R" in text, text
        rep = _payload(r)
        assert rep["code"] == "INVALID_REQUEST" and rep["fields"] == ["final_gates.minimum_rr"], rep
        # Same for the dual-target sub-fields (the other proven decimal.InvalidOperation crash site).
        c2 = model1_xauusd_short()
        c2["final_gates"]["dual_target_rr"] = {"tp1_min_rr": "2:1", "dol_min_rr": "3.0"}
        r2 = await _call(client, c2)
        text2 = r2.content[0].text
        assert text2.strip() != GENERIC_MASK, text2
        assert "final_gates.dual_target_rr" in text2, text2
        # Direct validator level: these raise ValueError with the exact path, NOT InvalidOperation.
        for bad, path in (({"minimum_rr": "2.0R"}, "final_gates.minimum_rr"),
                          ({"minimum_rr": "2:1"}, "final_gates.minimum_rr"),
                          ({"minimum_rr": [2.0]}, "final_gates.minimum_rr")):
            cc = model1_xauusd_short()
            cc["final_gates"].update(bad)
            try:
                parse_and_validate_contract(cc, XAU)
                raise AssertionError("must reject")
            except ValueError as exc:
                assert path in str(exc), str(exc)
    asyncio.run(_with_client(scenario))


# --------------------------------------------------------------------------------------
# (d) failed validation creates no Unified row, no correlated legacy record, no outbox item,
#     no Telegram acknowledgement
# --------------------------------------------------------------------------------------
def check_d_failed_validation_zero_side_effects():
    async def scenario(client, box, sent):
        db, _engine = main._get_zf()
        before_rows = len(db.list_setups())
        bad_payloads = []
        c1 = model1_xauusd_short(); del c1["trap_context"]["required_liquidity_events"][0]["side"]; bad_payloads.append(c1)
        c2 = model1_xauusd_short(); c2["pda_context"]["existing_opposing_fvgs"][0] = {"low": 1, "high": 2}; bad_payloads.append(c2)
        c3 = model1_xauusd_short(); c3["final_gates"]["minimum_rr"] = "2.0R"; bad_payloads.append(c3)
        for c in bad_payloads:
            r = await _call(client, c)
            assert r.is_error and _payload(r)["registered"] is False
            assert "no Unified row" in _payload(r)["registration_note"]
        assert len(db.list_setups()) == before_rows == 0, db.list_setups()      # no Unified row
        assert box["records"] == {}, box["records"]                               # no correlated legacy record
        assert db.list_outbox() == [], db.list_outbox()                           # no outbox item / ack
        assert box["outbox"] == [], box["outbox"]
        assert sent == [], sent                                                   # no Telegram whatsoever
    asyncio.run(_with_client(scenario))


# --------------------------------------------------------------------------------------
# (e) valid model-1 and valid model-5 fixture contracts remain accepted through the MCP tool
# --------------------------------------------------------------------------------------
def check_e_valid_model1_and_model5_accepted():
    async def scenario(client, box, sent):
        r1 = await _call(client, model1_xauusd_short())
        assert not r1.is_error, r1.content[0].text
        assert "Unified v6.1 contract registered — XAUUSD-20261223-1001-A-SHORT v1" in r1.content[0].text
        assert "model #1 ICT 2022" in r1.content[0].text
        assert "SETUP REGISTERED — WATCHING" in r1.content[0].text
        r5 = await _call(client, model5_xauusd_long())
        assert not r5.is_error, r5.content[0].text
        assert "Unified v6.1 contract registered — XAUUSD-20261223-1001-B-LONG v1" in r5.content[0].text
        assert "model #5 Turtle Soup Deferred + Rejection" in r5.content[0].text
        db, _engine = main._get_zf()
        assert sorted((r["setup_id"], r["engine_status"]) for r in db.list_setups()) == \
            [("XAUUSD-20261223-1001-A-SHORT", "WATCHING"), ("XAUUSD-20261223-1001-B-LONG", "WATCHING")]
        reg_items = [i for i in db.list_outbox() if i["outbox_id"].startswith("REG:")]
        assert len(reg_items) == 2, reg_items                                    # exactly one ack each
    asyncio.run(_with_client(scenario))


# --------------------------------------------------------------------------------------
# schema/validator consistency: the machine-facing schema now documents the exact nested
# requirements (the root cause of the first production rejections) and both fixtures parse
# --------------------------------------------------------------------------------------
def check_schema_documents_enforced_nested_shapes():
    s = export_json_schema()
    trap_items = s["properties"]["trap_context"]["properties"]["required_liquidity_events"]["items"]
    assert trap_items["required"] == ["side", "level"], trap_items
    assert trap_items["properties"]["side"]["enum"] == ["BSL", "SSL"]
    fvg_items = s["properties"]["pda_context"]["properties"]["existing_opposing_fvgs"]["items"]
    assert fvg_items["required"] == ["lower", "upper"], fvg_items
    assert "NEVER 'low'/'high'" in s["properties"]["pda_context"]["properties"]["existing_opposing_fvgs"]["description"]
    assert "REJECTED" in s["properties"]["final_gates"]["properties"]["minimum_rr"]["description"]
    disp = s["properties"]["collection_requirements"]["properties"]["displacement_definition"]
    assert disp["properties"]["fvg_boundary_mode"]["enum"] == ["WICK", "BODY"]
    assert "MANDATE 'BODY'" in disp["description"] and "model #1" in disp["description"]
    # both sanitized fixtures are genuinely valid against the real validator
    parse_and_validate_contract(model1_xauusd_short(), XAU)
    parse_and_validate_contract(model5_xauusd_long(), XAU)


# --------------------------------------------------------------------------------------
# reporter units: dotted-path extraction and the diagnostic scan (payload-driven only)
# --------------------------------------------------------------------------------------
def check_reporter_units():
    assert main._extract_dotted_path("trap_context.required_liquidity_events[0].side: missing required field") == \
        "trap_context.required_liquidity_events[0].side"
    assert main._extract_dotted_path("Missing or invalid required section: ilos_context") is None
    assert main._extract_dotted_path("execution_json is not valid JSON: x") == "execution_json"
    c = model1_xauusd_short()
    del c["trap_context"]["required_liquidity_events"][0]["side"]
    c["pda_context"]["existing_opposing_fvgs"][0] = {"low": 1, "high": 2}
    c["final_gates"]["minimum_rr"] = "2.0R"
    fields = [p["field"] for p in main._contract_problem_scan(c)]
    assert "trap_context.required_liquidity_events[0].side" in fields
    assert "pda_context.existing_opposing_fvgs[0].lower" in fields
    assert "pda_context.existing_opposing_fvgs[0].upper" in fields
    assert "final_gates.minimum_rr" in fields
    # the scan reads only the submitted payload: no invention, no mutation
    snapshot = json.dumps(c, sort_keys=True)
    main._contract_problem_scan(c)
    assert json.dumps(c, sort_keys=True) == snapshot


# --------------------------------------------------------------------------------------
# (f) existing watch_v6 behavior remains green (structured registration + legacy flat path)
# --------------------------------------------------------------------------------------
def check_f_existing_watch_v6_behavior_green():
    async def scenario(client, box, sent):
        # legacy flat path still works unchanged (non-executable legacy_v0 tracking)
        r = await client.call_tool("watch_v6", {
            "symbol": "XAUUSD", "a_side": "SHORT", "a_zone_low": 2648.0, "a_zone_high": 2654.0,
            "a_entry": 2647.5, "a_sl": 2658.0, "a_tp1": 2638.0, "a_invalidation": 2656.5, "a_name": "22A"})
        assert not r.is_error, r.content[0].text
        assert "XAUUSD" in r.content[0].text, r.content[0].text
        # mixed flat + execution_json still rejected with its own clear message
        r2 = await client.call_tool("watch_v6", {
            "symbol": "XAUUSD", "execution_json": json.dumps(model1_xauusd_short()),
            "a_side": "SHORT"})
        assert r2.is_error and "Ambiguous watch_v6 call" in r2.content[0].text, r2.content[0].text
    asyncio.run(_with_client(scenario))


if __name__ == "__main__":
    print(f"=== watch_v6 validation-error diagnostics tests — python {sys.version.split()[0]} ===")
    for fn in (
        check_a_missing_trap_side_exact_path,
        check_b_malformed_opposing_fvg_exact_path,
        check_c_second_failure_never_masked,
        check_d_failed_validation_zero_side_effects,
        check_e_valid_model1_and_model5_accepted,
        check_schema_documents_enforced_nested_shapes,
        check_reporter_units,
        check_f_existing_watch_v6_behavior_green,
    ):
        fn()
        print(f"PASS {fn.__name__}")
    print("ALL WATCH_V6 VALIDATION-ERROR TESTS PASSED")
