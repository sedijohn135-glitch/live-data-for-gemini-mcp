"""/lir tests: the owner mode switch, the removed checks, the /lir ticket and the zone
models A and B — BUY + SELL, gold + BTC, once-per-zone, dispatch point-3 recheck.

Zone geometry used below (LONG): zone 2400.00–2404.00, SL 2396.00, TP1 2412.00,
invalidation 2397.00. SELL mirrors everything (old.flip semantics).
All timestamps are minute-aligned so model A's "closed M1 candle before E's minute" is exact.
"""
import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

import old
import zf_v6.outbox as outbox_module
from zf_v6 import lir, mode_store, zone_models
from zf_v6.db import ZFDatabase
from zf_v6.market_feed import Bar, Tick

MIN = 60_000
MINUTE = 1_700_000_400_000  # divisible by 60000
T0 = MINUTE + 1000


# --------------------------------------------------------------------------- helpers
@pytest.fixture(autouse=True)
def _mode_reset(tmp_path):
    mode_store.configure(tmp_path / "mode_data")
    mode_store.set_mode("vjeter", T0)
    yield
    mode_store.configure(None)


def _db(tmp_path):
    db = ZFDatabase(tmp_path / "lir.db")
    db.migrate()
    return db


def _contract(*, setup_id="XAU-LIR-LONG", side="LONG", zone_low="2400.00", zone_high="2404.00",
              sl="2396.00", tp1="2412.00", tp2="2418.00", tp3=None, invalidation="2397.00",
              symbol="XAUUSD", digits=2, max_spread="0.50", model=4, model_name="Turtle Soup",
              created_ms=T0 - 3600 * 1000, valid_until_ms=T0 + 3600 * 1000):
    ident = {
        "setup_id": setup_id, "setup_version": 1, "strategy_version": "MULTISNIPER07_v6.0",
        "contract_version": "6.1", "symbol": symbol, "side": side, "scenario_priority": 1,
        "created_at_ms": created_ms, "valid_until_ms": valid_until_ms,
        "scenario_status": "NO_TRADE_CONDITIONAL", "original_conviction": "C",
        "failed_original_gates": [], "display_label": f"{symbol} {side} LIR TEST",
    }
    levels = {
        "real_zone_low": zone_low, "real_zone_high": zone_high,
        "projected_entry": str((Decimal(zone_low) + Decimal(zone_high)) / 2),
        "structural_sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "invalidation_level": invalidation, "invalidation_timeframes": ["M5"],
        "invalidation_operator": "ANY_OF", "sl_override_reason": "lir test",
    }
    return {
        "identity": ident,
        "original_levels": levels,
        "execution_model": {
            "primary_entry_model": model, "primary_entry_model_name": model_name,
            "model_parameters": {}, "execution_method": "MARKET_ON_CONFIRMED_CLOSE",
            "entry_anchor_rule": {"anchor": "POST_CONFIRMATION"},
            "entry_price_formula": {"quote": "BID"}, "post_confirmation_action": "EXECUTE_IMMEDIATELY_ON_QUOTE",
            "retracement_required": False, "retracement_definition": None,
            "dynamic_entry_refinement_allowed": False,
            "authorized_execution_boundaries": {"low": zone_low, "high": zone_high},
            "missed_entry_condition": {"max_chase_price": sl, "boundary_exit_is_missed": False},
        },
        "final_gates": {
            "allowed_kill_zones": ["NY_AM_KZ"], "macro_conditions": {"op": "FACT", "key": "zone_touched"},
            "collection_grade_required": ["A", "B"], "conviction_required": ["B", "C"],
            "minimum_rr": "2.0", "minimum_rr_target": "TP1",
            "dual_target_rr": {"tp1_min_rr": "2.0", "dol_min_rr": "3.0"},
            "maximum_spread": max_spread,
            "re_evaluation_conditions": {"op": "FACT", "key": "zone_touched"},
            "mandatory_gates": {"op": "FACT", "key": "zone_touched"},
            "forbidden_conditions": {"op": "FACT", "key": "never_triggered"},
        },
        "symbol_spec": {"digits": digits},
    }


def _insert_setup(db, contract, *, engine_status="WATCHING", state=None, now_ms=T0):
    ident = contract["identity"]
    db.upsert_setup({
        "setup_id": ident["setup_id"], "setup_version": ident["setup_version"],
        "strategy_version": ident["strategy_version"], "contract_version": "6.1",
        "symbol": ident["symbol"], "side": ident["side"],
        "scenario_priority": ident["scenario_priority"], "scenario_status": ident["scenario_status"],
        "engine_status": engine_status,
        "setup_valid": 1, "confirmation_complete": 0, "execution_valid": 0,
        "zero_float_status": "WATCHING", "permanent_invalidation": 0,
        "invalidation_reason": None, "invalidation_ts_ms": None,
        "needs_reanalysis_reason": None, "objective_status": "LOCKED",
        "created_at_ms": ident["created_at_ms"], "valid_until_ms": ident.get("valid_until_ms"),
        "last_tick_ms": None, "last_tick_seq": None,
        "last_closed_bar_ms_json": "{}",
        "contract_json": json.dumps(contract), "state_json": json.dumps(state or {}),
        "updated_at_ms": now_ms,
    })


def _live_cfg(**extra):
    return SimpleNamespace(mode="live", live_enter_now_enabled=True,
                           operating_mode="UNIFIED_LIVE", agent_policy="consolidated",
                           max_tick_age_ms=30_000, **extra)


def _bar(tf, open_ms, o, h, low, c):
    span = MIN if tf == "M1" else 5 * MIN
    return Bar(tf=tf, open_ms=open_ms, close_ms=open_ms + span, open=Decimal(str(o)),
               high=Decimal(str(h)), low=Decimal(str(low)), close=Decimal(str(c)), volume=Decimal("1"))


def _atr_bars(base_high, base_low, *, n=31):
    """31 flat closed M1 bars, 2..32 minutes before MINUTE (ATR=high-low)."""
    return [_bar("M1", MINUTE - i * MIN, (base_high + base_low) / 2, base_high, base_low, (base_high + base_low) / 2)
            for i in range(2, 2 + n)]


def _tick(bid, ask, ts):
    return Tick(symbol="XAUUSD", bid=Decimal(str(bid)), ask=Decimal(str(ask)),
                timestamp_ms=ts, received_ms=ts)


def _outbox_texts(db):
    return [dict(r) for r in db.conn.execute("SELECT * FROM zf_outbox ORDER BY created_at_ms").fetchall()]


# --------------------------------------------------------------------------- mode switch
def test_mode_defaults_to_vjeter_and_persists_owner_choice(tmp_path):
    assert mode_store.current_mode() == "vjeter" and mode_store.lir_active() is False
    info = mode_store.set_mode("lir", 1234, updated_at="26.12.2026 10:00 Tiranë")
    assert info["mode"] == "lir" and mode_store.lir_active() is True
    # a fresh reader (new process semantics) sees the same persisted choice
    payload = json.loads((tmp_path / "mode_data" / "mode.json").read_text(encoding="utf-8"))
    assert payload["mode"] == "lir" and payload["updated_at_ms"] == 1234
    mode_store.set_mode("vjeter", 2345)
    assert mode_store.lir_active() is False
    # corrupt file -> safe default
    (tmp_path / "mode_data" / "mode.json").write_text("{broken", encoding="utf-8")
    mode_store.configure(tmp_path / "mode_data")
    assert mode_store.current_mode() == "vjeter"


def test_telegram_mode_commands_owner_only(tmp_path):
    import telegram_commands as tc
    sent = []

    async def send(text):
        sent.append(text)
        return True

    owner = {"message": {"chat": {"id": 42, "type": "private"}, "from": {"id": 42},
                         "text": "/lir", "date": 1}}
    asyncio.run(tc.handle(owner, 42, {}, lambda s: None, lambda s: None, send))
    assert mode_store.current_mode() == "lir"
    assert any("Modi LIR aktiv" in t for t in sent) and any("/modi" in t for t in sent)

    sent.clear()
    group = {"message": {"chat": {"id": -100999, "type": "supergroup"},
                         "from": {"id": 42}, "text": "/vjeter", "date": 1}}
    asyncio.run(tc.handle(group, 42, {}, lambda s: None, lambda s: None, send))
    assert mode_store.current_mode() == "lir"  # unauthorized: no switch, no answer
    assert sent == []

    sent.clear()
    modi = {"message": {"chat": {"id": 42, "type": "private"}, "from": {"id": 42},
                        "text": "/modi", "date": 1}}
    asyncio.run(tc.handle(modi, 42, {}, lambda s: None, lambda s: None, send))
    assert any("Modi aktiv" in t and "LIR" in t for t in sent)
    back = {"message": {"chat": {"id": 42, "type": "private"}, "from": {"id": 42},
                        "text": "/vjeter", "date": 1}}
    asyncio.run(tc.handle(back, 42, {}, lambda s: None, lambda s: None, send))
    assert mode_store.current_mode() == "vjeter"
    assert any("Modi VJETER aktiv" in t for t in sent)


# --------------------------------------------------------------------------- /lir removals
def test_lir_relaxed_contract_and_shared_facts():
    contract = _contract()
    relaxed = lir.lir_relaxed_contract({"collection_requirements": {
        "shadow_delta_requirement": {"required": True, "doji_policy": "REJECT"}},
        "final_gates": {"minimum_rr": "2.0"}})
    assert relaxed["collection_requirements"]["shadow_delta_requirement"]["required"] is False
    assert relaxed["final_gates"]["minimum_rr"] == "0"

    mode_store.set_mode("lir", 1)
    from zf_v6.market_feed import session_state
    sess = session_state(T0, "XAUUSD")
    lir.apply_lir_session(sess)
    assert sess.is_ny_lunch is False and sess.is_weekend_closed is False and sess.is_late_ny is False
    assert sess.active_kill_zones == ("LIR",) and sess.active_silver_bullets == ("LIR",)
    assert sess.active_macros == ("LIR",) and sess.active_opening_ranges == ("LIR",)

    htf = {"htf_available": False, "live_htf_aligned": False, "h4": {}}
    lir.apply_lir_htf(htf, "LONG")
    assert htf["htf_available"] is True and htf["live_htf_aligned"] is True
    lir.apply_lir_htf(htf, "SHORT")
    assert htf["h4"]["bias"] == "BEARISH"


def test_lir_ticket_format_and_enter_now_recognition():
    mode_store.set_mode("lir", 1)
    ticket = lir.format_lir_ticket(
        model_line="A — gracka + thyerje", side="LONG", symbol="XAUUSD",
        price="2402.70", quote_side="ASK", zone_low="2400.00", zone_high="2404.00",
        sl="2396.00", tps=["2412.00", "2418.00"], digits=2, now_ms=T0)
    lines = ticket.splitlines()
    assert lines[0] == lir.TICKET_HEADER
    assert lines[1] == "Modeli: A — gracka + thyerje"
    assert "BLEJ XAUUSD" in lines[2] and "Çmimi: 2402.70 (Ask)" in lines[2]
    assert "Zona: 2400.00–2404.00" in ticket
    assert "SL: 2396.00 (67.0 pips)" in ticket  # gold: distance 6.70 / 1 pip $0.10
    assert "TP1: 2412.00 · TP2: 2418.00" in ticket
    assert ticket.endswith("Tiranë")
    assert old.is_v6_enter_now_text(ticket) is True
    assert outbox_module._is_entry_ticket_text(ticket) is True
    assert mode_store.lir_active() is True and outbox_module.is_lir_zone_model_row(
        {"outbox_id": "ABX:x:v1:A"}) is True

    btc = lir.format_lir_ticket(
        model_line="B — ritest + 3 kuota lart", side="SHORT", symbol="BTCUSD",
        price="47000.00", quote_side="BID", zone_low="46947.24", zone_high="47174.93",
        sl="47480.00", tps=["46129.13"], digits=2, now_ms=T0)
    assert "SHIT BTCUSD" in btc and "SL: 47480.00 (480.0 pips)" in btc  # BTC: 1 pip = $1.00
    assert "Çmimi: 47000.00 (Bid)" in btc


# --------------------------------------------------------------------------- model A
def test_model_a_buy_braking_plus_break_emits_once(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0) + [_bar("M1", MINUTE - MIN, 2401.5, 2402.0, 2401.0, 2401.5)]

    seq = [
        (T0, 2403.90, 2404.00),          # first touch of the near edge: episode starts
        (T0 + 1000, 2402.00, 2402.10),   # E = 2402.00
        (T0 + 2000, 2402.60, 2402.70),   # bottom1 confirmed; d_ok (break of 2402.00); hold starts
        (T0 + 3000, 2402.05, 2402.15),   # pend low 2
        (T0 + 4000, 2402.55, 2402.65),   # bottom2 confirmed -> c_ok (braking)
        (T0 + 5000, 2402.62, 2402.72),   # back over the 0.6xATR threshold (hold restarts)
        (T0 + 16000, 2402.70, 2402.80),  # 10 s sustained -> READY, Ask inside zone -> EMIT
        (T0 + 17000, 2402.72, 2402.82),  # nothing more: once per zone
    ]
    emitted = []
    for ts, bid, ask in seq:
        emitted += runner.on_tick("XAUUSD", _tick(bid, ask, ts),
                                  {"M1": bars, "M5": []}, ts, connected=True)

    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{contract['identity']['setup_id']}:v1:A"
    assert item["dedup_key"] == f"{contract['identity']['setup_id']}:v1:AB:A:a0"
    assert item["quote_side"] == "ASK" and item["state"] == "PENDING"
    lines = item["telegram_text"].splitlines()
    assert lines[0] == lir.TICKET_HEADER and "BLEJ XAUUSD" in lines[2]
    assert "SL: 2396.00 (68.0 pips)" in item["telegram_text"]  # entry 2402.80 -> 6.80 / $0.10
    st = json.loads(db.conn.execute("SELECT state_json FROM zf_ab_state WHERE model='A'").fetchone()[0])
    assert st["c_ok"] is True and st["d_ok"] is True and st["a_ok"] is False and st["b_ok"] is False
    # once per zone: further identical ticks never emit again
    more = runner.on_tick("XAUUSD", _tick(2402.8, 2402.9, T0 + 20000), {"M1": bars, "M5": []},
                          T0 + 20000, connected=True)
    assert more == []
    assert db.conn.execute("SELECT COUNT(*) c FROM zf_outbox").fetchone()["c"] == 1


def test_cf_migrations_009_010_widen_ab_state_and_emission_sources(tmp_path):
    db = _db(tmp_path)
    assert db.schema_version() == 11
    db.conn.execute("DROP TABLE zf_ab_state")  # simulate the pre-009 shape (CHECK A,B only)
    db.conn.execute(
        "CREATE TABLE zf_ab_state (zone_key TEXT NOT NULL, model TEXT NOT NULL "
        "CHECK (model IN ('A', 'B')), symbol TEXT NOT NULL, side TEXT NOT NULL, "
        "state_json TEXT NOT NULL, updated_at_ms INTEGER NOT NULL, PRIMARY KEY (zone_key, model))")
    # rows written under the old schema (models A/B) survive the rebuild ...
    db.conn.execute(
        "INSERT INTO zf_ab_state (zone_key, model, symbol, side, state_json, updated_at_ms) "
        "VALUES ('Z:v1', 'A', 'XAUUSD', 'LONG', '{\"E\": \"2401.9\"}', 1)")
    db.conn.execute(
        "INSERT INTO zf_ab_state (zone_key, model, symbol, side, state_json, updated_at_ms) "
        "VALUES ('Z:v1', 'B', 'XAUUSD', 'LONG', '{\"E\": \"2401.0\"}', 2)")
    db.conn.commit()
    from zf_v6.db import MIGRATIONS_DIR  # re-apply 009 on the rebuilt old-shape table
    sql = (MIGRATIONS_DIR / "009_lir_zone_models_cf.sql").read_text(encoding="utf-8")
    db.conn.executescript(sql)
    db.conn.commit()
    # ... and models C-F are now accepted exactly like A/B
    for model, state in (("C", {"phase": "HOLD"}), ("D", {"phase": "TURN"}),
                         ("E", {"phase": "QUALIFIED"}), ("F", {"phase": "ARMED"})):
        db.save_ab_state("Z:v1", model, "XAUUSD", "LONG", json.dumps(state), T0)
    rows = {r["model"]: json.loads(r["state_json"]) for r in db.load_ab_states()}
    assert rows["A"]["E"] == "2401.9" and rows["B"]["E"] == "2401.0"
    assert rows["C"] == {"phase": "HOLD"} and rows["D"] == {"phase": "TURN"}
    assert rows["E"] == {"phase": "QUALIFIED"} and rows["F"] == {"phase": "ARMED"}
    # migration 010: the once-per-zone registry also accepts the MODEL_C..MODEL_F sources
    db.record_zone_emission(zone_key="Z:v9", setup_id="Z", setup_version=9, symbol="XAUUSD",
                            side="LONG", source="MODEL_F", model_label="Modeli F",
                            dedup_key="Z:v9:AB:F:a0", now_ms=T0, telegram_text="")
    assert db.get_zone_emission("Z:v9")["source"] == "MODEL_F"
    assert db.first_delivered_ab_entry("Z:v1") is None


def test_model_a_sell_trap_plus_break_emits_once(tmp_path):
    db = _db(tmp_path)
    contract = _contract(setup_id="XAU-LIR-SHORT", side="SHORT", sl="2408.00", tp1="2392.00",
                         tp2="2386.00", invalidation="2407.00")
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2403.0, 2402.0) + [_bar("M1", MINUTE - MIN, 2402.5, 2403.0, 2402.0, 2402.5)]

    seq = [
        (T0, 2400.50, 2400.60),                    # Bid >= zone_low: episode starts (mirrored)
        (T0 + 1000, 2403.50, 2403.60),             # E = 2403.50 (mirrored lowest Bid)
        (T0 + 41000, 2402.85, 2402.95),            # threshold crossed slowly -> b_ok stays False; a_ok fires
        (T0 + 42000, 2401.80, 2401.90),            # d_ok (Bid under the previous candle's low)
        (T0 + 52000, 2401.50, 2401.60),            # 10 s sustained, Ask inside zone -> EMIT
    ]
    emitted = []
    for ts, bid, ask in seq:
        emitted += runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)

    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{contract['identity']['setup_id']}:v1:A"
    assert item["quote_side"] == "BID" and item["side"] == "SHORT"
    assert "SHIT XAUUSD" in item["telegram_text"]
    st = json.loads(db.conn.execute("SELECT state_json FROM zf_ab_state WHERE model='A'").fetchone()[0])
    assert st["a_ok"] is True and st["d_ok"] is True and st["b_ok"] is False
    assert runner.zones[zone_models.zone_key_of(contract["identity"]["setup_id"], 1)].emitted is True


def test_model_a_return_to_zone_warning_once_and_new_low_resets(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0) + [_bar("M1", MINUTE - MIN, 2401.5, 2402.0, 2401.0, 2401.5)]

    seq = [
        (T0, 2403.90, 2404.00),
        (T0 + 1000, 2402.00, 2402.10),
        (T0 + 2000, 2402.60, 2402.70),
        (T0 + 3000, 2402.05, 2402.15),
        (T0 + 4000, 2402.55, 2402.65),
        (T0 + 5000, 2402.62, 2402.72),
        (T0 + 16000, 2405.00, 2405.10),   # READY but Ask 2405.10 is ABOVE the zone -> ↩️ once
        (T0 + 17000, 2405.10, 2405.20),   # same E: no second ↩️
        (T0 + 18000, 2401.50, 2401.60),   # new low resets the measurement
    ]
    rows = []
    for ts, bid, ask in seq:
        rows += runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)

    kinds = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if ":W:" in r["outbox_id"]]
    assert kinds == ["RETURN-2402_00"]
    assert all("↩️ Prit kthimin në zonë" in r["telegram_text"] for r in rows)
    # no entry was sent (Ask never came back inside the zone)
    assert all(r["outbox_id"].endswith("RETURN-2402_00") for r in rows)
    # the new low reset the measurement (E = 2401.50, entry flags cleared) while the
    # braking bottoms history is kept (c_ok survives a new low, per spec)
    tr = runner.zones[zone_models.zone_key_of(contract["identity"]["setup_id"], 1)]
    assert tr.a["E"] == "2401.5" and tr.a["d_ok"] is False and tr.a["c_ok"] is True


def test_sl_touch_before_entry_warns_once_and_tracking_continues(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0)
    rows = runner.on_tick("XAUUSD", _tick(2395.50, 2395.60, T0), {"M1": bars, "M5": []}, T0, connected=True)
    assert len(rows) == 1 and ":W:SLWARN" in rows[0]["outbox_id"]
    assert "⚠️ SL u prek para hyrjes" in rows[0]["telegram_text"]
    rows2 = runner.on_tick("XAUUSD", _tick(2395.40, 2395.50, T0 + 1000), {"M1": bars, "M5": []},
                           T0 + 1000, connected=True)
    assert rows2 == []  # ⚠️ only once; the zone keeps being followed


# --------------------------------------------------------------------------- model B
def test_model_b_buy_full_sequence_emits_once(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0)

    # W = 4.00 -> region = [2400.00, 2401.60]; return >= max(0.32, 1.5*0.10)=0.32;
    # retest <= E+0.12; run >= max(0.16, 0.10)=0.16 over 3 rising quotes.
    seq = [
        (T0, 2401.00, 2401.10),          # E = 2401.00 inside the bottom 40%
        (T0 + 500, 2401.05, 2401.15),    # under the return threshold
        (T0 + 1000, 2401.40, 2401.50),   # return 0.40 >= 0.32 -> armed
        (T0 + 1500, 2401.10, 2401.20),   # retest at 0.10 <= E+0.12, no new low
        (T0 + 2000, 2401.08, 2401.18),   # hold quotes 1
        (T0 + 2500, 2401.10, 2401.20),   # 2
        (T0 + 3000, 2401.16, 2401.26),   # 3
        (T0 + 3500, 2401.22, 2401.32),   # 4
        (T0 + 4000, 2401.30, 2401.40),   # 5
        (T0 + 4500, 2401.35, 2401.45),   # hold >= 2 s, 6 quotes, run 0.27 -> EMIT B
        (T0 + 5000, 2401.36, 2401.46),   # once per zone
    ]
    rows = []
    for ts, bid, ask in seq:
        rows += runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)

    assert len(rows) == 1
    item = rows[0]
    assert item["outbox_id"] == f"ABX:{contract['identity']['setup_id']}:v1:B"
    assert item["dedup_key"] == f"{contract['identity']['setup_id']}:v1:AB:B:a0"
    assert "BLEJ XAUUSD" in item["telegram_text"]
    st = json.loads(db.conn.execute("SELECT state_json FROM zf_ab_state WHERE model='B'").fetchone()[0])
    assert st["E"] == "2401.0" and st["hold_ok_seen"] is True and st["up_ok_seen"] is True


def test_model_b_sell_mirror_emits_once(tmp_path):
    db = _db(tmp_path)
    contract = _contract(setup_id="XAU-LIR-SHORT-B", side="SHORT", sl="2408.00", tp1="2392.00",
                         tp2=None, invalidation="2407.00")
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2403.0, 2402.0)

    # Mirrored: region flipped [bottom -2404, region_high -2400+0.4*4 = -2401.6]
    seq = [
        (T0, 2403.00, 2403.10),          # Bid >= zone_low; E = 2403.00 (mirrored)
        (T0 + 500, 2402.95, 2403.05),    # under (mirrored above) the return threshold
        (T0 + 1000, 2402.60, 2402.70),   # return 0.40 -> armed
        (T0 + 1500, 2402.90, 2403.00),   # retest within 0.12 of E, no new low
        (T0 + 2000, 2402.92, 2403.02),   # hold 1
        (T0 + 2500, 2402.90, 2403.00),   # hold 2
        (T0 + 3000, 2402.84, 2402.94),   # hold 3
        (T0 + 3500, 2402.78, 2402.88),   # hold 4
        (T0 + 4000, 2402.70, 2402.80),   # hold 5
        (T0 + 4500, 2402.65, 2402.75),   # run 0.27 over 3 falling (mirrored rising) quotes -> EMIT B
    ]
    rows = []
    for ts, bid, ask in seq:
        rows += runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)

    assert len(rows) == 1 and rows[0]["outbox_id"].endswith(":B")
    assert "SHIT XAUUSD" in rows[0]["telegram_text"]
    assert rows[0]["quote_side"] == "BID"


def test_model_b_ignores_quotes_outside_bottom_40_percent(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0)
    # never enters the bottom 40% (region_high = 2401.60)
    for i, (bid, ask) in enumerate([(2402.5, 2402.6), (2403.0, 2403.1), (2401.8, 2401.9)]):
        assert runner.on_tick("XAUUSD", _tick(bid, ask, T0 + i * 1000), {"M1": bars, "M5": []},
                              T0 + i * 1000, connected=True) == []
    assert db.conn.execute("SELECT COUNT(*) c FROM zf_outbox").fetchone()["c"] == 0


# --------------------------------------------------------------------------- A/B persistence & ownership
def test_ab_keeps_tracking_when_old_system_refuses_and_cancels(tmp_path):
    db = _db(tmp_path)
    contract = _contract(valid_until_ms=T0 + 100000)
    _insert_setup(db, contract, engine_status="NEEDS_REANALYSIS", state={"needs_reanalysis_reason": "agents said JO"}, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0) + [_bar("M1", MINUTE - MIN, 2401.5, 2402.0, 2401.0, 2401.5)]
    # the old system said JO — A/B STILL follow the zone and can emit on their own
    seq = [
        (T0, 2403.90, 2404.00),
        (T0 + 1000, 2402.00, 2402.10),
        (T0 + 2000, 2402.60, 2402.70),
        (T0 + 3000, 2402.05, 2402.15),
        (T0 + 4000, 2402.55, 2402.65),
        (T0 + 5000, 2402.62, 2402.72),
        (T0 + 16000, 2402.70, 2402.80),
    ]
    rows = []
    for ts, bid, ask in seq:
        rows += runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)
    assert any(r["outbox_id"].endswith(":A") for r in rows)

    # a NEW analysis (same zone, v2) replaces the old one: v2 tracks, v1 is superseded
    contract2 = json.loads(json.dumps(contract))
    contract2["identity"]["setup_version"] = 2
    contract2["identity"]["created_at_ms"] = T0 + 19000  # the newer analysis
    _insert_setup(db, contract2, engine_status="WATCHING", now_ms=T0 + 20000)
    db.cancel_previous_analyses(contract2["identity"]["symbol"],
                                contract2["identity"]["created_at_ms"], T0 + 20000,
                                new_setup_id=contract2["identity"]["setup_id"],
                                new_setup_version=2)
    runner.sync(T0 + 20000)
    assert zone_models.zone_key_of(contract["identity"]["setup_id"], 1) not in runner.zones
    assert zone_models.zone_key_of(contract["identity"]["setup_id"], 2) in runner.zones


def test_ab_owned_expiry_and_invalidation_messages_once(tmp_path):
    db = _db(tmp_path)
    contract = _contract(valid_until_ms=T0 - 1)  # already expired
    _insert_setup(db, contract, engine_status="NEEDS_REANALYSIS", now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    rows = runner.on_tick("XAUUSD", _tick(2401.0, 2401.1, T0), {"M1": [], "M5": []}, T0, connected=True)
    assert len(rows) == 1 and ":W:EXPIRED" in rows[0]["outbox_id"]
    assert "⌛ Zona skadoi" in rows[0]["telegram_text"]
    assert runner.on_tick("XAUUSD", _tick(2401.0, 2401.1, T0 + 1000), {"M1": [], "M5": []},
                          T0 + 1000, connected=True) == []

    # invalidation: a CLOSED M5 candle beyond invalidation_level cancels the zone
    db2 = _db(tmp_path / "inv")
    contract2 = _contract(setup_id="XAU-LIR-INV")
    _insert_setup(db2, contract2, engine_status="MISSED_ENTRY", now_ms=T0)
    runner2 = zone_models.ZoneModelRunner(db2, _live_cfg())
    runner2.sync(T0)
    m5 = [_bar("M5", MINUTE - 5 * MIN, 2398.0, 2398.5, 2396.5, 2396.5)]  # close 2396.5 < 2397.00
    rows2 = runner2.on_tick("XAUUSD", _tick(2396.6, 2396.7, T0), {"M1": [], "M5": m5}, T0, connected=True)
    assert len(rows2) == 1 and ":W:INVALIDATED" in rows2[0]["outbox_id"]
    assert "❌ Zona u anulua" in rows2[0]["telegram_text"]
    assert "2396.5" in rows2[0]["telegram_text"]
    assert runner2.on_tick("XAUUSD", _tick(2396.6, 2396.7, T0 + 1000), {"M1": [], "M5": m5},
                           T0 + 1000, connected=True) == []


def test_no_signal_twice_when_old_system_already_alerted(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, state={"alerted_dedup_key": f"{contract['identity']['setup_id']}:v1:OLD"}, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0) + [_bar("M1", MINUTE - MIN, 2401.5, 2402.0, 2401.0, 2401.5)]
    seq = [(T0, 2403.90, 2404.00), (T0 + 1000, 2402.00, 2402.10), (T0 + 2000, 2402.60, 2402.70),
           (T0 + 3000, 2402.05, 2402.15), (T0 + 4000, 2402.55, 2402.65), (T0 + 5000, 2402.62, 2402.72),
           (T0 + 16000, 2402.70, 2402.80)]
    rows = []
    for ts, bid, ask in seq:
        rows += runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)
    # the old system already sent: A never gets a second 🟢 ticket, but it reports itself once (🟡)
    assert [r["outbox_id"] for r in rows] == [f"ABX:{contract['identity']['setup_id']}:v1:W:LATECONF-A"]
    assert rows[0]["candidate_exec_price"] == ""
    assert "I pari: sistemi i vjetër" in rows[0]["telegram_text"]

    # a DELIVERED unified ENTER NOW also silences A/B forever and heals the once-per-zone registry
    db2 = _db(tmp_path / "delivered")
    contract2 = _contract(setup_id="XAU-LIR-DELIV")
    _insert_setup(db2, contract2, now_ms=T0)
    zk2 = zone_models.zone_key_of(contract2["identity"]["setup_id"], 1)
    db2.enqueue_outbox({
        "outbox_id": f"OBX:{zk2}:a0", "dedup_key": f"{zk2}:unified:a0",
        "setup_id": contract2["identity"]["setup_id"], "setup_version": 1,
        "symbol": "XAUUSD", "side": "LONG", "mode": "live", "state": "SENT", "attempts": 1,
        "telegram_text": "🟢 REAL CONFIRMATION — ENTER NOW\n...", "valid_entry_low": "2400.00",
        "valid_entry_high": "2404.00", "candidate_exec_price": "2402.00", "quote_side": "ASK",
        "confirmation_ts_ms": T0, "first_eligible_event_ts_ms": T0, "dispatch_ts_ms": T0,
        "last_error": None, "created_at_ms": T0, "updated_at_ms": T0,
    })
    runner2 = zone_models.ZoneModelRunner(db2, _live_cfg())
    runner2.sync(T0)
    tr2 = runner2.zones[zk2]
    assert tr2.emitted is True
    assert db2.get_zone_emission(zk2) is not None
    bars = _atr_bars(2402.0, 2401.0) + [_bar("M1", MINUTE - MIN, 2401.5, 2402.0, 2401.0, 2401.5)]
    seq2 = [(T0, 2403.90, 2404.00), (T0 + 1000, 2402.00, 2402.10), (T0 + 2000, 2402.60, 2402.70),
            (T0 + 3000, 2402.05, 2402.15), (T0 + 4000, 2402.55, 2402.65), (T0 + 5000, 2402.62, 2402.72),
            (T0 + 16000, 2402.70, 2402.80)]
    rows2 = []
    for ts, bid, ask in seq2:
        rows2 += runner2.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)
    assert [r["outbox_id"] for r in rows2] == [f"ABX:{contract2['identity']['setup_id']}:v1:W:LATECONF-A"]
    assert "I pari: sistemi i vjetër" in rows2[0]["telegram_text"]
    assert tr2.emitted_by == "OLD"


def test_zone_emission_registry_is_first_wins(tmp_path):
    db = _db(tmp_path)
    first = db.record_zone_emission(zone_key="Z1:v1", setup_id="Z1", setup_version=1, symbol="XAUUSD",
                                    side="LONG", source="MODEL_A", model_label="A", dedup_key="d1",
                                    now_ms=T0, telegram_text="t")
    second = db.record_zone_emission(zone_key="Z1:v1", setup_id="Z1", setup_version=1, symbol="XAUUSD",
                                     side="LONG", source="MODEL_B", model_label="B", dedup_key="d2",
                                     now_ms=T0 + 1, telegram_text="t2")
    assert first is True and second is False
    assert db.get_zone_emission("Z1:v1")["source"] == "MODEL_A"


def test_list_trackable_setups_includes_refused_and_excludes_terminal(tmp_path):
    db = _db(tmp_path)
    for sid, status in (("A", "WATCHING"), ("B", "CONFIRMED_AWAITING_ENTRY"),
                        ("C", "NEEDS_REANALYSIS"), ("D", "MISSED_ENTRY"),
                        ("E", "INVALIDATED"), ("F", "CANCELLED"), ("G", "EXPIRED"), ("H", "SUPERSEDED")):
        c = _contract(setup_id=f"LIR-{sid}")
        if sid == "H":
            c["identity"]["setup_version"] = 2
            db.upsert_setup({**_setup_row(c, status), "setup_version": 1, "engine_status": "SUPERSEDED"})
        _insert_setup(db, c, engine_status=status)
    tracked = {r["setup_id"] for r in db.list_trackable_setups("XAUUSD")}
    assert tracked == {"LIR-A", "LIR-B", "LIR-C", "LIR-D"}


def _setup_row(contract, status, now_ms=T0):
    ident = contract["identity"]
    return {
        "setup_id": ident["setup_id"], "setup_version": ident["setup_version"],
        "strategy_version": ident["strategy_version"], "contract_version": "6.1",
        "symbol": ident["symbol"], "side": ident["side"], "scenario_priority": 1,
        "scenario_status": ident["scenario_status"], "engine_status": status,
        "setup_valid": 1, "confirmation_complete": 0, "execution_valid": 0,
        "zero_float_status": "WATCHING", "permanent_invalidation": 0,
        "invalidation_reason": None, "invalidation_ts_ms": None,
        "needs_reanalysis_reason": None, "objective_status": "LOCKED",
        "created_at_ms": ident["created_at_ms"], "valid_until_ms": ident.get("valid_until_ms"),
        "last_tick_ms": None, "last_tick_seq": None, "last_closed_bar_ms_json": "{}",
        "contract_json": json.dumps(contract), "state_json": "{}", "updated_at_ms": now_ms,
    }


# --------------------------------------------------------------------------- dispatch (path to Telegram)
def test_dispatch_ab_row_in_consolidated_live_sends_point3_only(tmp_path):
    mode_store.set_mode("lir", T0)  # /lir: the ABX exemption + point-3 revalidation are active
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    bars = _atr_bars(2402.0, 2401.0) + [_bar("M1", MINUTE - MIN, 2401.5, 2402.0, 2401.0, 2401.5)]
    seq = [(T0, 2403.90, 2404.00), (T0 + 1000, 2402.00, 2402.10), (T0 + 2000, 2402.60, 2402.70),
           (T0 + 3000, 2402.05, 2402.15), (T0 + 4000, 2402.55, 2402.65), (T0 + 5000, 2402.62, 2402.72),
           (T0 + 16000, 2402.70, 2402.80)]
    for ts, bid, ask in seq:
        runner.on_tick("XAUUSD", _tick(bid, ask, ts), {"M1": bars, "M5": []}, ts, connected=True)
    items = [i for i in db.conn.execute("SELECT * FROM zf_outbox WHERE state='PENDING'").fetchall()]
    assert len(items) == 1 and zone_models.is_ab_item(dict(items[0]))
    item = dict(items[0])

    sent_texts = []

    async def send_fn(text):
        sent_texts.append(text)
        return True

    # consolidated + UNIFIED_LIVE: the ABX row must dispatch WITHOUT UnifiedAuthority proof,
    # revalidated by the /lir point-3 branch only.
    dispatcher = outbox_module.OutboxDispatcher(db, _live_cfg())
    fresh_tick = _tick(2402.70, 2402.80, T0 + 16000)
    results = asyncio.run(dispatcher.dispatch_pending(
        send_fn=send_fn,
        latest_tick_fn=lambda sym: fresh_tick,
        safety_ok_fn=lambda sid, sym, ver: (True, "lir"),
        now_ms_fn=lambda: T0 + 16000,
        revalidate_dispatch_fn=lambda it, tick, now: main_lir_revalidate(it, tick, now, runner),
        on_delivery_fn=None, on_abort_fn=None,
    ))
    assert results[0]["state"] == "SENT" and results[0]["sent"] is True
    assert sent_texts == [item["telegram_text"]]
    assert db.conn.execute("SELECT state FROM zf_outbox").fetchone()["state"] == "SENT"
    # a second drain sends nothing (no duplication)
    results2 = asyncio.run(dispatcher.dispatch_pending(
        send_fn=send_fn, latest_tick_fn=lambda sym: fresh_tick,
        safety_ok_fn=lambda sid, sym, ver: (True, "lir"), now_ms_fn=lambda: T0 + 17000,
        revalidate_dispatch_fn=lambda it, tick, now: main_lir_revalidate(it, tick, now, runner),
        on_delivery_fn=None, on_abort_fn=None))
    assert all(r["state"] != "SENT" for r in results2) and len(sent_texts) == 1


def main_lir_revalidate(item, fresh_tick, ts_now, runner):
    import main as main_module
    return main_module._lir_revalidate_ab_dispatch(item, fresh_tick, ts_now, runner, connected=True)


def test_lir_revalidate_aborts_out_of_band_spread_and_beyond_tp1(tmp_path):
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    item = {
        "outbox_id": f"ABX:{contract['identity']['setup_id']}:v1:A",
        "dedup_key": "d", "setup_id": contract["identity"]["setup_id"], "setup_version": 1,
        "symbol": "XAUUSD", "side": "LONG", "quote_side": "ASK",
        "valid_entry_low": "2400.00", "valid_entry_high": "2404.00",
        "telegram_text": "🟢 REAL CONFIRMATION — ENTER NOW · HYR TANI\n...",
        "candidate_exec_price": "2402.70",
    }
    ok, reason, _, audit = main_lir_revalidate(item, _tick(2402.70, 2402.80, T0), T0, runner)
    assert ok is True and audit["dispatch_validation_result"] == "APPROVED"

    ok, reason, _, _ = main_lir_revalidate(item, _tick(2405.00, 2405.10, T0), T0, runner)
    assert ok is False and "outside valid entry" in reason

    ok, reason, _, _ = main_lir_revalidate(item, _tick(2412.50, 2412.60, T0), T0, runner)
    assert ok is False and "beyond TP1/SL" in reason

    wide = runner.zones[zone_models.zone_key_of(contract["identity"]["setup_id"], 1)]
    wide.max_spread = Decimal("0.50")
    ok, reason, _, _ = main_lir_revalidate(item, _tick(2402.00, 2403.00, T0), T0, runner)  # spread 1.0 > 0.5
    assert ok is False and "spread" in reason

    ok, reason, _, _ = main_lir_revalidate(item, None, T0, runner)
    assert ok is False and "no fresh quote" in reason

    # informational rows (⌛/❌/↩️/⚠️) have no entry price: they pass wherever price is
    warn = {**item, "outbox_id": f"ABX:{contract['identity']['setup_id']}:v1:W:EXPIRED",
            "candidate_exec_price": ""}
    ok, _, _, _ = main_lir_revalidate(warn, _tick(2500.00, 2500.10, T0), T0, runner)
    assert ok is True


def test_vjeter_mode_keeps_consolidated_proof_fail_closed_for_ab_rows(tmp_path):
    # /vjeter (default): an ABX row is NOT exempt — consolidated proof is required (fail closed)
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)
    item = {
        "outbox_id": f"ABX:{contract['identity']['setup_id']}:v1:A",
        "dedup_key": f"{contract['identity']['setup_id']}:v1:AB:A:a0",
        "setup_id": contract["identity"]["setup_id"], "setup_version": 1,
        "symbol": "XAUUSD", "side": "LONG", "quote_side": "ASK",
        "valid_entry_low": "2400.00", "valid_entry_high": "2404.00",
        "candidate_exec_price": "2402.70", "confirmation_ts_ms": T0,
        "first_eligible_event_ts_ms": T0, "dispatch_ts_ms": None, "last_error": None,
        "created_at_ms": T0, "updated_at_ms": T0, "attempts": 0, "mode": "live", "state": "PENDING",
        "telegram_text": "🟢 REAL CONFIRMATION — ENTER NOW · HYR TANI\nModeli: A\nBLEJ XAUUSD",
    }
    db.enqueue_outbox(item)
    assert outbox_module.is_lir_zone_model_row(item) is False  # /vjeter: no exemption
    dispatcher = outbox_module.OutboxDispatcher(db, _live_cfg())

    async def send_fn(text):
        return True

    results = asyncio.run(dispatcher.dispatch_pending(
        send_fn=send_fn, latest_tick_fn=lambda sym: _tick(2402.0, 2402.1, T0),
        safety_ok_fn=lambda sid, sym, ver: (True, "ok"), now_ms_fn=lambda: T0,
        revalidate_dispatch_fn=None, on_delivery_fn=None, on_abort_fn=None))
    assert results[0]["state"] == "FAILED_EXPIRED"  # no UnifiedAuthority proof in /vjeter
    assert db.conn.execute("SELECT state FROM zf_outbox").fetchone()["state"] == "FAILED_EXPIRED"


def test_migration_008_tables_and_ab_state_roundtrip(tmp_path):
    db = _db(tmp_path)
    names = {r["name"] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"zf_zone_emissions", "zf_ab_state"} <= names
    db.save_ab_state("Z:v1", "A", "XAUUSD", "LONG", json.dumps({"E": "2402.0"}), T0)
    db.save_ab_state("Z:v1", "B", "XAUUSD", "LONG", json.dumps({"E": "2401.0"}), T0)
    db.save_ab_state("Z:v1", "A", "XAUUSD", "LONG", json.dumps({"E": "2401.9"}), T0 + 1)
    rows = db.load_ab_states()
    assert {r["model"]: json.loads(r["state_json"])["E"] for r in rows} == {"A": "2401.9", "B": "2401.0"}


# --------------------------------------------------------------------------- pipeline-level /lir removals
def test_consolidated_gates_relaxed_in_lir(tmp_path, monkeypatch):
    """U08/U12/U18/U21/U28 and G06/G08/G18/G21/G25 are relaxed in /lir; the trap and ILOS stay."""
    mode_store.set_mode("lir", 1)
    from zf_v6.agent_policy_consolidated import _g06_hard_safety_news_spread, _g08_session_kill_zone, _g18_pda, _g21_risk_rr, _g25_live_htf

    ctx = {"agent_res": {"safety_blocks": ["HIGH_IMPACT_NEWS: within ±30m"],
                         "missing_required": ["NEWS_CALENDAR_UNAVAILABLE"],
                         "reconciled": {"news": {"effective_status": "BLOCK"},
                                        "spread": {"effective_status": "NORMAL"},
                                        "htf": {"effective_status": "CAUTION"}}},
           "_rec": None}
    p = {"risk": {"spread_ok": True, "status": "FAIL", "reason": "RR below minimum",
                  "spread": "0.30"},
         "session": {"kz_ok": True, "lunch": True, "weekend": True, "ny_time": "12:00"},
         "pda": {"status": "FAIL", "reason": "PDA zone consumed (3 touches > max 2)",
                 "zone_consumed": True, "touches": 3},
         "live_htf": {"htf_available": False, "live_htf_aligned": False}}

    def _rec(ctx, key):
        return (ctx["agent_res"].get("reconciled") or {}).get(key) or {}

    st, detail = _g08_session_kill_zone(p, ctx)
    assert st == "PASS" and "LIR" in detail
    st, detail = _g21_risk_rr(p, ctx)
    assert st == "PASS" and "LIR" in detail  # risk FAIL (RR below minimum) is removed in /lir
    st, detail = _g18_pda(p, ctx)
    assert st == "PASS" and "touch limit" in detail  # zone consumed no longer removes the zone
    st, detail = _g25_live_htf(p, ctx)
    assert st == "PASS" and "LIR" in detail  # HTF removed
    p_bad_spread = {**p, "risk": {"spread_ok": False, "status": "FAIL", "spread": "9.99"}}
    st, detail = _g21_risk_rr(p_bad_spread, ctx)
    assert st == "FAIL" and "spread" in detail  # point 3 stays: spread is still enforced

    st, detail = _g06_hard_safety_news_spread(p, ctx)
    assert st == "PASS" and "news removed" in detail  # news gone; spread normal
    p_spread_block = {**p}
    ctx_spread = {"agent_res": {"safety_blocks": ["ABNORMAL_SPREAD: wide"],
                                "missing_required": [],
                                "reconciled": {"news": {"effective_status": "NORMAL"},
                                               "spread": {"effective_status": "BLOCK"}}}}
    st, detail = _g06_hard_safety_news_spread(p_spread_block, ctx_spread)
    assert st == "FAIL" and "ABNORMAL_SPREAD" in detail  # point 3: the spread stays
    p_bad = {**p, "risk": {"spread_ok": False, "status": "FAIL", "spread": "9.99"}}
    st, detail = _g06_hard_safety_news_spread(p_bad, ctx)
    assert st == "FAIL" and "risk.spread_ok=False" in detail

    # /vjeter: everything is back (fail closed)
    mode_store.set_mode("vjeter", 2)
    st, _ = _g08_session_kill_zone(p, ctx)
    assert st == "FAIL"  # lunch + weekend -> FAIL again
    st, _ = _g21_risk_rr(p, ctx)
    assert st == "FAIL"  # risk FAIL again
    st, _ = _g18_pda(p, ctx)
    assert st == "FAIL"  # consumed zone again
    st, detail = _g06_hard_safety_news_spread(p, ctx)
    assert st == "FAIL" and "HIGH_IMPACT_NEWS" in detail
    st, _ = _g25_live_htf(p, ctx)
    assert st == "UNKNOWN"  # HTF unavailable -> fail closed again


def test_lir_filter_agent_blocks_keeps_spread_and_feed():
    mode_store.set_mode("lir", 1)
    agent_res = {
        "safety_blocks": ["HIGH_IMPACT_NEWS: x", "ABNORMAL_SPREAD: y", "FEED_UNRELIABLE: z"],
        "critical_flags": ["HIGH_IMPACT_NEWS", "MARKET_STALE"],
        "missing_required": ["NEWS_CALENDAR_UNAVAILABLE", "SPREAD_BASELINE_PENDING"],
        "reconciled": {"news": {"effective_status": "BLOCK", "blocking_effect": "HARD_BLOCK"},
                       "spread": {"effective_status": "NORMAL"}},
    }
    out = lir.lir_filter_agent_blocks(agent_res)
    assert out["safety_blocks"] == ["ABNORMAL_SPREAD: y", "FEED_UNRELIABLE: z"]
    assert out["critical_flags"] == ["MARKET_STALE"]
    assert out["missing_required"] == ["SPREAD_BASELINE_PENDING"]
    assert out["reconciled"]["news"]["effective_status"] == "PASS"
    assert out["reconciled"]["spread"]["effective_status"] == "NORMAL"


def test_lir_contract_acceptance_without_htf_rr_shadow_conviction_fields(tmp_path):
    """Point 6: a contract missing the HTF/RR/SL-limit/shadow-delta/conviction/spread fields is
    accepted in /lir (defaults injected) and strictly REJECTED in /vjeter (unchanged)."""
    from zf_v6.contract import parse_and_validate_contract
    from zf_v6.decimal_utils import SymbolSpec

    spec = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1)
    raw = _contract()
    raw["identity"] = {
        **raw["identity"],
        "created_at": "2026-12-26T10:00:00+01:00",
        "valid_until": "2026-12-26T18:00:00+01:00",
    }
    raw["trap_context"] = {
        "trap_type": "TYPE_1_EQH_BREAKOUT_TRAP",
        "trap_location": {"low": "2400.00", "high": "2404.00"},
        "trap_phase": "ENGINEERING", "trap_score": 6,
        "required_trap_completion": {"op": "ALL_OF", "conditions": [
            {"op": "FACT", "key": "required_liquidity_events_swept"},
            {"op": "FACT", "key": "displacement_confirmed"},
            {"op": "FACT", "key": "structure_shift_confirmed"}]},
        "required_liquidity_events": [{"side": "SSL", "level": "2399.00", "timeframe": "M1"}],
    }
    raw["pda_context"] = {
        "pda_type": "ORDER_BLOCK", "pda_low": "2400.00", "pda_high": "2404.00", "pda_rank": 1,
        "pda_anchor": {"timeframe": "M5", "max_valid_touches": 5},
        "pda_validity_conditions": {"op": "ALL_OF", "conditions": [
            {"op": "FACT", "key": "pda_dol_aligned"}, {"op": "FACT", "key": "pda_not_consumed"}]},
        "breaker_precedence_conditions": {"required_clear": False},
        "opposing_fvg_rules": {"timeframes": ["M5", "M15"], "boundary_mode": "BODY", "min_gap_size": "0.50"},
        "existing_opposing_fvgs": [], "dynamic_opposing_fvg_detection": True,
        "ifvg_confirmation_rules": {"inversion_timeframes": ["M1", "M5", "M15"]},
    }
    raw["ilos_context"] = {
        "primary_liquidity_objective": {"level": "2420.00", "side": "BSL"},
        "current_dol": {"level": "2420.00", "side": "BSL"},
        "objective_lock_status": "LOCKED",
    }
    raw["collection_requirements"] = {
        "required_sweep_levels": ["2399.00"], "sweep_side": "SSL",
        "sweep_sequence": ["SSL_SWEEP_2399_00", "BULLISH_DISPLACEMENT_FVG", "POST_SWEEP_MSS"],
        "sweep_timeframe": "M1", "rejection_definition": {"require_close_back": True},
        "displacement_definition": {"atr_period": 5, "min_atr_multiple": "1.5",
                                    "min_body_ratio": "0.60", "require_fvg": True,
                                    "fvg_boundary_mode": "BODY", "min_fvg_size": "0.50"},
        "displacement_timeframe": "M1", "displacement_candle_window": [1, 3],
        "structure_shift_definition": {"require_displacement": True},
        "mss_reference_rule": {"swing_mode": "EXPLICIT_LEVEL", "explicit_level": "2400.50",
                               "explicit_swing_id": "M1:APPROACH_LOW"},
        "mss_timeframes": ["M1", "M5"], "mss_timeframe_operator": "ANY_OF",
        "initial_collection_grade": "D", "initial_collection_steps": "1/3",
    }
    raw["final_gates"] = {}
    # /vjeter: strictly rejected (missing required fields) — the old behavior is unchanged.
    try:
        parse_and_validate_contract(json.loads(json.dumps(raw)), spec)
        rejected = False
    except ValueError:
        rejected = True
    assert rejected is True

    # /lir: accepted with /lir defaults for the removed fields only.
    mode_store.set_mode("lir", 1)
    filled = lir.lir_contract_defaults(json.loads(json.dumps(raw)))
    parsed = parse_and_validate_contract(filled, spec)
    assert parsed["identity"]["setup_id"] == raw["identity"]["setup_id"]
    assert parsed["final_gates"]["maximum_spread"] == "0.50"  # gold default
    assert parsed["final_gates"]["minimum_rr"] is None  # no RR minimum
    assert parsed["collection_requirements"]["shadow_delta_requirement"]["required"] is False
    assert parsed["ilos_context"]["thesis_direction"] == "LONG"  # Gemini's side, not HTF's
    # Gemini's own zone / SL / TPs were never invented or modified:
    assert parsed["original_levels"]["structural_sl"] == "2396.00"
    assert parsed["original_levels"]["tp1"] == "2412.00"
    # the persisted JSON string path works too
    parsed2 = parse_and_validate_contract(lir.lir_contract_defaults(json.dumps(raw)), spec)
    assert parsed2["final_gates"]["maximum_spread"] == "0.50"


def test_lir_wait_notification_throttled_to_one_per_15_minutes(tmp_path):
    mode_store.set_mode("lir", 1)
    db = _db(tmp_path)
    contract = _contract()
    _insert_setup(db, contract, now_ms=T0)  # the outbox FK needs the durable setup row
    first = ln_maybe(db, contract, T0, identity=111)
    assert first is True
    again = ln_maybe(db, contract, T0 + 5 * MIN, identity=222)  # changed identity, within 15 min
    assert again is False
    later = ln_maybe(db, contract, T0 + 16 * MIN, identity=333)
    assert later is True
    texts = [r["telegram_text"] for r in db.conn.execute(
        "SELECT * FROM zf_outbox WHERE outbox_id LIKE 'NOTIF:%'").fetchall()]
    assert all(t.startswith("⏳ Po prit hyrjen e vlefshme — ✅") for t in texts)
    # /vjeter: every confirmation identity still gets its own message (unchanged)
    mode_store.set_mode("vjeter", 2)
    db2 = _db(tmp_path / "vj")
    _insert_setup(db2, contract, now_ms=T0)
    assert ln_maybe(db2, contract, T0, identity=111) is True
    assert ln_maybe(db2, contract, T0 + 5 * MIN, identity=222) is True


def ln_maybe(db, contract, now_ms, *, identity):
    from zf_v6 import lifecycle_notify as ln_module
    return ln_module.maybe_enqueue_lifecycle_notification(
        db, contract, ln_module.KIND_TECHNICALLY_CONFIRMED, now_ms,
        blocker="waiting", event_identity=identity, confirmation_ts_ms=identity, mode="live")


def test_lir_notification_and_registration_texts_are_albanian_emoji():
    mode_store.set_mode("lir", 1)
    from zf_v6 import lifecycle_notify as ln_module
    from zf_v6 import registration_ack as ra_module
    contract = _contract()
    assert ln_module.build_notification_text(contract, ln_module.KIND_ZONE_TOUCHED).startswith("🎯 Zona u prek")
    assert ln_module.build_notification_text(contract, ln_module.KIND_TECHNICALLY_CONFIRMED).startswith("⏳ Po prit")
    assert "✅ konfirmimi teknik" in ln_module.build_notification_text(
        contract, ln_module.KIND_TECHNICALLY_CONFIRMED, blocker="spread")
    assert ln_module.build_notification_text(contract, ln_module.KIND_INVALIDATED).startswith("❌ Zona u anulua")
    assert ln_module.build_notification_text(contract, ln_module.KIND_EXPIRED).startswith("⌛ Zona skadoi")
    assert ln_module.build_notification_text(contract, ln_module.KIND_NEEDS_REANALYSIS).startswith("🔄")
    assert "Modelet A/B vazhdojnë" in ln_module.build_notification_text(
        contract, ln_module.KIND_NEEDS_REANALYSIS)
    assert ra_module.build_registration_ack_text(contract).startswith("📌 Zona u regjistrua")
    # /vjeter: the exact old texts
    mode_store.set_mode("vjeter", 2)
    assert ln_module.build_notification_text(contract, ln_module.KIND_ZONE_TOUCHED).startswith(
        "UNIFIED v6.1 — ZONE TOUCHED")
    assert ra_module.build_registration_ack_text(contract).startswith("SETUP REGISTERED — WATCHING")
