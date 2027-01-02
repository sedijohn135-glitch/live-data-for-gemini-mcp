"""The setups' records in state.json, the state machine and its guards, the Telegram dedup rules, the outbox and
the JSONL decision log.

Guards: only the Zone Touch Agent moves a setup to ZONE_TOUCHED; only the Final Decision Agent sets the decision
states; INVALIDATED needs the Invalidation Agent's invalidated=true; a message exists only after a Final Decision
Agent output. Terminal states never change again (one ENTER NOW per setup at most)."""
import json
import logging
from datetime import datetime, timezone

from .agents import supervisor
from .agents.accountant import daily_guard, made, new_score
from .agents.final import SPEC as FINAL
from .contract import MIN

log = logging.getLogger("confirmation")
STATES = ("REGISTERED", "WAITING_FOR_ZONE_TOUCH", "ZONE_TOUCHED", "AGENTS_ANALYZING", "WAITING_FOR_CONFIRMATION",
          "CONFIRMED_ENTRY", "WEAK_CONFIRMATION", "AVOID", "INVALIDATED", "CANCELLED", "EXPIRED", "MISSED_MOVE")
TERMINAL = ("CONFIRMED_ENTRY", "INVALIDATED", "CANCELLED", "EXPIRED", "MISSED_MOVE")
ANALYSED = ("WAITING_FOR_CONFIRMATION", "WEAK_CONFIRMATION", "AVOID", "CONFIRMED_ENTRY", "INVALIDATED", "EXPIRED",
            "MISSED_MOVE", "CANCELLED")
NEXT = {"REGISTERED": ("WAITING_FOR_ZONE_TOUCH", "CANCELLED"),
        "WAITING_FOR_ZONE_TOUCH": ("ZONE_TOUCHED", "EXPIRED", "INVALIDATED", "CANCELLED"),
        "ZONE_TOUCHED": ("AGENTS_ANALYZING", "CANCELLED"),
        "AGENTS_ANALYZING": ANALYSED,
        "WAITING_FOR_CONFIRMATION": ("AGENTS_ANALYZING", "CANCELLED"),
        "WEAK_CONFIRMATION": ("AGENTS_ANALYZING", "CANCELLED"),
        "AVOID": ("AGENTS_ANALYZING", "CANCELLED")}
BY = {"WAITING_FOR_ZONE_TOUCH": ("SetupIntakeAgent", FINAL.name), "ZONE_TOUCHED": ("ZoneTouchAgent",),
      "AGENTS_ANALYZING": ("Orchestrator",), "CANCELLED": ("SetupIntakeAgent", "Operator", FINAL.name)}
DEBOUNCE = 60_000      # a non-critical change must hold this long before it is sent
COOLDOWN = 10 * MIN    # at least this between two non-critical messages of one setup
CAP = 8                # non-critical messages per setup; critical ones (touch, ENTER NOW, endings) always go
KEEP = 24 * 60 * MIN   # finished records stay this long for the status, then go
OUTBOX = 50


class IllegalTransition(ValueError):
    pass


def ensure_state(root):
    """root['confirm'] = {'records': {setupId: record}, 'outbox': [[queued ms, text]]}, repaired in place: the live
    loop, the sender and the MCP tools all hold this same dict, so it is never replaced."""
    box = root.get("confirm")
    if not isinstance(box, dict):
        box = root["confirm"] = {}
    if not isinstance(box.get("records"), dict):
        box["records"] = {}
    for k in [k for k, r in box["records"].items()
              if not (isinstance(r, dict) and r.get("state") in STATES and isinstance(r.get("setup"), dict))]:
        del box["records"][k]
    if not isinstance(box.get("outbox"), list):
        box["outbox"] = []
    if not isinstance(box.get("ledger"), dict):
        box["ledger"] = {}  # agent -> [right, wrong]: each agent's stance at the decision against what the market did
    if not isinstance(box.get("score"), dict):
        box["score"] = new_score()
    if not isinstance(box.get("daily"), dict):
        box["daily"] = {}
    if not isinstance(box.get("monthly"), dict):
        box["monthly"] = {}
    if not isinstance(box.get("files"), dict):
        box["files"] = {}
    box["outbox"][:] = [m for m in box["outbox"] if isinstance(m, list) and len(m) == 2][-OUTBOX:]
    return box


def new_record(intake_report, now):
    """A record from the Setup Intake Agent's valid report, waiting for its zone (a rejected setup gets no record:
    it never reaches live confirmation)."""
    st = intake_report["setup"]
    rec = {"id": st["setupId"], "setup": st, "state": "REGISTERED", "created": now, "updated": now, "touch": None,
           "decision": None, "score": None, "confidence": None, "gateSince": None, "gateBar": None, "gateLast": None, "enterSent": False,
           "lastKey": None, "pending": None, "lastSent": 0, "sent": 0, "history": [],
           "intake": {k: intake_report[k] for k in ("status", "warnings", "summary")}}
    move(rec, "WAITING_FOR_ZONE_TOUCH", "SetupIntakeAgent", now, intake_report["summary"])
    return rec


def transition(rec, to, by):
    """One guarded step of the state machine."""
    if to == rec["state"]:
        return
    if to not in NEXT.get(rec["state"], ()):
        raise IllegalTransition(f"{rec['state']} -> {to}")
    if by not in BY.get(to, (FINAL.name,)):
        raise IllegalTransition(f"{by} may not move a setup to {to}")
    rec["state"] = to


def move(rec, to, by, now, why=""):
    before = rec["state"]
    transition(rec, to, by)
    if rec["state"] != before:
        rec["updated"] = now
        rec["history"] = (rec["history"] + [[now, to, by, why[:160]]])[-40:]


def target(fin, touched, cfg):
    d = fin["finalDecision"]
    if d == "ENTER NOW":
        return "CONFIRMED_ENTRY"
    if d in ("INVALIDATED", "EXPIRED", "MISSED_MOVE", "CANCELLED", "AVOID"):
        return d
    if not touched:
        return "WAITING_FOR_ZONE_TOUCH"
    return "WEAK_CONFIRMATION" if fin["finalScore"] >= cfg.enter_score - 10 else "WAITING_FOR_CONFIRMATION"


def key_of(fin, cfg):
    """What a non-critical message is about: the decision, and for WAIT the score band crossed."""
    s = fin["finalScore"]
    if fin["finalDecision"] != "WAIT":
        return fin["finalDecision"]
    return "WAIT/" + ("weak" if s >= cfg.enter_score - 10 else "mid" if s >= cfg.wait_score else "low")


def notify(rec, fin, to, first_touch, now, cfg):
    """The dedup rules: the first touch, ENTER NOW and every ending go at once (an ending without any earlier
    message only when it is not a plain cancel); a decision change or a score band crossing must hold DEBOUNCE, wait
    COOLDOWN after the last message and stay under CAP."""
    if to in TERMINAL:
        return to != "CANCELLED" or rec["sent"] > 0
    if fin.get("entryA") and not rec.get("entryA"):
        return True  # entry A goes at once, one time per setup
    if first_touch:
        if rec.get("quietTouch"):  # a stop-hunt setup: the ⚡ message already said it, the dedup starts from here
            rec.update(lastKey=key_of(fin, cfg), lastSent=now)
            return False
        return True
    if rec["touch"] is None:
        return False
    key = key_of(fin, cfg)
    if key == rec["lastKey"]:
        rec["pending"] = None
        return False
    if not rec["pending"] or rec["pending"][0] != key:
        rec["pending"] = [key, now]
        return False
    return now - rec["pending"][1] >= DEBOUNCE and now - rec["lastSent"] >= COOLDOWN and rec["sent"] < CAP


def in_time(rec, ev):
    """The price still gives a worthwhile entry (the Risk Agent's maxEntry)."""
    rk = ev["reports"].get("riskReward") or {}
    price, top = rk.get("entryPrice"), rk.get("maxEntry")
    if price is None or top is None:
        return False
    return price <= top if rec["setup"]["direction"] == "BUY" else price >= top


def apply(box, rec, ev, now, cfg):
    """An evaluation -> the record's next state, its memory, and the queued message when the dedup rules allow.
    -> what changed (a dict for the log) or None."""
    fin, zt, inv = ev["final"], ev["reports"]["zoneTouch"], ev["reports"]["invalidation"]
    if fin["agentName"] != FINAL.name or "finalDecision" not in fin:
        raise IllegalTransition("only the Final Decision Agent sets finalDecision")
    if fin["finalDecision"] == "INVALIDATED" and not inv.get("invalidated"):
        raise IllegalTransition("INVALIDATED without the Invalidation Agent's hard invalidation")
    if rec["state"] in TERMINAL:
        return None
    before = (rec["state"], rec["decision"])
    first_touch = rec["touch"] is None and bool(zt.get("touched"))
    if first_touch:
        rec["touch"] = {"t": zt["touchTime"], "px": zt["touchPrice"]}
        move(rec, "ZONE_TOUCHED", zt["agentName"], now, zt["summary"])
        made(box, "touched", now)
    rest, to = rec["state"], target(fin, rec["touch"] is not None, cfg)
    if rest in NEXT and "AGENTS_ANALYZING" in NEXT[rest]:
        transition(rec, "AGENTS_ANALYZING", "Orchestrator")  # transient: never stored as a resting state
    transition(rec, to, fin["agentName"])
    if rec["state"] != rest:
        rec["updated"] = now
        rec["history"] = (rec["history"] + [[now, to, fin["agentName"], "; ".join(fin["mainReasons"][:2])[:160]]])[-40:]
    if fin["gatesPassed"]:
        # Old persisted records may have a timer but no candle identity. Restart safely.
        if ev.get("holdReset") or rec.get("gateSince") is None or (cfg.require_new_m1 and rec.get("gateBar") is None):
            rec["gateSince"] = now
            rec["gateBar"] = ev.get("latestClosedM1")
        rec["gateLast"] = now
    else:
        rec["gateSince"], rec["gateBar"], rec["gateLast"] = None, None, None
    rec.update(decision=fin["finalDecision"], score=fin["finalScore"], confidence=fin["finalConfidence"])
    if rec["touch"] is not None and fin["finalDecision"] in ("ENTER NOW", "WAIT", "AVOID"):
        # The agents are judged on the last moment an entry still made sense, not on what they said once price ran.
        good = fin["finalDecision"] == "ENTER NOW" or in_time(rec, ev)
        if good or not rec.get("whyInTime"):
            rec["board"] = fin["board"]  # the stances the agents are paid on once the market answers
            rec["why"] = supervisor.snapshot(ev, rec)  # the Përgjegjësi's notes, for a post-mortem
            rec["whyInTime"] = good
    fin["shouldNotifyTelegram"] = notify(rec, fin, to, first_touch, now, cfg)
    if fin.get("entryA") and not rec.get("entryA"):
        rec["entryA"] = {"t": now, "px": ev["reports"]["riskReward"]["entryPrice"]}  # kept apart from entry B
    if to == "CONFIRMED_ENTRY":
        rec["enterSent"] = True
        made(box, "enter", now)
        ev["message"] += daily_guard(box, now)  # a risk note, never a block
    elif to in TERMINAL and to != "CANCELLED":
        made(box, "other", now)
    if fin["shouldNotifyTelegram"]:
        queue(box, rec, ev["message"], now, terminal=to in TERMINAL, key=key_of(fin, cfg))
    if (rec["state"], rec["decision"]) == before and not fin["shouldNotifyTelegram"]:
        return None
    return {"state": rec["state"], "from": before[0], "decision": rec["decision"], "score": rec["score"],
            "confidence": rec["confidence"], "notified": fin["shouldNotifyTelegram"]}


def queue(box, rec, text, now, terminal=False, key=None):
    box["outbox"].append([now, text])
    del box["outbox"][:-OUTBOX]
    rec["sent"] += 1
    if not terminal:
        rec.update(lastKey=key, lastSent=now, pending=None)


def cancel(box, rec, reason, now, fin, text, notify=True):
    """The operator cancelled the setup: optionally notify unless a replacement analysis makes that notice obsolete."""
    if rec["state"] in TERMINAL:
        return False
    move(rec, "CANCELLED", "Operator", now, reason)
    rec.update(decision=fin["finalDecision"], score=0)
    if notify and rec["sent"]:
        queue(box, rec, text, now, terminal=True)
    return True


def prune(box, now):
    """Finished records go KEEP after their last change; at most 50 records; one still followed always stays."""
    recs = box["records"]
    keep = [k for k, r in recs.items() if r["state"] not in TERMINAL or now - r["updated"] < KEEP]
    keep = set(sorted(keep, key=lambda k: recs[k]["updated"])[-50:]) | {k for k, r in recs.items() if r.get("follow")}
    gone = [k for k in recs if k not in keep]
    for k in gone:
        del recs[k]
    return bool(gone)


class Journal:
    """The decision log, one JSON object per line (DATA_DIR/confirmation.jsonl): registrations, state and decision
    changes with every agent's verdict, messages, errors. Rotates to .1 past 50 MB. path=None: log only."""

    def __init__(self, path, max_bytes=50_000_000):  # a month of decisions stays whole for the review
        self.path, self.max_bytes = path, max_bytes

    def write(self, event, **fields):
        line = json.dumps({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event, **fields},
                          ensure_ascii=False, default=str)
        if self.path is None:
            log.debug("journal %s", line)
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                self.path.replace(self.path.with_suffix(".jsonl.1"))
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as e:
            log.warning("confirmation journal: %s", e)


def verdicts(ev):
    """Every agent's verdict in one line each, for the log and the status."""
    out = {k: [r["status"], r["score"], r["confidence"], r["recommendation"], r["riskFlags"]]
           for k, r in ev["reports"].items()}
    out["qc"] = [ev["qc"]["overallDataQuality"], ev["qc"]["qualityOk"], ev["qc"]["issues"][:3]]
    out["consensus"] = [ev["consensus"]["confidenceAdjustedScore"], ev["consensus"]["conflictLevel"],
                        ev["consensus"]["majorRisks"]]
    return out
