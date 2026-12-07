"""Automated test suite for MULTISNIPER07 v6.0 (v6.py, main.py bridge, skill/master-v6/SKILL.md):
python test_v6.py  (no live cTrader or Telegram credentials needed)."""
import asyncio
import hashlib
import io
import json
import logging
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

import yaml

TEMP_DATA = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TEMP_DATA
os.environ["NEWS_URL"] = "off"

import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

import main  # noqa: E402
import v11  # noqa: E402
import v6  # noqa: E402
from ctrader import CTraderError  # noqa: E402

REPO = Path(__file__).parent
MIN, P5 = 60_000, 300_000
sent: list[str] = []


async def fake_telegram(text: str) -> bool:
    sent.append(text)
    return True


ORIG_TELEGRAM = main.telegram
main.telegram = fake_telegram


class FakeCT:
    live, account, error = True, {"traderLogin": 77}, None
    ids = {"XAUUSD": 1, "BTCUSD": 2, "EURUSD": 3}

    def __init__(self):
        self.ready = asyncio.Event()
        self.ready.set()
        self.prices = {
            1: {"bid": 2650.00, "ask": 2650.30},
            2: {"bid": 95000.00, "ask": 95015.00},
            3: {"bid": 1.05500, "ask": 1.05512},
        }
        self.data: dict[str, list] = {}
        self.symbols = dict(self.ids)

    async def symbol(self, name: str):
        if name not in self.ids:
            raise CTraderError("SYMBOL_NOT_FOUND", name)
        return self.ids[name], (5 if name == "EURUSD" else 2)

    async def bars(self, name: str, tf: str, count: int):
        return self.data.get(tf, [])[-count:]

    async def range_bars(self, name: str, tf: str, start: int, end: int):
        return [b for b in self.data.get(tf, []) if start <= b[0] < end]

    async def all_time_high(self, name: str):
        return 4500.0


def et_ms(h: int, m: int, d: date = date(2026, 12, 3)) -> int:
    return v11.at_et(d, h * 60 + m)


def reset_state():
    sent.clear()
    v6._INFLIGHT_KEYS.clear()
    main.HISTORY.clear()
    main.state["v6"] = {"watches": {}, "sent_ids": [], "history": []}
    main.save()


# ---------- 1. Master V6 Prompt Integrity ----------

def check_master_v6_integrity():
    skill_path = REPO / "skill" / "master-v6" / "SKILL.md"
    content = skill_path.read_text(encoding="utf-8")
    marker = "# 🎯 MULTISNIPER07 v6.0 — MASTER PROMPT FINAL"
    assert marker in content, "Canonical Master V6 header missing"
    current_body = content[content.index(marker):]

    head_content = subprocess.check_output(
        ["git", "show", "HEAD:skill/master-v6/SKILL.md"], cwd=REPO, text=True
    )
    expected_body = head_content[head_content.index(marker):]
    assert hashlib.sha256(current_body.encode()).hexdigest() == hashlib.sha256(expected_body.encode()).hexdigest(), (
        "Canonical MULTISNIPER07 v6.0 Master Prompt body was altered!"
    )
    # Verify additions contain Live Data, Scenario A/B, and the Railway watch_v6 bridge
    additions = content[:content.index(marker)]
    for req in ("get_market_data", "🅰️ SKENARI", "🅱️ SKENARI", "watch_v6", 'mode="no_trade"', 'mode="zero_float"'):
        assert req in additions, f"Missing {req} in SKILL.md ADDITIONS"


# ---------- 2. Module 00 Time Gate ----------

def check_time_gate():
    london = v6.time_gate(et_ms(3, 15))
    assert london["kill_zone_active"] and not london["ny_lunch"] and "London Silver Bullet" in london["kill_zone"]

    lunch = v6.time_gate(et_ms(12, 25))
    assert lunch["ny_lunch"] and not lunch["kill_zone_active"] and lunch["kill_zone"] == "LUNCH NO-TRADE"

    # Iron Rule 9: 15:30 ET (3:30 PM) is Last Hour, NEVER Silver Bullet
    last_hr = v6.time_gate(et_ms(15, 30))
    assert "Silver Bullet" not in last_hr["kill_zone"] and "Last Hour" in last_hr["kill_zone"]

    # Macro +/- 10 min around 09:50-10:10 ET
    ny_open_macro = v6.time_gate(et_ms(9, 55))
    assert ny_open_macro["macro"].startswith("AKTIVE:") and "NY Open 10:00" in ny_open_macro["macro"]


# ---------- 3. Pre-Registration Validation Engine ----------

async def check_input_validation():
    reset_state()
    main.ct = FakeCT()
    base_short = dict(
        a_side="SHORT", a_name="BSL Sweep + Breaker", a_zone_low=2658.0, a_zone_high=2662.0,
        a_timeframe="M15", a_pda="Breaker", a_trigger="any_ltf", a_model="20 — Breaker",
        a_entry=2659.0, a_sl=2664.0, a_tp1=2647.0, a_tp2=2635.0,
    )

    # SL inside zone -> rejected
    for kwargs, err_part in [
        ({**base_short, "a_sl": 2661.0}, "strictly above zone_high"),
        ({**base_short, "a_zone_low": 2665.0, "a_zone_high": 2662.0}, "zone_low"),
        ({**base_short, "a_tp1": 2655.0, "a_tp2": 0.0}, "below Master V6 minimum 1:2"),
        ({**base_short, "a_zone_high": 2659.2, "a_entry": 2659.0, "a_sl": 2659.5}, "below the minimum 1.00"),
        # Same-side Scenario A and B -> rejected
        ({**base_short, "b_side": "SHORT", "b_zone_low": 2670.0, "b_zone_high": 2673.0,
          "b_entry": 2671.0, "b_sl": 2675.0, "b_tp1": 2655.0}, "opposite sides"),
        # Zero Float with Conviction C -> rejected (Master V6 07.E / CHECK 4)
        ({"mode": "zero_float", "conviction": "C", "trap_score": 8, **base_short}, "conviction A or B"),
        # Zero Float with low Trap Score < 7 -> rejected
        ({"mode": "zero_float", "conviction": "A", "trap_score": 5, **base_short}, "Trap Score 7-9/9"),
    ]:
        try:
            await main._run_watch_v6("XAUUSD", **kwargs)
            raise AssertionError(f"Expected validation failure for {err_part}")
        except (ValueError, ToolError) as e:
            assert err_part in str(e), (err_part, str(e))

    # BTCUSD SL min $50 check (07.D)
    try:
        await main._run_watch_v6(
            "BTCUSD", mode="no_trade", a_side="LONG", a_zone_low=94560.0, a_zone_high=94600.0,
            a_entry=94580.0, a_sl=94550.0, a_tp1=94800.0,  # sl < zone_low, risk = $30 < $50 min
        )
        raise AssertionError("Expected BTCUSD SL min $50 failure")
    except (ValueError, ToolError) as e:
        assert "50.00" in str(e), str(e)

    # Equilibrium TP1 (1.4R) allowed when TP2/DOL >= 2.0R (Iron Rule 24)
    res = await main._run_watch_v6(
        "XAUUSD", mode="no_trade", dol=2630.0,
        a_side="SHORT", a_zone_low=2658.0, a_zone_high=2662.0, a_timeframe="M15", a_pda="OB",
        a_entry=2659.0, a_sl=2664.0, a_tp1=2652.0, a_tp2=2635.0,  # TP1=1.4R, TP2=4.8R
    )
    assert "Scenario A (SHORT" in res and "RR 1:4.80" in res, res


# ---------- 4. Anti-False-Confirmation Engine ----------

async def check_no_false_confirmations():
    reset_state()
    main.ct = fake = FakeCT()
    t0 = et_ms(9, 30)  # 09:30 NY ET (RTH Open, valid session)

    # Arm LONG Scenario A at 2640.00-2642.00, entry 2641.50, SL 2638.00, TP1 2650.00, TP2 2656.00
    fake.prices[1] = {"bid": 2646.00, "ask": 2646.30}
    sc = v6.validate_scenario(
        "A", "XAUUSD", "no_trade", "LONG", "Discount Bull OB", 2640.0, 2642.0, "M15", "OB",
        "any_ltf", "19 — CISD", 2641.5, 2638.0, 2650.0, 2656.0, 0.0, 0.0, "",
        2646.0, 2646.3, 2, t0,
    )
    sc["created"] = t0
    exp = t0 + 12 * 3_600_000

    # Pre-history baseline candles (ATR ~ 1.0)
    pre_m1 = [(t0 - (15 - i) * MIN, 2646.0, 2646.6, 2645.6, 2646.1, 10) for i in range(15)]
    pre_m5 = [(t0 - (15 - i) * P5, 2646.0, 2647.0, 2645.0, 2646.2, 50) for i in range(15)]

    # Case A: Pre-touch bullish MSS above 2646.6 BEFORE price ever touched 2640-2642 (Iron Rule 13) -> None
    m1_pre_mss = pre_m1 + [(t0, 2646.1, 2648.5, 2646.0, 2648.2, 20)]
    assert v6.evaluate_scenario("XAUUSD", dict(sc), m1_pre_mss, pre_m5, 2648.0, 2648.3, t0 + MIN, exp) is None

    # Case B: Raw zone touch (bearish knife into 2641.0, closes bearish at 2641.1, weak lower wick) -> None!
    knife = pre_m1 + [
        (t0, 2645.5, 2645.6, 2643.0, 2643.2, 15),
        (t0 + MIN, 2643.2, 2643.3, 2640.8, 2641.0, 20),  # touches 2640-2642, closes bearish, wick=0.2 < 3x body
    ]
    sc_knife = dict(sc)
    assert v6.evaluate_scenario("XAUUSD", sc_knife, knife, pre_m5, 2641.0, 2641.3, t0 + 2 * MIN, exp) is None
    assert sc_knife["touch_t"] == t0 + MIN  # touch recorded, but NOT confirmed!

    # Case C: Forming (*) candle has a massive Shadow Delta wick, NOT closed yet (bar_open + MIN > now) -> None!
    forming_spike = knife + [
        (t0 + 2 * MIN, 2641.0, 2642.5, 2638.8, 2642.2, 30),  # closes at t0 + 3*MIN, so at t0 + 2*MIN + 30s still open!
    ]
    assert v6.evaluate_scenario("XAUUSD", dict(sc_knife), forming_spike, pre_m5, 2641.9, 2642.2, t0 + 2 * MIN + 30_000, exp) is None

    # Case D: Trigger candle during NY Lunch (12:00-13:00 NY ET) -> Module 00 Binary Gate blocks confirmation!
    lunch_t = et_ms(12, 10)
    sc_lunch = dict(sc, created=lunch_t - 5 * MIN, checked_bar=lunch_t - 5 * MIN)
    lunch_bars = [(lunch_t - (15 - i) * MIN, 2644.0, 2644.5, 2643.5, 2644.0, 10) for i in range(15)] + [
        (lunch_t, 2641.5, 2641.8, 2639.0, 2641.7, 25),  # 4x Shadow Delta wick, but inside 12:10 ET NY Lunch!
    ]
    assert v6.evaluate_scenario("XAUUSD", sc_lunch, lunch_bars, pre_m5, 2641.5, 2641.8, lunch_t + 2 * MIN, exp) is None

    # Case E: Overextended explosive displacement arms Regime 2 (retest_armed with Limit/Breaker level & RR >= 1:2.0),
    # then confirms cleanly (retest_confirmed) on pullback without chasing Market!
    sc_pull = dict(sc)
    # Touch at t0+1m (low 2640.8), swing high at t0+2m (2643.8 > 2643.4), higher low t0+3m (2641.2), MSS at t0+4m!
    seq = pre_m1 + [
        (t0, 2645.5, 2645.6, 2643.0, 2643.2, 15),
        (t0 + MIN, 2643.2, 2643.4, 2640.8, 2641.5, 20),      # touches zone 2640-2642
        (t0 + 2 * MIN, 2641.5, 2643.8, 2641.3, 2643.0, 12),  # post-touch swing high 2643.8
        (t0 + 3 * MIN, 2643.0, 2643.1, 2641.2, 2641.4, 12),  # higher low 2641.2
        (t0 + 4 * MIN, 2641.4, 2646.2, 2641.3, 2646.0, 35),  # strong displacement + MSS above 2643.8!
    ]
    # Live quote overextended at 2646.50 (5.0 pts above 2641.50 entry, risk=3.5 -> chased!) -> arms Limit retest!
    assert v6.evaluate_scenario("XAUUSD", sc_pull, seq, pre_m5, 2646.2, 2646.5, t0 + 5 * MIN, exp) == "retest_armed"
    assert sc_pull["status"] == "awaiting_retest" and sc_pull["retest_level"] is not None and sc_pull["live_rr"] >= 2.0
    # Next minute price retraces into FVG/Breaker at 2642.20 / 2642.50 -> confirms retest cleanly without chasing!
    assert v6.evaluate_scenario("XAUUSD", sc_pull, seq, pre_m5, 2642.2, 2642.5, t0 + 6 * MIN, exp) == "retest_confirmed"
    assert sc_pull["status"] == "confirmed" and "MSS/CHoCH" in sc_pull["reason"], sc_pull["reason"]

    # Case F: Slow grind break (< 1.5x ATR, no FVG) does NOT falsely confirm MSS!
    grind = pre_m1 + [
        (t0, 2645.5, 2645.6, 2643.0, 2643.2, 15),
        (t0 + MIN, 2643.2, 2643.4, 2641.5, 2641.8, 10),
        (t0 + 2 * MIN, 2641.8, 2642.2, 2641.7, 2642.0, 10),  # tiny swing high 2642.2
        (t0 + 3 * MIN, 2642.0, 2642.05, 2641.8, 2641.9, 10),
        (t0 + 4 * MIN, 2641.9, 2642.3, 2641.85, 2642.25, 10),  # 0.45 range < 1.5x ATR, no FVG -> slow grind!
    ]
    sc_grind = dict(sc, trigger="mss")
    assert v6.evaluate_scenario("XAUUSD", sc_grind, grind, pre_m5, 2642.1, 2642.4, t0 + 5 * MIN, exp) is None


# ---------- 5. Scenario A & B Preservation, Independence, Persistence & Deduplication ----------

async def check_scenario_ab_and_persistence():
    reset_state()
    main.ct = fake = FakeCT()
    t0 = et_ms(8, 30)  # 08:30 NY ET (NY Pre-Open PRIME)
    fake.prices[1] = {"bid": 2650.00, "ask": 2650.30}

    # Register BOTH Scenario A (SHORT at 2658-2662) and Scenario B (LONG at 2632-2635, EQ TP1=2645 < current Bid 2650!)
    orig_now = main.now_ms
    main.now_ms = lambda: t0
    try:
        reply = await main._run_watch_v6(
            "XAUUSD",
            mode="no_trade",
            dol=2620.0,
            trap_score=6,
            conviction="B",
            gate_failed="Collection Gate 2/3",
            a_side="SHORT", a_name="BSL Sweep Breaker", a_zone_low=2658.0, a_zone_high=2662.0,
            a_timeframe="M15", a_pda="Breaker", a_trigger="any_ltf", a_model="20 — Breaker",
            a_entry=2659.5, a_sl=2664.5, a_tp1=2645.0, a_tp2=2620.0,
            b_side="LONG", b_name="SSL Sweep OB", b_zone_low=2632.0, b_zone_high=2635.0,
            b_timeframe="M15", b_pda="OB", b_trigger="any_ltf", b_model="4 — Turtle Soup",
            b_entry=2634.0, b_sl=2629.5, b_tp1=2645.0, b_tp2=2662.0,
        )
        assert "Scenario A (SHORT" in reply and "Scenario B (LONG" in reply, reply

        # Idempotent duplicate call from Gemini -> same fingerprint, no duplicate side effects
        reply2 = await main._run_watch_v6(
            "XAUUSD",
            mode="no_trade",
            dol=2620.0,
            trap_score=6,
            conviction="B",
            gate_failed="Collection Gate 2/3",
            a_side="SHORT", a_name="BSL Sweep Breaker", a_zone_low=2658.0, a_zone_high=2662.0,
            a_timeframe="M15", a_pda="Breaker", a_trigger="any_ltf", a_model="20 — Breaker",
            a_entry=2659.5, a_sl=2664.5, a_tp1=2645.0, a_tp2=2620.0,
            b_side="LONG", b_name="SSL Sweep OB", b_zone_low=2632.0, b_zone_high=2635.0,
            b_timeframe="M15", b_pda="OB", b_trigger="any_ltf", b_model="4 — Turtle Soup",
            b_entry=2634.0, b_sl=2629.5, b_tp1=2645.0, b_tp2=2662.0,
        )
        assert reply == reply2

        # Verify persistent state written on disk contains BOTH A and B
        disk = json.loads(main.STATE_FILE.read_text(encoding="utf-8"))
        assert set(disk["v6"]["watches"]["XAUUSD"]["scenarios"]) == {"A", "B"}

        # Step 1: M5 candle closes ABOVE Scenario A's SL (2664.50) -> Scenario A invalidates ONCE, Scenario B stays watching!
        base_m1 = [(t0 - (15 - i) * MIN, 2650.0, 2650.8, 2649.5, 2650.2, 10) for i in range(15)]
        base_m5 = [(t0 - (15 - i) * P5, 2650.0, 2651.5, 2649.0, 2650.5, 50) for i in range(15)]
        fake.data["M1"] = base_m1 + [(t0, 2658.0, 2666.0, 2657.5, 2665.5, 40)]
        fake.data["M5"] = base_m5 + [(t0, 2655.0, 2666.0, 2654.5, 2665.2, 100)]  # M5 close 2665.2 > 2664.5 SL!
        fake.prices[1] = {"bid": 2665.10, "ask": 2665.40}

        await main.v6_step(t0 + P5 + 5_000)
        assert len(sent) == 1, sent
        assert "⛔ MULTISNIPER07 v6.0 — 🅰️ Skenari A U ANULUA (XAUUSD)" in sent[0], sent[0]
        assert "Skenari B (LONG 2632.00–2635.00) mbetet në monitorim aktiv." in sent[0], sent[0]

        # Re-run v6_step -> NO duplicate invalidation message!
        await main.v6_step(t0 + P5 + 25_000)
        assert len(sent) == 1

        # Simulate a full Railway server restart: reload state from STATE_FILE on disk!
        reloaded = {k: v for k, v in main.load_state().items() if k in main.STATE_KEYS}
        v6.ensure_state(reloaded)
        main.state.clear()
        main.state.update(reloaded)
        assert main.state["v6"]["watches"]["XAUUSD"]["scenarios"]["A"]["status"] == "invalidated"
        assert main.state["v6"]["watches"]["XAUUSD"]["scenarios"]["B"]["status"] == "watching"

        # Step 2: Price drops into Scenario B's discount zone 2632-2635 (even though initial Bid 2650 was > EQ TP1 2645!)
        # Prints a 4.5x Shadow Delta stop-hunt wick to 2631.20 (M5 body stays > 2629.50 SL, so NOT invalidated!)
        t2 = t0 + 6 * P5
        main.HISTORY.clear()
        fake.data["M5"] = base_m5 + [
            (t0, 2655.0, 2666.0, 2654.5, 2665.2, 100),
            (t0 + P5, 2665.2, 2665.5, 2648.0, 2649.0, 90),
            (t0 + 2 * P5, 2649.0, 2649.5, 2636.0, 2636.5, 90),
            (t0 + 3 * P5, 2636.5, 2637.0, 2631.2, 2634.6, 120),  # sweep to 2631.2, closes inside 2634.6 (> 2629.5 SL)
        ]
        # M1 shows a textbook Shadow Delta stop-hunt candle: open 2634.3, low 2631.2, high 2634.8, close 2634.6
        # body = 0.3, lower wick = 3.1 (> 10x body, 86% of 3.6 range!)
        fake.data["M1"] = [(t2 - (15 - i) * MIN, 2636.0, 2636.6, 2635.6, 2636.0, 15) for i in range(15)] + [
            (t2, 2634.3, 2634.8, 2631.2, 2634.6, 50),
        ]
        fake.prices[1] = {"bid": 2634.50, "ask": 2634.80}

        await main.v6_step(t2 + MIN + 5_000)
        assert len(sent) == 2, sent
        assert "🎯 MULTISNIPER07 v6.0 — 🅱️ SKENARI B U KONFIRMUA" in sent[1], sent[1]
        assert "Shadow Delta wick" in sent[1] and "TP1: 2645.00 · TP2: 2662.00" in sent[1], sent[1]

        # Calling v6_step repeatedly + reloading state from disk -> NEVER duplicates the confirmation alert!
        await main.v6_step(t2 + MIN + 25_000)
        reloaded2 = {k: v for k, v in main.load_state().items() if k in main.STATE_KEYS}
        v6.ensure_state(reloaded2)
        main.state.clear()
        main.state.update(reloaded2)
        await main.v6_step(t2 + 2 * MIN + 5_000)
        assert len(sent) == 2

        # Corrupt state.json recovery check: server never crash-loops on malformed JSON
        main.STATE_FILE.write_text("{corrupt-json", encoding="utf-8")
        recovered = main.load_state()
        assert recovered == {} and main.STATE_FILE.with_suffix(".corrupt.json").exists()
    finally:
        main.now_ms = orig_now


# ---------- 6. Live HTTP MCP Bridge (Gemini Schema Compatibility & Cold-Start Resilience) ----------

async def check_http_bridge_and_security():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    reset_state()
    main.ct = fake = FakeCT()
    secret = "test-v6-secret-0123456789abcdef"
    app = main.build_app(secret)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)

    orig_now = main.now_ms
    t_prime = et_ms(10, 15)  # 10:15 NY ET (AM Silver Bullet PRIME)
    main.now_ms = lambda: t_prime
    try:
        for prefix in ("raw", "mcp"):
            async with Client(f"http://127.0.0.1:{port}/{prefix}/{secret}") as client:
                tools = {t.name: t for t in (await client.list_tools()).tools}
                assert "watch_v6" in tools and "get_v6_status" in tools
                # Google Gemini Connector compatibility: NO $defs, NO $ref, NO anyOf null unions!
                for name in ("watch_v6", "get_v6_status"):
                    raw_schema = json.dumps(tools[name].input_schema)
                    assert "$defs" not in raw_schema and "$ref" not in raw_schema and "anyOf" not in raw_schema, (
                        name, raw_schema
                    )

        # Simulate cold start right after Railway restart: symbols empty momentarily until cTrader finishes login
        fake.symbols = {}
        fake.ready.clear()

        async def finish_handshake():
            await asyncio.sleep(0.15)
            fake.symbols = dict(fake.ids)
            fake.ready.set()

        asyncio.create_task(finish_handshake())
        fake.prices[1] = {"bid": 2659.30, "ask": 2659.60}

        async with Client(f"http://127.0.0.1:{port}/raw/{secret}") as client:
            # Zero Float Entry over HTTP MCP during cold-start reconnect -> succeeds & sends 1 Telegram message!
            zf_args = {
                "symbol": "xauusd",
                "mode": "zero_float",
                "dol": 2635.0,
                "trap_score": 8,
                "conviction": "A",
                "a_side": "SHORT",
                "a_name": "EQH Sweep + Bear Breaker",
                "a_zone_low": 2658.5,
                "a_zone_high": 2661.0,
                "a_timeframe": "M5",
                "a_pda": "Breaker",
                "a_trigger": "mss",
                "a_model": "1 — ICT 2022 Model",
                "a_entry": 2659.5,
                "a_sl": 2663.5,
                "a_tp1": 2650.0,
                "a_tp2": 2635.0,
            }
            r1 = await client.call_tool("watch_v6", zf_args)
            assert not r1.is_error and "ZERO FLOAT CONFIRMED" in r1.content[0].text, r1.content[0].text
            assert len(sent) == 1 and "ZERO FLOAT U KONFIRMUA" in sent[0]

            # Duplicate HTTP retry of the exact same Zero Float call -> NO second Telegram message!
            r2 = await client.call_tool("watch_v6", zf_args)
            assert not r2.is_error and "duplicate skipped" in r2.content[0].text, r2.content[0].text
            assert len(sent) == 1

            st = json.loads((await client.call_tool("get_v6_status", {"symbol": "XAUUSD"})).content[0].text)
            assert st["engine"] == "MULTISNIPER07 v6.0" and st["live_trading_enabled"] is False
            assert len(st["recent_confirmations"]) == 1

        # /health check: trading=False, no secrets exposed
        def fetch_health():
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                return resp.read().decode()

        health_body = await asyncio.to_thread(fetch_health)
        health_json = json.loads(health_body)
        assert health_json["trading"] is False and health_json["status"] == "ok"
        assert secret not in health_body
    finally:
        main.now_ms = orig_now
        server.should_exit = True
        await task


# ---------- 7. No Live MT5/cTrader Orders & No Secret Leaks ----------

async def check_no_live_orders_and_secret_redaction():
    cfg = yaml.safe_load((REPO / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["trading"]["enabled"] is False, "Live trading MUST be disabled in config.yaml"
    assert cfg["hybrid"]["enabled"] is False, "Legacy hybrid bot MUST stay disabled in config.yaml"

    forbidden = ("ProtoOANewOrderReq", "2106", "MetaTrader5", "order_send", "NEW_ORDER_REQ")
    for fname in ("main.py", "ctrader.py", "v6.py"):
        src = (REPO / fname).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in src, f"Forbidden order-execution symbol '{token}' found in {fname}"

    # Verify real `main.telegram` redacts TELEGRAM_BOT_TOKEN if urlopen raises an error containing the URL!
    secret_tok = "999888777:AAFakeSecretBotToken_XYZ123"
    os.environ["TELEGRAM_BOT_TOKEN"] = secret_tok
    os.environ["TELEGRAM_CHAT_ID"] = "123456"
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    main.log.addHandler(handler)
    orig_urlopen = urllib.request.urlopen
    orig_sleep = asyncio.sleep

    def failing_urlopen(req, timeout=20):
        raise RuntimeError(f"Connection failed for {req.full_url}")

    async def fast_sleep(_):
        return None

    urllib.request.urlopen = failing_urlopen
    asyncio.sleep = fast_sleep
    try:
        ok = await ORIG_TELEGRAM("Test redaction")
        logged = stream.getvalue()
        assert ok is False
        assert secret_tok not in logged and "[REDACTED]" in logged, logged
    finally:
        urllib.request.urlopen = orig_urlopen
        asyncio.sleep = orig_sleep
        main.log.removeHandler(handler)
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("TELEGRAM_CHAT_ID", None)


# ---------- 8. Deep Microstructure Anti-Fakeout & Zero-Missed-Trade Suite ----------

async def check_deep_microstructure_engine():
    reset_state()
    main.ct = fake = FakeCT()
    t0 = et_ms(9, 30)  # 09:30 NY ET (RTH Open)
    exp = t0 + 12 * 3_600_000

    base_sc = v6.validate_scenario(
        "A", "XAUUSD", "no_trade", "LONG", "Discount Bull OB", 2640.0, 2642.0, "M15", "OB",
        "any_ltf", "1 — ICT 2022", 2641.5, 2638.0, 2650.0, 2656.0, 0.0, 0.0, "",
        2646.0, 2646.3, 2, t0,
    )
    base_sc["created"] = t0
    pre_m1 = [(t0 - (15 - i) * MIN, 2646.0, 2646.5, 2645.5, 2646.0, 12) for i in range(15)]
    pre_m5 = [(t0 - (15 - i) * P5, 2646.0, 2647.0, 2645.0, 2646.1, 60) for i in range(15)]

    # 8A. False-BOS / Shooting-Star Bull Trap Rejected (breaks swing high 2643.2 up to 2645.4, closes weak at 2643.25)
    trap_mss = pre_m1 + [
        (t0, 2645.5, 2645.6, 2642.8, 2643.0, 15),
        (t0 + MIN, 2643.0, 2643.2, 2640.8, 2641.4, 18),      # touch 2640-2642
        (t0 + 2 * MIN, 2641.4, 2643.2, 2641.3, 2642.9, 14),  # swing high 2643.2
        (t0 + 3 * MIN, 2642.9, 2643.0, 2641.5, 2641.7, 14),  # higher low
        (t0 + 4 * MIN, 2641.7, 2645.4, 2641.6, 2643.25, 40), # closes > 2643.2, BUT close_strength = 0.43 < 0.55 (bull trap!)
    ]
    assert v6.evaluate_scenario("XAUUSD", dict(base_sc), trap_mss, pre_m5, 2643.0, 2643.3, t0 + 5 * MIN, exp) is None

    # 8B. M5 Waterfall / Falling-Knife Veto: 2 huge bearish M5 marubozus crash into zone -> lone M1 wick is vetoed!
    waterfall_m5 = pre_m5 + [
        (t0 - P5, 2650.0, 2650.1, 2645.8, 2646.0, 120),      # -4.0 body, closes in bottom 5%
        (t0, 2646.0, 2646.1, 2640.8, 2641.0, 150),           # -5.0 body, cumulative 9.0 > 2.4x ATR!
    ]
    lone_m1_wick = pre_m1 + [
        (t0 + 4 * MIN, 2641.4, 2641.7, 2639.2, 2641.6, 25),  # 11x Shadow Delta wick, but M5 is waterfalling!
    ]
    assert v6.evaluate_scenario(
        "XAUUSD", dict(base_sc), lone_m1_wick, waterfall_m5, 2641.4, 2641.7, t0 + 5 * MIN, exp
    ) is None

    # 8C. High-Impact USD News Shield [-15m, +10m], Daily Rollover (17:05 ET) & Broker Spread-Spike Veto
    valid_wick_m1 = pre_m1 + [
        (t0, 2641.4, 2641.7, 2639.2, 2641.6, 30),  # clean 11x Shadow Delta + institutional volume
    ]
    cpi_events = [(t0 + 5 * MIN, "USD Core CPI m/m", "High")]
    assert v6.evaluate_scenario(
        "XAUUSD", dict(base_sc), valid_wick_m1, pre_m5, 2641.4, 2641.7, t0 + MIN, exp, news_events=cpi_events
    ) is None

    roll_t = et_ms(17, 5)  # 17:05 NY ET daily market rollover
    assert v6.time_gate(roll_t)["rollover"] is True
    sc_roll = dict(base_sc, created=roll_t - 2 * MIN, checked_bar=roll_t - 2 * MIN)
    roll_m1 = [(roll_t - (15 - i) * MIN, 2644.0, 2644.5, 2643.5, 2644.0, 12) for i in range(15)] + [
        (roll_t, 2641.4, 2641.7, 2639.2, 2641.6, 30),
    ]
    assert v6.evaluate_scenario("XAUUSD", sc_roll, roll_m1, pre_m5, 2641.4, 2641.7, roll_t + MIN, roll_t + 3_600_000) is None

    # Spread-Spike Veto: spread = $1.80 holds confirmation, then spread normalizing to $0.30 confirms 5s later!
    sc_spread = dict(base_sc)
    assert v6.evaluate_scenario("XAUUSD", sc_spread, valid_wick_m1, pre_m5, 2640.50, 2642.30, t0 + MIN, exp) is None
    assert sc_spread.get("armed_evidence") and sc_spread["status"] == "watching"
    assert v6.evaluate_scenario("XAUUSD", sc_spread, valid_wick_m1, pre_m5, 2641.40, 2641.70, t0 + MIN + 5_000, exp) == "confirmed"

    # 8D. 2-Bar Institutional Absorption: sweep pinbar with small opposing body -> rejects if unfollowed, confirms if defended!
    sc_short = v6.validate_scenario(
        "A", "XAUUSD", "no_trade", "SHORT", "BSL Sweep Supply", 2658.0, 2662.0, "M15", "OB",
        "any_ltf", "4 — Turtle Soup", 2659.0, 2664.0, 2648.0, 2638.0, 0.0, 0.0, "",
        2654.0, 2654.3, 2, t0,
    )
    sc_short["created"] = t0
    pre_s_m1 = [(t0 - (15 - i) * MIN, 2654.0, 2654.6, 2653.6, 2654.1, 12) for i in range(15)]
    pre_s_m5 = [(t0 - (15 - i) * P5, 2654.0, 2655.0, 2653.0, 2654.2, 55) for i in range(15)]
    # Bar 1 opens below zone (2657.8), sweeps to 2661.4, closes with small green opposing body (2658.4, 83% upper wick)
    pin_only = pre_s_m1 + [(t0, 2657.8, 2661.4, 2657.7, 2658.4, 25)]
    assert v6.evaluate_scenario("XAUUSD", dict(sc_short), pin_only, pre_s_m5, 2658.3, 2658.6, t0 + MIN, exp) is None
    # Trap follow-through: Bar 2 closes higher at 2658.7 (no bearish defence) -> STILL None!
    pin_trap = pin_only + [(t0 + MIN, 2658.4, 2659.5, 2658.1, 2658.7, 15)]
    assert v6.evaluate_scenario("XAUUSD", dict(sc_short), pin_trap, pre_s_m5, 2658.6, 2658.9, t0 + 2 * MIN, exp) is None
    # True 2-Bar Institutional Absorption: Bar 2 defends 2661.4 (high 2659.0) and closes strong bearish at 2657.2!
    pin_defended = pin_only + [(t0 + MIN, 2658.4, 2659.0, 2657.0, 2657.2, 28)]
    sc_abs = dict(sc_short)
    assert v6.evaluate_scenario("XAUUSD", sc_abs, pin_defended, pre_s_m5, 2657.2, 2657.5, t0 + 2 * MIN, exp) == "confirmed"
    assert "absorbim 2-qirinjsh" in sc_abs["reason"], sc_abs["reason"]

    # 8E. 2-3 Bar Institutional Staircase Impulse (3 progressive bars, each < 1.3x ATR, net body = 2.1x ATR + MSS)
    staircase = pre_m1 + [
        (t0, 2645.0, 2645.1, 2642.6, 2642.7, 14),
        (t0 + MIN, 2642.7, 2642.8, 2640.9, 2641.2, 16),       # touch zone 2640-2642
        (t0 + 2 * MIN, 2641.2, 2642.4, 2641.1, 2642.1, 12),   # swing high 2642.4
        (t0 + 3 * MIN, 2642.1, 2642.15, 2641.0, 2641.1, 12),  # higher low 2641.0
        (t0 + 4 * MIN, 2641.1, 2641.9, 2641.05, 2641.85, 18), # bar 1 of staircase (+0.75)
        (t0 + 5 * MIN, 2641.85, 2642.65, 2641.80, 2642.60, 20), # bar 2 of staircase (+0.75, breaks 2642.4)
        (t0 + 6 * MIN, 2642.60, 2643.35, 2642.55, 2643.30, 22), # bar 3 of staircase (+0.70, net 2.20 > 1.9x ATR!)
    ]
    sc_stair = dict(base_sc, trigger="displacement")
    assert v6.evaluate_scenario("XAUUSD", sc_stair, staircase, pre_m5, 2643.1, 2643.4, t0 + 7 * MIN, exp) == "confirmed"
    assert "impulse" in sc_stair["reason"], sc_stair["reason"]

    # 8F. 0.10 x ATR(M5) Institutional Front-Run: reverses 0.15 above zone_high (2642.15 <= 2642.0 + 0.10*2.0)
    front_wick_only = pre_m1 + [
        (t0, 2642.5, 2642.8, 2642.15, 2642.75, 25),  # front-run wick without MSS -> rejected!
    ]
    assert v6.evaluate_scenario("XAUUSD", dict(base_sc), front_wick_only, pre_m5, 2642.6, 2642.9, t0 + MIN, exp) is None
    front_mss = pre_m1 + [
        (t0, 2644.5, 2644.6, 2642.15, 2642.4, 16),           # front-run low 2642.15 (within 0.10 x M5 ATR = 0.20!)
        (t0 + MIN, 2642.4, 2643.3, 2642.3, 2643.1, 14),      # swing high 2643.3
        (t0 + 2 * MIN, 2643.1, 2643.15, 2642.3, 2642.4, 12), # higher low
        (t0 + 3 * MIN, 2642.4, 2644.4, 2642.35, 2644.3, 30), # Grade-A MSS + Kill Candle!
    ]
    sc_fr = dict(base_sc)
    assert v6.evaluate_scenario("XAUUSD", sc_fr, front_mss, pre_m5, 2644.0, 2644.3, t0 + 4 * MIN, exp) == "confirmed"

    # 8G. Dynamic Trap-Extreme SL Verification: intra-M5 sweep pierces 2638.00 SL to 2637.75 while M5 body holds
    deep_sweep_m1 = pre_m1 + [
        (t0, 2641.5, 2641.9, 2637.75, 2641.8, 45),  # sweeps 2637.75 (< 2638.00 SL), closes strong inside 2641.80!
    ]
    sc_dyn = dict(base_sc)
    assert v6.evaluate_scenario("XAUUSD", sc_dyn, deep_sweep_m1, pre_m5, 2641.5, 2641.8, t0 + MIN, exp) == "confirmed"
    assert sc_dyn["confirmed_sl"] <= 2637.30, sc_dyn["confirmed_sl"]  # safely below 2637.75 sweep - spread buffer!

    # 8H. Real IC Markets Nov 25 XAUUSD Tape Replay (test_xauusd_2026_11_25.json):
    # Rejects 20:13, 20:16-20:18 & 20:23 traps, arms explosive SELL LIMIT at 20:31:00 UTC, catches 3576.58 retest!
    fixture_path = REPO / "test_xauusd_2026_11_25.json"
    if fixture_path.exists():
        raw_tape = json.loads(fixture_path.read_text(encoding="utf-8"))
        tape_m1, tape_m5 = raw_tape["M1"], raw_tape["M5"]
        t_arm = next(
            b[0] for b in tape_m1
            if datetime.fromtimestamp(b[0] / 1000, v6. ZoneInfo("UTC")).strftime("%H:%M") == "18:45"
        )
        reset_state()
        fake.prices[1] = {"bid": 3551.00, "ask": 3551.30}
        orig_now = main.now_ms
        main.now_ms = lambda: t_arm
        try:
            await main._run_watch_v6(
                "XAUUSD", mode="no_trade", dol=3545.0,
                a_side="SHORT", a_name="Fresh M5 Supply Inside H4",
                a_zone_low=3580.37, a_zone_high=3588.73, a_timeframe="M15", a_pda="Supply OB",
                a_trigger="any_ltf", a_model="1 — ICT 2022",
                a_entry=3584.50, a_sl=3590.50, a_tp1=3565.00, a_tp2=3545.00,
            )
            fake.data["M5"] = [tuple(x) + (0,) * (6 - len(x)) for x in tape_m5]
            all_m1 = [tuple(x) + (0,) * (6 - len(x)) for x in tape_m1]

            for idx, b in enumerate(all_m1):
                if b[0] < t_arm:
                    continue
                main.HISTORY.clear()
                fake.data["M1"] = all_m1[:idx + 1]
                watch_sc = main.state["v6"]["watches"].get("XAUUSD", {}).get("scenarios", {}).get("A")
                if watch_sc and watch_sc["status"] == "awaiting_retest":
                    # Simulate intra-minute 5s quote check catching the 20:31 M1 pullback high (3576.58)
                    fake.prices[1] = {"bid": b[2], "ask": round(b[2] + 0.30, 2)}
                    await main.v6_step(b[0] + 30_000)
                if "XAUUSD" not in main.state["v6"]["watches"]:
                    break
                fake.prices[1] = {"bid": b[4], "ask": round(b[4] + 0.30, 2)}
                await main.v6_step(b[0] + MIN)
                ts_utc = datetime.fromtimestamp((b[0] + MIN) / 1000, v6.ZoneInfo("UTC")).strftime("%H:%M")
                if ts_utc <= "20:30":
                    assert len(sent) == 0, f"False confirmation before real 20:30 reversal at {ts_utc}: {sent}"

            # Verify BOTH Regime 2 alerts fired once and in exact institutional order:
            # 1) Explosive confirmation + SELL LIMIT @ 3577.52, then 2) Retest caught @ 3576.58 (HYR TANI)!
            assert len(sent) == 2, sent
            assert "U KONFIRMUA ME SHPËRTHIM" in sent[0] and "Vendos SELL LIMIT: 3577.52" in sent[0], sent[0]
            assert "RITESTIMI U KAP (HYR TANI)" in sent[1] and "3576.58" in sent[1], sent[1]
        finally:
            main.now_ms = orig_now


if __name__ == "__main__":
    check_master_v6_integrity()
    check_time_gate()
    asyncio.run(check_input_validation())
    asyncio.run(check_no_false_confirmations())
    asyncio.run(check_scenario_ab_and_persistence())
    asyncio.run(check_http_bridge_and_security())
    asyncio.run(check_no_live_orders_and_secret_redaction())
    asyncio.run(check_deep_microstructure_engine())
    print("v6 checks passed")
