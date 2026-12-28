"""/mes zone models R (refuzim me bisht) and T (thyerje strukture): closed-candle
confirmations on the trigger TF (M5 for BTC*, M1 otherwise), wired into the same live
path as A-F — same once-per-zone emission, same point-3 revalidate, same zf_ab_state.

The guards under test: mode gating (R/T run ONLY in /mes), the first-3-touching-candles
freshness rule, RR >= 1.0 to TP1, the ±15 min news hold (hold, not drop), the anti-chase
cap (one ↩️ then silence), the custom dispatch band [floor, cap] and the 🟡 late-confirm
when another model already took the zone's 🟢.
"""
import json
from decimal import Decimal

import pytest

from test_lir_zone_models import (
    MIN, MINUTE, T0, _atr_bars, _bar, _contract, _db, _insert_setup, _live_cfg, _tick,
)
from zf_v6 import mode_store, zone_models

S = Decimal("0.20")


@pytest.fixture
def mes_mode(tmp_path):
    mode_store.configure(tmp_path)
    mode_store.set_mode("mes", T0)
    yield
    mode_store.configure(None)


def _tk(bid, ts, spread=S):
    bid = Decimal(str(bid))
    return _tick(bid, bid + spread, ts)


def _feed(runner, bars, seq, news=None):
    out = []
    for ts, bid in seq:
        out += runner.on_tick("XAUUSD", _tk(bid, ts), {"M1": bars, "M5": []}, ts,
                              connected=True, news_events=news)
    return out


def _warmup(runner, bars, start_ts, n=20, bid=2405.00):
    return _feed(runner, bars, [(start_ts + i * 100, bid if i % 2 == 0 else bid + 0.01)
                                for i in range(n)])


def _zone(db, **kw):
    contract = _contract(**kw)
    _insert_setup(db, contract)
    runner = zone_models.ZoneModelRunner(db, _live_cfg())
    runner.sync(T0)
    zk = f"{contract['identity']['setup_id']}:v1"
    return runner, zk


def _state(runner, zk, model):
    return runner.zones[zk].state_of(model)


def _rows(db):
    return [dict(r) for r in db.conn.execute(
        "SELECT * FROM zf_outbox ORDER BY created_at_ms").fetchall()]


# ATR of the 31 flat warm-up candles: 2402.60-2401.40 = 1.20
# R rejection candle: touches the zone top 2404, range 1.60 >= 0.60, wick 1.20 >= 0.64,
# close position 0.875 >= 0.5 -> floor 2403.20, cap 2404.20 + 0.36 = 2404.56.
R_CANDLE = ("M1", MINUTE - MIN, 2403.80, 2404.20, 2402.60, 2404.00)


def _r_bars():
    return _atr_bars(2402.60, 2401.40) + [_bar(*R_CANDLE)]


# ------------------------------------------------------------------------------ MODEL R
def test_model_r_rejection_candle_confirms_with_band(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00")
    bars0 = _atr_bars(2402.60, 2401.40)
    _warmup(runner, bars0, T0 - 60_000)  # sets last_eval (no retro-evaluation)
    emitted = _feed(runner, _r_bars(), [(T0, 2403.50)])
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:R"
    assert item["dedup_key"] == f"{zk}:AB:R:a0"
    assert "R — refuzim me bisht (qiri M1 i mbyllur)" in item["telegram_text"]
    assert item["candidate_exec_price"] == "2403.70" and item["quote_side"] == "ASK"
    # the dispatch band is [arm floor, anti-chase cap], NOT the registered zone
    assert item["valid_entry_low"] == "2403.20"
    assert item["valid_entry_high"] == "2404.56"
    # the registered zone stays untouched in the ticket text
    assert "2400.00" in item["telegram_text"] and "2404.00" in item["telegram_text"]
    st = json.loads(db.conn.execute(
        "SELECT state_json FROM zf_ab_state WHERE model='R'").fetchone()[0])
    assert st["phase"] == "DONE"


def test_model_r_rr_guard_blocks_close_tp1(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00", tp1="2406.00")
    _warmup(runner, _atr_bars(2402.60, 2401.40), T0 - 60_000)
    # RR to TP1 at 2403.70 = 2.30 / 7.70 < 1.0 -> armed but never emitted
    assert _feed(runner, _r_bars(), [(T0, 2403.50)]) == []
    assert _state(runner, zk, "R")["phase"] == "ARMED"
    assert _rows(db) == []


def test_model_r_news_window_holds_then_fires(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00")
    _warmup(runner, _atr_bars(2402.60, 2401.40), T0 - 60_000)
    # a calendar event right now: hold (no row), the signal stays armed
    assert _feed(runner, _r_bars(), [(T0, 2403.50)], news=[{"ms": T0}]) == []
    assert _state(runner, zk, "R")["phase"] == "ARMED"
    # 20 s later, no event near: the same armed signal fires (hold, not drop)
    emitted = _feed(runner, _r_bars(), [(T0 + 20_000, 2403.50)], news=[])
    assert len(emitted) == 1 and emitted[0]["outbox_id"] == f"ABX:{zk}:R"


def test_model_r_anti_chase_warns_once_then_confirms_on_return(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00")
    _warmup(runner, _atr_bars(2402.60, 2401.40), T0 - 60_000)
    out = _feed(runner, _r_bars(), [(T0, 2404.80), (T0 + 2000, 2404.90)])  # above cap 2404.56
    assert len(out) == 1
    assert out[0]["outbox_id"] == f"ABX:{zk}:W:RTCHASE-R"
    assert "↩️ Çmimi iku pa ne — Modeli R" in out[0]["telegram_text"]
    assert out[0]["candidate_exec_price"] == ""  # informational, never entry evidence
    emitted = _feed(runner, _r_bars(), [(T0 + 5000, 2403.50)])  # back inside the band
    assert len(emitted) == 1 and emitted[0]["outbox_id"] == f"ABX:{zk}:R"


def test_model_r_only_first_three_touching_candles(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00")
    bars = _atr_bars(2402.60, 2401.40)
    _warmup(runner, bars, T0 - 60_000)
    # three weak touching candles first (no wick) burn the freshness budget
    weak = [_bar("M1", MINUTE + (i - 1) * MIN, 2403.00, 2403.20, 2402.80, 2403.10)
            for i in range(3)]
    good = _bar("M1", MINUTE + 2 * MIN, 2403.80, 2404.20, 2402.60, 2404.00)
    seq_bars = bars + weak + [good]
    assert _feed(runner, seq_bars, [(MINUTE + 3 * MIN + 1000, 2403.50)]) == []
    assert _state(runner, zk, "R")["touch_n"] == 4
    assert _state(runner, zk, "R")["phase"] == "IDLE"
    assert _rows(db) == []


# ------------------------------------------------------------------------------ MODEL T
def test_model_t_structure_break_confirms(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00", tp1="2418.00")
    bars0 = _atr_bars(2402.60, 2401.40)
    _warmup(runner, bars0, T0 - 60_000)
    # touch candle: reaches the zone, bearish close (R stays silent: close position 0.12)
    touch = _bar("M1", MINUTE - MIN, 2403.50, 2404.50, 2402.80, 2403.00)
    assert _feed(runner, bars0 + [touch], [(T0, 2404.60)]) == []
    assert _state(runner, zk, "T")["phase"] == "WAIT"
    assert Decimal(_state(runner, zk, "T")["struct"]) == Decimal("2404.50")
    # break candle: close 2404.90 > struct with body 1.50 >= 0.36 -> armed, then confirmed
    brk = _bar("M1", MINUTE, 2403.40, 2405.00, 2403.40, 2404.90)
    emitted = _feed(runner, bars0 + [touch, brk], [(MINUTE + MIN + 1000, 2404.70)])
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:T"
    assert "T — thyerje strukture (qiri M1 i mbyllur)" in item["telegram_text"]
    assert item["valid_entry_low"] == "2404.50"   # the frozen structure level
    # cap = candle high + 0.3×ATR, where the 14-candle ATR now includes the touch
    # candle's 1.70 range: (13×1.20 + 1.70)/14 = 1.2357 -> 2405.00 + 0.37
    assert item["valid_entry_high"] == "2405.37"
    assert json.loads(db.conn.execute(
        "SELECT state_json FROM zf_ab_state WHERE model='T'").fetchone()[0])["phase"] == "DONE"


def test_model_t_pattern_expires_after_max_candles(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00", tp1="2418.00")
    bars0 = _atr_bars(2402.60, 2401.40)
    _warmup(runner, bars0, T0 - 60_000)
    touch = _bar("M1", MINUTE - MIN, 2403.50, 2404.50, 2402.80, 2403.00)
    _feed(runner, bars0 + [touch], [(T0, 2404.60)])
    # 16 drifting candles without a break: the pattern expires back to IDLE
    drift = [_bar("M1", MINUTE + i * MIN, 2404.20, 2404.40, 2404.05, 2404.30)
             for i in range(16)]
    assert _feed(runner, bars0 + [touch] + drift,
                 [(MINUTE + 17 * MIN, 2404.35)]) == []
    assert _state(runner, zk, "T")["phase"] == "IDLE"
    assert _rows(db) == []


# ------------------------------------------------------------------------- mode gating
def test_rt_models_never_run_outside_mes(tmp_path):
    mode_store.configure(tmp_path)
    try:
        mode_store.set_mode("lir", T0)
        db = _db(tmp_path)
        runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00")
        _warmup(runner, _atr_bars(2402.60, 2401.40), T0 - 60_000)
        assert _feed(runner, _r_bars(), [(T0, 2403.50)]) == []
        assert _state(runner, zk, "R")["phase"] == "IDLE"
        assert _state(runner, zk, "R")["last_eval_candle_ts"] is None  # never stepped
        assert _rows(db) == []
    finally:
        mode_store.configure(None)


def test_mes_mode_store_semantics(tmp_path):
    mode_store.configure(tmp_path)
    try:
        mode_store.set_mode("mes", T0)
        assert mode_store.current_mode() == "mes"
        assert mode_store.lir_active() is True   # mes = lir + R/T
        assert mode_store.mes_active() is True
        info = mode_store.mode_info()
        assert info["lir"] is True and info["mes"] is True
        mode_store.set_mode("lir", T0 + 1)
        assert mode_store.lir_active() is True and mode_store.mes_active() is False
        mode_store.set_mode("vjeter", T0 + 2)
        assert mode_store.lir_active() is False and mode_store.mes_active() is False
    finally:
        mode_store.configure(None)


# -------------------------------------------------------------- once-per-zone + 🟡 late
def test_rt_late_confirm_after_another_model_won(tmp_path, mes_mode):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2404.00")
    _warmup(runner, _atr_bars(2402.60, 2401.40), T0 - 60_000)
    tr = runner.zones[zk]
    tr.emitted = True
    tr.emitted_by = "A"  # another model already took the zone's only 🟢
    out = _feed(runner, _r_bars(), [(T0, 2403.50)])
    assert len(out) == 1
    assert out[0]["outbox_id"] == f"ABX:{zk}:W:LATECONF-R"
    assert "🟡 Konfirmoi edhe Modeli R" in out[0]["telegram_text"]
    assert "I pari: Modeli A" in out[0]["telegram_text"]
    assert _state(runner, zk, "R")["phase"] == "DONE"
    # DONE is sticky: nothing further from R on the next ticks
    assert _feed(runner, _r_bars(), [(T0 + 3000, 2403.60)]) == []
