"""Check 2: delistings among names that satisfy the liquidity rules, by rank band.
Uses only dollar_volume, raw_close (as a validity mask / price floor) and last trading date.
No returns are computed. Type whitelist (rule 2) cannot be applied: the cache has no type field.
History requirement is 252 sessions here (504 is infeasible on a 518-session cache)."""
from pathlib import Path

import numpy as np
import pandas as pd

root = str(Path(__file__).resolve().parents[2] / "data" / "cached_equity_data" / "daily_closes") + "/"
b = pd.read_parquet(root + "bars.parquet")
b["valid"] = (b.raw_close > 0) & (b.dollar_volume > 0)

dv = b.pivot(index="date", columns="symbol", values="dollar_volume")
px = b.pivot(index="date", columns="symbol", values="raw_close")
valid = b.pivot(index="date", columns="symbol", values="valid").fillna(False).astype(bool)
dates = list(dv.index)
data_end = dates[-1]
buffer_date = dates[-6]  # last_date must be at least 5 sessions before data end to count as ended

# last valid trading date per symbol, from bars
last_valid = b[b.valid].groupby("symbol").date.max()
defs = pd.read_parquet(root + "definitions.parquet").set_index("symbol")
mismatch = (defs.last_date.reindex(last_valid.index) != last_valid).sum()
print(f"sessions {len(dates)}, data_end {data_end}; symbols whose definitions.last_date != last valid bar date: {mismatch}")

# month-start rebalance dates with >= 252 prior sessions
first_of_month = pd.Series(dates).groupby(pd.Series(dates).str[:7]).first().tolist()
rebs = [d for d in first_of_month if dates.index(d) >= 252]
print("rebalance dates:", rebs[0], "...", rebs[-1], f"({len(rebs)})")

rows, events = [], []
for k, d in enumerate(rebs):
    i = dates.index(d)
    w = dates[i - 252:i]  # through prior close
    v = valid.loc[w]
    ok = v.mean() >= 0.95
    med_dv = dv.loc[w].where(v).median()
    med_px = px.loc[w].where(v).median()
    elig = ok & (med_px >= 10)
    ranked = med_dv[elig].dropna().sort_values(ascending=False)
    top = ranked.head(600)
    nxt = rebs[k + 1] if k + 1 < len(rebs) else None
    full_month = nxt is not None  # last rebalance has a truncated window; excluded from rates
    for rank, (s, _) in enumerate(top.items(), start=1):
        lv = last_valid.get(s)
        ended = (lv is not None) and (lv <= buffer_date) and (lv >= d) and (nxt is None or lv < nxt)
        rows.append((d, s, rank, full_month, ended))
        if ended:
            events.append((d, s, rank, lv))
r = pd.DataFrame(rows, columns=["reb", "symbol", "rank", "full_month", "ended"])
r["band"] = pd.cut(r["rank"], [0, 100, 300, 600], labels=["1-100", "101-300", "301-600"])

f = r[r.full_month]
print("\nnames in pool per rebalance (median):", r.groupby("reb").size().median())
print("rebalances used for rates:", f.reb.nunique(), "| name-months:", len(f))
tot = f.groupby("band", observed=True).agg(name_months=("ended", "size"), ended=("ended", "sum"))
tot.loc["all"] = [len(f), f.ended.sum()]
tot["name_years"] = tot.name_months / 12
tot["events_per_name_year"] = tot.ended / tot.name_years
print(tot.round(4).to_string())

# among distinct names ever in the pool
names = f.groupby("symbol").size()
print("\ndistinct names ever in top-600:", len(names), "| distinct that ended within a month of membership:", f[f.ended].symbol.nunique())

ev = pd.DataFrame(events, columns=["rebalance", "symbol", "rank", "last_valid_date"])
ev = ev[ev.rebalance.isin(f.reb.unique())]
print("\nending events (symbol, rank at last rebalance, last valid date):")
print(ev.sort_values("last_valid_date").to_string(index=False))
