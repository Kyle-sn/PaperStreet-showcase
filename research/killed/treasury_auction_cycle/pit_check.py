"""
Point-in-time check on auction timing (workflow 1.4, D6). Dates only; no returns.

    python -m research.killed.treasury_auction_cycle.pit_check

For each month and cluster, the anchor is the cluster's first auction (workflow 3). An entry k
ZN trading days before the anchor is only legal if the anchor's date was already public then.
The Fiscal Data `announce_date` is the per-auction announcement; the quarterly tentative
schedule may have published the date earlier, which this check does not see.
"""

from __future__ import annotations

from pathlib import Path

import databento as db
import numpy as np
import pandas as pd

from research.killed.treasury_auction_cycle.auctions_pull import load

OUT = Path(__file__).resolve().parents[2] / "data" / "raw" / "databento" / "zn"
DEV_END = pd.Timestamp("2021-06-30")


def zn_trade_dates() -> pd.DatetimeIndex:
    st = pd.concat([db.DBNStore.from_file(p).to_df() for p in sorted(OUT.glob("ZN_statistics_*.dbn.zst"))])
    st = st.reset_index()
    st = st[(st.stat_type == 3) & (st.price > 0)]
    d = pd.to_datetime(st.ts_ref).dt.tz_convert(None).dt.normalize()
    return pd.DatetimeIndex(sorted(d[d.dt.dayofweek < 5].unique()))


MAX_GAP_DAYS = 4  # auctions within one cluster are at most 3 calendar days apart (Tue to Thu)


def anchors() -> pd.DataFrame:
    """One row per cluster of contiguous auctions in a family (D10): a new cluster starts when
    the gap to the previous auction of the same family exceeds MAX_GAP_DAYS. Grouping by
    calendar month instead merges a late-month 2-year with the next month's 5- and 7-year."""
    a = load()
    a = a[(a.cluster != "other") & (a.auction_date >= "2010-06-07")].sort_values("auction_date").copy()
    gap = a.groupby("cluster").auction_date.diff().dt.days
    a["cid"] = (gap.isna() | (gap > MAX_GAP_DAYS)).astype(int).groupby(a.cluster).cumsum()
    g = a.groupby(["cluster", "cid"])
    out = g.agg(first_auction=("auction_date", "first"), last_auction=("auction_date", "last"),
                announce=("announce_date", "first"), n=("term", "size"),
                terms=("term", lambda s: "/".join(s))).reset_index()
    out["ym"] = out.first_auction.dt.to_period("M")
    return out.sort_values("first_auction").reset_index(drop=True)[
        ["ym", "cluster", "first_auction", "last_auction", "announce", "n", "terms"]]


def main() -> None:
    days = zn_trade_dates()
    pos = pd.Series(np.arange(len(days)), index=days)
    an = anchors()
    an = an[an.first_auction <= days.max()].copy()
    # business-day position of each date (searchsorted gives the next trade day on a gap)
    an["auc_i"] = days.searchsorted(an.first_auction)
    an["ann_i"] = days.searchsorted(an.announce)
    an["lead_bd"] = an.auc_i - an.ann_i
    print(f"anchors {len(an)} ({an.first_auction.min().date()} to {an.first_auction.max().date()}); "
          f"anchor date not a ZN trade day: {int((~an.first_auction.isin(days)).sum())}")
    print("announce -> anchor lead, ZN trading days:", an.lead_bd.value_counts().sort_index().to_dict())
    for cl, g in an.groupby("cluster"):
        print(f"  {cl}: median lead {g.lead_bd.median():.0f}, min {g.lead_bd.min()}, "
              f"share announced fewer than 3 days ahead {(g.lead_bd < 3).mean():.0%}")
    for k in (3, 5):
        entry_i = an.auc_i - k
        known = an.lead_bd >= k
        an[f"known_k{k}"] = known
        print(f"k={k}: entry on/after announcement for {known.mean():.0%} of anchors "
              f"({int((~known).sum())} entries precede the announcement)")
        for cl, g in an.groupby("cluster"):
            dev = g[g.first_auction <= DEV_END]
            print(f"    {cl}: all {g[f'known_k{k}'].mean():.0%}, development {dev[f'known_k{k}'].mean():.0%}")
    print("\nyears of announce lead (median bd) by cluster, dev/holdout:")
    an["era"] = np.where(an.first_auction <= DEV_END, "dev", "holdout")
    print(an.groupby(["cluster", "era"]).lead_bd.agg(["median", "min", "max"]).to_string())
    an.drop(columns=["auc_i", "ann_i"]).to_csv(OUT.parent.parent / "treasury" / "anchors_pit.csv", index=False)


if __name__ == "__main__":
    main()
