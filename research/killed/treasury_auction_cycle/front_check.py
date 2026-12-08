"""
Front-contract data check (workflow 2.2). Structure only: no returns, no price changes.

    python -m research.killed.treasury_auction_cycle.front_check

Builds the front ZN contract per trading day with the project's roll rule (roll 3 trading days
before first notice, DATA_MODEL.md -> futures_roll_calendar) and checks that the contract has a
usable settlement that day: present, positive, not a 0.0 placeholder, and not on a day Databento
marks degraded. Also reports the relative price gap between the outgoing and incoming contract
on each roll day, which must be a normal calendar spread and not a data error.
"""

from __future__ import annotations

from pathlib import Path

import databento as db
import pandas as pd

from research.killed.stress_residual_reversal.databento_scope import _client
from research.killed.treasury_auction_cycle.pit_check import OUT, zn_trade_dates
from research.killed.treasury_auction_cycle.zn_series import (ROLL_BDAYS_BEFORE_FND, START, contracts, roll_calendar,
                                                       settlements)

def main() -> None:
    all_days = zn_trade_dates()
    days = all_days[all_days >= START]
    con = contracts()
    con = con[con.exp > START].reset_index(drop=True)  # earlier contracts are never front in the window
    n0 = len(con)
    con = roll_calendar(con, all_days)
    print(f"contracts rolled out before the first settle date (skipped): {n0 - len(con)}")
    print(f"contracts {len(con)}; first roll {con.roll.iloc[0].date()}, last {con.roll.iloc[-1].date()}")

    # symbol alone repeats every decade, so keep the contract's own row (symbol + expiry)
    rows = []
    for d in days:
        live = con[con.roll > d]
        rows.append((d, live.symbol.iloc[0], live.exp.iloc[0]) if len(live) else (d, None, pd.NaT))
    f = pd.DataFrame(rows, columns=["d", "symbol", "exp"])
    print(f"trading days {len(f)}, days with no front contract: {int(f.symbol.isna().sum())}")
    f = f.dropna(subset=["symbol"])
    # decade check: front contract's expiry must be within 4 months of the day
    gap = (f.exp - f.d).dt.days
    print(f"front expiry {gap.min()} to {gap.max()} calendar days ahead (expect about 25 to 130)")

    st = settlements()
    m = f.merge(st, on=["symbol", "d"], how="left")
    print("front-day with no settlement record:", int(m.price.isna().sum()),
          "| zero placeholder only:", int((m.good == False).sum()))  # noqa: E712
    r = _client().metadata.get_dataset_condition(dataset="GLBX.MDP3", start_date="2010-06-06",
                                                 end_date="2026-10-14")
    bad = pd.to_datetime(pd.DataFrame(r).query("condition != 'available'").date)
    hit = m[m.d.isin(bad)]
    print(f"Databento degraded days: {len(bad)}; on front-contract trading days: {len(hit)}")
    print("  ", [str(x.date()) for x in hit.d])
    # Do degraded days still carry a settle in line with the bar close?
    bars = pd.concat([db.DBNStore.from_file(OUT / "ZN_ohlcv-1d.dbn.zst").to_df()]).reset_index()
    bars["d"] = pd.to_datetime(bars.ts_event).dt.tz_convert(None).dt.normalize()
    chk = hit.merge(bars[["symbol", "d", "close", "volume"]], on=["symbol", "d"], how="left")
    ratio = (chk.close / chk.price).dropna()
    print(f"degraded front days with a bar: {len(ratio)} of {len(chk)}; close/settle min {ratio.min():.4f}, "
          f"max {ratio.max():.4f} (normal band 0.992 to 1.011)")
    # Which auction windows (entry k=2 to auction day + 4 days) contain a degraded front day?
    an = pd.read_csv(OUT.parent.parent / "treasury" / "anchors_pit.csv", parse_dates=["first_auction", "last_auction"])
    ti = pd.Series(range(len(all_days)), index=all_days)
    hits = []
    for _, a in an.iterrows():
        i = all_days.searchsorted(a.first_auction)
        lo, hi = all_days[max(i - 5, 0)], all_days[min(int(ti.get(a.last_auction, i)) + 4, len(all_days) - 1)]
        inside = hit.d[(hit.d >= lo) & (hit.d <= hi)]
        if len(inside):
            hits.append((a.first_auction.date(), a.cluster, [str(x.date()) for x in inside]))
    print(f"auction windows (5 days before first auction to 4 days after last) touching a degraded front day: "
          f"{len(hits)} of {len(an)}")
    for h in hits:
        print("  ", h)
    unusable = m[m.price.isna() | (m.good == False)]  # noqa: E712
    print("unusable front settle dates:", [f"{x.date()}" for x in unusable.d][:20])

    # roll-day calendar spread: outgoing vs incoming contract on the roll date
    gaps = []
    for _, c in con.iloc[:-1].iterrows():
        nxt = con[con.exp > c.exp].iloc[0].symbol
        a = st[(st.symbol == c.symbol) & (st.d == c.roll) & st.good].price
        b = st[(st.symbol == nxt) & (st.d == c.roll) & st.good].price
        if len(a) and len(b) and c.roll >= START:
            gaps.append((c.roll, float(b.iloc[0] / a.iloc[0] - 1)))
    g = pd.Series({d: v for d, v in gaps})
    print(f"roll-day incoming/outgoing price gap: {len(g)} rolls, "
          f"min {g.min():.4f}, median {g.median():.4f}, max {g.max():.4f}; "
          f"rolls with no pair of settles: {len(con[con.roll >= START]) - len(g) - 1}")


if __name__ == "__main__":
    main()
