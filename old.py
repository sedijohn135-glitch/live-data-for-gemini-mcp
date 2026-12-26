"""Shared trade helpers, kept from the Old Sniper bot (removed in December 2026): V13 and the multi-agent factory
use them.
- ensure_state: a bot's box in state.json (V13's under 'v13');
- flip: a candle in BUY terms; last_swing: the last swing high / low before a candle;
- trade_bar / result / management / trade_text: an open trade on closed M1 candles: TP1 -> close 1/n, SL to BE;
  TP2 -> close 1/n, SL to TP1; the last TP -> closed; the stop -> closed;
- flush: the queued Telegram messages, oldest first.
"""
from core import swings

MIN = 60_000
HOUR = 60 * MIN
LOOK = 30               # candles before the extreme searched for its swing high / low
CHASE_R = 0.25          # the message: enter only while price is within this many R of the entry
FOLLOW = 7 * 24 * HOUR  # an open trade is followed this long at most
OUTBOX = 50             # messages kept while Telegram does not take them
ACTIVE = ("waiting", "touched", "open")


def ensure_state(root, key):
    """root[key] = {'setups': [setup], 'outbox': [[queued ms, text]]}; anything else is dropped (V13: key 'v13')."""
    box = root.get(key) if isinstance(root.get(key), dict) else {}
    setups = [x for x in box.get("setups") or [] if isinstance(x, dict) and x.get("status") in ACTIVE]
    outbox = [m for m in box.get("outbox") or [] if isinstance(m, list) and len(m) == 2][-OUTBOX:]
    root[key] = {"setups": setups, "outbox": outbox}
    return root[key]


def flip(b, s):
    """A candle in BUY terms: a SELL's prices negated, so its high becomes the low and one code serves both sides."""
    return b if s > 0 else (b[0], -b[1], -b[3], -b[2], -b[4]) + tuple(b[5:])


def last_swing(bars, end, high=True, fallback=True):
    """The last swing high (low) among bars[:end], LOOK candles back at most: 2 candles on each side, all inside
    bars[:end]. No swing there: the highest high (lowest low) of those candles, or None without fallback."""
    w = bars[max(0, end - LOOK):end]
    found = swings(w)[0 if high else 1]
    if found:
        return w[found[-1]][2 if high else 3]
    return (max if high else min)((b[2 if high else 3] for b in w), default=None) if fallback else None


def trade_bar(st, b, s):
    """One closed M1 candle of an open trade, in BUY terms -> its events. Within one candle the stop is checked before
    the TPs; TP1 moves the stop to the entry, TP2 to TP1; the last TP closes the trade ('won')."""
    tps = [t * s for t in st["tps"]]
    if b[3] <= st["stop"] * s:
        st.update(status=("sl", "be", "locked")[min(st["hit"], 2)], at=b[0])
        return [st["status"]]
    out = []
    while st["hit"] < len(tps) and b[2] >= tps[st["hit"]]:
        st["hit"] += 1
        stop = st["entry"]["px"] * s if st["hit"] == 1 else tps[st["hit"] - 2]
        st.update(stop=stop * s, at=b[0])
        out.append(f"tp{st['hit']}")
    if st["hit"] == len(tps):
        st["status"] = "won"
    return out


def result(st):
    """Realised R: 1/n of the position closed at each of the n TPs reached, the rest at the stop."""
    e, n, s = st["entry"], len(st["tps"]), 1 if st["side"] == "BUY" else -1
    r = lambda p: (p - e["px"]) * s / abs(e["px"] - e["sl"])  # noqa: E731
    got = sum(r(t) for t in st["tps"][:st["hit"]]) / n
    return got if st["status"] == "won" else got + (n - st["hit"]) / n * r(st["stop"])


def management(st):
    """The management line of an entry, as trade_bar follows it: 1/n at each TP, the stop to BE at TP1, to TP1 at TP2."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    n = len(st["tps"])
    steps = ([f"TP1 → mbyll 1/{n}, SL në BE ({f(st['entry']['px'])})"] + [f"TP2 → mbyll 1/{n}, SL te TP1"] * (n > 2)
             + [f"TP{n} → mbyll pjesën e mbetur"]) if n > 1 else ["TP1 → mbyll gjithçka"]
    return "Menaxhimi: " + " · ".join(steps) + "."


def trade_text(st, ev, head, when):
    """The Telegram message of an open trade's event (trade_bar's): tp1..tpN, sl, be, locked, else the timeout."""
    f = lambda x: f"{x:.{st['digits']}f}"  # noqa: E731
    e, n = st["entry"], len(st["tps"])
    total = f"Rezultati i trade-it: {result(st):+.2f}R" + (f" (1/{n} te çdo TP)" if n > 1 else "")
    if ev.startswith("tp"):
        k = int(ev[2:])
        r = abs(st["tps"][k - 1] - e["px"]) / abs(e["px"] - e["sl"])
        if k == n:
            return f"🏆 {head} · TP{k} U ARRIT\nTP{k} {f(st['tps'][k - 1])} · +{r:.2f}R · {when}\n" \
                   f"Trade-i u mbyll plotësisht. {total}"
        move = f"çoje SL-në në BE ({f(e['px'])})" if k == 1 else f"çoje SL-në te TP{k - 1} ({f(st['tps'][k - 2])})"
        return f"✅ {head} · TP{k} U ARRIT\nTP{k} {f(st['tps'][k - 1])} · +{r:.2f}R · {when}\nMbyll 1/{n} dhe {move}."
    if ev == "sl":
        return f"🛑 {head} · SL U PREK\nSL {f(e['sl'])} · −1R · {when}. Trade-i u mbyll me humbje."
    if ev == "be":
        return f"⚖️ {head} · BE U PREK\nÇmimi u kthye te hyrja {f(e['px'])} pas TP1 · {when}. {total}"
    if ev == "locked":
        return f"🔒 {head} · SL TE TP{st['hit'] - 1} U PREK\nPjesa e mbetur u mbyll te {f(st['stop'])} · {when}. {total}"
    return f"⏱ {head} · NDJEKJA MBAROI\n7 ditë pa SL dhe pa TP{n}: boti nuk e ndjek më; vendos vetë në MT5."


def _unified_correlated_texts(box):
    """Correlation ids of persisted Unified v6.1 contracts maintained on the confirmation box by
    main.py (Task 21). Empty tuple when absent. Kept dependency-free to avoid an import cycle
    with the confirmation package."""
    ids = box.get("unifiedCorrelationIds") if isinstance(box, dict) else None
    return tuple(c for c in ids if isinstance(c, str) and c) if isinstance(ids, list) else ()


def _text_mentions_any(text, corr_ids):
    """True when the message text carries one of the correlation ids as a whole id (a trailing
    digit continues a longer version number, e.g. "X:v1" must not match "X:v10")."""
    for cid in corr_ids:
        start = text.find(cid)
        while start != -1:
            nxt = text[start + len(cid):start + len(cid) + 1]
            if not nxt.isdigit():  # end of string or a non-digit separator: a whole-id match
                return True
            start = text.find(cid, start + 1)
    return False


def is_v6_enter_now_text(text):
    """Identify an entry-ticket layout for suppression, never grant strategy authority.

    The green confirmation title is shared by V6 and V13.  Consolidated V13 messages are routed
    by their trusted record/queue path, not exempted by a title/source label.  ILOS/QM use HYR
    TANI and unrelated reports do not match these exact ticket layouts.  The known late-delivery
    prefix is stripped so it cannot disguise the original ticket.
    """
    text = str(text or "")
    lines = text.splitlines()
    if lines and lines[0].strip().startswith("⚠️ I VONUAR "):
        lines = lines[1:]
    first = lines[0].strip() if lines else ""
    if first.startswith("🟢 REAL CONFIRMATION — ENTER NOW"):
        return True
    return (first.startswith("MULTISNIPER07 v6.") and len(lines) > 1
            and lines[1].strip() == "REAL CONFIRMATION — ENTER NOW")


async def flush(box, now, send_fn, save_fn, *, consolidated_single_authority=False, outbox_key="outbox"):
    """The queued messages, oldest first, until Telegram refuses one (it is retried at the next look); a message
    that waited 2+ minutes says so.

    Task 21 central send boundary: a pending message that belongs to a Unified-correlated
    contract (its text carries a persisted correlation id, e.g. "Setup ID: <setup_id>:v<version>")
    is dropped unsent - including messages queued before a service restart. Unified v6.1 is the
    sole user-facing Telegram authority for correlated contracts; non-correlated legacy-flat
    messages keep their exact existing behavior.  When consolidated_single_authority is true,
    independent V6 ENTER NOW tickets are also dropped before transport.  Trusted consolidated
    V13 entries use a separate queue/sender; no V13 text label exempts the generic boundary."""
    outbox = box[outbox_key]
    while outbox:
        queued, msg = outbox[0]
        if consolidated_single_authority and is_v6_enter_now_text(msg):
            box["suppressedConsolidatedLegacy"] = int(box.get("suppressedConsolidatedLegacy") or 0) + 1
            outbox.pop(0)
            save_fn()
            continue
        corr_ids = _unified_correlated_texts(box)
        if corr_ids and _text_mentions_any(msg, corr_ids):
            log_suppressed = box.setdefault("suppressedCorrelated", 0)
            box["suppressedCorrelated"] = int(log_suppressed) + 1
            outbox.pop(0)
            save_fn()
            continue
        late = (now - queued) // MIN
        if not await send_fn(f"⚠️ I VONUAR {late} min (Telegram nuk e mori në kohë)\n{msg}" if late >= 2 else msg):
            break
        outbox.pop(0)
        save_fn()
