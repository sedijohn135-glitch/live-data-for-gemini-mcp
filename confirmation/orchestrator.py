"""One evaluation of one setup: the agents in pipeline order, each handed only the inputs its SPEC allows. Pure: no
I/O, no clock, no network, so the live loop and the offline simulation run exactly the same code."""
import logging

from old import flip

from .agents import SPECIALISTS, SPECS, consensus, final, quality, reporter, zone_touch
from .contract import MIN, geo, report

log = logging.getLogger("confirmation")
CONTEXT = 120 * MIN  # candles kept before the registration: swings, ATR baselines, pools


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
        if module not in SPECIALISTS + (zone_touch,):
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


def evaluate(rec, snap, cfg, now):
    """rec: the stored record (setup + memory); snap: market.snapshot(). -> {reports, qc, consensus, final, message}."""
    st = rec["setup"]
    g = geo(st)
    cut = st["timestamp"] - CONTEXT
    data = {"setup": st, "geo": g, "now": now, "bid": snap["bid"], "ask": snap["ask"], "spread": snap["spread"],
            "m1": [flip(b, g.s) for b in snap["m1"] if b[0] >= cut],
            "m5": [flip(b, g.s) for b in snap["m5"] if b[0] >= cut],
            "h4Up": snap["h4Up"], "news": snap["news"], "spreadBaseline": snap["spreadBaseline"],
            "dataAgeMs": snap["dataAgeMs"], "maxAgeMin": cfg.max_age_min}
    used, reports = {}, {}
    zt = reports["zoneTouch"] = call(zone_touch, data, used)
    data["touch"] = {k: zt.get(k) for k in ("touched", "touchTime", "touchPrice", "visitStart", "touchCount",
                                            "touchQuality")}
    for m in SPECIALISTS:
        reports[m.SPEC.key] = call(m, data, used)
    data.update(reports=reports, specs=SPECS, used=used, available={
        "m1": bool(data["m1"]), "m5": bool(data["m5"]), "bid": data["bid"] is not None, "ask": data["ask"] is not None,
        "spread": data["spread"] is not None, "h4Up": data["h4Up"] is not None, "news": data["news"] is not None,
        "spreadBaseline": data["spreadBaseline"] is not None, "dataAgeMs": data["dataAgeMs"] is not None})
    data["qc"] = call(quality, data)
    data["consensus"] = call(consensus, data)
    data["memory"] = {"state": rec["state"], "gateSince": rec.get("gateSince"),
                      "enterSent": rec.get("enterSent", False), "touchedBefore": rec.get("touch") is not None}
    data["cfg"] = cfg
    data["final"] = call(final, data)
    msg = call(reporter, data)["text"]
    return {"reports": reports, "qc": data["qc"], "consensus": data["consensus"], "final": data["final"],
            "message": msg}


def cancel_message(rec, reason, bid=None, ask=None):
    """The CANCELLED decision (from the Final Decision Agent's code) and its message, without market data."""
    fin = final.cancelled(rec["setup"], reason)
    text = call(reporter, {"setup": rec["setup"], "final": fin, "reports": {}, "bid": bid, "ask": ask,
                           "memory": {}})["text"]
    return fin, text
