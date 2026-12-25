"""One evaluation of one setup: the agents in pipeline order, each handed only the inputs its SPEC allows. Pure: no
I/O, no clock, no network, so the live loop and the offline simulation run exactly the same code."""
import logging

from core import aggregate, bucket
from old import flip

from .agents import SPECIALISTS, SPECS, consensus, final, inspector, metrics, quality, reporter, zone_touch
from .contract import MIN, geo, report

log = logging.getLogger("confirmation")
CONTEXT = 120 * MIN  # candles kept before the registration: swings, ATR baselines, pools
LINE = (zone_touch, metrics, *SPECIALISTS)  # the 20 production workers rotated by Përgjegjësi's spot checks


class View(dict):
    """The data an agent may read: its SPEC inputs and nothing else (reading another key is a KeyError). Records
    which keys the agent read, for the Quality Controller's unsupported-claim check."""

    def __init__(self, data, allowed):
        super().__init__({k: data.get(k) for k in allowed})
        self.used = set()

    def __getitem__(self, key):
        self.used.add(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        return self[key] if key in self else default


def call(module, data, used=None):
    """An agent's report; a crashing specialist becomes a FAIL report flagged AGENT_ERROR (never a support)."""
    view = View(data, module.SPEC.inputs)
    try:
        out = module.run(view)
    except Exception as e:
        if module not in LINE:
            raise
        log.exception("%s failed", module.SPEC.name)
        out = report(module.SPEC, "FAIL", 0, 0, flags=["AGENT_ERROR"], needs_more_data=True,
                     evidence_against=[f"agent error: {e!r}"[:200]], summary=f"agent error: {e!r}"[:200],
                     recommendation="WAIT" if "WAIT" in module.SPEC.recommendations else "NO_OPINION",
                     **{k: None for k in module.SPEC.output},
                     **({"touched": False, "touchQuality": "NOT_TOUCHED"} if module is zone_touch else {}))
    if used is not None:
        used[module.SPEC.key] = sorted(view.used)
    return out


def _closed_at(bars, now, span):
    """Only candles whose close was observable by `now`; offline replays may contain future/forming bars."""
    return [b for b in bars or () if b[0] + span <= now]


def build_data(rec, snap, cfg, now, staff=None, daily=0):
    st = rec["setup"]
    g = geo(st)
    cut = st["timestamp"] - CONTEXT
    m1_raw = _closed_at(snap.get("m1"), now, MIN)
    m5_raw = _closed_at(snap.get("m5"), now, 5 * MIN)
    m15_raw = _closed_at(snap.get("m15"), now, 15 * MIN)
    h1_raw = _closed_at(snap.get("h1"), now, 60 * MIN)
    m1 = [flip(b, g.s) for b in m1_raw if b[0] >= cut]
    m5 = [flip(b, g.s) for b in m5_raw if b[0] >= cut]
    m15 = [flip(b, g.s) for b in m15_raw if b[0] >= cut]
    h1 = [flip(b, g.s) for b in h1_raw]
    return {"setup": st, "geo": g, "now": now, "cfg": cfg, "bid": snap["bid"], "ask": snap["ask"], "spread": snap["spread"],
            "m1": m1, "m5": m5, "m15": m15,
            "h1": h1,  # HTF context: the whole H1 history, H4 / D1 closed candles from it
            "h4": [flip(b, g.s) for b in aggregate(h1_raw, "H4") if b[0] != bucket(now, "H4")],
            "d1": [flip(b, g.s) for b in aggregate(h1_raw, "D1") if b[0] != bucket(now, "D1")],
            "m5h": [flip(b, g.s) for b in m5_raw],  # closed M5 history, for the Historian
            "partners": {p: [flip(b, g.s) for b in _closed_at(m1, now, MIN) if b[0] >= cut]
                         for p, m1 in (snap.get("partners") or {}).items()},
            "h4Up": snap["h4Up"], "news": snap["news"], "spreadBaseline": snap["spreadBaseline"],
            "dataAgeMs": snap["dataAgeMs"], "maxAgeMin": cfg.max_age_min,
            "staff": staff or {}, "daily": daily or 0,  # the Përgjegjësi's sheet, today's lost entries, shared facts
            "facts": {}}


def rerun(mod, rec, snap, cfg, now, ev, staff=None):
    """Re-runs one production worker on the exact inputs of `ev`, for Përgjegjësi's spot check."""
    data = build_data(rec, snap, cfg, snap.get("now", now), staff)
    zt = ev["reports"]["zoneTouch"]
    data["touch"] = {k: zt.get(k) for k in ("touched", "touchTime", "touchPrice", "visitStart", "touchCount",
                                            "touchQuality")}
    prior = []
    for m in LINE:
        if m is mod:
            break
        prior.append(m.SPEC.key)
    ev_facts = ev.get("facts") or {}
    data["facts"] = {k: ev_facts[k] for k in prior if k in ev_facts}
    return call(mod, data)


def evaluate(rec, snap, cfg, now, staff=None, daily=0):
    """rec: the stored record (setup + memory); snap: market.snapshot(). -> {reports, qc, consensus, final, message}."""
    data = build_data(rec, snap, cfg, now, staff, daily)
    used, reports, facts = {}, {}, data["facts"]

    def run_worker(mod):
        rep = reports[mod.SPEC.key] = call(mod, data, used)
        if isinstance(rep.get("facts"), dict):
            facts[mod.SPEC.key] = rep["facts"]
        return rep

    zt = run_worker(zone_touch)
    data["touch"] = {k: zt.get(k) for k in ("touched", "touchTime", "touchPrice", "visitStart", "touchCount",
                                            "touchQuality")}
    run_worker(metrics)  # the measurements first: numbers, never an opinion
    for m in SPECIALISTS:
        run_worker(m)
    data.update(reports=reports, specs=SPECS, used=used, available={
        "m1": bool(data["m1"]), "m5": bool(data["m5"]), "bid": data["bid"] is not None, "ask": data["ask"] is not None,
        "spread": data["spread"] is not None, "h4Up": data["h4Up"] is not None, "news": data["news"] is not None,
        "spreadBaseline": data["spreadBaseline"] is not None, "dataAgeMs": data["dataAgeMs"] is not None,
        "h1": bool(data["h1"]), "h4": bool(data["h4"]), "d1": bool(data["d1"]), "facts": True})
    data["qc"] = call(quality, data)
    data["consensus"] = call(consensus, data)
    # A gap in observations cannot prove persistence, even if the process later recovers.
    last = rec.get("gateLast")
    hold_reset = rec.get("gateSince") is not None and (last is None or now < last or now - last > max(15_000, 3 * cfg.interval_ms))
    data["memory"] = {"state": rec["state"], "gateSince": None if hold_reset else rec.get("gateSince"),
                      "gateBar": None if hold_reset else rec.get("gateBar"), "enterSent": rec.get("enterSent", False), "touchedBefore": rec.get("touch") is not None}
    data["final"] = call(final, data)
    data["message"] = msg = call(reporter, data)["text"]
    insp = data["inspection"] = call(inspector, data)  # the controller checks the finished product
    if not insp["approved"] and data["final"]["finalDecision"] == "ENTER NOW":  # repair: decided and written again
        data["final"] = call(final, data)
        msg = call(reporter, data)["text"]
    return {"reports": reports, "facts": facts, "qc": data["qc"], "consensus": data["consensus"],
            "final": data["final"], "message": msg, "inspection": insp,
            "latestClosedM1": max((b[0] for b in data["m1"] if b[0] + MIN <= now), default=None),
            "holdReset": hold_reset}


def cancel_message(rec, reason, bid=None, ask=None):
    """The CANCELLED decision (from the Final Decision Agent's code) and its message, without market data."""
    fin = final.cancelled(rec["setup"], reason)
    text = call(reporter, {"setup": rec["setup"], "final": fin, "reports": {}, "bid": bid, "ask": ask,
                           "memory": {}})["text"]
    return fin, text
