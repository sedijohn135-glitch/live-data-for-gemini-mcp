"""Private Telegram controls and a bounded archive of delivered multi-agent messages.

No trading operations: callbacks only clear a watch, list records or send an export. Telegram's
getUpdates is single-consumer and cannot operate while a webhook is set for the same bot.
"""
import asyncio
import json
import logging
import re
import urllib.request
from datetime import datetime, timezone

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


async def handle(update, chat_id, root, clear_v6, clear_v13, send):
    if not authorized(update, chat_id):
        return
    text = update["message"]["text"].strip()
    words = text.split()
    if not words or not words[0].startswith("/"):
        return
    cmd = words[0].split("@", 1)[0].lower()
    if cmd in ("/start", "/ndihme"):
        await send("Komandat private:\n/setupet — lista e ID-ve\n/anulo V6 XAUUSD ose /anulo V13 XAUUSD — "
                   "ndalon watch-et e atij burimi dhe simboli\n/eksporto SETUP_ID — mesazhet e arkivuara.\n"
                   "Anulimi nuk hap, ndryshon apo mbyll pozicione në MT5.")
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


def fetch_updates(token, offset, timeout=20):
    body = json.dumps({"offset": offset, "timeout": timeout, "allowed_updates": ["message"]}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/getUpdates", body,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout + 10) as response:
        payload = json.load(response)
    if not payload.get("ok") or not isinstance(payload.get("result"), list):
        raise RuntimeError("Telegram getUpdates returned an error")
    return payload["result"]


async def poll(root, token_fn, chat_fn, save, clear_v6, clear_v13, send):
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
                await handle(update, chat_id, root, clear_v6, clear_v13, send)
                root["telegram_update_offset"] = update["update_id"] + 1
                save()
        except Exception as exc:
            log.warning("Telegram command polling unavailable: %s", str(exc).replace(token, "[REDACTED]"))
            await asyncio.sleep(10)
