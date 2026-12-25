"""A dead sweep (no displacement) must not block a later one; the earliest sweep that displaces wins."""
from zf_v6 import collection as c


def fake(monkeypatch, sweeps, displaced):
    def sweep(bars, side, levels, min_ts, *a):
        ts = next((t for t in sweeps if t >= min_ts), None)
        return {"status": "PASS" if ts else "PENDING", "confirmed": ts is not None, "sweep_ts_ms": ts,
                "sweep_extreme": None if ts is None else c.Decimal(110 if ts == sweeps[0] else 105),
                "shadow_delta": {}, "detail": ""}

    def disp(bars, side, after, *a, **k):
        ok = after in displaced
        return {"status": "PASS" if ok else "PENDING", "confirmed": ok,
                "displacement_ts_ms": after + 1 if ok else None, "detail": ""}

    monkeypatch.setattr(c, "_check_sweep", sweep)
    monkeypatch.setattr(c, "_check_displacement", disp)
    col = {"sweep_timeframe": "M5", "required_sweep_levels": ["100"], "shadow_delta_requirement": {},
           "rejection_definition": {}, "displacement_timeframe": "M5", "displacement_definition": {},
           "displacement_candle_window": [1, 3], "mss_timeframe_operator": "ANY_OF",
           "mss_timeframes": ["M5"], "mss_reference_rule": {}}
    contract = {"collection_requirements": col, "original_levels": {},
                "identity": {"side": "SHORT", "created_at_ms": 0}}
    return c.evaluate_collection(contract, {}, htf_aligned=True)


def test_later_sweep_replaces_dead_one(monkeypatch):
    r = fake(monkeypatch, [10, 50], {50})
    assert r["sweep"]["sweep_ts_ms"] == 50 and r["displacement"]["confirmed"]
    assert r["sweep_extreme"] == "110"  # SL check still uses the worst extreme


def test_first_displaced_sweep_wins(monkeypatch):
    assert fake(monkeypatch, [10, 50], {10, 50})["sweep"]["sweep_ts_ms"] == 10


def test_newest_sweep_waits_for_displacement(monkeypatch):
    r = fake(monkeypatch, [10, 50], set())
    assert r["sweep"]["sweep_ts_ms"] == 50 and not r["displacement"]["confirmed"]


def test_no_sweep(monkeypatch):
    r = fake(monkeypatch, [], set())
    assert not r["sweep"]["confirmed"] and not r["displacement"]["confirmed"]
