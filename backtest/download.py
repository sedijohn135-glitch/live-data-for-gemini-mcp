"""Phase 1 data (docs/TASK_bot.md §1): XAUUSD M1 Bid candles from the cTrader Open API, through the server's read-only
route /raw/<MCP_SECRET>/history (it holds the cTrader login), month by month into Parquet. Resumable: finished
months are skipped. Usage: RAW_URL=https://<domain>/raw/<MCP_SECRET> python -m backtest.download [months=24]
or ... python -m backtest.download 2020-01 2024-11 (a range of whole months)."""
import io
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

DATA = Path(__file__).parent / "data"  # gitignored


def fetch(base, tf, start, end, symbol="XAUUSD"):
    """Candles [start, end) (UTC dates) as a DataFrame t (UTC ms), open, high, low, close, volume."""
    url = f"{base}/history?symbol={symbol}&tf={tf}&from={start}&to={end}"
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "backtest"}), timeout=600) as r:
                return pd.read_csv(io.BytesIO(r.read()))
        except (urllib.error.URLError, TimeoutError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code == 400:
                raise SystemExit(f"{tf} {start}..{end}: {e.read().decode()}") from None
            wait = 2 ** attempt * 5
            print(f"  {tf} {start}: {e}; again in {wait} s", flush=True)
            time.sleep(wait)
    raise SystemExit(f"{tf} {start}..{end}: failed 5 times")


def months(n, today=None):
    """The last n calendar months up to today: [(first day, first day of the next month)], oldest first."""
    today = today or date.today()
    first = today.replace(day=1)
    out = []
    for _ in range(n + 1):
        nxt = (first + timedelta(days=32)).replace(day=1)
        out.append((first, min(nxt, today + timedelta(days=1))))
        first = (first - timedelta(days=1)).replace(day=1)
    return out[::-1]


def month_range(first, last):
    """'YYYY-MM' .. 'YYYY-MM' inclusive -> [(first day, first day of the next month)]."""
    out, d = [], date(int(first[:4]), int(first[5:]), 1)
    while f"{d:%Y-%m}" <= last:
        nxt = (d + timedelta(days=32)).replace(day=1)
        out.append((d, nxt))
        d = nxt
    return out


def download(base, n=24, tf="M1", spans=None):
    DATA.mkdir(exist_ok=True)
    spans = spans or months(n)
    for start, end in spans:
        path = DATA / f"XAUUSD_{tf}_{start:%Y-%m}.parquet"
        current = end > date.today()
        if path.exists() and not current:
            continue
        t0 = time.time()
        frame = fetch(base, tf, start, end)
        frame.to_parquet(path, index=False)
        print(f"{tf} {start:%Y-%m}: {len(frame)} candles in {time.time() - t0:.0f} s", flush=True)
    return load(tf)


def load(tf="M1"):
    """All downloaded candles of a timeframe, oldest first, duplicates dropped."""
    files = sorted(DATA.glob(f"XAUUSD_{tf}_*.parquet"))
    frame = pd.concat([pd.read_parquet(f) for f in files]).drop_duplicates("t").sort_values("t")
    return frame.reset_index(drop=True)


if __name__ == "__main__":
    base = os.environ.get("RAW_URL", "").rstrip("/")
    if not base:
        raise SystemExit("Set RAW_URL=https://<domain>/raw/<MCP_SECRET>")
    args = sys.argv[1:]
    m1 = download(base, spans=month_range(*args)) if len(args) == 2 else download(base, int(args[0]) if args else 24)
    print(f"M1: {len(m1)} candles, {pd.to_datetime(m1.t.iloc[0], unit='ms')} -> {pd.to_datetime(m1.t.iloc[-1], unit='ms')} UTC")
