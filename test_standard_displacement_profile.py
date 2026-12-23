"""Task 22C — standard execution profile (MASTER_V6_STANDARD_DISPLACEMENT_V1) and
complete-contract registration.

Deterministic SYNTHETIC fixtures only. Zero production writes, zero real Telegram, zero live
broker calls, zero order code.

Proves:
(a) a valid real-zone contract registers with sweep / displacement / FVG / MSS still PENDING
    and without any claim that they occurred;
(b) no market-data / ATR call is needed to select the standard profile;
(c) Unified later evaluates displacement from REAL CLOSED LTF candles;
(d) boundary candles just below / above 1.0 ATR and 0.60 body ratio evaluate correctly, and the
    1.0 ATR requirement is RANGE-based (never reinterpreted as body-only);
(e) a missing FVG still blocks confirmation;
(f) Model #1 BODY behaviour is unchanged (and every existing suite stays green);
(g) no ENTER NOW is fabricated during registration.

Run: python test_standard_displacement_profile.py
"""
import asyncio
import copy
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main                                                    # noqa: E402
import test_main as tm                                        # noqa: E402
import test_unified_v6 as tu                                  # noqa: E402
import test_watch_v6_validation_errors as tv                 # noqa: E402
from confirmation import state as cstate                      # noqa: E402
from mcp import Client                                        # noqa: E402
from zf_v6.collection import _check_displacement, _displacement_config_error  # noqa: E402
from zf_v6.contract import export_json_schema, parse_and_validate_contract     # noqa: E402
from zf_v6.db import ZFDatabase                               # noqa: E402
from zf_v6.decimal_utils import SymbolSpec, to_decimal        # noqa: E402
from zf_v6.market_feed import Bar, MIN_MS, Tick               # noqa: E402
from zf_v6.standard_profile import (                         # noqa: E402
    BODY_BOUNDARY_MODEL_IDS,
    STANDARD_ATR_PERIOD,
    STANDARD_DISPLACEMENT_PROFILE_ID,
    STANDARD_MIN_ATR_MULTIPLE,
    STANDARD_MIN_BODY_RATIO,
    standard_displacement_definition,
    standard_displacement_profile_report,
    verified_min_fvg_size,
    verify_supported_feed_ticks,
)
from zf_v6.structure import check_displacement_candle, compute_atr  # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline        # noqa: E402

XAU_SPEC = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")
BTC_SPEC = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")
PAPER_CFG = tu.PAPER_CFG
GENERIC_MASK = "Error executing tool watch_v6"


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------
def model1_xauusd_contract(**over):
    """Valid real-zone XAUUSD model-1 (ICT 2022) SHORT contract carrying the STANDARD profile."""
    c = tv.model1_xauusd_short()
    std = standard_displacement_definition("XAUUSD", primary_entry_model=1)
    c["collection_requirements"]["displacement_definition"] = std
    c["trap_context"]["trap_phase"] = "ENGINEERING"          # nothing has happened yet
    c["trap_context"]["required_trap_completion"] = {
        "op": "ALL_OF",
        "conditions": [
            {"op": "FACT", "key": "required_liquidity_events_swept"},
            {"op": "FACT", "key": "displacement_confirmed"},
            {"op": "FACT", "key": "structure_shift_confirmed"},
        ],
    }
    c["identity"]["scenario_status"] = "NO_TRADE_CONDITIONAL"
    c["identity"]["original_conviction"] = "C"
    c["identity"]["failed_original_gates"] = ["collection_incomplete", "trap_engineering"]
    for k, v in over.items():
        c[k] = v
    return c


def closed_m1(base_ms, minute, o, h, lo, c, *, closed=True, tf="M1"):
    span = {"M1": 1, "M5": 5, "M15": 15}[tf] * MIN_MS
    op = base_ms + minute * MIN_MS
    return Bar(tf=tf, open_ms=op, close_ms=op + span, open=to_decimal(o), high=to_decimal(h),
               low=to_decimal(lo), close=to_decimal(c), volume=Decimal("100"), closed=closed)


def flat_atr_bars(base_ms, n=15, rng="10.00", mid="2650.00"):
    """`n` closed bars, each with range exactly `rng` and close == `mid` -> ATR(n) == rng."""
    r = Decimal(rng) / 2
    m = Decimal(mid)
    out = []
    for i in range(n):
        out.append(closed_m1(base_ms, i, m, m + r, m - r, m))
    return out


def bearish_candle(base_ms, minute, rng, body, mid="2650.00", closed=True):
    """Closed BEARISH candle with exact range `rng` and exact real body `body` (close < open)."""
    r, b, m = Decimal(rng), Decimal(body), Decimal(mid)
    o = m + b / 2
    c = m - b / 2
    pad = (r - b) / 2
    return closed_m1(base_ms, minute, o, o + pad, c - pad, c, closed=closed)


STD_DISP = {
    "atr_period": STANDARD_ATR_PERIOD,
    "min_atr_multiple": STANDARD_MIN_ATR_MULTIPLE,
    "min_body_ratio": STANDARD_MIN_BODY_RATIO,
    "require_fvg": True,
    "min_fvg_size": "0.01",
    "fvg_boundary_mode": "BODY",
}


# --------------------------------------------------------------------------------------
# single source of truth
# --------------------------------------------------------------------------------------
def check_profile_is_single_source_of_truth():
    rep = standard_displacement_profile_report()
    assert rep["profile_id"] == "MASTER_V6_STANDARD_DISPLACEMENT_V1" == STANDARD_DISPLACEMENT_PROFILE_ID
    assert rep["status"] == "EXPLICIT_INITIAL_OPERATIONAL_PROFILE"
    assert "NOT a claim" in rep["provenance"] and "statistical optimality" in rep["provenance"]
    d = rep["displacement_definition"]
    assert d["atr_period"] == 14 == STANDARD_ATR_PERIOD
    assert d["min_atr_multiple"] == "1.0" == STANDARD_MIN_ATR_MULTIPLE
    assert d["min_body_ratio"] == "0.60" == STANDARD_MIN_BODY_RATIO
    assert d["require_fvg"] is True
    assert d["min_fvg_size_rule"] == "ONE_VERIFIED_BROKER_MINIMUM_TICK"
    assert d["min_fvg_size_verified_by_symbol"] == {"XAUUSD": "0.01", "BTCUSD": "0.01"}
    assert d["fvg_boundary_mode"] == "MODEL_SPECIFIC"
    assert rep["market_data_calls_required"] is False
    assert rep["contract_completeness"]["auto_fill"] is False
    # range-based measurement is declared explicitly (never body-only)
    assert rep["force_measurement"]["range_based_not_body_only"] is True
    assert "RANGE >= min_atr_multiple x ATR(atr_period)" in rep["force_measurement"]["rule"]
    for step in ("sweep", "displacement", "fvg", "mss"):
        assert rep["registration_semantics"][step] == "PENDING at registration"

    # the SAME values appear in the canonical schema exported to Gemini
    schema = export_json_schema()
    assert schema["standard_displacement_profile"] == rep
    props = schema["properties"]["collection_requirements"]["properties"]["displacement_definition"]["properties"]
    assert "14" in props["atr_period"]["description"]
    assert "\"1.0\"" in props["min_atr_multiple"]["description"]
    assert "\"0.60\"" in props["min_body_ratio"]["description"]
    assert "ONE_VERIFIED_BROKER_MINIMUM_TICK" in props["min_fvg_size"]["description"]
    assert "model #1" in props["fvg_boundary_mode"]["description"]
    # tool output exposes the profile from the same module
    out = json.loads(asyncio.run(main._run_v6_contract_schema()))
    assert out["standard_displacement_profile"] == rep
    assert out["standard_displacement_profile_id"] == STANDARD_DISPLACEMENT_PROFILE_ID
    assert out["standard_displacement_profile_tick_verification"]["all_verified"] is True
    # model ids are reused from the existing constant, never redefined
    assert tuple(BODY_BOUNDARY_MODEL_IDS) == (1, 6, 7, 8)


def check_min_fvg_size_verified_not_hardcoded_blindly():
    ev = verify_supported_feed_ticks()
    assert ev["all_verified"] is True, ev
    for sym in ("XAUUSD", "BTCUSD"):
        assert ev["by_symbol"][sym]["declared_verified_min_tick"] == "0.01"
        assert ev["by_symbol"][sym]["matches"] is True
        assert verified_min_fvg_size(sym) == "0.01"
    # another symbol NEVER inherits the XAUUSD/BTCUSD constant
    try:
        verified_min_fvg_size("EURUSD")
        raise AssertionError("must fail closed without a verified spec")
    except ValueError as exc:
        assert "never applied blindly" in str(exc)
    eur = SymbolSpec.from_digits("EURUSD", 5)
    assert verified_min_fvg_size("EURUSD", eur) == "0.00001"      # its OWN tick, not 0.01
    jpy = SymbolSpec.from_digits("USDJPY", 3)
    assert verified_min_fvg_size("USDJPY", jpy) == "0.001"
    # a contradicting broker spec for a verified symbol is refused, not silently accepted
    try:
        verified_min_fvg_size("XAUUSD", SymbolSpec.from_digits("XAUUSD", 3, pip_position=1))
        raise AssertionError("must reject tick mismatch")
    except ValueError as exc:
        assert "does not match the verified minimum tick" in str(exc)


def check_standard_definition_model_specific_boundary():
    assert standard_displacement_definition("XAUUSD", primary_entry_model=1) == {
        "atr_period": 14, "min_atr_multiple": "1.0", "min_body_ratio": "0.60",
        "require_fvg": True, "min_fvg_size": "0.01", "fvg_boundary_mode": "BODY",
    }
    # model 1 BODY is mandated; WICK is refused for it
    try:
        standard_displacement_definition("XAUUSD", primary_entry_model=1, fvg_boundary_mode="WICK")
        raise AssertionError("model 1 must refuse WICK")
    except ValueError as exc:
        assert "mandates BODY" in str(exc)
    # a non-BODY model must state its boundary explicitly (C07) - never guessed
    try:
        standard_displacement_definition("XAUUSD", primary_entry_model=5)
        raise AssertionError("non-BODY model must require explicit boundary")
    except ValueError as exc:
        assert "explicitly" in str(exc)
    assert standard_displacement_definition(
        "XAUUSD", primary_entry_model=5, fvg_boundary_mode="WICK")["fvg_boundary_mode"] == "WICK"


# --------------------------------------------------------------------------------------
# (b) no market-data / ATR call is needed to select the standard profile
# --------------------------------------------------------------------------------------
def check_b_no_market_data_or_atr_call_needed():
    """Selecting/exposing the standard profile performs ZERO market-data work."""
    import ast

    import zf_v6.standard_profile as sp
    src = open(sp.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    # imports: only pure internal helpers - no market feed, no broker client, no network
    allowed = {"__future__", "decimal", ".decimal_utils", ".models"}
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            seen.add(("." * node.level) + (node.module or ""))
    assert seen <= allowed, seen - allowed
    # no market-data / network symbol is defined, called or referenced anywhere in the code
    forbidden_names = {"quote", "get_market_data", "get_prices", "ct", "requests", "httpx",
                       "urlopen", "Bar", "EventMarketCache"}
    code_names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    code_names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    code_names |= {n.func.id for n in ast.walk(tree)
                   if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not (code_names & forbidden_names), code_names & forbidden_names
    # no function in the module takes bars/candles/atr input: the profile is a pure declaration
    for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef)]:
        arg_names = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
        assert not (arg_names & {"bars", "candles", "atr", "market_data", "feed"}), fn.name

    async def scenario():
        saved = {}
        for name in ("quote", "prices", "get_market_data"):
            if hasattr(main, name):
                saved[name] = getattr(main, name)

                async def _boom(*a, **k):
                    raise AssertionError("market-data tool must not be called for the standard profile")
                setattr(main, name, _boom)
        try:
            out = json.loads(await main._run_v6_contract_schema())
            assert out["standard_displacement_profile"]["displacement_definition"]["atr_period"] == 14
        finally:
            for name, fn in saved.items():
                setattr(main, name, fn)
    asyncio.run(scenario())

    # the profile is a pure constant function: same answer with no bars / no feed / no spec
    assert standard_displacement_definition("XAUUSD", primary_entry_model=1)["min_atr_multiple"] == "1.0"
    assert standard_displacement_definition("BTCUSD", primary_entry_model=1)["min_body_ratio"] == "0.60"


# --------------------------------------------------------------------------------------
# (a) + (g) registration: PENDING, no claims, no ENTER NOW
# --------------------------------------------------------------------------------------
def check_a_and_g_registration_is_pending_and_truthful():
    contract = model1_xauusd_contract()
    # the contract itself carries the standard profile unchanged
    assert contract["collection_requirements"]["displacement_definition"] == {
        "atr_period": 14, "min_atr_multiple": "1.0", "min_body_ratio": "0.60",
        "require_fvg": True, "min_fvg_size": "0.01", "fvg_boundary_mode": "BODY",
    }
    parse_and_validate_contract(contract, XAU_SPEC)     # valid, real-zone contract

    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    created = int(datetime.fromisoformat(contract["identity"]["created_at"]).timestamp() * 1000)
    pipe.register_contract(contract, XAU_SPEC, created)

    row = db.get_setup("XAUUSD-20261223-1001-A-SHORT", 1)
    assert row["engine_status"] == "WATCHING"
    assert row["setup_valid"] == 0 and row["confirmation_complete"] == 0 and row["execution_valid"] == 0
    assert row["zero_float_status"] == "PENDING"
    st = json.loads(row["state_json"])
    assert st["gate_matrix"] == {} and st["blocking_reasons"] == []
    assert st["technical_confirmation_ts_ms"] is None and st["first_eligible_event_ts_ms"] is None
    assert st["alert_dispatch_ts_ms"] is None and st["alerted_dedup_key"] is None
    assert st["confirmed_at_ms"] is None if "confirmed_at_ms" in st else True
    assert row["contract_json"]                     # persisted contract is complete & explicit
    stored = json.loads(row["contract_json"])
    assert stored["collection_requirements"]["displacement_definition"]["atr_period"] == 14
    assert stored["trap_context"]["trap_phase"] == "ENGINEERING"      # no sweep claim stored
    # (g) no ENTER NOW / no entry authorization of any kind at registration
    assert db.list_outbox() == []
    assert [e["event_type"] for e in db.list_events("XAUUSD-20261223-1001-A-SHORT", 1)] == ["SETUP_REGISTERED"]
    db.close()

    # ... and through the REAL MCP watch_v6 tool, with real-zone XAUUSD payload
    async def scenario(client, box, sent):
        c = model1_xauusd_contract()
        r = await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(c)})
        assert not r.is_error, r.content[0].text
        text = r.content[0].text
        assert "SETUP REGISTERED — WATCHING" in text
        assert "ENTER NOW" not in text and "CONFIRMED" not in text.upper().replace("CONFIRMATION", "")
        d, _engine = main._get_zf()
        row = d.get_setup("XAUUSD-20261223-1001-A-SHORT", 1)
        assert row["engine_status"] == "WATCHING" and row["setup_valid"] == 0
        assert row["confirmation_complete"] == 0 and row["execution_valid"] == 0
        items = d.list_outbox()
        assert [i["outbox_id"] for i in items] == ["REG:XAUUSD-20261223-1001-A-SHORT:v1"]
        ack = items[0]["telegram_text"]
        assert "SETUP REGISTERED — WATCHING" in ack and "No entry is authorized yet" in ack
        assert "ENTER NOW" not in ack
        assert items[0]["confirmation_ts_ms"] == 0 and items[0]["first_eligible_event_ts_ms"] == 0
    asyncio.run(_with_client(scenario))

    # evaluating a registered contract with no qualifying closed candles: still PENDING, never
    # claimed as occurred, and still no ENTER NOW
    c = model1_xauusd_contract()
    base = int(datetime.fromisoformat(c["identity"]["created_at"]).timestamp() * 1000)
    bars = {"M1": flat_atr_bars(base, n=15, rng="2.00", mid="2651.00"),
            "M5": [], "M15": [], "H1": [], "H4": [], "D1": []}
    db2 = ZFDatabase(":memory:")
    p2 = UnifiedV6Pipeline(db2, PAPER_CFG)
    p2.register_contract(c, XAU_SPEC, base)
    tick = Tick.from_raw("XAUUSD", "2651.00", "2651.10", base + 20 * MIN_MS, base + 20 * MIN_MS, 1)
    out = p2.evaluate("XAUUSD-20261223-1001-A-SHORT", 1, tick=tick, raw_bars_by_tf=bars,
                      connected=True, now_ms=base + 20 * MIN_MS, news_events=[],
                      spread_baseline=1.0, persist=True)
    gm = out.gate_matrix
    assert gm["U11_COLLECTION_SWEEP"]["status"] == "PENDING", gm["U11_COLLECTION_SWEEP"]
    assert gm["U13_COLLECTION_DISPLACEMENT_FVG"]["status"] == "PENDING", gm["U13_COLLECTION_DISPLACEMENT_FVG"]
    assert gm["U14_COLLECTION_MSS"]["status"] == "PENDING", gm["U14_COLLECTION_MSS"]
    assert gm["U15_COLLECTION_GRADE"]["status"] in ("PENDING", "FAIL")
    assert out.setup_valid is False and out.confirmation_complete is False and out.execution_valid is False
    assert out.final_decision != "ENTER NOW"
    assert out.should_enqueue_outbox is False and out.should_emit_live is False
    assert out.technical_confirmation_ts_ms is None and out.first_eligible_event_ts_ms is None
    assert not [i for i in db2.list_outbox() if not i["outbox_id"].startswith(("REG:", "NOTIF:"))]
    db2.close()


# --------------------------------------------------------------------------------------
# (c) + (d) real closed candles drive displacement; exact boundary behaviour
# --------------------------------------------------------------------------------------
def check_c_displacement_evaluated_from_real_closed_ltf_candles():
    base = tu.T0
    bars = flat_atr_bars(base, n=15, rng="10.00")           # ATR(14) == 10.00 exactly
    idx = len(bars)
    cand = bearish_candle(base, idx, rng="12.00", body="9.00", mid="2650.00")
    bars.append(cand)
    assert compute_atr(bars, idx, 14) == Decimal("10.00")   # ATR from the closed bars only
    ev = check_displacement_candle(bars, idx, "BEARISH", STD_DISP)
    assert ev is not None
    assert ev["candle_id"] == cand.bar_id and ev["tf"] == "M1"
    assert ev["atr_period"] == 14 and ev["atr_value"] == "10.00"
    assert Decimal(ev["range_over_atr"]) == Decimal("1.20")   # range 12.00 / ATR 10.00
    assert Decimal(ev["body_ratio"]) == Decimal("0.75")      # body 9.00 / range 12.00
    assert ev["direction"] == "BEARISH" and ev["close_ms"] == cand.close_ms
    # 1.0 ATR is RANGE-based: the real body (9.00) is BELOW 1.0 x ATR(10.00) and it still passes
    assert cand.body < Decimal("10.00") and ev is not None

    # a FORMING (not closed) candle is never used as displacement evidence
    bars2 = flat_atr_bars(base, n=15, rng="10.00")
    bars2.append(bearish_candle(base, 15, rng="20.00", body="18.00", closed=False))
    res = _check_displacement(bars2, "SHORT", base + 14 * MIN_MS, STD_DISP, (1, 3), set(),
                              primary_model_id=1)
    assert res["confirmed"] is False and res["status"] == "PENDING"
    assert res["evidence"] is None and res["displacement_ts_ms"] is None

    # sweep -> displacement on real CLOSED candles, full collection gate evidence
    c = model1_xauusd_contract()
    c["collection_requirements"]["sweep_timeframe"] = "M1"
    c["collection_requirements"]["displacement_timeframe"] = "M1"
    c["collection_requirements"]["displacement_candle_window"] = [1, 3]
    created = int(datetime.fromisoformat(c["identity"]["created_at"]).timestamp() * 1000)
    m1 = flat_atr_bars(created, n=15, rng="10.00", mid="2651.00")
    # sweep bar: wick above required BSL 2656.00, closes back below it, big rejection wick
    m1.append(closed_m1(created, 15, "2651.00", "2660.00", "2650.90", "2651.00"))
    # displacement candle: range 12.00 = 1.2x ATR(14)=10.00, body 9.00 -> 0.75 >= 0.60
    m1.append(closed_m1(created, 16, "2653.00", "2653.10", "2641.10", "2644.00"))
    # follow-through leaves a BEARISH BODY FVG: bar15 body low 2651.00 > bar17 body high 2644.00
    m1.append(closed_m1(created, 17, "2644.00", "2644.10", "2640.00", "2641.00"))
    res2 = _check_displacement(m1, "SHORT", m1[15].close_ms, STD_DISP, (1, 3), set(),
                               primary_model_id=1)
    assert res2["confirmed"] is True and res2["status"] == "PASS", res2
    # the reported evidence is derived from the REAL closed bars, not from a constant:
    real_atr = compute_atr(m1, 16, 14)
    assert Decimal(res2["evidence"]["atr_value"]) == real_atr
    assert Decimal(res2["evidence"]["range_over_atr"]) == (m1[16].range / real_atr).quantize(Decimal("0.01"))
    assert Decimal(res2["evidence"]["range_over_atr"]) >= Decimal("1.0")   # >= 1.0 x ATR(14)
    assert Decimal(res2["evidence"]["body_ratio"]) == (m1[16].body / m1[16].range).quantize(Decimal("0.01"))
    assert Decimal(res2["evidence"]["body_ratio"]) == Decimal("0.75") >= Decimal("0.60")
    assert res2["fvg_created"] is not None and res2["fvg_created"]["side"] == "BEAR"
    assert res2["fvg_created"]["boundary_mode"] == "BODY"      # model 1 -> BODY boundaries
    assert res2["effective_fvg_boundary_mode"] == "BODY"
    assert res2["displacement_ts_ms"] == m1[16].close_ms      # measured from a closed candle

    # ... and through the REAL engine: Unified itself performs the closed-candle measurement.
    c = model1_xauusd_contract()
    c["collection_requirements"]["sweep_timeframe"] = "M1"
    c["collection_requirements"]["shadow_delta_requirement"]["timeframe"] = "M1"
    c["collection_requirements"]["displacement_timeframe"] = "M1"
    created = int(datetime.fromisoformat(c["identity"]["created_at"]).timestamp() * 1000)
    e_m1 = flat_atr_bars(created, n=15, rng="10.00", mid="2651.00")
    # sweep: nonzero body 1.00, upper wick 7.00 (>= 3x body), high 2660 > BSL 2656.00, close back below
    e_m1.append(closed_m1(created, 15, "2652.00", "2660.00", "2651.90", "2653.00"))
    e_m1.append(closed_m1(created, 16, "2653.00", "2653.10", "2641.10", "2644.00"))
    e_m1.append(closed_m1(created, 17, "2644.00", "2644.10", "2640.00", "2641.00"))
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(c, XAU_SPEC, created)
    now = created + 20 * MIN_MS
    tick = Tick.from_raw("XAUUSD", "2641.00", "2641.10", now, now, 1)
    out = pipe.evaluate("XAUUSD-20261223-1001-A-SHORT", 1, tick=tick,
                        raw_bars_by_tf={"M1": e_m1, "M5": [], "M15": [], "H1": [], "H4": [], "D1": []},
                        connected=True, now_ms=now, news_events=[], spread_baseline=1.0, persist=True)
    gm = out.gate_matrix
    assert gm["U11_COLLECTION_SWEEP"]["status"] == "PASS", gm["U11_COLLECTION_SWEEP"]
    assert gm["U13_COLLECTION_DISPLACEMENT_FVG"]["status"] == "PASS", gm["U13_COLLECTION_DISPLACEMENT_FVG"]
    # the engine measured it from the real closed candle id + a real BODY FVG
    assert e_m1[16].bar_id in gm["U13_COLLECTION_DISPLACEMENT_FVG"]["detail"]
    assert "BEAR" in gm["U13_COLLECTION_DISPLACEMENT_FVG"]["detail"]
    assert "(mode=BODY)" in gm["U13_COLLECTION_DISPLACEMENT_FVG"]["detail"]
    # MSS has NOT occurred -> still PENDING, grade C (2/3) -> never authorized, never ENTER NOW
    assert gm["U14_COLLECTION_MSS"]["status"] == "PENDING", gm["U14_COLLECTION_MSS"]
    assert out.evidence["collection"]["grade"] == "C" and out.evidence["collection"]["steps_met"] == 2
    assert out.evidence["collection"]["authorized"] is False
    assert out.setup_valid is False and out.confirmation_complete is False and out.execution_valid is False
    assert out.final_decision != "ENTER NOW" and out.should_emit_live is False
    db.close()


def check_d_exact_atr_and_body_ratio_boundaries():
    base = tu.T0
    atr = Decimal("10.00")
    cases = [
        # (range, body, expected, note)
        ("9.99", "9.00", False, "range just BELOW 1.0 x ATR must not qualify"),
        ("10.00", "9.00", True, "range exactly 1.0 x ATR qualifies"),
        ("10.01", "9.00", True, "range just ABOVE 1.0 x ATR qualifies"),
        ("12.00", "7.19", False, "body ratio just BELOW 0.60 must not qualify"),
        ("12.00", "7.20", True, "body ratio exactly 0.60 qualifies"),
        ("12.00", "7.21", True, "body ratio just ABOVE 0.60 qualifies"),
    ]
    for rng, body, expected, note in cases:
        bars = flat_atr_bars(base, n=15, rng=str(atr))
        idx = len(bars)
        bars.append(bearish_candle(base, idx, rng=rng, body=body))
        got = check_displacement_candle(bars, idx, "BEARISH", STD_DISP) is not None
        assert got is expected, f"{note}: range={rng} body={body} -> {got}"
    # 1.0 ATR is NOT reinterpreted as body-only: a candle whose BODY alone is below 1.0 x ATR
    # still qualifies when its RANGE reaches 1.0 x ATR and body/range >= 0.60.
    bars = flat_atr_bars(base, n=15, rng=str(atr))
    bars.append(bearish_candle(base, 15, rng="10.00", body="6.00"))   # body 6.00 < ATR 10.00
    assert bars[15].body < atr
    ev = check_displacement_candle(bars, 15, "BEARISH", STD_DISP)
    assert ev is not None and ev["body_ratio"] == "0.60" and ev["range_over_atr"] == "1.00"
    # wrong direction never counts as bearish displacement
    bars2 = flat_atr_bars(base, n=15, rng=str(atr))
    b = bearish_candle(base, 15, rng="12.00", body="9.00")
    bull = closed_m1(base, 15, b.close, b.high, b.low, b.open)          # mirrored -> bullish
    bars2.append(bull)
    assert check_displacement_candle(bars2, 15, "BEARISH", STD_DISP) is None
    assert check_displacement_candle(bars2, 15, "BULLISH", STD_DISP) is not None


# --------------------------------------------------------------------------------------
# (e) missing FVG still blocks confirmation
# --------------------------------------------------------------------------------------
def check_e_missing_fvg_still_blocks():
    base = tu.T0
    # displacement candle qualifies on range + body, but NO FVG is left
    bars = flat_atr_bars(base, n=15, rng="10.00")
    bars.append(closed_m1(base, 15, "2651.00", "2660.00", "2650.90", "2651.00"))   # sweep
    bars.append(closed_m1(base, 16, "2653.00", "2653.10", "2641.10", "2644.00"))   # strong disp
    bars.append(closed_m1(base, 17, "2644.00", "2655.00", "2643.90", "2654.90"))   # NO gap left
    res = _check_displacement(bars, "SHORT", bars[15].close_ms, STD_DISP, (1, 3), set(),
                              primary_model_id=1)
    assert res["confirmed"] is False and res["status"] == "PENDING"
    assert res["fvg_created"] is None and "leaving FVG" in res["detail"]

    # ... and through the full pipeline: no FVG -> no confirmation, no ENTER NOW
    c = model1_xauusd_contract()
    created = int(datetime.fromisoformat(c["identity"]["created_at"]).timestamp() * 1000)
    m1 = flat_atr_bars(created, n=15, rng="10.00", mid="2651.00")
    m1.append(closed_m1(created, 15, "2651.00", "2660.00", "2650.90", "2651.00"))
    m1.append(closed_m1(created, 16, "2653.00", "2653.10", "2641.10", "2644.00"))
    m1.append(closed_m1(created, 17, "2644.00", "2655.00", "2643.90", "2654.90"))
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(c, XAU_SPEC, created)
    now = created + 20 * MIN_MS
    tick = Tick.from_raw("XAUUSD", "2651.00", "2651.10", now, now, 1)
    out = pipe.evaluate("XAUUSD-20261223-1001-A-SHORT", 1, tick=tick,
                        raw_bars_by_tf={"M1": m1, "M5": [], "M15": [], "H1": [], "H4": [], "D1": []},
                        connected=True, now_ms=now, news_events=[], spread_baseline=1.0, persist=True)
    assert out.gate_matrix["U13_COLLECTION_DISPLACEMENT_FVG"]["status"] != "PASS"
    assert out.confirmation_complete is False and out.execution_valid is False
    assert out.final_decision != "ENTER NOW" and out.should_emit_live is False
    db.close()

    # require_fvg is part of the standard profile: a contract cannot silently drop it
    assert STD_DISP["require_fvg"] is True
    bad = dict(STD_DISP)
    del bad["require_fvg"]
    err = _displacement_config_error(bad)
    assert err is not None and "require_fvg" in err


# --------------------------------------------------------------------------------------
# (f) Model 1 BODY behaviour unchanged + no hidden fallback for the standard profile
# --------------------------------------------------------------------------------------
def check_f_model1_body_behaviour_unchanged():
    base = tu.T0
    bars = flat_atr_bars(base, n=15, rng="10.00")
    bars.append(closed_m1(base, 15, "2651.00", "2660.00", "2650.90", "2651.00"))
    bars.append(closed_m1(base, 16, "2653.00", "2653.10", "2641.10", "2644.00"))
    bars.append(closed_m1(base, 17, "2644.00", "2644.10", "2640.00", "2641.00"))

    # model 1 + standard profile -> BODY boundaries actually used
    res = _check_displacement(bars, "SHORT", bars[15].close_ms, STD_DISP, (1, 3), set(),
                              primary_model_id=1)
    assert res["effective_fvg_boundary_mode"] == "BODY"
    assert res["contract_wick_override_blocked"] is False

    # model 1 declaring WICK is blocked and forced to BODY (unchanged User Decision 2)
    wick_cfg = dict(STD_DISP)
    wick_cfg["fvg_boundary_mode"] = "WICK"
    res_w = _check_displacement(bars, "SHORT", bars[15].close_ms, wick_cfg, (1, 3), set(),
                                primary_model_id=1)
    assert res_w["contract_wick_override_blocked"] is True
    assert res_w["effective_fvg_boundary_mode"] == "BODY"
    assert "WICK override blocked" in res_w["detail"]

    # a MISSING boundary mode with require_fvg: for a BODY-mandated model the mandate itself
    # supplies BODY (existing behaviour, unchanged); for any other model it BLOCKS (C07).
    no_mode = dict(STD_DISP)
    del no_mode["fvg_boundary_mode"]
    res_n1 = _check_displacement(bars, "SHORT", bars[15].close_ms, no_mode, (1, 3), set(),
                                 primary_model_id=1)
    assert res_n1["effective_fvg_boundary_mode"] == "BODY"      # model #1 mandate supplies it
    assert res_n1["contract_fvg_boundary_mode"] is None
    res_n5 = _check_displacement(bars, "SHORT", bars[15].close_ms, no_mode, (1, 3), set(),
                                 primary_model_id=5)
    assert res_n5["status"] == "CONFLICT_UNRESOLVED" and res_n5["confirmed"] is False
    assert "C07_FVG_BOUNDARY_BODY_VS_WICK" in res_n5["detail"]

    # NO HIDDEN FALLBACK: the server never injects the standard profile into a contract
    assert _displacement_config_error({}) is not None
    err = _displacement_config_error({"atr_period": 14})
    assert err is not None and "min_atr_multiple" in err and "min_fvg_size" in err
    c = model1_xauusd_contract()
    del c["collection_requirements"]["displacement_definition"]
    try:
        parse_and_validate_contract(c, XAU_SPEC)
        raise AssertionError("displacement_definition must stay required")
    except ValueError as exc:
        assert "collection_requirements.displacement_definition" in str(exc)
    # ... and an existing explicitly-supplied (non-profile) configuration is still accepted
    legacy = model1_xauusd_contract()
    legacy["collection_requirements"]["displacement_definition"] = {
        "atr_period": 5, "min_atr_multiple": "1.5", "min_body_ratio": "0.60",
        "require_fvg": True, "min_fvg_size": "10.00", "fvg_boundary_mode": "BODY",
    }
    parse_and_validate_contract(legacy, XAU_SPEC)                    # unchanged behaviour
    assert _displacement_config_error(
        legacy["collection_requirements"]["displacement_definition"]) is None


def check_model1_requirements_unchanged():
    """Task 22C requirement 4: every Model #1 registration requirement is still enforced."""
    c = model1_xauusd_contract()
    assert c["execution_model"]["primary_entry_model"] == 1
    assert c["execution_model"]["execution_method"] == "FVG_ENTRY"
    assert c["execution_model"]["post_confirmation_action"] == "WAIT_FOR_FVG_TOUCH"
    assert c["collection_requirements"]["displacement_definition"]["fvg_boundary_mode"] == "BODY"
    assert c["pda_context"]["opposing_fvg_rules"]["boundary_mode"] == "BODY"
    assert c["trap_context"]["required_liquidity_events"][0]["side"] == "BSL"
    assert c["trap_context"]["required_liquidity_events"][0]["level"] == "2656.00"
    assert c["pda_context"]["existing_opposing_fvgs"][0]["lower"] == "2654.50"
    assert c["final_gates"]["minimum_rr"] == "2.0"
    assert c["conflict_resolutions"]["C07_FVG_BOUNDARY_BODY_VS_WICK"] == "BODY_BOUNDARY"
    parse_and_validate_contract(c, XAU_SPEC)

    # each of those requirements is STILL enforced (no gate removed or weakened)
    mutations = [
        (lambda x: x["trap_context"]["required_liquidity_events"][0].pop("side"),
         "trap_context.required_liquidity_events[0].side"),
        (lambda x: x["trap_context"]["required_liquidity_events"][0].pop("level"),
         "trap_context.required_liquidity_events[0].level"),
        (lambda x: x["pda_context"]["existing_opposing_fvgs"][0].pop("lower"),
         "pda_context.existing_opposing_fvgs[0].lower"),
        (lambda x: x["final_gates"].update({"minimum_rr": "2.0R"}), "final_gates.minimum_rr"),
        (lambda x: x["execution_model"].update({"post_confirmation_action": "NOT_AN_ACTION"}),
         "execution_model.post_confirmation_action"),
        (lambda x: x["execution_model"].update({"primary_entry_model": 99}),
         "execution_model.primary_entry_model"),
    ]
    for mutate, path in mutations:
        bad = copy.deepcopy(c)
        mutate(bad)
        try:
            parse_and_validate_contract(bad, XAU_SPEC)
            raise AssertionError(f"must still reject: {path}")
        except ValueError as exc:
            assert path in str(exc), f"{path} -> {exc}"

    # C07 boundary enforcement is unchanged and lives at EVALUATION (not registration):
    # an unresolvable boundary still blocks a non-BODY model, while model #1's BODY mandate
    # stays authoritative. Neither behaviour was altered by introducing the standard profile.
    bogus = copy.deepcopy(c)
    bogus["collection_requirements"]["displacement_definition"]["fvg_boundary_mode"] = "BOGUS"
    parse_and_validate_contract(bogus, XAU_SPEC)         # accepted at registration (unchanged)
    assert _displacement_config_error(
        bogus["collection_requirements"]["displacement_definition"]) is None
    base = tu.T0
    bars = flat_atr_bars(base, n=15, rng="10.00")
    bars.append(closed_m1(base, 15, "2651.00", "2660.00", "2650.90", "2651.00"))
    bars.append(closed_m1(base, 16, "2653.00", "2653.10", "2641.10", "2644.00"))
    bars.append(closed_m1(base, 17, "2644.00", "2644.10", "2640.00", "2641.00"))
    bogus_def = bogus["collection_requirements"]["displacement_definition"]
    m1_res = _check_displacement(bars, "SHORT", bars[15].close_ms, bogus_def, (1, 3), set(),
                                 primary_model_id=1)
    assert m1_res["effective_fvg_boundary_mode"] == "BODY"     # model #1 mandate authoritative
    m5_res = _check_displacement(bars, "SHORT", bars[15].close_ms, bogus_def, (1, 3), set(),
                                 primary_model_id=5)
    assert m5_res["status"] == "CONFLICT_UNRESOLVED"          # non-BODY model still blocked
    assert "C07_FVG_BOUNDARY_BODY_VS_WICK" in m5_res["detail"]
    # Model 1 is still registered as an IMPLEMENTED model, never silently mapped to model 5
    from zf_v6.models import list_model_registry
    m1 = [m for m in list_model_registry() if m["model_id"] == 1][0]
    assert m1["name"] == "ICT 2022" and m1["support_status"] == "IMPLEMENTED"
    assert m1["default_method"] == "FVG_ENTRY"
    assert "BODY" in m1["confirmation_trigger"]


# --------------------------------------------------------------------------------------
# MCP harness (real tool path, sanitized fixtures, zero production writes)
# --------------------------------------------------------------------------------------
async def _with_client(fn):
    main.ct = tm.FakeCT() if hasattr(tm, "FakeCT") else main.ct

    class FakeCT2(tm.FakeCT):
        def symbol_spec(self, name):
            return None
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
    path = "/mcp/test-secret-0123456789"
    import uvicorn
    app = main.build_app("test-secret-0123456789")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8787, log_level="critical"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with Client(f"http://127.0.0.1:8787{path}") as client:
            return await fn(client, box, sent)
    finally:
        server.should_exit = True
        await task
        main.telegram = orig_telegram


if __name__ == "__main__":
    print(f"=== standard displacement profile tests — python {sys.version.split()[0]} ===")
    for fn in (
        check_profile_is_single_source_of_truth,
        check_min_fvg_size_verified_not_hardcoded_blindly,
        check_standard_definition_model_specific_boundary,
        check_b_no_market_data_or_atr_call_needed,
        check_a_and_g_registration_is_pending_and_truthful,
        check_c_displacement_evaluated_from_real_closed_ltf_candles,
        check_d_exact_atr_and_body_ratio_boundaries,
        check_e_missing_fvg_still_blocks,
        check_f_model1_body_behaviour_unchanged,
        check_model1_requirements_unchanged,
    ):
        fn()
        print(f"PASS {fn.__name__}")
    print("ALL STANDARD DISPLACEMENT PROFILE TESTS PASSED")
