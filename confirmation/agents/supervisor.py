"""Përgjegjësi (the supervisor): he knows every process and produces nothing. He checks the work from time to time
(spot checks every ~5 min per active setup, one worker in rotation, recording any defect as a silent warning in that
worker's file), stops the line when a worker is stuck (a crash for 30 s or more: one Telegram message, and one more
when it runs again), and when the market answers against a decision he explains why it went wrong: who said yes and
who said no, in their own words, and the cause (MAKINË, RRETHANË)."""
import re

from ..contract import MIN, source_tag, validate

STUCK_MS = 30_000
SPOT_MS = 5 * MIN
WEEK_MS = 7 * 24 * 60 * MIN
MAX_WARNINGS = 50
CIRCUMSTANCES = {"HIGH_IMPACT_NEWS", "NEWS_SOON", "ABNORMAL_SPREAD", "WIDE_SPREAD", "EXTREME_VOLATILITY", "ROLLOVER",
                 "FRIDAY_CLOSE", "WEEKLY_OPEN"}
AGREE = {"PASS": {"SUPPORT_ENTRY", "NO_OPINION", "NO_INVALIDATION"},
         "CAUTION": {"WAIT", "NO_OPINION"},
         "FAIL": {"AVOID", "WAIT", "INVALIDATE"},
         "BLOCK": {"AVOID", "WAIT", "INVALIDATE"},
         "NOT_APPLICABLE": {"NO_OPINION", "NO_INVALIDATION", "WAIT", "AVOID"}}
PRICE_FIELDS = ("touchPrice", "chochLevel", "sweptLevel", "entryPrice")


def stuck(ev):
    """The workers that crashed in this evaluation (AGENT_ERROR) -> {worker: what its report says}."""
    reps = [*ev["reports"].items(), ("quality", ev["qc"]), ("consensus", ev["consensus"]), ("final", ev["final"])]
    return {k: (r.get("summary") or "crashed")[:120] for k, r in reps if "AGENT_ERROR" in (r.get("riskFlags") or [])}


def line(box, stuck_now, now):
    """Stuck for STUCK_MS -> '⛔ LINJA U NDAL' once; running again -> '✅ LINJA RINISI'. -> text or None."""
    ln = box.setdefault("line", {"since": None, "sent": False})
    if not stuck_now:
        was = ln["sent"]
        ln.update(since=None, sent=False)
        return "✅ LINJA RINISI\nPunëtorët punojnë sërish normalisht." if was else None
    if ln["since"] is None:
        ln["since"] = now
    if ln["sent"] or now - ln["since"] < STUCK_MS:
        return None
    ln["sent"] = True
    return "\n".join(["⛔ LINJA U NDAL", *[f"• {k}: {why}" for k, why in sorted(stuck_now.items())],
                      "Asnjë ENTER NOW nuk del derisa të rregullohet: kontrolli i cilësisë e mban vendimin te WAIT."])


def warn(box, worker, now, setup_id, defect, rec=None):
    """Write a silent warning into the worker's file (no Telegram)."""
    entry = box.setdefault("files", {}).setdefault(worker, {})
    ws = entry.setdefault("warnings", [])
    ws.append([now, setup_id, str(defect)[:160]])
    del ws[:-MAX_WARNINGS]
    if rec is not None:
        rec.setdefault("defects", {})[worker] = str(defect)[:160]


def _price_range(snap):
    bars = (snap.get("m1") or []) + (snap.get("m5") or []) + (snap.get("h1") or [])
    pts = [b[3] for b in bars] + [b[2] for b in bars]
    for q in (snap.get("bid"), snap.get("ask")):
        if q is not None:
            pts.append(q)
    return (min(pts), max(pts)) if pts else None


def _check_prices(rep, st, snap):
    bounds = _price_range(snap)
    if bounds is None:
        return None
    lo_px, hi_px = bounds
    d = int(st.get("digits") or 2)
    eps = max(10 ** (-d) * 1.5, 1e-6)
    for fld in PRICE_FIELDS:
        val = rep.get(fld)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and not (lo_px - eps <= val <= hi_px + eps):
            return f"{fld} {val} outside candle range {lo_px:.{d}f}-{hi_px:.{d}f}"
    facts = rep.get("facts") if isinstance(rep.get("facts"), dict) else {}
    fact_px = [facts.get(k) for k in ("sweptLevel", "sweepExtreme", "chochLevel", "higherLow")]
    fact_px += [p.get("price") for p in (facts.get("pools") or ()) if isinstance(p, dict)]
    fact_px += [x.get("price") for x in (facts.get("levels") or ()) if isinstance(x, dict)]
    fact_px += list(facts.get("sweptLevels") or ())
    for val in fact_px:
        if isinstance(val, (int, float)) and not isinstance(val, bool) and not (lo_px - eps <= val <= hi_px + eps):
            return f"fact price {val} outside candle range {lo_px:.{d}f}-{hi_px:.{d}f}"
    if d <= 0:
        return None
    plan = [st["zoneLow"], st["zoneHigh"], st["entry"], st["stopLoss"], st["invalidation"], *st.get("takeProfits", ())]
    for opt in (st.get("momentumTrigger"), rep.get("chaseLimit"), rep.get("expectedMove"), rep.get("adr"),
                rep.get("atrM1"), rep.get("atrM5")):
        if isinstance(opt, (int, float)) and not isinstance(opt, bool):
            plan.append(opt)
    span = max(hi_px, *plan) - min(lo_px, *plan)
    floor = max(0.5 * lo_px, span + eps)
    pat = re.compile(r"(?<![A-Za-z0-9.+:-])\d+\.\d{" + str(d) + r"}(?![0-9%xR])")
    texts = [rep.get("summary") or "", *(rep.get("evidenceFor") or ()), *(rep.get("evidenceAgainst") or ())]
    for txt in texts:
        for m in pat.findall(str(txt)):
            val = float(m)
            if floor <= val <= 2.0 * hi_px and not any(abs(val - p) <= eps for p in plan):
                if not (lo_px - eps <= val <= hi_px + eps):
                    return f"quoted price {m} outside candle range {lo_px:.{d}f}-{hi_px:.{d}f}"
    return None


def check_zone_touch(zt, st, snap):
    """Independently re-measure the zone touch on raw candles and live Bid."""
    buy = st["direction"] == "BUY"
    d = int(st.get("digits") or 2)
    eps = max(10 ** (-d) * 1.5, 1e-6)
    m1 = [b for b in (snap.get("m1") or ()) if b[0] >= st["timestamp"]]
    bid = snap.get("bid")
    hit = any((b[3] <= st["zoneHigh"] if buy else b[2] >= st["zoneLow"]) for b in m1)
    live = bid is not None and (bid <= st["zoneHigh"] if buy else bid >= st["zoneLow"])
    raw_touched = hit or live
    if bool(zt.get("touched")) != raw_touched:
        return f"touched={zt.get('touched')} disagrees with raw candles ({raw_touched})"
    tpx = zt.get("touchPrice")
    if raw_touched and isinstance(tpx, (int, float)):
        if (buy and tpx > st["zoneHigh"] + eps) or (not buy and tpx < st["zoneLow"] - eps):
            return f"touchPrice {tpx} did not reach the zone"
    return None


def check_liquidity_sweep(lq, zt, st, snap):
    """Independently re-measure the liquidity sweep and reclaim on raw M1 candles."""
    if lq.get("status") == "NOT_APPLICABLE":
        return None
    lvl = lq.get("sweptLevel")
    if bool(lq.get("liquidityEventDetected")) != (lvl is not None):
        return "liquidityEventDetected disagrees with sweptLevel"
    if lvl is None:
        return None
    buy = st["direction"] == "BUY"
    v0 = (zt.get("visitStart") or st["timestamp"]) - 15 * MIN
    bars = [b for b in (snap.get("m1") or ()) if b[0] >= v0]
    swept = any((b[3] < lvl + 1e-9 if buy else b[2] > lvl - 1e-9) for b in bars)
    if not swept:
        return f"claimed sweep of {lvl} never happened on raw M1 candles"
    if lq.get("reclaimConfirmed"):
        held = bool(bars) and (bars[-1][4] > lvl - 1e-9 if buy else bars[-1][4] < lvl + 1e-9)
        if not held:
            return f"claimed reclaim of {lvl} not held on last closed M1"
    return None


def inspect_worker(mod, rep, again, rec, snap, ev):
    """Spot-check one worker's report -> defect string or None."""
    if "AGENT_ERROR" in (rep.get("riskFlags") or ()) or "AGENT_ERROR" in (again.get("riskFlags") or ()):
        return "worker crashed during evaluation"
    if again != rep:
        return "re-run gave a different answer"
    bad = validate(rep, mod.SPEC)
    if bad:
        return f"schema violation: {bad[0]}"
    if rep.get("recommendation") not in AGREE.get(rep.get("status"), ()):
        return f"status {rep.get('status')} disagrees with recommendation {rep.get('recommendation')}"
    px_err = _check_prices(rep, rec["setup"], snap)
    if px_err:
        return px_err
    if mod.SPEC.key == "zoneTouch":
        return check_zone_touch(rep, rec["setup"], snap)
    if mod.SPEC.key == "liquidity":
        return check_liquidity_sweep(rep, ev["reports"]["zoneTouch"], rec["setup"], snap)
    return None


def spot_check(box, rec, ev, snap, cfg, now, staff, line_mods, rerun_fn):
    """Every ~5 min per active setup, inspect one worker in rotation and re-measure zoneTouch & liquidity sweep.
    A defect writes a silent warning into that worker's file (no Telegram). -> {worker: defect}."""
    last = rec.get("spotAt")
    if last is None:
        rec["spotAt"] = rec.get("created", now)
        last = rec["spotAt"]
    if now - last < SPOT_MS:
        return {}
    idx = rec.get("spotIdx", 0) % len(line_mods)
    mod = line_mods[idx]
    rec["spotAt"], rec["spotIdx"] = now, idx + 1
    found = {}
    key = mod.SPEC.key
    again = rerun_fn(mod, rec, snap, cfg, now, ev, staff)
    err = inspect_worker(mod, ev["reports"][key], again, rec, snap, ev)
    if err:
        found[key] = err
    zt_err = check_zone_touch(ev["reports"]["zoneTouch"], rec["setup"], snap)
    if zt_err and "zoneTouch" not in found:
        found["zoneTouch"] = zt_err
    if "liquidity" in ev["reports"] and "liquidity" not in found:
        lq_err = check_liquidity_sweep(ev["reports"]["liquidity"], ev["reports"]["zoneTouch"], rec["setup"], snap)
        if lq_err:
            found["liquidity"] = lq_err
    for w, why in found.items():
        warn(box, w, now, rec["id"], why, rec)
    return found


def snapshot(ev, rec=None):
    """At the decision: each worker's stance in its own words, the missing gates and the circumstances."""
    fin, reps = ev["final"], ev["reports"]
    return {"words": {k: [s, (reps.get(k) or {}).get("summary", "")[:140]] for k, s in fin["board"].items()
                      if s != "NEUTRAL"},
            "gates": fin["failedGates"][:3], "keys": list(fin.get("failedKeys") or []),
            "flags": sorted({f for r in reps.values() for f in (r.get("riskFlags") or []) if f in CIRCUMSTANCES}),
            "defects": dict((rec or {}).get("defects") or {})}


def gate_costs(box, rec, worked):
    """A touched setup stayed out and the market answered: each gate that held it back blocked a winner or a loser
    (box['gates'][key] = [winners blocked, losers blocked])."""
    if rec.get("enterSent") or not rec.get("why"):
        return
    for k in rec["why"].get("keys", []):
        box.setdefault("gates", {}).setdefault(k, [0, 0])[not worked] += 1


def post_mortem(rec, worked, box=None, now=None):
    """The market answered against the decision (ENTER NOW and the SL first, or no entry and TP1 first): who was
    wrong and who was right, in their own words, and the cause (PAKUJDESI, RRETHANË, MAKINË); writes the blame into
    the workers' files when `box` is given. -> text or None."""
    why, entered, st = rec.get("why"), bool(rec.get("enterSent")), rec["setup"]
    if not why or entered == bool(worked):
        return None
    yes = [(k, w) for k, (s, w) in why["words"].items() if s == "SUPPORT"]
    no = [(k, w) for k, (s, w) in why["words"].items() if s == "AGAINST"]
    wrong, right = (yes, no) if entered else (no, yes)
    said = ("thanë PO", "thanë JO") if entered else ("thanë JO", "thanë PO")
    lines = [f"🔍 PËRGJEGJËSI ({source_tag(st)}) · pse doli gabim · {st['symbol']} {st['direction']} · {st['setupId']}",
             "ENTER NOW, por SL-ja erdhi e para." if entered else
             f"Pa hyrje ({rec.get('decision')}), por TP1 erdhi i pari."]
    if wrong:
        lines += [f"E gabuan ({said[0]}):", *[f"• {k}: {w}" for k, w in wrong[:6]]]
    if right:
        lines += [f"E kishin të drejtë ({said[1]}):", *[f"• {k}: {w}" for k, w in right[:4]]]
    defects = dict(why.get("defects") or {})
    defects.update(rec.get("defects") or {})
    careless = [(k, defects[k]) for k, _ in wrong if k in defects] or list(defects.items())
    care = ("PAKUJDESI: " + "; ".join(f"{k} ({d})" for k, d in careless[:2])) if careless else None
    mach = ("MAKINË: rregullat e lanë ENTER NOW të kalojë" if entered
            else "MAKINË: e mbajtën jashtë " + ("; ".join(why["gates"]) or "rregullat"))
    circ = "RRETHANË: " + ", ".join(why["flags"]) if why["flags"] else None
    causes = [x for x in [care, *([circ, mach] if entered and circ else [mach, circ])] if x]
    first, second = causes[0], (causes[1] if len(causes) > 1 else None)
    if box is not None:
        t = rec.get("updated") or st.get("timestamp", 0) if now is None else now
        blamed = {k: ("PAKUJDESI" if k in defects else ("RRETHANË" if circ and entered else "MAKINË"))
                  for k, _ in wrong}
        for k in defects:
            blamed.setdefault(k, "PAKUJDESI")
        for k, cause in blamed.items():
            entry = box.setdefault("files", {}).setdefault(k, {})
            entry["blames"] = entry.get("blames", 0) + 1
            bl = entry.setdefault("blame", [])
            bl.append([t, st["setupId"], cause])
            del bl[:-MAX_WARNINGS]
    return "\n".join(lines + ["Shkaku: " + first + (f"; edhe {second}" if second else "") + "."])


WALLS = ("zoneTouch", "priceAction", "riskReward", "invalidation", "feed", "news", "spread")  # never on probation
CASES = 30  # a worker's record counts only after this many cases


def sheet(box, bench=(), now=None):
    """The staff sheet from the ledger ({worker: [right, wrong]}) and spot-check files -> {worker: cases, right, wrong,
    accuracy, warnings, recentWarnings, blames, status, weight, vote}. Earned weight: 1 until 30 cases, then 1 ± up to
    0.3 (accuracy 75%+: 1.3; 25% or less: 0.7). PROBATION (accuracy under 45% after 30 cases, or 3+ warnings in 7
    days): weight ×0.5 and half a vote. BENCHED (only the owner, with CONFIRMATION_BENCH): out of the vote and the
    weights. The walls are never on probation or benched."""
    ledger, stored, files = box.get("ledger") or {}, box.get("files") or {}, {}
    for k in set(ledger) | set(bench) | set(stored):
        right, wrong = ledger.get(k, [0, 0])
        n = right + wrong
        acc = right / n if n else 0.5
        f_doc = stored.get(k) or {}
        ws = f_doc.get("warnings") or []
        recent = sum(1 for w in ws if isinstance(w, (list, tuple)) and (now is None or now - w[0] <= WEEK_MS))
        earned = 1.0 if n < CASES else 1 + 0.3 * max(-1.0, min(1.0, (acc - 0.5) / 0.25))
        prob = (n >= CASES and acc < 0.45) or recent >= 3
        status = "ACTIVE" if k in WALLS else "BENCHED" if k in bench else "PROBATION" if prob else "ACTIVE"
        vote = {"ACTIVE": 1, "PROBATION": 0.5, "BENCHED": 0}[status]
        files[k] = {"cases": n, "right": right, "wrong": wrong, "accuracy": round(100 * acc) if n else None,
                    "warnings": len(ws), "recentWarnings": recent, "blames": f_doc.get("blames", 0),
                    "status": status, "weight": round(earned * vote, 2), "vote": vote}
    return files


def discipline(box, files):
    """A worker that falls on probation (accuracy <45% after 30 cases, or 3+ warnings in 7 days): one Telegram note;
    still bad (30 more cases or 3 more warnings on probation): one removal proposal (the owner decides:
    CONFIRMATION_BENCH on Railway); back to ACTIVE: one recovery note."""
    seen, out = box.setdefault("staffNotes", {}), []
    for k, f in sorted(files.items()):
        note = seen.get(k)
        low_acc = f["cases"] >= CASES and (f["accuracy"] or 0) < 45
        if f["status"] == "PROBATION" and note is None:
            seen[k] = {"at": f["cases"], "warns": f.get("warnings", 0), "proposed": False}
            why = (f"Saktësia {f['accuracy']}% pas {f['cases']} rastesh (nën 45%)." if low_acc
                   else f"{f['recentWarnings']} paralajmërime në 7 ditët e fundit (pakujdesi në kontrolle).")
            out.append(f"📋 PËRGJEGJËSI · {k} në PROVË\n{why} Tani ka gjysmë vote dhe peshë ×0.5. Nëse nuk "
                       "përmirësohet, do të propozoj ta heqësh.")
        elif f["status"] == "PROBATION" and not note["proposed"] and (
                f["cases"] - note["at"] >= CASES or f.get("warnings", 0) - note.get("warns", 0) >= 3):
            note["proposed"] = True
            more_cases = f["cases"] - note["at"] >= CASES
            why = (f"Edhe pas {f['cases'] - note['at']} rastesh të tjera saktësia është {f['accuracy']}%."
                   if more_cases else f"Edhe {f['warnings'] - note.get('warns', 0)} paralajmërime të tjera në provë "
                                      f"({f['recentWarnings']} në 7 ditë).")
            out.append(f"🗳 PËRGJEGJËSI · propozim: hiqe {k}\n{why} Për ta hequr nga vota vendos "
                       f"CONFIRMATION_BENCH={k} në Railway. Vendimi është yti.")
        elif f["status"] == "ACTIVE" and note is not None:
            del seen[k]
            tail = (f"saktësia {f['accuracy']}% pas {f['cases']} rastesh." if f["accuracy"] is not None
                    else "pa paralajmërime të reja në 7 ditët e fundit.")
            out.append(f"✅ PËRGJEGJËSI · {k} doli nga prova: {tail}")
    return out
