"""
Scope and price the Databento quote pull for stress-day cost calibration
(workflow section 3.2). No returns are computed.

    python -m research.killed.stress_residual_reversal.databento_scope select
    python -m research.killed.stress_residual_reversal.databento_scope cost

select  Fixes the sample and writes databento_scope.json:
        - days: chosen from VIX alone (trailing-252-day percentile, IBKR VIX daily, no stock
          returns) inside the daily-close cache window, so every sampled day can be
          cross-checked against the cache. stress = pct >= 0.90 (all of them); mid = a seeded
          sample of 0.50 < pct < 0.90; calm = a seeded sample of pct <= 0.50.
        - symbols: COMMON-only (IBKR stockType) names from the cache liquidity pool that were
          valid on >= 99% of cache sessions, every 12th by liquidity rank. Requires Gateway.
cost    Asks Databento for the billable size and cost (free metadata calls) of that sample for
        each candidate schema, over the full day and over the first 30 minutes. Reads the key
        from $DATABENTO_API_KEY or ~/.config/databento/api_key; it is never printed.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
SCOPE = HERE / "databento_scope.json"
DATASET = "EQUS.MINI"
SCHEMAS = ["bbo-1m", "tbbo", "mbp-1"]
SEED = 0
N_MID, N_CALM, SAMPLE_STEP = 45, 87, 12
N_PRICED = 8
WINDOW_START, WINDOW_END = "2024-07-01", "2026-07-24"


def select():
    from research.session import Session
    from research.killed.stress_residual_reversal import primitives as prim
    from research.killed.stress_residual_reversal.ibkr_depth_probe import Probe, _contract, _fetch
    from research.killed.stress_residual_reversal.ibkr_reference_probe import CACHE, _Details, cache_pool

    with Session() as s:
        vix = _fetch(s._app, _contract(Probe("VIX", sec_type="IND", exchange="CBOE")), "30 Y", "TRADES").close
        pct = prim.trailing_percentile_rank(vix, 252)
        pct.index = pct.index.strftime("%Y-%m-%d")
        w = pct[WINDOW_START:WINDOW_END].dropna()
        rng = np.random.default_rng(SEED)
        stress = sorted(w[w >= 0.90].index)
        mid = sorted(rng.choice(w[(w > 0.5) & (w < 0.9)].index, N_MID, replace=False))
        calm = sorted(rng.choice(w[w <= 0.5].index, N_CALM, replace=False))

        reb, pool = cache_pool(k=1100)
        b = pd.read_parquet(CACHE / "bars.parquet")
        b = b[(b.raw_close > 0) & (b.dollar_volume > 0)]
        n_sessions = b.date.nunique()
        full = (b.groupby("symbol").size() >= 0.99 * n_sessions)
        det = _Details(s._app)
        commons = []
        for i, sym in enumerate(pool):
            if len(commons) >= 600:
                break
            rows = det.lookup(9500 + i, sym)
            if rows and rows[0].stockType == "COMMON":
                commons.append(sym)
    kept = [c for c in commons if full.get(c, False)]
    symbols = kept[SAMPLE_STEP // 2::SAMPLE_STEP]
    out = {
        "dataset": DATASET, "pool_date": reb, "seed": SEED,
        "days": {"stress": stress, "mid": [str(d) for d in mid], "calm": [str(d) for d in calm]},
        "n_commons_in_pool": len(commons), "n_present_all_sessions": len(kept), "symbols": symbols,
    }
    SCOPE.write_text(json.dumps(out, indent=1))
    print(f"stress {len(stress)} | mid {len(mid)} | calm {len(calm)} | symbols {len(symbols)} "
          f"(of {len(kept)} always-listed commons, {len(commons)} commons in pool at {reb})")


def _client():
    import databento as db

    key = os.environ.get("DATABENTO_API_KEY")
    kf = Path.home() / ".config" / "databento" / "api_key"
    if not key and kf.exists():
        key = kf.read_text().strip()
    if not key:
        sys.exit("No Databento key: set DATABENTO_API_KEY or write ~/.config/databento/api_key")
    return db.Historical(key)


def cost():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    sc = json.loads(SCOPE.read_text())
    c = _client()
    print("dataset range:", c.metadata.get_dataset_range(DATASET))
    avail = c.metadata.list_schemas(DATASET)
    print("schemas available:", avail)
    et = ZoneInfo("America/New_York")

    def price(kw, tries=4):
        for i in range(tries):
            try:
                return c.metadata.get_cost(**kw), c.metadata.get_billable_size(**kw)
            except Exception as e:  # 504s on heavy schemas; back off and retry
                if i == tries - 1:
                    print("  gave up:", kw["schema"], kw["start"].date(), type(e).__name__)
                    return float("nan"), float("nan")
                time.sleep(2 ** i)

    # Metadata calls are slow (5-10 s each), so price an evenly spaced subset of each day group
    # in parallel and scale by the day count. Actual pull cost is read exactly before buying.
    jobs = []
    for schema in [s for s in SCHEMAS if s in avail]:
        for group, days in sc["days"].items():
            used = days[:: max(1, len(days) // N_PRICED)][:N_PRICED]
            for window in ("full", "open30"):
                for d in used:
                    day = datetime.fromisoformat(d).replace(tzinfo=et)
                    end = day.replace(hour=16) if window == "full" else day.replace(hour=10)
                    kw = dict(dataset=sc["dataset"], symbols=sc["symbols"], schema=schema,
                              start=day.replace(hour=9, minute=30), end=end, stype_in="raw_symbol")
                    jobs.append((schema, group, window, len(days), len(used), kw))
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda j: price(j[5]), jobs))
    agg = {}
    for (schema, group, window, n_days, n_used, _), (cst, size) in zip(jobs, res):
        a = agg.setdefault((schema, group, window), [n_days, n_used, 0.0, 0.0])
        a[2] += size
        a[3] += cst
    rows = [(k[0], k[1], k[2], v[0], v[1], v[2] * v[0] / v[1] / 1e6, v[3] * v[0] / v[1]) for k, v in agg.items()]
    df = pd.DataFrame(rows, columns=["schema", "day_group", "window", "days", "priced_days", "MB", "usd"])
    print(df.round(2).to_string(index=False))
    print("\ntotals by schema/window (USD):")
    print(df.groupby(["schema", "window"]).usd.sum().round(2).to_string())


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("select", "cost"):
        print(__doc__)
        sys.exit(1)
    {"select": select, "cost": cost}[sys.argv[1]]()
