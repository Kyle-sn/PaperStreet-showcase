"""Check 1: is cache dollar_volume = raw_close * raw shares (continuous across splits)?
No forward returns. Uses only dollar_volume, raw_close, close_split and split dates."""
import os
from pathlib import Path
import numpy as np
import pandas as pd

root = str(Path(__file__).resolve().parents[2] / "data" / "cached_equity_data") + "/"
b = pd.read_parquet(root + "daily_closes/bars.parquet")
b = b[b.raw_close > 0]
start, end = b.date.min(), b.date.max()

g = b.groupby("symbol").dollar_volume.median()
liq = g[g >= 20e6].index  # liquid enough that a split-day jump is visible
print("liquid symbols checked:", len(liq))

rows = []
for s in liq:
    for kind in ("splits",):
        f = f"{root}corp_actions/{s}.{kind}.parquet"
        if not os.path.exists(f):
            continue
        x = pd.read_parquet(f)
        if "execution_date" not in x.columns or len(x) == 0:
            continue
        x = x[(x.execution_date > start) & (x.execution_date < end)]
        for _, r in x.iterrows():
            ratio = r.split_to / r.split_from
            if abs(ratio - 1) < 1e-9:
                continue
            rows.append((s, r.execution_date, ratio, r.adjustment_type))
sp = pd.DataFrame(rows, columns=["symbol", "date", "ratio", "type"])
print("split events in window among liquid names:", len(sp))

bs = {s: d.sort_values("date").reset_index(drop=True) for s, d in b[b.symbol.isin(sp.symbol.unique())].groupby("symbol")}
out = []
for _, r in sp.iterrows():
    d = bs[r.symbol]
    i = d.index[d.date >= r.date]
    if len(i) == 0:
        continue
    i = i[0]
    pre, post = d.iloc[max(0, i - 10):i], d.iloc[i + 1:i + 11]
    if len(pre) < 5 or len(post) < 5:
        continue
    dv_ratio = post.dollar_volume.median() / pre.dollar_volume.median()
    px_ratio = post.raw_close.median() / pre.raw_close.median()
    # implied share volume ratio if dollar_volume were raw px * raw shares
    sh_ratio = (post.dollar_volume / post.raw_close).median() / (pre.dollar_volume / pre.raw_close).median()
    out.append((r.symbol, r.date, r.ratio, r.type, px_ratio, dv_ratio, sh_ratio))
o = pd.DataFrame(out, columns=["symbol", "date", "split_ratio", "type", "raw_px_ratio", "dollar_vol_ratio", "implied_shares_ratio"])
pd.set_option("display.width", 200)
print()
print("median dollar_vol_ratio:", o.dollar_vol_ratio.median())
print("median |log(dv_ratio)| :", np.median(np.abs(np.log(o.dollar_vol_ratio))))
print("median |log(split_ratio)|:", np.median(np.abs(np.log(o.split_ratio))))
print("events where dv_ratio is within 25% of 1:", (np.abs(np.log(o.dollar_vol_ratio)) < 0.22).sum(), "of", len(o))
print("events where dv_ratio is within 25% of the split ratio:", (np.abs(np.log(o.dollar_vol_ratio / o.split_ratio)) < 0.22).sum(), "of", len(o))

big = o[np.abs(np.log(o.split_ratio)) >= np.log(2)].copy()
big["d_to_1"] = np.abs(np.log(big.dollar_vol_ratio))
big["d_to_split"] = np.abs(np.log(big.dollar_vol_ratio / big.split_ratio))
print()
print("splits of 2x or more, either direction:", len(big))
print("  dollar volume closer to 1 than to the split ratio:", (big.d_to_1 < big.d_to_split).sum())
fw = big[big.split_ratio >= 5]
print("forward splits of 5x or more:", len(fw), "| closer to 1:", (fw.d_to_1 < fw.d_to_split).sum(),
      "| median dollar_vol_ratio:", round(fw.dollar_vol_ratio.median(), 2))
