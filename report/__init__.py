"""Phase 1 report (docs/TASK_bot.md §5): Markdown + HTML with charts, written to report/out/. Text in Albanian."""
import base64
import bisect
import json
from pathlib import Path

import markdown
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import core  # noqa: E402

OUT = Path(__file__).parent / "out"
MIN = core.MIN


def table(head, body):
    return "\n".join(["| " + " | ".join(map(str, head)) + " |", "|" + "---|" * len(head)]
                     + ["| " + " | ".join("" if x is None else str(x) for x in row) + " |" for row in body])


def row_of(name, m):
    return [name, m["trades"], m.get("trades_per_day", ""), m.get("win%", ""), m.get("expectancy", ""),
            m.get("profit_factor", ""), m.get("max_dd_R", ""), m.get("longest_losing_streak", ""),
            m.get("positive_months%", ""), m.get("fill%", ""), m.get("total_R", "")]


HEAD = ["variant", "trades", "trades/day", "win %", "expectancy R", "PF", "max DD R", "losing streak", "% months +",
        "fill %", "total R"]


def equity_chart(path, res, split, title):
    trades = sorted((r for r in res if r.get("r") is not None), key=lambda r: r["fill_t"])
    xs, ys, cum = [], [], 0.0
    for r in trades:
        cum += r["r"]
        xs.append(core.server_time(r["fill_t"]))
        ys.append(cum)
    fig, ax = plt.subplots(figsize=(10, 3.6))
    ax.plot(xs, ys, color="#2563eb", lw=1.4)
    ax.axvline(core.server_time(split), color="#dc2626", ls="--", lw=1)
    ax.text(core.server_time(split), max(ys or [0]), "  out-of-sample", color="#dc2626", va="top", fontsize=9)
    ax.axhline(0, color="#888", lw=0.6)
    ax.set_title(title, fontsize=11)
    ax.set_ylabel("R kumulative")
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def months_chart(path, months, title):
    fig, ax = plt.subplots(figsize=(10, 3.2))
    keys = list(months)
    ax.bar(keys, [months[k] for k in keys], color=["#16a34a" if months[k] > 0 else "#dc2626" for k in keys])
    ax.axhline(0, color="#888", lw=0.6)
    ax.set_title(title, fontsize=11)
    ax.set_ylabel("R")
    ax.tick_params(axis="x", rotation=60, labelsize=8)
    ax.grid(axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def mae_chart(path, res):
    trades = [r for r in res if r.get("r") is not None]
    fig, ax = plt.subplots(figsize=(10, 3.2))
    bins = [x / 10 for x in range(0, 21)]
    ax.hist([min(r["mae_a"], 2) for r in trades if r["r"] > 0], bins=bins, alpha=0.7, color="#16a34a", label="fitues")
    ax.hist([min(r["mae_a"], 2) for r in trades if r["r"] <= 0], bins=bins, alpha=0.6, color="#dc2626", label="humbës")
    ax.set_xlabel("MAE (float) në njësi ATR14(M15), e prerë te 2")
    ax.set_ylabel("trade")
    ax.legend()
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def trade_chart(path, o, r, m5, t5):
    """M5 candles around one trade: the FVG, entry / SL / TP, the fill and the exit."""
    a = bisect.bisect_left(t5, o["x_t"] - 30 * MIN)
    end = (r.get("exit_t") or o["expiry_t"]) + 30 * MIN
    b = min(bisect.bisect_left(t5, end), a + 160)
    bars = m5[a:b]
    fig, ax = plt.subplots(figsize=(9, 4))
    for i, (t, op, hi, lo, cl, _) in enumerate(bars):
        color = "#16a34a" if cl >= op else "#dc2626"
        ax.vlines(i, lo, hi, color=color, lw=0.8)
        ax.add_patch(plt.Rectangle((i - 0.35, min(op, cl)), 0.7, max(abs(cl - op), 0.01), color=color))
    idx = lambda ms: bisect.bisect_left([x[0] for x in bars], ms)  # noqa: E731
    ax.axhspan(o["fvg"]["lo"], o["fvg"]["hi"], color="#facc15", alpha=0.25, label=f"FVG {o['fvg']['tf']}")
    for level, color, name in ((o["entry"], "#2563eb", "entry"), (o["sl"], "#dc2626", "SL"), (o["tp"], "#16a34a", "TP")):
        ax.axhline(level, color=color, lw=1, ls="--", label=f"{name} {level:.2f}")
    ax.plot(idx(o["x_t"]), o["x"], marker="o", color="black", ms=5)
    ax.annotate("X", (idx(o["x_t"]), o["x"]), textcoords="offset points", xytext=(4, -10 if o["side"] == "BUY" else 6))
    ax.axvline(idx(o["placed_t"]), color="#6b7280", lw=0.8)
    if r.get("fill_t"):
        ax.axvline(idx(r["fill_t"]), color="#2563eb", lw=0.8)
    ticks = list(range(0, len(bars), max(1, len(bars) // 8)))
    ax.set_xticks(ticks, [core.when(bars[i][0])[6:] for i in ticks], fontsize=8)
    ax.set_title(f"{o['side']} {core.when(o['placed_t'])[:5]} · {', '.join(o['pools'][:2])} · {r['status']} "
                 f"{r['r']:+.2f}R", fontsize=10)
    ax.legend(fontsize=7, loc="best")
    ax.grid(alpha=0.2)
    fig.tight_layout()
    fig.savefig(path, dpi=100)
    plt.close(fig)


def write(rep, results, lab, pick, bounds):
    OUT.mkdir(exist_ok=True)
    is_start, is_end, oos_end = bounds
    p, res, orders, _ = results[pick]
    by_id = {o["id"]: o for o in orders}
    md = ["# Phase 1 — backtest-i i strategjisë v1 (XAUUSD)\n",
          f"Të dhënat: {rep['data']['m1']:,} qirinj M1 (Bid) nga cTrader Open API, ora MT5. In-sample "
          f"{rep['data']['in_sample'][0]} → {rep['data']['in_sample'][1]} ({rep['data']['days_is']} ditë tregtimi), "
          f"out-of-sample → {rep['data']['out_of_sample'][1]} ({rep['data']['days_oos']} ditë). Kostot: spread "
          f"{p.spread}, komision {p.commission} pikë/round turn, slippage {p.slippage} në stop. 1R = hyrja→SL + kostot.\n"]
    if "aggregation_check" in rep:
        a = rep["aggregation_check"]
        md += ["## Kontrolli i qirinjve", f"M5/M15/H1 të ndërtuar nga M1 kundrejt qirinjve të API-së, kampioni {a['sample']}:\n",
               table(["TF", "API", "të përputhur", "OHLC ndryshe", "mungojnë në M1"],
                     [[tf, v["api"], v["matched"], v["mismatched"], v["missing_in_m1"]] for tf, v in a.items() if tf != "sample"]), ""]
    md += ["## Zgjedhja", rep["rule"], "",
           "### Të gjitha variantet e testuara — vetëm in-sample",
           table(HEAD, [row_of(n, v["in_sample"]) for n, v in rep["variants"].items()]), "",
           f"**Zgjodhi rregulli:** `{pick}`.\n"]
    oos = rep["oos"]
    md += ["## Out-of-sample (një herë)", table(HEAD, [row_of(pick, oos)]), "",
           "### Porta për Phase 2",
           table(["kushti", "vlera", "duhet", "kaloi"], [[n, v, need, "PO" if ok else "JO"] for n, v, need, ok in rep["gate"]]),
           "", f"**Porta: {'KALOI' if all(x[3] for x in rep['gate']) else 'NUK KALOI'}.**\n"]
    eq_png, mo_png, mae_png = OUT / "equity.png", OUT / "months.png", OUT / "mae.png"
    equity_chart(eq_png, res, is_end, f"{pick}: R kumulative (in-sample + out-of-sample)")
    all_months = {}
    for r in res:
        if r.get("r") is not None:
            k = f"{core.server_time(r['fill_t']):%Y-%m}"
            all_months[k] = all_months.get(k, 0) + r["r"]
    months_chart(mo_png, dict(sorted(all_months.items())), f"{pick}: R për muaj")
    mae_chart(mae_png, [r for r in res if is_end <= r["placed_t"]] or res)
    md += ["![equity](equity.png)", "![months](months.png)", "", "## Float (MAE)",
           "Sa shkoi çmimi kundër hyrjes ndërsa trade-i ishte hapur (out-of-sample):\n",
           table(["", "p50", "p75", "p90", "max"],
                 [[k, *oos.get(k, {}).values()] for k in ("mae_winners_pts", "mae_losers_pts", "mae_winners_atr", "mae_losers_atr")]),
           "", "![mae](mae.png)", ""]
    for part in ("in_sample", "out_of_sample"):
        md.append(f"## Ndarjet — {part.replace('_', '-')}")
        for name, groups in rep["splits"][part].items():
            md += [f"**{name}**\n", table(["", "trades", "win %", "expectancy R", "total R"],
                                          [[k, v["trades"], v["win%"], v["expectancy"], v["total_R"]] for k, v in groups.items()]), ""]
    md += ["## Ndjeshmëria ndaj spread-it",
           table(["spread", "IS expectancy", "IS PF", "OOS expectancy", "OOS PF", "OOS trades"],
                 [[sp, v["in_sample"].get("expectancy"), v["in_sample"].get("profit_factor"), v["out_of_sample"].get("expectancy"),
                   v["out_of_sample"].get("profit_factor"), v["out_of_sample"]["trades"]] for sp, v in rep["spread"].items()]), "",
           "## Walk-forward (4 blloqe × 6 muaj)",
           "Blloku 1 nuk ka të dhëna para tij; blloqet 2–4 zgjedhin variantin me të njëjtin rregull mbi gjithë të dhënat para bllokut.\n",
           table(["blloku", f"`{pick}` expectancy", "trades", "zgjedhja WF", "WF expectancy", "WF trades"],
                 [[w["block"], w["selected_result"].get("expectancy"), w["selected_result"]["trades"], w.get("walk_forward_pick", "—"),
                   w.get("walk_forward_result", {}).get("expectancy", "—"), w.get("walk_forward_result", {}).get("trades", "—")]
                  for w in rep["walk_forward"]]), "",
           "## Shembujt e referencës (FVG M15, SL te skaji i largët, KZ + 07:00–09:00)"]
    for ex in rep["reference"]:
        md.append(f"**{ex['example']})** {ex['expected']}\n")
        if ex["found"]:
            md.append(f"- U gjet: pool {', '.join(ex['pools'])}; X {ex['x']}; CHoCH {ex['choch']}; zona {ex['zone']}; "
                      f"limit {ex['entry']} (SL {ex['sl']}, TP {ex['tp']}) më {ex['placed']}; rezultati: {ex['result']}"
                      f"{' më ' + ex['fill'] if ex['fill'] else ''}{' ' + format(ex['r'], '+.2f') + 'R' if ex['r'] is not None else ''}.\n")
        else:
            md.append("- Nuk u gjet me këtë X. Sweep-et e asaj dite me këtë X dhe si mbaruan:\n")
            md += [f"  - {s['pools']} breach {s['breach']}, X {s['x']}, CHoCH {s['choch']}: **{s['ended']}** ({s['at']})" for s in ex["sweeps"]] or ["  - asnjë sweep me këtë X"]
            md.append("")
    trades = sorted((r for r in res if r.get("r") is not None), key=lambda r: r["fill_t"])
    picks = [trades[i * (len(trades) - 1) // 19] for i in range(20)] if len(trades) >= 20 else trades
    md.append(f"## 20 trade shembull ({pick})")
    t5 = [b[0] for b in lab.m5]
    for k, r in enumerate(picks):
        name = f"trade_{k + 1:02d}.png"
        trade_chart(OUT / name, by_id[r["id"]], r, lab.m5, t5)
        md.append(f"![{name}]({name})")
    notes = Path(__file__).parent / "notes.md"  # the conclusions, written after reading the numbers
    if notes.exists():
        md.insert(md.index(f"## 20 trade shembull ({pick})"), notes.read_text())
    (OUT / "REPORT.md").write_text("\n".join(md) + "\n")
    (OUT / "results.json").write_text(json.dumps({k: v for k, v in rep.items() if k != "examples"}, indent=1, default=str))
    html = markdown.markdown("\n".join(md), extensions=["tables"])
    for png in OUT.glob("*.png"):  # self-contained HTML
        html = html.replace(f'src="{png.name}"', f'src="data:image/png;base64,{base64.b64encode(png.read_bytes()).decode()}"')
    (OUT / "report.html").write_text(
        "<!doctype html><html lang='sq'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Phase 1 backtest</title><style>body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:auto;padding:16px;"
        "color:#111;background:#fff}table{border-collapse:collapse;display:block;overflow-x:auto;font-size:13px}td,th{border:1px "
        "solid #ddd;padding:4px 8px;text-align:right}th{background:#f3f4f6}img{max-width:100%}@media(prefers-color-scheme:dark)"
        "{body{background:#111;color:#eee}th{background:#222}td,th{border-color:#333}}</style>" + html + "</html>")
    return OUT / "REPORT.md"


def write_check(rep, res, split):
    """The one-run check of a fixed configuration -> report/out/v<version>/REPORT.md and report.html."""
    out = OUT / f"v{rep['version']}"
    out.mkdir(parents=True, exist_ok=True)
    md = [f"# Kontroll: strategjia {rep['name']} — një ekzekutim, pa tuning\n",
          f"Të njëjtat 24 muaj si Phase 1: in-sample {rep['data']['in_sample'][0]} → {rep['data']['in_sample'][1]} "
          f"({rep['data']['days_is']} ditë tregtimi), out-of-sample → {rep['data']['out_of_sample'][1]} "
          f"({rep['data']['days_oos']} ditë). Asnjë variant dhe asnjë zgjedhje: vetëm konfigurimi i `config.yaml`.\n",
          "**Konfigurimi:** " + ", ".join(f"`{k}={v}`" for k, v in rep["params"].items()) + "\n",
          "## Rezultati", table(HEAD, [row_of("in-sample", rep["in_sample"]), row_of("out-of-sample", rep["out_of_sample"])]), "",
          "![equity](equity.png)", "", "Si mbaruan urdhrat:\n",
          table(["", "in-sample", "out-of-sample"],
                [[k, rep["in_sample"]["statuses"].get(k, 0), rep["out_of_sample"]["statuses"].get(k, 0)]
                 for k in sorted(set(rep["in_sample"]["statuses"]) | set(rep["out_of_sample"]["statuses"]))]), "",
          "## Float (MAE), out-of-sample",
          table(["", "p50", "p75", "p90", "max"],
                [[k, *rep["out_of_sample"].get(k, {}).values()] for k in ("mae_winners_pts", "mae_losers_pts", "mae_winners_atr", "mae_losers_atr")]), ""]
    for title, key in (("BUY / SELL", "direction"), ("Sipas dritareve V17 të orës së mbushjes (një trade mund të jetë në disa)", "windows")):
        md.append(f"## {title}")
        for part in ("in_sample", "out_of_sample"):
            md += [f"**{part.replace('_', '-')}**\n", table(["", "trades", "win %", "expectancy R", "total R"],
                   [[k, v["trades"], v["win%"], v["expectancy"], v["total_R"]] for k, v in rep[f"{part}_{key}"].items()]), ""]
    md.append("## Shembujt e referencës")
    for ex in rep["reference"]:
        md.append(f"**{ex['example']})** {ex['expected']}\n")
        if ex["found"]:
            md.append(f"- U gjet: pool {', '.join(ex['pools'])}; X {ex['x']}; CHoCH {ex['choch']}; zona {ex['zone']}; "
                      f"limit (Bid) {ex['entry']} (SL {ex['sl']}, TP {ex['tp']}) më {ex['placed']}; rezultati: {ex['result']}"
                      f"{' më ' + ex['fill'] if ex['fill'] else ''}{' ' + format(ex['r'], '+.2f') + 'R' if ex['r'] is not None else ''}.\n")
        else:
            md.append("- Nuk u gjet me këtë X. Sweep-et e asaj dite me këtë X dhe si mbaruan:\n")
            md += [f"  - {s['pools']} breach {s['breach']}, X {s['x']}, CHoCH {s['choch']}: **{s['ended']}** ({s['at']})"
                   for s in ex["sweeps"]] or ["  - asnjë sweep me këtë X"]
            md.append("")
    md += ["## Sweep-et", table(["si mbaroi", "sa"], sorted(rep["sweeps"].items(), key=lambda kv: -kv[1]))]
    equity_chart(out / "equity.png", res, split, f"{rep['name']}: R kumulative")
    (out / "REPORT.md").write_text("\n".join(md) + "\n")
    (out / "results.json").write_text(json.dumps(rep, indent=1, default=str))
    html = markdown.markdown("\n".join(md), extensions=["tables"]).replace(
        'src="equity.png"', f'src="data:image/png;base64,{base64.b64encode((out / "equity.png").read_bytes()).decode()}"')
    (out / "report.html").write_text(
        "<!doctype html><html lang='sq'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Kontroll {rep['name']}</title><style>body{{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:auto;"
        "padding:16px;color:#111;background:#fff}table{border-collapse:collapse;display:block;overflow-x:auto;font-size:13px}"
        "td,th{border:1px solid #ddd;padding:4px 8px;text-align:right}th{background:#f3f4f6}img{max-width:100%}"
        "@media(prefers-color-scheme:dark){body{background:#111;color:#eee}th{background:#222}td,th{border-color:#333}}</style>"
        + html + "</html>")
    return out / "REPORT.md"


def write_hypotheses(rep):
    """H5 / H6 / H7 against v1.1 -> report/out/hypotheses/REPORT.md and report.html."""
    out = OUT / "hypotheses"
    out.mkdir(parents=True, exist_ok=True)
    pick = rep["selected"]
    md = ["# Hipotezat H5 / H6 / H7 kundrejt v1.1\n",
          f"Të njëjtat 24 muaj: in-sample {rep['data']['in_sample'][0]} → {rep['data']['in_sample'][1]} ({rep['data']['days_is']} "
          f"ditë), out-of-sample → {rep['data']['out_of_sample'][1]} ({rep['data']['days_oos']} ditë). Secila hipotezë vetëm mbi "
          "v1.1, pa tuning.\n",
          "- **H5**: BUY vetëm kur buza e poshtme e FVG-së është ≤ 50% e këmbës nga X te high-i më i lartë para urdhrit "
          "(SELL pasqyrë). Hyrja, SL, TP si v1.1.",
          f"- **H6**: Seek & Destroy: ditët kur 09:00–12:00 mori edhe high-in edhe low-in e Asian range (02:00–07:00) → pa "
          f"mbushje 14:00–18:00. U gjetën {rep['seek_destroy_days']} ditë të tilla në 24 muaj. (\"Pa hyrje të reja\" = pa mbushje.)",
          "- **H7**: pa mbushje 18:00–20:30 MT5, në vend të 19:00–20:00.\n",
          "## Rregulli i vendimit", rep["rule"], "", "## In-sample",
          table(HEAD, [row_of(n, m) for n, m in rep["in_sample"].items()]), "",
          "Si mbaruan urdhrat (in-sample):\n"]
    keys = sorted({k for m in rep["in_sample"].values() for k in m["statuses"]})
    md += [table(["", *rep["in_sample"]], [[k, *(m["statuses"].get(k, 0) for m in rep["in_sample"].values())] for k in keys]), "",
           f"**Fitoi rregulli:** `{pick}`.\n", "## Out-of-sample (vetëm fituesi, një herë)",
           table(HEAD, [row_of(pick, rep["oos"])]), "", "### Porta për Phase 2",
           table(["kushti", "vlera", "duhet", "kaloi"], [[n, v, need, "PO" if ok else "JO"] for n, v, need, ok in rep["gate"]]),
           "", f"**Porta: {'KALOI' if all(x[3] for x in rep['gate']) else 'NUK KALOI'}.**\n",
           "## Vetëm info: v1.1 sipas orës së mbushjes (MT5)", "Pa rregull dhe pa vendim; dritaret mbivendosen (15:30–18:00 "
           "përfshin 16:00–16:30).\n"]
    for part in ("in_sample", "out_of_sample"):
        md += [f"**{part.replace('_', '-')}**\n", table(["", "trades", "win %", "expectancy R", "total R"],
               [[k, *(rep["info"][part].get(k, {}).get(c, 0) for c in ("trades", "win%", "expectancy", "total_R"))]
                for k in ("14:00–14:30", "15:00–15:30", "16:00–16:30", "15:30–18:00")]), ""]
    notes = Path(__file__).parent / "notes_hypotheses.md"  # written after reading the numbers
    if notes.exists():
        md.append(notes.read_text())
    (out / "REPORT.md").write_text("\n".join(md) + "\n")
    (out / "results.json").write_text(json.dumps(rep, indent=1, default=str))
    (out / "report.html").write_text(
        "<!doctype html><html lang='sq'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Hipotezat H5-H7</title><style>body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:auto;padding:16px;"
        "color:#111;background:#fff}table{border-collapse:collapse;display:block;overflow-x:auto;font-size:13px}td,th{border:1px "
        "solid #ddd;padding:4px 8px;text-align:right}th{background:#f3f4f6}@media(prefers-color-scheme:dark){body{background:"
        "#111;color:#eee}th{background:#222}td,th{border-color:#333}}</style>"
        + markdown.markdown("\n".join(md), extensions=["tables"]) + "</html>")
    return out / "REPORT.md"


def write_calendar(rep):
    """v1.1-cal and H1a-H4 -> report/out/v1.1-cal/REPORT.md and report.html."""
    out = OUT / "v1.1-cal"
    out.mkdir(parents=True, exist_ok=True)
    pick, d = rep["selected"], rep["data"]
    ex = rep["news_exclusion_is"]
    md = ["# v1.1-cal dhe hipotezat H1a–H4\n",
          f"{rep['m1']:,} qirinj M1 XAUUSD (cTrader, Bid). In-sample {d['in_sample'][0]} → {d['in_sample'][1]} "
          f"({d['days_is']} ditë tregtimi; pjesa nga 2024-12 ishte parë tashmë). Out-of-sample {d['out_of_sample'][0]} → "
          f"{d['out_of_sample'][1]} ({d['days_oos']} ditë), i paparë deri tani.\n",
          "## Kalendari i lajmeve (TASK_bot §3.10)",
          f"`backtest/usd_high_news_2020-2026.csv`: {rep['news_events']} lajme USD me impakt të lartë (ForexFactory, "
          "ora MT5 = ora e New York-ut + 7). **v1.1-cal** = v1.1 me këtë kalendar: pa mbushje ±30 min nga çdo lajm, si "
          "live.\n",
          table(["përjashtimi i lajmeve (in-sample)", "mbushje të hequra"],
                [["orët fikse 15:15 / 15:30 / 17:00 çdo ditë pune (para)", ex["fixed times"]],
                 ["kalendari i vërtetë (v1.1-cal)", ex["calendar"]]]), "",
          "## Hipotezat (secila veçmas mbi v1.1-cal, pa tuning)",
          "- **H1a wick**: qiriri M5 që merr pool-in mbyllet përsëri brenda nivelit; përndryshe s'ka sweep.",
          "- **H1b Type 7 / TBS**: qiriri M5 që merr pool-in mbyllet përtej nivelit, dhe qiriri M5 pasues mbyllet përsëri "
          "brenda; sweep-i nis atëherë.",
          "- **H2 pa mur**: në momentin e urdhrit s'ka FVG H1/H4 të pambushur (asnjë qiri s'ka hyrë në të) në drejtim të "
          "kundërt mes hyrjes dhe TP-së.",
          "- **H3 bias CRT ditor**: dje çmimi kaloi nën low-in e pardjeshëm → mbyllje mbi të = vetëm BUY sot, poshtë tij = "
          "vetëm SELL; pasqyra për high-in. Kur bien ndesh ose mungojnë, pa filtër.",
          "- **H4 First Presented FVG**: në 08:30–09:00, 14:00–14:30, 20:30–21:00 MT5, FVG-ja e parë M1 me të tre qirinjtë "
          "brenda dritares; tregtohet vetëm kur një pool (cilido) u mor në 60 minutat para qiririt të saj të parë dhe qiriri "
          "i mesëm ka trup ≥ 2×ATR10 M1. Drejtimi = i FVG-së. Hyrja, SL, TP dhe afati si te v1.1.\n",
          "## Rregulli i vendimit", rep["rule"], "", "## In-sample",
          table(HEAD, [row_of(n, m) for n, m in rep["in_sample"].items()]), "", "Si mbaruan urdhrat (in-sample):\n"]
    keys = sorted({k for m in rep["in_sample"].values() for k in m["statuses"]})
    md += [table(["", *rep["in_sample"]], [[k, *(m["statuses"].get(k, 0) for m in rep["in_sample"].values())] for k in keys]), "",
           "H4: si përfunduan dritaret (7 vite):\n",
           table(["", "sa"], sorted(rep["h4_windows"].items(), key=lambda kv: -kv[1])), "",
           f"**Fitoi rregulli:** `{pick}`.\n", "## Out-of-sample 2020–2022 (vetëm fituesi, një herë)",
           table(HEAD, [row_of(pick, rep["oos"])]), "", "### Porta për Phase 2",
           table(["kushti", "vlera", "duhet", "kaloi"], [[n, v, need, "PO" if ok else "JO"] for n, v, need, ok in rep["gate"]]),
           "", f"**Porta: {'KALOI' if all(x[3] for x in rep['gate']) else 'NUK KALOI'}.**\n",
           "## Vetëm info, in-sample: v1.1-cal sipas orës së mbushjes (MT5)",
           table(["", "trades", "win %", "expectancy R", "total R"],
                 [[k, *(rep["info_spans"].get(k, {}).get(c, 0) for c in ("trades", "win%", "expectancy", "total_R"))]
                  for k in ("14:00–14:30", "15:00–15:30", "16:00–16:30", "15:30–18:00")]), "",
           "## Vetëm info, in-sample: mbushjet ±30 min nga lajmet e vërteta, po të mos përjashtoheshin",
           table(["", "trades", "win %", "expectancy R", "total R"],
                 [[k, v["trades"], v["win%"], v["expectancy"], v["total_R"]] for k, v in rep["info_news"].items()]), ""]
    notes = Path(__file__).parent / "notes_calendar.md"
    if notes.exists():
        md.append(notes.read_text())
    (out / "REPORT.md").write_text("\n".join(md) + "\n")
    (out / "results.json").write_text(json.dumps(rep, indent=1, default=str))
    (out / "report.html").write_text(
        "<!doctype html><html lang='sq'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>v1.1-cal</title><style>body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:auto;padding:16px;"
        "color:#111;background:#fff}table{border-collapse:collapse;display:block;overflow-x:auto;font-size:13px}td,th{border:1px "
        "solid #ddd;padding:4px 8px;text-align:right}th{background:#f3f4f6}@media(prefers-color-scheme:dark){body{background:"
        "#111;color:#eee}th{background:#222}td,th{border-color:#333}}</style>"
        + markdown.markdown("\n".join(md), extensions=["tables"]) + "</html>")
    return out / "REPORT.md"
