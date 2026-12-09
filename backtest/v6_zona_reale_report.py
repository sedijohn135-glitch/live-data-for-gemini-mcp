"""Zona Reale tables: per confluence score and entry rule, in-sample | out-of-sample:
n, win% (TP = leg high), net avg R, gross avg R, average RR taken at entry."""
import sys
import pandas as pd

df = pd.read_pickle(sys.argv[1])
for f in sys.argv[2:]:
    k, v = f.split("=")
    df = df[df[k].astype(str) == v]
RULES = ["TOUCH", "LIMIT CE", "MSS M1", "MSS+DISP M1", "MSS M5", "MSS+DISP M5", "DISPLACEMENT M5", "PRICE +0.5R",
         "PRICE +1R"]
print(f"zones touched: {len(df)}; zones that reached the leg high first: {100 * (df.fate == 'win').mean():.0f}%")
groups = {"all": df.index == df.index}
for sc in sorted(df.score.unique()):
    groups[f"score {sc}"] = df.score == sc
groups["score>=2"] = df.score >= 2
groups["fvg"] = df.fvg
groups["pool"] = df.pool
groups["open"] = df.open
groups["trend with"] = df.trend
groups["score>=2 & trend"] = (df.score >= 2) & df.trend
for g, m in groups.items():
    print(f"\n== {g}: {int(m.sum())} zones")
    print(f"{'rule':16} {'IS n':>5} {'win%':>5} {'net':>6} {'gross':>6} {'RR':>4} | {'OOS n':>5} {'win%':>5} {'net':>6} {'gross':>6} {'RR':>4}")
    for r in RULES:
        if r not in df:
            continue
        line = f"{r:16}"
        for part in (df[m & ~df.oos], df[m & df.oos]):
            x = part[r].dropna()
            c = part[r + " c"].reindex(x.index).mean()
            rr = part[r + " rr"].reindex(x.index).mean() if r + " rr" in part else float("nan")
            line += f" {len(x):5d} {100 * (x > 0).mean():5.1f} {x.mean():+6.3f} {x.mean() + c:+6.3f} {rr:4.1f} |"
        print(line.rstrip("|"))
