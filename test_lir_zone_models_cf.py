"""Zone models C, D, E and F (/lir): the four sonnet-spec state machines wired into the same
live path as A/B — same once-per-zone emission, same point-3 revalidate, same zf_ab_state.

The eight spec scenarios (✅/❌ per model) are reproduced with the exact numbers of the
specification; the convention tests cover the shared gates (S_ref warm-up, spread spike,
zone-width guard, 10 s gap → IDLE, fail-closed waits, ATR freeze at the anchor, one ↩️ per
arming) and the once-per-zone rule across all six models.

Zones are chosen so that ONLY the model under test can fire: the other five are audited to
stay silent on the same tick stream (the row-count assertions catch any cross-talk).
"""
import json
from decimal import Decimal

import pytest

from test_lir_zone_models import (
    MIN, MINUTE, T0, _atr_bars, _bar, _contract, _db, _insert_setup, _live_cfg, _tick,
)
from zf_v6 import zone_models

S = Decimal("0.20")  # the constant spread of every scenario (S_ref = 0.20)


def _tk(bid, ts, spread=S):
    bid = Decimal(str(bid))
    return _tick(bid, bid + spread, ts)


def _feed(runner, bars, seq):
    out = []
    for ts, bid in seq:
        out += runner.on_tick("XAUUSD", _tk(bid, ts), {"M1": bars, "M5": []}, ts, connected=True)
    return out


def _warmup(runner, bars, start_ts, n=20, bid=2405.00):
    """20 quote changes above every zone top: S_ref becomes 0.20, models stay IDLE."""
    return _feed(runner, bars, [(start_ts + i * 100, bid if i % 2 == 0 else bid + 0.01)
                                for i in range(n)])


def _ring_warmup(runner, bars, first_open, candles=21, per_candle=60):
    """Fills the per-candle quote ring: 21 closed M1 candles with 60 quote changes each,
    so the model E activity median is 60 (needed rate 1.2/s)."""
    seq = []
    for k in range(candles):
        base = first_open + k * MIN
        for i in range(per_candle):
            seq.append((base + i * 990, 2405.00 if i % 2 == 0 else 2405.01))
    return _feed(runner, bars, seq)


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


def _f_bars(c_open, c_close):
    prev = [_bar("M1", c_open - i * MIN, 2401.10, 2401.70, 2400.50, 2401.10)
            for i in range(15, 0, -1)]
    return prev + [_bar("M1", c_open, 2401.50, 2401.80, 2400.40, c_close)]


# ------------------------------------------------------------------ MODEL C (spec ✅/❌)
def test_model_c_sweep_reclaim_confirm_buy(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)  # ATR 1.20
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45)]
    assert _feed(runner, bars, seq) == []
    assert _state(runner, zk, "C")["phase"] == "HOLD"
    emitted = _feed(runner, bars, [(B + 15500, 2400.50)])
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:C"
    assert item["dedup_key"] == f"{zk}:AB:C:a0"
    assert item["candidate_exec_price"] == "2400.70" and item["quote_side"] == "ASK"
    assert "C — pastrim+rikthim (b)" in item["telegram_text"]  # optional (b): 6 of 7 quotes up
    st = json.loads(db.conn.execute(
        "SELECT state_json FROM zf_ab_state WHERE model='C'").fetchone()[0])
    assert st["phase"] == "ARMED"  # machines keep running: late confirms stay visible


def test_model_c_no_reclaim_within_45s_fails_then_restarts(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 11000, 2400.25), (B + 13000, 2399.95)]
    drift = [(B + 16000 + i * 1000, 2399.60 if i % 2 == 0 else 2399.85) for i in range(34)]
    assert _feed(runner, bars, seq + drift) == []
    _feed(runner, bars, [(B + 52000, 2399.70)])  # 47 s after the first break: no reclaim
    assert _state(runner, zk, "C")["phase"] == "FAILED"
    _feed(runner, bars, [(B + 55000, 2400.30)])  # back above lo+buf: INSIDE, still no signal
    assert _state(runner, zk, "C")["phase"] == "INSIDE"
    assert _rows(db) == []


def test_model_c_sweep_reclaim_confirm_sell(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, setup_id="XAU-LIR-SHORT", side="SHORT", zone_low="2400.00",
                       zone_high="2401.00", sl="2405.00", tp1="2389.00", tp2="2383.00",
                       invalidation="2403.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000, bid=2398.00)  # below the zone: flipped above the top
    seq = [(B, 2400.20), (B + 3000, 2400.70), (B + 5000, 2401.10), (B + 7000, 2401.50),
           (B + 9000, 2401.30), (B + 10000, 2401.05), (B + 11000, 2400.75), (B + 12000, 2400.65),
           (B + 13000, 2400.70), (B + 14000, 2400.55)]
    assert _feed(runner, bars, seq) == []
    emitted = _feed(runner, bars, [(B + 15500, 2400.50)])
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:C"
    assert item["candidate_exec_price"] == "2400.50" and item["quote_side"] == "BID"
    assert "C — pastrim+rikthim (b)" in item["telegram_text"]


def test_model_c_sweep_deeper_than_1_5_atr_fails(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    _feed(runner, bars, [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90)])
    _feed(runner, bars, [(B + 7000, 2398.00)])  # depth 2.00 > 1.5×ATR (1.80)
    assert _state(runner, zk, "C")["phase"] == "FAILED"
    _feed(runner, bars, [(B + 9000, 2400.30)])
    assert _state(runner, zk, "C")["phase"] == "INSIDE"
    assert _rows(db) == []


# ------------------------------------------------------------------ MODEL D (spec ✅/❌)
def test_model_d_higher_low_break_confirm_buy(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.50", zone_high="2402.40")
    bars = _atr_bars(2469.20, 2468.00)  # ATR 1.20; tall bars keep models A/B/C/E/F silent
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2401.50), (B + 4000, 2400.90), (B + 8000, 2400.50), (B + 11000, 2400.90),
           (B + 14000, 2401.30), (B + 16000, 2401.70), (B + 20000, 2401.45), (B + 24000, 2401.30),
           (B + 28000, 2401.10), (B + 31000, 2401.25), (B + 33000, 2401.40), (B + 35000, 2401.65),
           (B + 37000, 2401.80), (B + 38000, 2401.85)]
    assert _feed(runner, bars, seq) == []
    assert _state(runner, zk, "D")["phase"] == "ARMED"
    emitted = _feed(runner, bars, [(B + 39500, 2401.90)])
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:D"
    assert item["candidate_exec_price"] == "2402.10" and item["quote_side"] == "ASK"
    assert "D — dysheme më e lartë (a)" in item["telegram_text"]  # pullback slower than the leg
    st = json.loads(db.conn.execute(
        "SELECT state_json FROM zf_ab_state WHERE model='D'").fetchone()[0])
    assert st["phase"] == "ARMED"  # machines keep running: late confirms stay visible


def test_model_d_retrace_over_070_restarts_the_leg(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.50", zone_high="2402.40")
    bars = _atr_bars(2469.20, 2468.00)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2401.50), (B + 4000, 2400.90), (B + 8000, 2400.50), (B + 11000, 2400.90),
           (B + 14000, 2401.30), (B + 16000, 2401.70), (B + 20000, 2401.20), (B + 24000, 2400.65),
           (B + 27000, 2401.00), (B + 30000, 2401.40), (B + 33000, 2401.85)]
    assert _feed(runner, bars, seq) == []
    st = _state(runner, zk, "D")
    assert st["phase"] == "PULLBACK" and st["H1"] == "2401.85" and st["L2"] is None
    assert _rows(db) == []


# ------------------------------------------------------------------ MODEL E (spec ✅/❌)
def test_model_e_absorption_base_breakout_confirm_buy(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.10", zone_high="2402.30")
    bars = _atr_bars(2402.60, 2401.40)
    B = MINUTE + 21 * MIN
    _ring_warmup(runner, bars, MINUTE)  # 21 closed candles x 60 quotes: median 60
    cycle = [2401.05, 2401.15, 2401.30, 2401.40, 2401.30, 2401.20, 2401.10, 2401.00]
    seq = [(B, 2401.00)] + [(B + 600 * k, cycle[(k - 1) % 8]) for k in range(1, 76)]
    assert _feed(runner, bars, seq) == []
    st = _state(runner, zk, "E")
    assert st["phase"] == "QUALIFIED" and st["q_n"] == 75  # 75 quotes in 45 s (rate 1.67)
    brk = [(B + 49800, 2401.60), (B + 50400, 2401.70), (B + 51000, 2401.65), (B + 51900, 2401.75)]
    emitted = _feed(runner, bars, brk)
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:E"
    assert item["candidate_exec_price"] == "2401.95" and item["quote_side"] == "ASK"
    assert "E — baza e absorbimit (b)" in item["telegram_text"]  # spread no wider than frozen
    assert _state(runner, zk, "E")["phase"] == "ARMED"


def test_model_e_slow_base_never_qualifies_then_waits_return(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.10", zone_high="2402.30")
    bars = _atr_bars(2402.60, 2401.40)
    B = MINUTE + 21 * MIN
    _ring_warmup(runner, bars, MINUTE)
    cycle = [2401.05, 2401.15, 2401.30, 2401.40, 2401.30, 2401.20, 2401.10, 2401.00]
    seq = [(B, 2401.00)] + [(B + 2000 * k, cycle[(k - 1) % 8]) for k in range(1, 46)]
    assert _feed(runner, bars, seq) == []  # q=45 >= 40 but rate 0.50 < 1.2: stays BASE
    assert _state(runner, zk, "E")["phase"] == "BASE"
    _feed(runner, bars, [(B + 92000, 2401.60)])  # leaves the band upward: WAIT_RETURN
    assert _state(runner, zk, "E")["phase"] == "WAIT_RETURN"
    assert _rows(db) == []


# ------------------------------------------------------------------ MODEL F (spec ✅/❌)
def test_model_f_rejection_candle_break_confirm_buy(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2402.00")
    CB = MINUTE + 2 * MIN
    bars = _f_bars(CB, 2401.60)  # C: O2401.50 H2401.80 L2400.40 C2401.60, ATR_prev 1.20
    _warmup(runner, bars, CB - 3000)
    close = CB + MIN
    assert _feed(runner, bars, [(close - 1000, 2401.55)]) == []  # C still open: only seeded
    assert _state(runner, zk, "F")["last_eval_candle_ts"] == CB - MIN
    post = [(close + 3000, 2401.55), (close + 7000, 2401.45), (close + 11000, 2401.60),
            (close + 15000, 2401.70), (close + 19000, 2401.75)]
    assert _feed(runner, bars, post) == []
    st = _state(runner, zk, "F")
    assert st["phase"] == "ARMED" and Decimal(str(st["arm_floor"])) == Decimal("2400.95")
    assert Decimal(str(st["arm_brk"])) == Decimal("2401.90")  # candle high + max(0.05×ATR, 0.5×S_ref)
    emitted = _feed(runner, bars, [(close + 23000, 2401.92), (close + 24200, 2401.95)])
    assert len(emitted) == 1
    item = emitted[0]
    assert item["outbox_id"] == f"ABX:{zk}:F"
    assert item["candidate_exec_price"] == "2402.15" and item["quote_side"] == "ASK"
    assert "F — qiri refuzues (b)" in item["telegram_text"]  # closed higher than the previous
    assert _state(runner, zk, "F")["phase"] == "ARMED"


def test_model_f_weak_close_stays_idle_no_late_confirm(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2402.00")
    CB = MINUTE + 2 * MIN
    bars = _f_bars(CB, 2400.90)  # wick 0.50 < 0.70 and close position 0.36 < 0.65
    _warmup(runner, bars, CB - 3000)
    close = CB + MIN
    assert _feed(runner, bars, [(close - 1000, 2401.55), (close + 3000, 2401.95)]) == []
    assert _state(runner, zk, "F")["phase"] == "IDLE"  # judged once, not qualified
    assert _rows(db) == []


# ------------------------------------------------------------------ shared conventions
def test_cf_spread_spike_blocks_confirmation_until_spread_recovers(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45)]
    _feed(runner, bars, seq)
    # the arming tick itself carries a spread spike (0.60 > 2×S_ref): no confirmation
    out = runner.on_tick("XAUUSD", _tk(2400.50, B + 15500, spread=Decimal("0.60")),
                         {"M1": bars, "M5": []}, B + 15500, connected=True)
    assert out == [] and _state(runner, zk, "C")["phase"] == "ARMED"
    emitted = _feed(runner, bars, [(B + 17000, 2400.45)])  # spread back to 0.20: confirmed
    assert len(emitted) == 1 and emitted[0]["outbox_id"] == f"ABX:{zk}:C"


def test_cf_narrow_zone_never_confirms_and_never_warns(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.30", zone_high="2401.10")  # W = 0.80 < 5×S_ref
    bars = _atr_bars(2469.20, 2468.00)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.00), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.60), (B + 13000, 2400.70),
           (B + 15000, 2400.80), (B + 17000, 2400.80), (B + 21000, 2400.80)]
    assert _feed(runner, bars, seq) == []
    assert _state(runner, zk, "C")["phase"] == "ARMED"  # armed, but W < 5×S_ref: silent
    assert _rows(db) == []  # not even the ↩️ warning (the width gate comes first)


def test_cf_gap_over_10s_drops_every_machine_to_idle(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    # the reclaim tick stays just under model A's 0.6×ATR threshold so A never arms here
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.21)]
    _feed(runner, bars, seq)
    assert _state(runner, zk, "C")["phase"] == "HOLD"
    _feed(runner, bars, [(B + 21500, 2405.00)])  # 10.5 s without a quote: gap (bid above top:
    assert _state(runner, zk, "C")["phase"] == "IDLE"   # no machine may restart on this tick)
    assert _state(runner, zk, "D")["phase"] == "IDLE"
    assert _state(runner, zk, "E")["phase"] == "IDLE"
    assert len(runner._cf_env[zk]["spreads"]) >= 2  # the spread history survives
    st = json.loads(db.conn.execute(
        "SELECT state_json FROM zf_ab_state WHERE model='C'").fetchone()[0])
    assert st["phase"] == "IDLE"
    _feed(runner, bars, [(B + 22500, 2399.90)])  # a fresh episode may start
    assert _state(runner, zk, "C")["phase"] == "SWEEP"


def test_cf_fail_closed_without_20_spread_ticks(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 11000, 2400.25), (B + 15500, 2400.50)]
    assert _feed(runner, bars, seq) == []  # < 20 spreads seen: every C-F machine waits
    assert _state(runner, zk, "C")["phase"] == "IDLE"
    assert _rows(db) == []


def test_cf_once_per_zone_across_all_models(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(_feed(runner, bars, seq)) == 1  # C confirms first: the only 🟢 ticket
    more = _feed(runner, bars, [(B + 20000, 2400.40), (B + 21000, 2400.45),
                                (B + 22000, 2400.50), (B + 23000, 2400.55)])
    late = [r for r in more if "LATECONF" in r["outbox_id"]]
    assert [r["outbox_id"] for r in late] == [f"ABX:{zk}:W:LATECONF-A"]  # A also completed: 🟡
    assert all("candidate_exec_price" not in r or not r["candidate_exec_price"] for r in late)
    assert any("I pari: Modeli C" in r["telegram_text"] for r in late)
    again = _feed(runner, bars, [(B + 26000, 2400.44), (B + 27000, 2400.48)])
    assert [r for r in again if "LATECONF" in r["outbox_id"]] == []  # once per model per zone
    tickets = [r for r in _rows(db) if r["candidate_exec_price"]]
    assert [r["outbox_id"] for r in tickets] == [f"ABX:{zk}:C"]  # still exactly one 🟢


def test_cf_state_restored_from_zf_ab_state_continues_the_hold(tmp_path):
    db = _db(tmp_path)
    runner1, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner1, bars, B - 2000)
    _feed(runner1, bars, [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90),
                          (B + 7000, 2399.50), (B + 9000, 2399.70), (B + 10000, 2399.95),
                          (B + 11000, 2400.25), (B + 12000, 2400.35)])
    saved = json.loads(db.conn.execute(
        "SELECT state_json FROM zf_ab_state WHERE model='C'").fetchone()[0])
    assert saved["phase"] == "HOLD" and saved["q_n"] == 3 and saved["hold_since_ms"] == B + 11000

    runner2 = zone_models.ZoneModelRunner(db, _live_cfg())  # a fresh process: state from DB
    runner2.sync(B + 12100)
    _feed(runner2, bars, [(B + 12100 + i * 100, 2400.35 if i % 2 == 0 else 2400.36)
                          for i in range(20)])
    assert _state(runner2, zk, "C")["phase"] == "HOLD"  # restored, held time still counting
    emitted = _feed(runner2, bars, [(B + 15000, 2400.40)])
    assert len(emitted) == 1 and emitted[0]["outbox_id"] == f"ABX:{zk}:C"


def test_cf_late_confirm_from_another_model_once(tmp_path):
    """C wins the zone; later model D completes its higher-low sequence and reports itself
    exactly once with a 🟡 informational row (no second entry ticket)."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45)]
    assert _feed(runner, bars, seq) == []
    tickets = _feed(runner, bars, [(B + 15500, 2400.50)])
    assert [r["outbox_id"] for r in tickets] == [f"ABX:{zk}:C"]  # C wins the race
    # post-emission: D finishes TURN + the held break of H1 and reports itself once
    late = _feed(runner, bars, [(B + 20000, 2400.40), (B + 21000, 2400.45), (B + 22000, 2400.50),
                                (B + 23000, 2400.55), (B + 25000, 2400.25), (B + 27000, 2400.20),
                                (B + 29000, 2400.50), (B + 30000, 2400.70), (B + 31000, 2400.75),
                                (B + 32000, 2400.80)])
    # A (10 s sustained + fast reversal) AND D (higher-low + held break) both complete: 🟡 each
    assert [r["outbox_id"] for r in late] == [f"ABX:{zk}:W:LATECONF-A", f"ABX:{zk}:W:LATECONF-D"]
    assert all(r["candidate_exec_price"] == "" for r in late)  # informational, never entries
    d_row = late[-1]
    assert "🟡 Konfirmoi edhe Modeli D — D — dysheme më e lartë" in d_row["telegram_text"]
    assert "I pari: Modeli C" in d_row["telegram_text"]
    a_row = late[0]
    assert "A — " in a_row["telegram_text"] and "I pari: Modeli C" in a_row["telegram_text"]
    again = _feed(runner, bars, [(B + 35000, 2400.70), (B + 36000, 2400.75)])
    assert [r for r in again if "LATECONF" in r["outbox_id"]] == []  # once per model per zone
    tickets2 = [r for r in _rows(db) if r["candidate_exec_price"]]
    assert [r["outbox_id"] for r in tickets2] == [f"ABX:{zk}:C"]  # still exactly one 🟢


def test_cf_restart_with_delivered_model_ticket_sends_no_second_ticket(tmp_path):
    """After a restart the delivered ABX ticket itself proves the zone is done: no second
    🟢, and the winner stays known (🟡 attribution keeps working)."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(_feed(runner, bars, seq)) == 1
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 16000, dispatch_ts_ms=B + 16000)

    runner2 = zone_models.ZoneModelRunner(db, _live_cfg())  # a fresh process
    runner2.sync(B + 17000)
    tr2 = runner2.zones[zk]
    assert tr2.emitted is True and tr2.emitted_by == "C"
    emission = db.get_zone_emission(zk)  # registry healed with the model source
    assert emission is not None and emission["source"] == "MODEL_C"
    rows = _feed(runner2, bars, seq)  # same conditions again: still no second 🟢 ticket
    assert all(not r["candidate_exec_price"] for r in rows)  # only 🟡 informational rows
    assert f"ABX:{zk}:W:LATECONF-C" not in [r["outbox_id"] for r in rows]  # winner never self-reports
    tickets = [r for r in _rows(db) if r["candidate_exec_price"]]
    assert [r["outbox_id"] for r in tickets] == [f"ABX:{zk}:C"]


def test_cf_manage_tp_sl_breakeven_alerts_after_delivery(tmp_path):
    """After the 🟢 ticket is delivered the trade is watched: 🎯 TP1/TP2 → mbyll disa?,
    💰 return to entry → mundësi kthese, ⚠️ SL → mbyll të gjitha. Once each; nothing
    before delivery; everything stops after the SL touch."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(_feed(runner, bars, seq)) == 1  # C confirms at Ask 2400.70
    assert _feed(runner, bars, [(B + 17000, 2406.50)]) == []  # ticket not delivered yet: silent
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    rows = _feed(runner, bars, [
        (B + 70000, 2406.50),   # half-way to TP1 (5.65 of 11.30): the scale-out obstacle
        (B + 74000, 2412.20),   # TP1
        (B + 78000, 2418.50),   # TP2 (best 2418.50, turn armed again)
        (B + 82000, 2408.00),   # retrace 10.5 >= 40% of 17.8: turn from the best
        (B + 86000, 2400.40),   # back inside the zone
        (B + 90000, 2399.80),   # back at the entry: breakeven chance
        (B + 94000, 2395.90),   # SL touched: close everything, alerts stop
    ])
    mg = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" not in r["outbox_id"]]
    late = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" in r["outbox_id"]]
    assert mg == ["MIDHIT", "TP1HIT", "TP2HIT", "TURN-1", "ZONEHIT", "BEEXIT", "REARM", "SLHIT"]
    assert late == ["LATECONF-A"]  # A also reports itself once (visibility, no price)
    assert all(r["candidate_exec_price"] == "" for r in rows)  # alerts never carry entry evidence
    txt = {k: next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":" + k))
           for k in mg}
    assert "🎯 Gjysma e rrugës drejt TP1 — pengesë" in txt["MIDHIT"]
    assert "🎯 TP1 u arrit — vendos vetë: mbyll disa ose la të vijojë" in txt["TP1HIT"]
    assert "🎯 TP2 u arrit" in txt["TP2HIT"]
    assert "💰 Kthim nga maja" in txt["TURN-1"] and "nga niveli më i mirë 2418.50" in txt["TURN-1"]
    assert "⚠️ Çmimi u kthye brenda zonës" in txt["ZONEHIT"]
    assert "💰 Mundësi kthese" in txt["BEEXIT"]
    assert "⚠️ SL u prek pas hyrjes — vendos vetë: mbyll të gjitha ose rifikso" in txt["SLHIT"]
    assert _feed(runner, bars, [(B + 98000, 2418.60)]) == []  # each alert once; SL stops everything
    tr = runner.zones[zk]
    assert tr.a["mg"]["done"] is True and tr.a["mg"]["tp_hit"] == ["TP1HIT", "TP2HIT"]
    assert tr.a["mg"]["turn_n"] == 1 and Decimal(tr.a["mg"]["best"]) == Decimal("2418.50")


def test_cf_manage_restart_after_sl_hit_stays_silent(tmp_path):
    """The management state rides the persisted A state: after a restart the SL-hit zone
    sends no duplicate alerts and no second ticket — the only new row is the single 🔄
    re-arm (a second ticket needs a brand-new FULL confirmation, not a replay)."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(_feed(runner, bars, seq)) == 1
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    rows = _feed(runner, bars, [(B + 70000, 2395.90)])  # straight to the SL
    assert [r["outbox_id"].rsplit(":", 1)[-1] for r in rows] == ["SLHIT"]
    runner2 = zone_models.ZoneModelRunner(db, _live_cfg())  # a fresh process
    runner2.sync(B + 90000)
    tr2 = runner2.zones[zk]
    assert tr2.a["mg"]["done"] is True
    rows2 = _feed(runner2, bars, seq + [(B + 100000, 2395.80)])
    assert [r["outbox_id"].rsplit(":", 1)[-1] for r in rows2] == ["REARM"]  # and nothing else
    tickets = [r for r in _rows(db) if r["candidate_exec_price"]]
    assert [r["outbox_id"] for r in tickets] == [f"ABX:{zk}:C"]  # mid-move reset: no replay ticket


def test_cf_manage_short_side_exit_alerts_use_the_ask(tmp_path):
    """SHORT flips: the exit quote is the ASK (close-short buys back), TP below, SL above."""
    db = _db(tmp_path)
    runner, zk = _zone(db, side="SHORT", sl="2408.00", tp1="2394.00", tp2="2388.00",
                       tp3=None, invalidation="2406.50")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    tr = runner.zones[zk]
    assert runner._emit(tr, "A", "A — gracka + thyerje", _tk(2400.50, B), B) is not None
    assert tr.a["mg"]["entry"] == "2400.50"  # the SHORT entry quote is the Bid
    db.update_outbox_state(f"ABX:{zk}:A", "SENT", B + 1000, dispatch_ts_ms=B + 1000)
    rows = _feed(runner, bars, [(B + 4000, 2400.40), (B + 8000, 2393.80),   # TP1 at ask 2394.00
                                (B + 12000, 2400.40),                        # turn from the best
                                (B + 14000, 2392.00), (B + 15000, 2396.00),  # new best -> TURN-2
                                (B + 16000, 2407.90)])                       # SL (ask above it)
    mg = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" not in r["outbox_id"]]
    # B+14000 makes the new best AND crosses half-way (MIDHIT had not fired yet); TURN-2 next
    assert mg == ["TP1HIT", "TURN-1", "MIDHIT", "TURN-2", "SLHIT"]
    assert rows[0]["telegram_text"].count("TP1: 2394.00") == 1
    turn1 = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":TURN-1"))
    assert "nga niveli më i mirë 2394.00" in turn1  # the SHORT best price is an ASK level
    assert runner.zones[zk].a["mg"]["turn_n"] == 2


def test_cf_return_warning_once_per_arming_then_confirms_in_region(tmp_path):
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45)]
    _feed(runner, bars, seq)
    emitted = _feed(runner, bars, [(B + 15500, 2400.80)])  # armed, but the price is above the
    assert len(emitted) == 1                                # bottom-half region: one ↩️
    warn = emitted[0]
    assert warn["outbox_id"] == f"ABX:{zk}:W:RETURN-2400_80C"
    assert warn["candidate_exec_price"] == ""
    assert "↩️ Prit kthimin në zonë" in warn["telegram_text"] and "Modeli C" in warn["telegram_text"]
    assert _feed(runner, bars, [(B + 17000, 2400.80)]) == []  # same arming: never twice
    emitted2 = _feed(runner, bars, [(B + 18000, 2400.30)])  # back inside the region: 🟢
    assert len(emitted2) == 1 and emitted2[0]["outbox_id"] == f"ABX:{zk}:C"
    assert len(_rows(db)) == 2


if __name__ == "__main__":
    import sys
    import subprocess
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", __file__, "-q"] + sys.argv[1:]))


def _obs_rev_bar(close):
    """A closed M1 candle (closes 3 minutes after T0) whose body closes at `close`."""
    return _bar("M1", MINUTE + 120_000, close + 0.3, close + 0.9, close - 0.3, close)


def test_cf_obstacles_on_the_profit_path_ticket_line_and_alerts(tmp_path):
    """The 🟢 ticket maps the turn-back levels (M5 swings + the unfilled FVG) with WHY tags.
    Touching an obstacle is SILENT; the alert comes only when the next closed M1 candle
    closes back on the entry side of it (a real reversal): 🧱 with 'mbyll all tani'."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    highs = [2402.0, 2403.0, 2405.0, 2403.0, 2402.0, 2403.0, 2409.0, 2404.0, 2403.0]
    m5 = [_bar("M5", T0 - (len(highs) - k) * 5 * MIN, h - 0.8, h, h - 1.0, h - 0.5)
          for k, h in enumerate(highs)]  # swings at 2405.00 and 2409.00 (entry→TP1 2412.00)

    def feed5(seq, m1):
        out = []
        for ts, bid in seq:
            out += runner.on_tick("XAUUSD", _tk(bid, ts), {"M1": m1, "M5": m5}, ts,
                                  connected=True)
        return out

    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    emitted = feed5(seq, bars)
    assert len(emitted) == 1
    # the 2409→2404→2403 drop leaves an UNFILLED bearish M5 gap: its near edge 2403.00 is
    # the first turn-back level; the 2405→2403→2402 gap was traversed later and is NOT listed
    assert ("🧱 Pengesa në rrugë: 2403.00 (FVG) · 2405.00 (majë) · 2409.00 (majë)"
            in emitted[0]["telegram_text"])
    mg = runner.zones[zk].a["mg"]
    assert [Decimal(o) for o in mg["obs"]] == [Decimal("2403.0"), Decimal("2405.0"),
                                               Decimal("2409.0")]
    assert mg["obs_kind"] == ["FVG", "majë", "majë"]
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    m1 = bars + [_obs_rev_bar(2402.50)]  # closes back under 2403 and 2405 (a real reversal)
    # the touch itself is silent: no closed M1 candle has closed since the touch yet
    assert not [r for r in feed5([(B + 70000, 2405.00), (B + 72000, 2405.00)], m1)
                if ":OBS" in r["outbox_id"]]  # touches: no obstacle alert
    rows = feed5([(B + 181000, 2402.60),   # the reversal candle is closed: OBS1 then OBS2
                  (B + 183000, 2402.60)], m1)
    kinds = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" not in r["outbox_id"]]
    assert kinds == ["OBS1HIT", "OBS2HIT"]
    obs1 = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":OBS1HIT"))
    assert "🧱 Pengesë në 2403.00 (FVG e pambushur — imbalancë ku çmimi shpesh kthehet)" in obs1
    assert "kthim i vërtetë" in obs1 and "mbyll all tani" in obs1
    assert "vendos SL në breakeven" not in obs1
    obs2 = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":OBS2HIT"))
    assert "🧱 Pengesë në 2405.00 (majë swing — pengesë strukturore)" in obs2


def test_cf_obstacle_passed_through_stays_silent_and_open(tmp_path):
    """Price touches the obstacle and goes THROUGH it (the first closed M1 candle closes
    beyond it): nothing is sent, the trade stays open, and a later return never alerts."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    highs = [2402.0, 2403.0, 2405.0, 2403.0, 2402.0, 2403.0, 2409.0, 2404.0, 2403.0]
    m5 = [_bar("M5", T0 - (len(highs) - k) * 5 * MIN, h - 0.8, h, h - 1.0, h - 0.5)
          for k, h in enumerate(highs)]

    def feed5(seq, m1):
        out = []
        for ts, bid in seq:
            out += runner.on_tick("XAUUSD", _tk(bid, ts), {"M1": m1, "M5": m5}, ts,
                                  connected=True)
        return out

    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(feed5(seq, bars)) == 1
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    passed = _bar("M1", MINUTE + 120_000, 2404.0, 2406.8, 2403.8, 2406.5)  # body beyond 2405
    m1 = bars + [passed]
    rows = feed5([(B + 70000, 2405.00), (B + 181000, 2406.40), (B + 183000, 2406.50),
                  (B + 240000, 2402.60), (B + 300000, 2402.50)], m1)  # goes through, later returns
    assert not [r for r in rows if ":OBS" in r["outbox_id"]]  # no obstacle alert at all
    mg = runner.zones[zk].a["mg"]
    assert set(mg["obs_pass"]) == {"OBS1HIT", "OBS2HIT"}  # both passed, closed for good
    assert not mg.get("obs_hit")


def test_cf_obstacles_equal_levels_cluster_and_filled_fvg_dropped(tmp_path):
    """Two near-equal swing highs collapse into ONE EQ liquidity level (stop cluster); a
    gap that was later traversed is dropped — only the UNFILLED imbalance is listed."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    highs = [2402.0, 2403.0, 2405.0, 2402.0, 2401.5, 2402.0, 2405.1, 2402.0, 2401.0]
    m5 = [_bar("M5", T0 - (len(highs) - k) * 5 * MIN, h - 0.8, h, h - 1.0, h - 0.5)
          for k, h in enumerate(highs)]

    def feed5(seq, m1):
        out = []
        for ts, bid in seq:
            out += runner.on_tick("XAUUSD", _tk(bid, ts), {"M1": m1, "M5": m5}, ts,
                                  connected=True)
        return out

    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    emitted = feed5(seq, bars)
    assert len(emitted) == 1
    # the 2405.0/2405.1 pair is ONE EQ stop cluster; the filled 2401.50 gap is absent
    assert "🧱 Pengesa në rrugë: 2401.00 (FVG) · 2405.10 (EQ)" in emitted[0]["telegram_text"]
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    m1 = bars + [_obs_rev_bar(2400.60)]  # closes back under 2401.00 (a real reversal)
    assert not [r for r in feed5([(B + 70000, 2401.00), (B + 72000, 2405.10)], m1)
                if ":OBS" in r["outbox_id"]]  # touches: no obstacle alert
    rows = feed5([(B + 181000, 2400.60), (B + 183000, 2400.60)], m1)
    kinds = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" not in r["outbox_id"]]
    assert kinds == ["OBS1HIT", "OBS2HIT"]
    obs2 = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":OBS2HIT"))
    assert "🧱 Pengesë në 2405.10 (nivele të barabarta — klaster likuiditeti (stop-e))" in obs2


def test_cf_zone_rearm_sends_one_second_ticket_with_sweep_note(tmp_path):
    """The evening re-test of a morning zone: after the first trade's cycle ends (💰 BE)
    and the price leaves the zone, 🔄 re-arms the six machines; a brand-new full C
    confirmation sends the ONE ticket 2/2 (with the 🔁 shallower-second-sweep note),
    its own T2 alerts run, and after its SL the zone is finished for good. The re-arm
    survives a restart."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(_feed(runner, bars, seq)) == 1  # ticket 1 (C), entry Ask 2400.70
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    rows = _feed(runner, bars, [(B + 70000, 2406.60),   # half-way (5.90 of 11.30)
                                (B + 74000, 2400.70),   # turn from the best
                                (B + 76000, 2400.70),   # back inside the zone
                                (B + 78000, 2400.70),   # back at the entry: the cycle is over
                                (B + 80000, 2399.75)])  # the price leaves the zone → 🔄
    kinds = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" not in r["outbox_id"]]
    assert kinds == ["MIDHIT", "TURN-1", "ZONEHIT", "BEEXIT", "REARM"]
    rearm_txt = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":REARM"))
    assert "🔄 Zona u ri-armua" in rearm_txt and "NJË tiketë e dytë (2/2)" in rearm_txt

    runner2 = zone_models.ZoneModelRunner(db, _live_cfg())  # a fresh process: durability
    runner2.sync(B + 90000)
    tr2 = runner2.zones[zk]
    assert tr2.emitted is True and tr2.emitted_by == "C"
    assert (tr2.a.get("rearm") or {}).get("armed") is True  # the re-arm survives a restart
    OFF = 300000  # the second, SHALLOWER sweep: 2399.60 against the first 2399.50
    _warmup(runner2, bars, B + OFF - 2000)
    seq2 = [(B + OFF, 2400.80), (B + OFF + 3000, 2400.30), (B + OFF + 5000, 2399.90),
            (B + OFF + 7000, 2399.60), (B + OFF + 9000, 2399.70), (B + OFF + 10000, 2399.95),
            (B + OFF + 11000, 2400.25), (B + OFF + 12000, 2400.35), (B + OFF + 13000, 2400.30),
            (B + OFF + 14000, 2400.45), (B + OFF + 15500, 2400.50)]
    rows2 = [r for r in _feed(runner2, bars, seq2) if r["candidate_exec_price"]]
    assert len(rows2) == 1  # exactly ONE second ticket
    r2 = rows2[0]
    assert r2["outbox_id"] == f"ABX:{zk}:R2:C" and r2["dedup_key"] == f"{zk}:AB:C:r2a0"
    assert "🔄 Tiketa 2/2 — zona u ri-armua" in r2["telegram_text"]
    assert "🔁 Pastrim i dytë i zonës — fund më i lartë se i pari" in r2["telegram_text"]
    assert tr2.a["mg"]["oid"] == f"ABX:{zk}:R2:C" and tr2.a["rearm"]["used"] is True
    assert tr2.emitted_by == "C"  # the FIRST winner's attribution is never rewritten

    db.update_outbox_state(f"ABX:{zk}:R2:C", "SENT", B + OFF + 18000,
                           dispatch_ts_ms=B + OFF + 18000)
    rows3 = _feed(runner2, bars, [(B + OFF + 70000, 2406.60), (B + OFF + 74000, 2395.90)])
    kinds3 = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows3 if "LATECONF" not in r["outbox_id"]]
    assert kinds3 == ["T2MIDHIT", "T2SLHIT"]  # trade 2 has its own alert ids
    assert _feed(runner2, bars, [(B + OFF + 78000, 2400.50)]) == []  # the zone is finished
    tickets = [r for r in _rows(db) if r["candidate_exec_price"]]
    assert [r["outbox_id"] for r in tickets] == [f"ABX:{zk}:C", f"ABX:{zk}:R2:C"]


def test_cf_dd_side_alerts_farsweep_half_sl_and_reclaim(tmp_path):
    """Today's BTC pain: the ticket enters, the far edge gets swept and the bot says
    NOTHING until the SL. Now the DD side talks too: ⚠️ beyond the far edge (the
    engineered stop-hunt), ⚠️ half-way to the SL, ✅ reclaimed back into the zone —
    each once, only while the trade lives, and the ticket states the DD budget."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    emitted = _feed(runner, bars, seq)
    assert len(emitted) == 1
    assert ("📐 DD normale: sweep i buzës së largët 2400.00 është i pritshëm — "
            "plani prishet vetëm te SL 2396.00") in emitted[0]["telegram_text"]
    assert _feed(runner, bars, [(B + 17000, 2399.40)]) == []  # not delivered yet: silent
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    rows = _feed(runner, bars, [(B + 70000, 2399.40),   # beyond the far edge: the stop-hunt
                                (B + 72000, 2399.30),   # still beyond: no repeat
                                (B + 74000, 2398.30),   # adverse 2.40 >= half of 4.70 to SL
                                (B + 76000, 2400.10),   # swept back INTO the zone: it held
                                (B + 78000, 2395.90)])  # the SL decides the plan, as always
    kinds = [r["outbox_id"].rsplit(":", 1)[-1] for r in rows if "LATECONF" not in r["outbox_id"]]
    assert kinds == ["FARSWEEP", "DDHALF", "RECLAIM", "SLHIT"]
    fs = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":FARSWEEP"))
    assert "⚠️ Çmimi përtej buzës së largët 2400.00 — gjueti stop-esh" in fs
    assert "duro me SL strukturor ose mbyll me humbje të vogël" in fs
    ddh = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":DDHALF"))
    assert "⚠️ Gjysma e rrugës drejt SL" in ddh
    rc = next(r["telegram_text"] for r in rows if r["outbox_id"].endswith(":RECLAIM"))
    assert "✅ Çmimi u rikthye në zonë pas sweep-it — struktura mbajti" in rc
    assert all(r["candidate_exec_price"] == "" for r in rows)  # informational, never entries


def test_cf_sweep_status_on_tickets_late_confirms_and_registration_ack(tmp_path):
    """Which of the 3-4 entries is the post-sweep one? Every 🟢 and 🟡 now says it:
    ⏳ before the far-edge stop-hunt (early entry, DD ahead) vs ✅ after it (the classic).
    The /lir registration ack explains the EXPECTED sweep upfront. Nothing is blocked."""
    from zf_v6 import registration_ack as ra
    from zf_v6 import mode_store
    from test_lir_zone_models import _contract
    mode_store.configure(tmp_path)  # keep mode.json inside tmp_path — never leak into data/
    try:
        mode_store.set_mode("lir", 1)
        contract = _contract(zone_low="2400.00", zone_high="2401.00")
        ack = ra.build_registration_ack_text(contract)
        assert ack.startswith("📌 Zona u regjistrua")
        assert "🎣 Sweep i pritshëm: përtej 2400.00 — gjuetia e stop-eve" in ack  # LONG: far=low
        assert "konfirmimi PAS sweep-it është klasiku i fortë" in ack
        short_ack = ra.build_registration_ack_text(_contract(side="SHORT", sl="2408.00",
                                                             tp1="2394.00", tp2="2388.00",
                                                             tp3=None, invalidation="2406.50"))
        assert "🎣 Sweep i pritshëm: përtej 2404.00" in short_ack  # SHORT: far = zone high
    finally:
        mode_store.configure(None)

    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    tr = runner.zones[zk]
    # PRE-sweep 🟢 (model A emits directly before any far-edge episode): ⏳ early entry
    item = runner._emit(tr, "A", "A — gracka + thyerje", _tk(2400.50, B), B)
    assert item is not None
    assert "🎣 Sweep: ⏳ ende pa ndodhur (përtej 2400.00) — hyrje e hershme" in item["telegram_text"]
    # the far edge gets swept and reclaimed: every LATER confirmation is marked ✅
    db.update_outbox_state(f"ABX:{zk}:A", "SENT", B + 1000, dispatch_ts_ms=B + 1000)
    _feed(runner, bars, [(B + 4000, 2399.40), (B + 6000, 2400.30)])  # sweep + back inside
    late = runner._late_confirm(tr, "D", "D — dysheme më e lartë", _tk(2400.40, B + 8000),
                                B + 8000)
    assert late is not None
    assert "🎣 Sweep: ✅ u krye (përtej 2400.00) — konfirmim pas gjuetisë së stop-eve" \
        in late["telegram_text"]
    assert "I pari: Modeli A" in late["telegram_text"]  # nothing else about 🟡 changed


def test_cf_depth_check_flags_untapped_htf_liquidity_beyond_far_edge(tmp_path):
    """The 27-Dec BTC lesson: the registered zone (…–50087.66) was itself the inducement —
    the untapped M30 swing at 50309.91 beyond the far edge was the real wall that turned
    price to the tick. The bot now audits M30/H1/M15 once per zone and sends one 🧲 alert
    naming the nearest untapped pool within 2× zone-height beyond the far edge.
    Informational only: models keep running, nothing is gated."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")  # LONG: far edge = 2400
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    # 11 closed M30 bars; lows: deep untapped swing 2398.90 (idx 2), near untapped swing
    # 2399.20 (idx 6). Nearest to the far edge must win: 2399.20, 0.80 away (cap = 2×1.00).
    lows = [2400.60, 2400.40, 2398.90, 2400.10, 2400.50, 2400.30, 2399.20,
            2400.20, 2400.70, 2400.80, 2400.90]
    m30 = [_bar("M30", B - (len(lows) - i) * 30 * MIN, lo + 0.4, lo + 0.9, lo, lo + 0.5)
           for i, lo in enumerate(lows)]
    out = runner.on_tick("XAUUSD", _tk(2405.00, B), {"M1": bars, "M5": [], "M30": m30},
                         B, connected=True)
    assert [o["outbox_id"] for o in out] == [f"ABX:{zk}:W:DEPTH"]
    text = out[0]["telegram_text"]
    assert "🧲 Kontroll thellësie — BLEJ XAUUSD" in text
    assert "Likuiditet i pashfrytëzuar në 2399.20 (fund M30)" in text
    assert "përtej buzës së largët 2400.00" in text
    assert "vetëm informacion, vendos vetë" in text
    # once per zone: the audit never repeats, even with the same bars on the next tick
    assert runner.zones[zk].a.get("dpc") == 1
    assert runner.on_tick("XAUUSD", _tk(2405.01, B + 1000),
                          {"M1": bars, "M5": [], "M30": m30}, B + 1000, connected=True) == []
    # negative: a tapped swing (later low trades through it) and an out-of-cap swing stay
    # silent — the scan still completes and marks the zone audited
    runner2, zk2 = _zone(db, setup_id="XAU-LIR-DPC2", zone_low="2400.00", zone_high="2401.00")
    lows2 = [2400.60, 2400.40, 2397.50, 2400.10, 2400.50, 2399.20, 2400.30,
             2400.20, 2399.10, 2399.05, 2400.90]  # 2397.50 beyond cap; 2399.20 tapped (2399.10,
    # itself no 2-neighbor swing: 2399.05 right after it)
    m30b = [_bar("M30", B - (len(lows2) - i) * 30 * MIN, lo + 0.4, lo + 0.9, lo, lo + 0.5)
            for i, lo in enumerate(lows2)]
    out2 = runner2.on_tick("XAUUSD", _tk(2405.00, B), {"M1": bars, "M5": [], "M30": m30b},
                           B, connected=True)
    assert [o["outbox_id"] for o in out2 if ":W:DEPTH" in o["outbox_id"]] == []
    assert runner2.zones[zk2].a.get("dpc") == 1


def test_cf_depth_wall_touch_pings_once_even_after_zone_death(tmp_path):
    """The 27/28-Dec BTC night in miniature: the zone dies (M5 invalidation) BEFORE price
    reaches the deep wall; when the wall is finally touched the bot still sends ONE 🧲 ping
    (the signal to re-analyze), and never a second one."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")  # LONG: wall below
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    lows = [2400.60, 2400.40, 2398.90, 2400.10, 2400.50, 2400.30, 2399.20,
            2400.20, 2400.70, 2400.80, 2400.90]
    m30 = [_bar("M30", B - (len(lows) - i) * 30 * MIN, lo + 0.4, lo + 0.9, lo, lo + 0.5)
           for i, lo in enumerate(lows)]
    out = runner.on_tick("XAUUSD", _tk(2405.00, B), {"M1": bars, "M5": [], "M30": m30},
                         B, connected=True)
    assert [o["outbox_id"] for o in out] == [f"ABX:{zk}:W:DEPTH"]  # wall known: 2399.20
    # the zone dies first: an M5 candle closes below invalidation_level (2397.00)
    runner.zones[zk].status = "NEEDS_REANALYSIS"  # AB-owned: the runner cancels it itself
    kill = [_bar("M5", B + MIN, 2400.0, 2400.1, 2396.0, 2396.50)]
    out = runner.on_tick("XAUUSD", _tk(2400.50, B + 10 * MIN), {"M1": bars, "M5": kill},
                         B + 10 * MIN, connected=True)
    assert [o["outbox_id"] for o in out] == [f"ABX:{zk}:W:INVALIDATED"]
    assert runner.zones[zk].cancel_kind == "invalidated"
    # hours later price taps the dead zone's deep wall: exactly one 🧲 ping
    out = runner.on_tick("XAUUSD", _tk(2399.15, B + 60 * MIN), {"M1": bars, "M5": kill},
                         B + 60 * MIN, connected=True)
    assert [o["outbox_id"] for o in out] == [f"ABX:{zk}:W:DEPTHHIT"]
    text = out[0]["telegram_text"]
    assert "🧲 Muri i thellë u prek — BLEJ XAUUSD" in text
    assert "preku 2399.20 (fund M30)" in text and "analizë të re" in text
    assert runner.on_tick("XAUUSD", _tk(2399.10, B + 61 * MIN), {"M1": bars, "M5": kill},
                          B + 61 * MIN, connected=True) == []  # never twice


def test_cf_ticket_carries_full_registered_setup_and_id(tmp_path):
    """The 🟢 ticket names its registration completely: date, projected entry, invalidation,
    PDA + rank, model and the ID line — so a forgotten zone needs no Gemini-chat digging."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    tr = runner.zones[zk]
    item = runner._emit(tr, "A", "A — gracka + thyerje", _tk(2400.50, T0 + MIN), T0 + MIN)
    assert item is not None
    text = item["telegram_text"]
    assert "📋 Setupi i regjistruar më " in text
    assert "invalid " in text
    assert f"ID: {tr.setup_id} · v{tr.setup_version}" in text
    if tr.projected_entry is not None:
        assert "hyrja e projektuar " in text


def test_cf_pushback_into_zone_rearms_silently_and_reconfirms_with_trade1_alive(tmp_path):
    """The BTC case: the first obstacle turns the open trade back INTO the zone (SL untouched).
    The machines restart silently at the return; the stop-hunt then the retest's own full
    confirmation sends ONE 2/2 ticket, while trade 1 keeps its SL/TP alerts (plain ids) and
    trade 2 gets the T2 ids. The 🔄 announcement waits for the cycle end, never mid-trade."""
    db = _db(tmp_path)
    runner, zk = _zone(db, zone_low="2400.00", zone_high="2401.00")
    bars = _atr_bars(2402.60, 2401.40)
    B = T0 + MIN
    _warmup(runner, bars, B - 2000)
    seq = [(B, 2400.80), (B + 3000, 2400.30), (B + 5000, 2399.90), (B + 7000, 2399.50),
           (B + 9000, 2399.70), (B + 10000, 2399.95), (B + 11000, 2400.25), (B + 12000, 2400.35),
           (B + 13000, 2400.30), (B + 14000, 2400.45), (B + 15500, 2400.50)]
    assert len(_feed(runner, bars, seq)) == 1  # ticket 1 (C), Ask 2400.70
    db.update_outbox_state(f"ABX:{zk}:C", "SENT", B + 18000, dispatch_ts_ms=B + 18000)
    # the run stays BELOW half-way to TP1 (2406.35), like the BTC case: no BE exit yet
    rows = _feed(runner, bars, [(B + 70000, 2404.00),   # the obstacle run above the zone
                                (B + 74000, 2400.95)])  # pushed back INTO the zone (above entry)
    assert not [r for r in rows if r["outbox_id"].endswith(":REARM")]  # silent mid-trade
    tr = runner.zones[zk]
    assert tr.a["rearm"]["armed"] is True and tr.a["rearm"]["why"] == "PUSHBACK"
    assert tr.a["mg"]["done"] is False and tr.a["mg"]["be_done"] is False  # trade 1 alive
    # the stop-hunt beyond the far edge (SL 2396.00 NOT touched), then the retest confirms
    OFF = 100000
    _warmup(runner, bars, B + OFF - 2000)
    seq2 = [(B + OFF, 2400.80), (B + OFF + 3000, 2400.30), (B + OFF + 5000, 2399.90),
            (B + OFF + 7000, 2399.50), (B + OFF + 9000, 2399.70), (B + OFF + 10000, 2399.95),
            (B + OFF + 11000, 2400.25), (B + OFF + 12000, 2400.35), (B + OFF + 13000, 2400.30),
            (B + OFF + 14000, 2400.45), (B + OFF + 15500, 2400.50)]
    tickets = [r for r in _feed(runner, bars, seq2) if r["candidate_exec_price"]]
    assert len(tickets) == 1  # exactly ONE second ticket
    t2 = tickets[0]
    assert t2["outbox_id"] == f"ABX:{zk}:R2:C"
    assert "pengesa e parë ktheu çmimin në zonë" in t2["telegram_text"]  # trade 1 alive
    assert tr.a["rearm"]["used"] is True
    prev = tr.a["rearm"]["prev_mg"]
    assert prev["oid"] == f"ABX:{zk}:C" and prev["done"] is False  # trade 1 kept
    assert tr.a["mg"]["oid"] == f"ABX:{zk}:R2:C"  # trade 2 is the live one

    db.update_outbox_state(f"ABX:{zk}:R2:C", "SENT", B + OFF + 18000,
                           dispatch_ts_ms=B + OFF + 18000)
    rows3 = _feed(runner, bars, [(B + OFF + 70000, 2395.90)])  # both SLs hit: 2 alerts, ids apart
    kinds3 = sorted(r["outbox_id"].rsplit(":", 1)[-1] for r in rows3
                    if "LATECONF" not in r["outbox_id"])
    assert kinds3 == ["SLHIT", "T2SLHIT"]
