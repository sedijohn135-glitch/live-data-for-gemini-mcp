"""Task 23C — the operator-authorized FULL reset as a private Telegram command.

Deterministic SYNTHETIC fixtures only. Zero production access, zero production writes, zero real
Telegram, zero live broker calls, zero order code. Every assertion runs against a throwaway temp
DATA_DIR built by the test itself.

Covers:
(a) the command is refused for every unauthorized caller (other chat, other sender, group chat, bot
    sender, malformed chat id) - nothing is deleted and no reply leaks;
(b) `/fshije PO` without a preceding `/fshije` preview REFUSES and deletes nothing; malformed
    arguments are rejected;
(c) the `/fshije` preview is strictly read-only - it reports the real counts and deletes nothing;
(d) the confirmed reset empties EVERY application table in the right order (foreign keys on
    zf_setups, PRAGMA foreign_keys=ON) while `schema_migrations` is KEPT and the schema the
    application's own migrations built stays intact: integrity_check ok, schema_version 5;
(e) the legacy setup/monitoring/notification boxes are emptied IN PLACE - the very dict object the
    live confirmation loop holds is emptied, so its stale outbox can no longer be delivered;
(f) broker credentials and the Telegram anti-replay offsets are preserved byte-for-byte;
(g) after the reset NO stale notification can be dispatched (announce queues nothing, the outbox is
    empty, zero Telegram sends) and the monitoring JSONL logs are removed;
(h) the operating mode, `live_enter_now`, news settings and environment are UNCHANGED - the command
    never enables LIVE, never changes the mode and never registers anything;
(i) running the reset twice is harmless and the preview/confirm window expires.

Run: python test_full_reset_command.py
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="zf_full_reset_")
os.environ["DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["ZF_V6_DB_PATH"] = os.path.join(_TMP, "data", "zf_v6.db")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main                                                        # noqa: E402
import telegram_commands as commands                              # noqa: E402
import v6                                                          # noqa: E402
import old                                                         # noqa: E402
import confirmation                                                # noqa: E402
from zf_v6 import full_reset as fr                                # noqa: E402
from zf_v6.config import load_config                              # noqa: E402
from zf_v6.db import ZFDatabase                                   # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline             # noqa: E402

NOW = int(time.time() * 1000)
CHAT = "1"


def _seed_database(db):
    """One row in zf_setups plus a child row in every FK-carrying table (synthetic, temp dir only)."""
    conn = db.conn
    conn.execute(
        "INSERT INTO zf_setups(setup_id,setup_version,strategy_version,contract_version,symbol,side,"
        "engine_status,created_at_ms,valid_until_ms,updated_at_ms,contract_json,state_json)"
        " VALUES('OLD-1',1,'v6.1','1','XAUUSD','SHORT','WATCHING',?,?,?,'{}','{}')",
        (NOW, NOW + 3_600_000, NOW))
    conn.execute("INSERT INTO zf_agent_reports(setup_id,setup_version,snapshot_ts_ms,policy_version,"
                 "reports_json,created_at_ms) VALUES('OLD-1',1,?,'p1','{}',?)", (NOW, NOW))
    conn.execute("INSERT INTO zf_events(event_key,setup_id,setup_version,event_type,event_ts_ms,"
                 "payload_json,created_at_ms) VALUES('k1','OLD-1',1,'REGISTERED',?,'{}',?)", (NOW, NOW))
    conn.execute("INSERT INTO zf_signals(dedup_key,setup_id,setup_version,execution_event_key,symbol,side,mode,"
                 "executable_price,quote_side,sl,tp1,live_rr,spread,primary_model_id,primary_model_name,"
                 "execution_method,trigger_summary,collection_grade,conviction,confirmation_ts_ms,"
                 "signal_ts_ms,telegram_text,created_at_ms,evidence_json)"
                 " VALUES('d1','OLD-1',1,'e1','XAUUSD','SHORT','paper',2652.0,'BID',2660.0,2640.0,2.0,0.3,"
                 "'M1','Model 1','LIMIT','t','A','HIGH',?,?,'text',?,'{}')", (NOW, NOW, NOW))
    conn.execute("INSERT INTO zf_outbox(dedup_key,setup_id,setup_version,symbol,side,mode,state,attempts,"
                 "telegram_text,valid_entry_low,valid_entry_high,candidate_exec_price,quote_side,"
                 "confirmation_ts_ms,first_eligible_event_ts_ms,created_at_ms,updated_at_ms)"
                 " VALUES('od1','OLD-1',1,'XAUUSD','SHORT','paper','PENDING',0,'text',2650.0,2655.0,2652.0,"
                 "'BID',?,?,?,?)", (NOW, NOW, NOW, NOW))


def _dirty_state():
    """A state.json holding every legacy setup / monitoring / notification box, plus credentials."""
    return {
        "ctrader_tokens": {"access": "SYNTHETIC_ACCESS", "refresh": "SYNTHETIC_REFRESH", "env_refresh": "OLD"},
        "telegram_checked": "synthetichash0000",
        "telegram_update_offset": 987654321,
        "setups": {"XAUUSD": {"symbol": "XAUUSD", "status": "waiting", "created": NOW}},
        "journal": [{"symbol": "XAUUSD", "kind": "v6", "status": "watching", "created": NOW}],
        "last_report": NOW - 30 * 86_400_000,
        "hybrid": {"seen": {"x": NOW}, "fires": [NOW], "sweeps": [], "open": []},
        "spreads": {"12": [0.25, 400]},
        "hybrid_report": "2026-W51",
        "v11_alarms": {"XAUUSD": {"until": NOW + 3_600_000, "plans": [{"met": []}], "checked": NOW, "digits": 2}},
        "v6": {"watches": {"XAUUSD": {"id": "W1", "scenarios": [], "until": NOW + 3_600_000}}, "sent": ["k1"]},
        "v13": {"setups": [{"symbol": "BTCUSD", "status": "ACTIVE"}], "outbox": [[NOW, "STALE V13"]]},
        "confirm": {
            "records": {"S1:1": {"id": "S1:1", "setup": {
                "setupId": "S1:1", "symbol": "XAUUSD", "source": "MASTER_V6", "timestamp": NOW, "digits": 2,
                "direction": "SHORT", "zoneLow": 2650.0, "zoneHigh": 2655.0, "entry": 2652.0, "stopLoss": 2660.0,
                "takeProfits": [2640.0], "invalidation": 2662.0},
                "state": "WAITING_FOR_ZONE_TOUCH", "announced": False, "enterSent": False,
                "sent": 0, "lastSent": 0, "history": []}},
            "outbox": [[NOW, "STALE ENTER NOW"], [NOW, "STALE FOLLOW-UP"]],
            "ledger": {"Final": [3, 1]},
            "score": {"entered": [5, 2], "skipped": [1, 0], "r": 4.2, "closed": 7},
            "daily": {"d": {"losses": 2}}, "monthly": {"m": {"n": 9}}, "files": {"a": 1},
            "unifiedCorrelationIds": ["S1:1:v1"]},
        "telegram_archive": {"S1:1": [{"at": NOW, "text": "old"}]},
    }


def _reset_runtime():
    """Rebuild the throwaway DATA_DIR: a real migrated DB with rows + a dirty state.json + the logs."""
    data = Path(os.environ["DATA_DIR"])
    data.mkdir(parents=True, exist_ok=True)
    for name in ("zf_v6.db", "zf_v6.db-wal", "zf_v6.db-shm", "confirmation.jsonl", "hybrid.jsonl"):
        p = data / name
        if p.exists():
            p.unlink()
    (data / "state.json").write_text(json.dumps(_dirty_state()), encoding="utf-8")
    (data / "confirmation.jsonl").write_text('{"event":"register"}\n', encoding="utf-8")
    (data / "hybrid.jsonl").write_text('{"event":"candidate"}\n', encoding="utf-8")
    main.DATA = data
    main.STATE_FILE = data / "state.json"
    main.state.clear()
    main.state.update({k: v for k, v in json.loads(main.STATE_FILE.read_text()).items() if k in main.STATE_KEYS})
    main.state.setdefault("setups", {})
    main.state.setdefault("journal", [])
    v6.ensure_state(main.state)
    old.ensure_state(main.state, "v13")
    confirmation.ensure_state(main.state)
    main._ZF_RUNTIME.update({"engine": None, "db": None, "config": None, "init_error": None,
                             "queue": None, "cache": None, "outbox": None, "post_signal": None,
                             "latency": None, "wakeup": None, "dispatch_wakeup": None})
    cfg = load_config(data)
    os.environ["ZF_V6_DB_PATH"] = cfg.db_path
    db = ZFDatabase(cfg.db_path)
    UnifiedV6Pipeline(db, cfg)          # runs the application's own migrations
    _seed_database(db)
    db.close()
    main._full_reset_armed["at"] = 0
    return data


def _update(text, chat=CHAT, sender=CHAT, kind="private", bot=False):
    return {"update_id": 42, "message": {"chat": {"id": int(chat) if str(chat).isdigit() else 1, "type": kind},
                                         "from": {"id": int(sender) if str(sender).isdigit() else 1, "is_bot": bot},
                                         "text": text}}


class FullResetCommand(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = _reset_runtime()
        self.sent = []

    async def send(self, text):
        self.sent.append(text)
        return True

    async def _dispatch(self, text, chat=CHAT, sender=CHAT, kind="private", bot=False, chat_id=CHAT):
        async def _clear_v6(symbol):
            return "cleared"

        async def _clear_v13(symbol):
            return "cleared"
        await commands.handle(_update(text, chat=chat, sender=sender, kind=kind, bot=bot), chat_id,
                              main.state, _clear_v6, _clear_v13, self.send,
                              full_reset=main._run_full_reset)

    def _rows(self):
        db = ZFDatabase(load_config(self.data).db_path)
        try:
            return fr.database_counts(db)
        finally:
            db.close()

    # ---- (a) authorization -------------------------------------------------------------------
    async def test_unauthorized_callers_cannot_reset(self):
        before = self._rows()
        for kwargs in ({"chat": "999"}, {"sender": "999"}, {"kind": "group"}, {"bot": True}, {"chat_id": "@grp"}):
            self.sent.clear()
            await self._dispatch("/fshije", **kwargs)
            await self._dispatch("/fshije PO", **kwargs)
            assert not self.sent, f"unauthorized caller got a reply: {kwargs}"
        assert self._rows() == before, "an unauthorized caller changed the database"
        assert len(main.state["confirm"]["records"]) == 1
        assert not main._full_reset_armed["at"]

    # ---- (b) two-step confirmation ----------------------------------------------------------
    async def test_confirm_without_preview_refuses(self):
        before = self._rows()
        await self._dispatch("/fshije PO")
        assert len(self.sent) == 1 and "Asgjë nuk u fshi" in self.sent[0]
        assert self._rows() == before
        assert len(main.state["confirm"]["records"]) == 1
        assert len(main.state["confirm"]["outbox"]) == 2

    async def test_malformed_arguments_rejected(self):
        for text in ("/fshije jo", "/fshije PO tjetër"):
            self.sent.clear()
            await self._dispatch(text)
            assert len(self.sent) == 1 and "Përdor:" in self.sent[0]
            assert len(main.state["confirm"]["records"]) == 1

    async def test_confirm_window_expires(self):
        await self._dispatch("/fshije")
        assert main._full_reset_armed["at"]
        main._full_reset_armed["at"] -= main.FULL_RESET_CONFIRM_WINDOW_MS + 1
        before = self._rows()
        await self._dispatch("/fshije PO")
        assert "Asgjë nuk u fshi" in self.sent[-1]
        assert self._rows() == before

    # ---- (c) preview is read-only -----------------------------------------------------------
    async def test_preview_deletes_nothing_and_reports_real_counts(self):
        before = self._rows()
        legacy_before = fr.legacy_counts(main.state)
        await self._dispatch("/fshije")
        text = self.sent[0]
        assert "PARAPAMJE" in text and "asgjë nuk është fshirë ende" in text
        assert f"zf_setups={before['zf_setups']}" in text and f"schema_migrations={before['schema_migrations']}" in text
        assert f"confirm_records={legacy_before['confirm_records']}" in text
        assert self._rows() == before, "the preview changed the database"
        assert fr.legacy_counts(main.state) == legacy_before, "the preview changed state.json"
        assert main.state["ctrader_tokens"]["access"] == "SYNTHETIC_ACCESS"

    # ---- (d)(e)(f)(g)(h) the confirmed reset ------------------------------------------------
    async def test_confirmed_reset_clears_everything_safely(self):
        # The live confirmation loop holds a DIRECT reference to this very dict (confirmation.run:421).
        live_box = confirmation.ensure_state(main.state)
        assert id(live_box) == id(main.state["confirm"])
        cfg_before = load_config(self.data)
        mode_before = (cfg_before.operating_mode, cfg_before.mode, cfg_before.live_enter_now_enabled)
        news_before = os.environ.get("ZF_V6_REQUIRE_NEWS_CALENDAR")

        await self._dispatch("/fshije")
        await self._dispatch("/fshije PO")
        out = "\n".join(self.sent)
        assert "FSHIRJA E PLOTË — përfundoi." in out

        # (d) every application table empty, migrations kept, schema still valid
        counts = self._rows()
        for table in fr.APP_TABLES_DELETE_ORDER:
            assert counts[table] == 0, f"{table} not empty: {counts}"
        assert counts["schema_migrations"] == 5, "schema_migrations must be KEPT"
        assert "integrity_check=ok" in out and "schema_version=5" in out
        db = ZFDatabase(load_config(self.data).db_path)
        try:
            assert fr.database_integrity(db) == ("ok", 5)
            assert db.migrate() == [], "migrations must be idempotent after the reset"
        finally:
            db.close()

        # (e) the live loop's own dict object is the SAME object and is now empty
        assert id(live_box) == id(main.state["confirm"]), "the confirm box object was replaced"
        assert dict(live_box["records"]) == {} and list(live_box["outbox"]) == []
        assert dict(main.state["setups"]) == {} and list(main.state["journal"]) == []
        assert main.state["v6"] == {"watches": {}, "sent": []}
        assert main.state["v13"] == {"setups": [], "outbox": []}
        assert main.state["v11_alarms"] == {} and main.state["spreads"] == {}
        assert main.state["hybrid"] == {"seen": {}, "fires": [], "sweeps": [], "open": []}
        assert "last_report" not in main.state and "hybrid_report" not in main.state
        assert "telegram_archive" not in main.state
        assert main.state["confirm"]["score"] == {"entered": [0, 0], "skipped": [0, 0], "r": 0.0, "closed": 0}
        assert "unifiedCorrelationIds" not in main.state["confirm"]

        # (f) credentials and anti-replay preserved byte-for-byte
        assert main.state["ctrader_tokens"] == {"access": "SYNTHETIC_ACCESS", "refresh": "SYNTHETIC_REFRESH",
                                                "env_refresh": "OLD"}
        assert main.state["telegram_checked"] == "synthetichash0000"
        assert main.state["telegram_update_offset"] == 987654321
        on_disk = json.loads(main.STATE_FILE.read_text())
        assert on_disk["ctrader_tokens"]["access"] == "SYNTHETIC_ACCESS"
        assert on_disk["telegram_update_offset"] == 987654321

        # (g) no stale notification can be dispatched and the monitoring logs are gone
        assert not (self.data / "confirmation.jsonl").exists()
        assert not (self.data / "hybrid.jsonl").exists()
        sent_now = []

        async def _capture(text):
            sent_now.append(text)
            return True
        queued = confirmation.announce(main.state["confirm"], main.now_ms(), confirmation.config.settings())
        if main.state["confirm"]["outbox"]:
            await confirmation.flush(main.state["confirm"], main.now_ms(), _capture, main.save)
        assert not queued and not sent_now, "a stale notification would still be delivered"
        assert "Asnjë njoftim i vjetër nuk është në radhë" in out

        # (h) nothing about the operating mode, LIVE or the news configuration changed
        cfg_after = load_config(self.data)
        assert (cfg_after.operating_mode, cfg_after.mode, cfg_after.live_enter_now_enabled) == mode_before
        assert cfg_after.live_enter_now_enabled is False
        assert os.environ.get("ZF_V6_REQUIRE_NEWS_CALENDAR") == news_before
        assert "nuk u ndryshua mënyra e punës dhe LIVE mbetet siç ishte" in out
        # the database path is unchanged and still the configured one
        assert Path(cfg_after.db_path) == Path(cfg_before.db_path)

    # ---- (i) idempotency --------------------------------------------------------------------
    async def test_running_twice_is_harmless(self):
        for _ in range(2):
            await self._dispatch("/fshije")
            await self._dispatch("/fshije PO")
            assert self._rows()["schema_migrations"] == 5
        assert main.state["ctrader_tokens"]["access"] == "SYNTHETIC_ACCESS"
        assert main.state["telegram_update_offset"] == 987654321
        assert fr.legacy_counts(main.state)["confirm_records"] == 0

    async def test_reset_helper_is_callable_and_reports_counts(self):
        db = ZFDatabase(load_config(self.data).db_path)
        try:
            res = fr.reset_database(db)
            assert res["integrity_check"] == "ok" and res["schema_version"] == 5
            assert sum(res["deleted"].values()) >= 5, "seeded rows should have been deleted"
            assert res["after"]["zf_setups"] == 0 and res["after"]["schema_migrations"] == 5
        finally:
            db.close()
        before = fr.legacy_counts(main.state)
        out = fr.reset_legacy_state(main.state, v6, old, confirmation)
        assert out["before"] == before and out["after"]["confirm_records"] == 0
        assert set(out["kept"]) == {"ctrader_tokens", "telegram_checked", "telegram_update_offset"}
        assert fr.remove_runtime_logs(self.data) == ["confirmation.jsonl", "hybrid.jsonl"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
