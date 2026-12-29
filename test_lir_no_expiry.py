"""/lir & /mes: setups NEVER expire by clock — a zone dies only via invalidation, SL/TP
or supersession by the next analysis. /vjeter keeps the strict valid_until expiry."""
from pathlib import Path

from test_lir_zone_models import _contract, _db, _insert_setup, _live_cfg, _tick, T0
from zf_v6 import mode_store, zone_models


def _run_expiry(tmp_path: Path, mode: str):
    mode_store.configure(tmp_path / f"mode-{mode}")
    try:
        mode_store.set_mode(mode, T0)
        db = _db(tmp_path / f"db-{mode}")
        contract = _contract(valid_until_ms=T0 - 1)  # already past due
        _insert_setup(db, contract, engine_status="NEEDS_REANALYSIS", now_ms=T0)
        runner = zone_models.ZoneModelRunner(db, _live_cfg())
        runner.sync(T0)
        rows = runner.on_tick("XAUUSD", _tick(2401.0, 2401.1, T0), {"M1": [], "M5": []},
                              T0, connected=True)
        key = zone_models.zone_key_of(contract["identity"]["setup_id"], 1)
        return rows, key, runner
    finally:
        mode_store.configure(None)


def test_vjeter_still_expires(tmp_path):
    rows, key, runner = _run_expiry(tmp_path, "vjeter")
    assert len(rows) == 1 and ":W:EXPIRED" in rows[0]["outbox_id"]
    assert "⌛ Zona skadoi" in rows[0]["telegram_text"]


def test_lir_never_expires(tmp_path):
    rows, key, runner = _run_expiry(tmp_path, "lir")
    assert rows == []                      # no expiry alert
    assert key in runner.zones             # zone still tracked


def test_mes_never_expires(tmp_path):
    rows, key, runner = _run_expiry(tmp_path, "mes")
    assert rows == []
    assert key in runner.zones


def test_unified_expired_flag_respects_lir(tmp_path):
    """The v6 contract gate: past-due valid_until means EXPIRED only outside /lir//mes."""
    mode_store.configure(tmp_path / "mode-u")
    try:
        from zf_v6.mode_store import lir_active
        for mode, want_expired in (("vjeter", True), ("lir", False), ("mes", False)):
            mode_store.set_mode(mode, T0)
            past_due = True
            assert (past_due and not lir_active()) is want_expired, mode
    finally:
        mode_store.configure(None)
