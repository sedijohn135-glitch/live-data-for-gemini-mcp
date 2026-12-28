"""Private Telegram controls and a bounded archive of delivered multi-agent messages.

No trading operations: callbacks only clear a watch, list records or send an export. Telegram's
getUpdates is single-consumer and cannot operate while a webhook is set for the same bot.
"""
import asyncio
import json
import logging
import re
import time
import urllib.request
from datetime import datetime, timezone

from confirmation.config import settings
from confirmation.state import TERMINAL

log = logging.getLogger("prices")
MAX_SETUPS = 100
MAX_MESSAGES = 80
MAX_TEXT = 4000
ID_BOUNDARY = r"[A-Za-z0-9_:\-]"


def archive_sent(root, text, now):
    """Keep only actual delivered messages bearing exact multi-agent setup IDs, never inferred by symbol."""
    records = (root.get("confirm") or {}).get("records") or {}
    matches = [sid for sid in records if re.search(rf"(?<!{ID_BOUNDARY}){re.escape(sid)}(?!{ID_BOUNDARY})", text)]
    # If both a parent and a -SH/-RT child are named, archive under both explicitly.
    if not matches:
        return False
    archive = root.setdefault("telegram_archive", {})
    for sid in matches:
        items = archive.setdefault(sid, [])
        items.append({"at": now, "text": text[:MAX_TEXT]})
        del items[:-MAX_MESSAGES]
    while len(archive) > MAX_SETUPS:
        oldest = min(archive, key=lambda key: archive[key][-1]["at"] if archive[key] else 0)
        del archive[oldest]
    return True


def authorized(update, chat_id):
    """Only a configured numeric private chat, whose sender is the same user, can issue commands."""
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    return (bool(re.fullmatch(r"[1-9][0-9]*", str(chat_id or ""))) and chat.get("type") == "private"
            and str(chat.get("id")) == str(chat_id) and str(sender.get("id")) == str(chat_id)
            and not sender.get("is_bot") and isinstance(msg.get("text"), str))


# ---- mode switch (/vjeter, /lir, /modi) — owner-only via authorized() above ---------------

def _mode_store():
    from zf_v6 import mode_store
    return mode_store


def mode_text() -> str:
    """The /modi answer: which mode is active, when it was chosen, where it is stored."""
    ms = _mode_store()
    info = ms.mode_info()
    if info["mode"] == ms.MODE_MES:
        head = ("Modi aktiv: ⚖️ MES (lir + konfirmim me qiri të mbyllur)\n"
                "Gjithçka e /lir mbetet e plotë (modelet A–F, pa orë/lajme/HTF/RR të vjetrat). "
                "SHTESË: modelet R (refuzim me bisht) dhe T (thyerje strukture) mbi qirinj të mbyllur "
                "(M5 për BTC, M1 për të tjerët) me gardhe: RR ≥ 1.0 drejt TP1, pa 🟢 ±15 min rreth lajmeve, "
                "kufi anti-ndjekje +0.3×ATR. Një 🟢 për zonë — kush konfirmon i pari.")
    elif info["mode"] == ms.MODE_LIR:
        head = ("Modi aktiv: 🕊️ LIR (i lirë)\n"
                "Sistemi i vjetër punon pa orë/session/pushimin e NY/weekend, pa lajme, pa drejtim/HTF, "
                "pa minimumet RR dhe kufijtë e SL, pa limitin e prekjeve/'zona e konsumuar' dhe pa rregullat e bishtit 3×/doji. "
                "Gracka mbetet. Modelet A dhe B ndjekin çdo zonë dhe dërgojnë vetë 🟢 HYR TANI (një herë për zonë).")
    else:
        head = "Modi aktiv: 🧱 VJETER\nBoti punon saktësisht si më parë (sistemi i plotë me të gjitha kontrollat, pa modelet A/B)."
    when = info.get("updated_at") or "— (e parazgjedhur pas merge)"
    return (f"{head}\nZgjedhja e fundit: {when}\nRuajtja: {info['file']}\n\n"
            "Komandat: /vjeter · /lir · /mes · /modi")


async def switch_mode(cmd, send) -> None:
    """Owner switches /vjeter ↔ /lir ↔ /mes. Persisted in DATA_DIR (mode.json); nothing is
    deleted: active zones stay, nothing is re-sent, today's messages stay untouched."""
    ms = _mode_store()
    from zf_v6.lir import tirana_stamp
    mode = {"/vjeter": ms.MODE_VJETER, "/mes": ms.MODE_MES}.get(cmd, ms.MODE_LIR)
    now = int(time.time() * 1000)
    info = ms.set_mode(mode, now, updated_at=tirana_stamp(now))
    log.info("owner switched mode to %s via %s", info["mode"], cmd)
    if mode == ms.MODE_MES:
        body = ("⚖️ Modi MES aktiv.\n"
                "Gjithçka e /lir vazhdon pa ndryshim (modelet A–F, zonat aktive, 🧲/🎣/🧱 njoftimet).\n"
                "SHTESË — dy modele me qiri të MBYLLUR (M5 për BTC, M1 për të tjerët):\n"
                "R — refuzim me bisht: qiri prek zonën (nga 3 të parët), range ≥ 0.5×ATR, "
                "bishti ≥ 40% e range-it, mbyllja në gjysmën e sipërme.\n"
                "T — thyerje strukture: mbyllje mbi majën e mikro-strukturës me trup ≥ 0.3×ATR, "
                "brenda 15 qirinjve nga prekja.\n"
                "Gardhet e tyre: RR ≥ 1.0 drejt TP1 · pa 🟢 ±15 min rreth lajmeve (pritet, s'humbet) · "
                "kufi anti-ndjekje +0.3×ATR mbi qirin.\n"
                "Një 🟢 për zonë mbetet rregull — kush konfirmon i pari (i vjetri, A–F, R ose T).\n"
                "Boti NUK hap asnjë urdhër në MT5 — ekzekutimi është manual.")
    elif mode == ms.MODE_LIR:
        body = ("🕊️ Modi LIR aktiv.\n"
                "Të hequra: orë/session/pushimi i NY/weekend · lajmet · drejtimi/HTF (d1/h4/h1) · "
                "RR minimumet (TP1 2R, DOL 3R) dhe kufijtë e SL · limiti i prekjeve/'PDA e konsumuar' · "
                "bishti 3× dhe doji.\n"
                "Mbeten: gracka, ILOS, spreadi, çmimi i freskët, lidhja, pa dyfishime, dërgim vetëm brenda SL/TP1, "
                "anulimi kur M5 mbyllet përtej invalidation_level, skadenca, analiza e re zëvendëson të vjetrën.\n"
                "Modelet A dhe B ndjekin çdo zonë (edhe kur sistemi i vjetër thotë JO) dhe dërgojnë 🟢 HYR TANI — "
                "një herë për zonë, kush e pari.\nBoti NUK hap asnjë urdhër në MT5 — ekzekutimi është manual.")
    else:
        body = ("🧱 Modi VJETER aktiv.\nBoti punon saktësisht si më parë, pa modelet A/B.\n"
                "Zonat aktive mbeten; asgjë nuk u fshi; mesazhet e sotme nuk preken.")
    await send(f"{body}\n\n{mode_text()}")


def export_parts(setup_id, archive):
    items = archive.get(setup_id, [])
    if not items:
        return [f"Nuk ka mesazhe të arkivuara për {setup_id}. Arkivi përmban vetëm mesazhe të dorëzuara pas aktivizimit të këtij funksioni."]
    heading = (f"EKSPORT · {setup_id}\nMesazhe të dorëzuara nga boti; të dhëna për analizë, jo udhëzim tregtimi.\n"
               "Arkivi është i kufizuar dhe nuk përfshin mesazhe para aktivizimit.\n")
    sections = [heading]
    for item in items:
        stamp = datetime.fromtimestamp(item["at"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        sections.append(f"\n--- {stamp} ---\n{item['text']}\n")
    data = "".join(sections)
    # Reserve space for UTF-16 surrogate pairs as well as headers.
    chunks = [data[i:i + 1600] for i in range(0, len(data), 1600)]
    return [f"EKSPORT {setup_id} · {i + 1}/{len(chunks)}\n{chunk}" for i, chunk in enumerate(chunks)]


def setup_list(root):
    records = (root.get("confirm") or {}).get("records") or {}
    archive = root.get("telegram_archive") or {}
    lines = ["Setup-et multi-agent (ID për /eksporto):"]
    for sid, rec in list(records.items())[-30:]:
        st = rec.get("setup") or {}
        lines.append(f"{sid} · {st.get('direction', '?')} · {rec.get('state', '?')}")
    older = [sid for sid in archive if sid not in records]
    if older:
        lines.append("Vetëm në arkiv: " + ", ".join(older[-30:]))
    if len(lines) == 1:
        lines.append("Asnjë setup i disponueshëm.")
    return "\n".join(lines)


def watch_parts(root, cfg):
    """Read-only registered watches and follow-ups, not an assertion of feed health or an entry signal."""
    sections = []
    def add(title, rows):
        if rows:
            sections.extend([title, *rows, ""])

    v6_rows = []
    for symbol, watch in ((root.get("v6") or {}).get("watches") or {}).items():
        for sc in watch.get("scenarios", []):
            if sc.get("status") not in ("waiting", "touched"):
                continue
            sid = f"{watch.get('id', symbol)}:{sc.get('slot', '?')}"
            zone = sc.get("zone") or ["?", "?"]
            v6_rows.append(f"• {symbol} {sc.get('side', '?')} · {sc.get('status')} · zona {zone[0]}–{zone[1]}\n  ID: {sid}")
    add("V6 — skenarë aktivë:", v6_rows)

    v13_rows = []
    for st in (root.get("v13") or {}).get("setups") or []:
        if st.get("status") not in ("waiting", "open"):
            continue
        sid = str(st.get("id", "?"))
        if not sid.startswith("V13-"):
            sid = "V13-" + sid
        zone = st.get("zone") or ["?", "?"]
        factory = " · sinjalet kalojnë nga multi-agent" if st.get("factory") and cfg.enabled and cfg.mode == "live" else ""
        v13_rows.append(f"• {st.get('symbol', '?')} {st.get('side', '?')} · {st.get('status')} · zona {zone[0]}–{zone[1]}{factory}\n  ID: {sid}")
    add("V13 — setup-e aktive / ndjekje trade-i:", v13_rows)

    ilos_rows = []
    for symbol, st in (root.get("setups") or {}).items():
        zone = (f" · zona {st['zone_low']}–{st['zone_high']}" if "zone_low" in st and "zone_high" in st else "")
        ilos_rows.append(f"• {symbol} {str(st.get('side', '?')).upper()} · {st.get('stage', 'plan në pritje')}{zone}")
    add("ILOS — plane aktive:", ilos_rows)
    v11_rows = [f"• {symbol} · {len(book.get('plans') or [])} plan(e)" for symbol, book in
                (root.get("v11_alarms") or {}).items() if book.get("plans")]
    add("V11 — alarme aktive:", v11_rows)

    pending, followed = [], []
    for sid, rec in ((root.get("confirm") or {}).get("records") or {}).items():
        st, follow = rec.get("setup") or {}, rec.get("follow") or {}
        desc = (f"• {st.get('symbol', st.get('pair', '?'))} {st.get('direction', '?')} · "
                f"{rec.get('state', '?')}" + (f" · vendimi {rec['decision']}" if rec.get("decision") else "")
                + f"\n  ID: {sid}")
        if rec.get("state") not in TERMINAL:
            pending.append(desc)
        if follow:
            mode = {"trade": "trade pas ENTER NOW", "hunt": "stop-hunt", "outcome": "rezultati TP/SL"}.get(
                follow.get("mode"), follow.get("mode", "ndjekje"))
            followed.append(desc + f"\n  Ndjekja: {mode}")
    status = f"ON ({cfg.mode})" if cfg.enabled else "OFF — të ruajtura, nuk po vlerësohen"
    add(f"Multi-agent — konfirmime në pritje [{status}]:", pending)
    add(f"Multi-agent — ndjekje pas vendimit [{status}]:", followed)
    text = "WATCH — gjendja e regjistruar tani (nuk është sinjal hyrjeje):\n\n"
    text += "\n".join(sections) if sections else "Asnjë watch ose ndjekje aktive e regjistruar."
    text += "\nGjendja nuk garanton që feed-i live është i lidhur. /setupet tregon edhe historikun për eksport."
    chunks = [text[i:i + 1600] for i in range(0, len(text), 1600)]
    return [f"WATCH · {i + 1}/{len(chunks)}\n{chunk}" for i, chunk in enumerate(chunks)]


async def handle(update, chat_id, root, clear_v6, clear_v13, send, v6_diag=None):
    if not authorized(update, chat_id):
        return
    text = update["message"]["text"].strip()
    words = text.split()
    if not words or not words[0].startswith("/"):
        return
    cmd = words[0].split("@", 1)[0].lower()
    if cmd in ("/start", "/ndihme"):
        await send("Komandat private:\n/vjeter — boti punon saktësisht si më parë\n/lir — mënyra e lirë (pa orë/lajme/HTF/RR; modelet A dhe B)\n"
                   "/mes — lir + modelet R/T me qiri të mbyllur (RR ≥ 1, lajmet ±15 min, anti-ndjekje)\n"
                   "/modi — cili mënyrë është aktiv tani\n/watch — watch-et aktive\n/setupet — lista e ID-ve\n/anulo V6 XAUUSD ose /anulo V13 XAUUSD — "
                   "ndalon watch-et e atij burimi dhe simboli\n/eksporto SETUP_ID — mesazhet e arkivuara.\n"
                   "Diagnostika read-only v6.1:\n"
                   "/v6status · /v6agents · /v6models · /v6watch · /v6why BTCUSD · /v6latency · /v6feed · /v6shadow BTCUSD\n"
                   "Anulimi nuk hap, ndryshon apo mbyll pozicione në MT5. Nuk ka komandë për aktivizim live.")
    elif cmd == "/vjeter":
        await switch_mode("/vjeter", send)
    elif cmd == "/lir":
        await switch_mode("/lir", send)
    elif cmd == "/mes":
        await switch_mode("/mes", send)
    elif cmd == "/modi":
        await send(mode_text())
    elif cmd == "/v6status":
        await _send_diag(v6_diag, "status", None, send)
    elif cmd == "/v6agents":
        await _send_diag(v6_diag, "agents", None, send)
    elif cmd == "/v6models":
        await _send_diag(v6_diag, "models", None, send)
    elif cmd == "/v6watch":
        await _send_diag(v6_diag, "watch", None, send)
    elif cmd == "/v6latency":
        await _send_diag(v6_diag, "latency", None, send)
    elif cmd == "/v6feed":
        await _send_diag(v6_diag, "feed", None, send)
    elif cmd in ("/v6why", "/v6shadow"):
        if len(words) != 2 or not re.fullmatch(r"[A-Za-z0-9]{2,20}", words[1]):
            await send(f"Përdor: {cmd} BTCUSD ose {cmd} XAUUSD")
            return
        await _send_diag(v6_diag, cmd[3:], words[1].upper(), send)
    elif cmd in ("/watch", "/ndjekja"):
        for part in watch_parts(root, settings()):
            if not await send(part):
                break
    elif cmd == "/setupet":
        await send(setup_list(root))
    elif cmd == "/anulo":
        if len(words) != 3 or words[1].upper() not in ("V6", "V13") or not re.fullmatch(r"[A-Za-z0-9]{2,20}", words[2]):
            await send("Përdor: /anulo V6 XAUUSD ose /anulo V13 XAUUSD. Kjo prek të gjitha setup-et e atij burimi për simbolin.")
            return
        source, symbol = words[1].upper(), words[2].upper()
        try:
            result = await (clear_v6 if source == "V6" else clear_v13)(symbol)
        except Exception:
            log.exception("Telegram watch cancellation failed")
            await send("Anulimi dështoi. Kontrollo simbolin dhe provo përsëri; watch-i mund të jetë ende aktiv.")
            return
        await send(f"{result}\nNuk u ndryshua asnjë pozicion në MT5. Ndjekja multi-agent e një trade-i tashmë të hyrë mund të vazhdojë.")
    elif cmd == "/eksporto":
        if len(words) != 2 or len(words[1]) > 150:
            await send("Përdor: /eksporto SETUP_ID. Gjeje ID-në te /setupet ose te mesazhi i konfirmimit.")
            return
        for part in export_parts(words[1], root.get("telegram_archive") or {}):
            if not await send(part):
                break


async def _send_diag(v6_diag, key, arg, send):
    """Send read-only diagnostic text chunked safely under Telegram's 4096-char limit."""
    if not isinstance(v6_diag, dict) or key not in v6_diag:
        await send(f"Diagnostika /v6{key} nuk është e konfiguruar.")
        return
    try:
        fn = v6_diag[key]
        out = fn(arg) if arg is not None else fn()
    except Exception as exc:
        log.warning("Telegram diagnostic /v6%s failed: %s", key, type(exc).__name__)
        await send(f"Diagnostika /v6{key} dështoi: {type(exc).__name__}")
        return
    text = str(out or "Nuk ka të dhëna.")
    chunks = [text[i:i + 3500] for i in range(0, len(text), 3500)] or ["Nuk ka të dhëna."]
    for chunk in chunks:
        if not await send(chunk):
            break


def fetch_updates(token, offset, timeout=20):
    body = json.dumps({"offset": offset, "timeout": timeout, "allowed_updates": ["message"]}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/getUpdates", body,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout + 10) as response:
        payload = json.load(response)
    if not payload.get("ok") or not isinstance(payload.get("result"), list):
        raise RuntimeError("Telegram getUpdates returned an error")
    return payload["result"]


async def poll(root, token_fn, chat_fn, save, clear_v6, clear_v13, send, v6_diag=None):
    """Single long poller; persist offsets and do not replay historical commands on first activation."""
    while True:
        token, chat_id = token_fn(), chat_fn()
        if not token or not re.fullmatch(r"[1-9][0-9]*", str(chat_id or "")):
            await asyncio.sleep(30)
            continue
        try:
            offset = root.get("telegram_update_offset")
            if offset is None:
                # Start from now: acknowledge the last old update without executing stale commands.
                pending = await asyncio.to_thread(fetch_updates, token, -1, 0)
                root["telegram_update_offset"] = max((u["update_id"] + 1 for u in pending), default=0)
                save()
                continue
            updates = await asyncio.to_thread(fetch_updates, token, offset)
            for update in updates:
                await handle(update, chat_id, root, clear_v6, clear_v13, send, v6_diag=v6_diag)
                root["telegram_update_offset"] = update["update_id"] + 1
                save()
        except Exception as exc:
            log.warning("Telegram command polling unavailable: %s", str(exc).replace(token, "[REDACTED]"))
            await asyncio.sleep(10)
