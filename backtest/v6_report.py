"""Tables from conf_<SYM>.pkl: per entry rule, in-sample (before 2024) and out-of-sample (2024 on).
win% / avg R with the plan's TP (zone CE + 3R) and with TP = 2R from the actual entry; how often the rule fired on
zones that then worked (keeps winners) and on zones that then failed (lets losers in)."""
import sys

import numpy as np
import pandas as pd

df = pd.read_pickle(sys.argv[1])
fam = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] != "-" else None
speed = sys.argv[3] if len(sys.argv) > 3 else None
if fam:
    df = df[df.fam == fam]
if speed:
    df = df[df.fast] if speed == "fast" else df[~df.fast]
for f in sys.argv[4:]:                       # extra filters: side=1, trend=True, disc=False ...
    k, v = f.split("=")
    df = df[df[k].astype(str) == v]
meta = {"fam", "t", "oos", "side", "fate", "fast", "disc", "trend", "day"}
rules = [c for c in df.columns if c not in meta and not c.endswith((" t", " 2R", " c"))]
print(f"touches: {len(df)} (in-sample {int((~df.oos).sum())}, out-of-sample {int(df.oos.sum())}); "
      f"zones that worked: {100 * (df.fate == 'win').mean():.0f}%")
head = f"{'rule':34} {'period':4} {'n':>6} {'win%':>5} {'avgR':>6} {'gross':>6} | {'win%2R':>6} {'gross2R':>7} | " \
       f"{'on winners':>10} {'on losers':>9} {'min':>4}"
print(head)
for r in rules:
    for name, part in (("IS", df[~df.oos]), ("OOS", df[df.oos])):
        x = part[r].dropna()
        y = part[r + " 2R"].dropna() if r + " 2R" in part else pd.Series(dtype=float)
        w = part[part.fate == "win"]
        lz = part[part.fate == "loss"]
        on_w = 100 * w[r].notna().mean() if len(w) else np.nan
        on_l = 100 * lz[r].notna().mean() if len(lz) else np.nan
        mins = part[r + " t"].dropna().median() if r + " t" in part else np.nan
        cst = part[r + " c"].reindex(x.index).mean() if r + " c" in part else 0.0
        cst2 = part[r + " c"].reindex(y.index).mean() if r + " c" in part else 0.0
        print(f"{r:34} {name:4} {len(x):6d} {100 * (x > 0).mean():5.1f} {x.mean():+6.3f} {x.mean() + cst:+6.3f} | "
              f"{100 * (y > 0).mean():6.1f} {y.mean() + cst2:+7.3f} | {on_w:10.0f} {on_l:9.0f} {mins:4.0f}")
