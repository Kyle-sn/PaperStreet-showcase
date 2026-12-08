"""
Stage-3 study engine for treasury_auction_cycle on development data (workflow 3).

    python -m research.killed.treasury_auction_cycle.study

Mechanics (pre-committed in the workflow doc):
- an event is one (month, cluster) anchor: first auction A_first, last auction A_last;
- pre leg: short 1 ZN from the settle `k` ZN trading days before A_first to the settle of A_last;
- post leg: long 1 ZN from the settle of A_last for `j` trading days (j = 0: no post leg);
- primary k = 2, trading only anchors whose date was public at entry (D7: about 98.9% of them;
  holiday-week anchors announced one trading day ahead are skipped and counted); k = 3, 5 are
  labelled sensitivities that trade every anchor and are not eligible for promotion;
- trades fill at the day's settle (CME offers trade-at-settlement); every side pays half a tick
  plus fees, and a held position rolled across a contract change pays two sides;
- positions of overlapping events net; the daily series is authoritative, the per-event table is
  for diagnostics.

The holdout (2021-07-01 on) is unreachable from here: `development_front` refuses it.
"""

from __future__ import annotations

from dataclasses import dataclass

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd

from research.killed.stress_residual_reversal.signal_study import deflated_sharpe
from research.killed.treasury_auction_cycle.auctions_pull import load
from research.killed.treasury_auction_cycle.macro_calendar import headline, load_fomc
from research.killed.treasury_auction_cycle.pit_check import anchors
from research.killed.treasury_auction_cycle.zn_series import START, TICK_VALUE, build_front

DEV_END = pd.Timestamp("2021-06-30")
EQUITY = 75_000.0            # deployable track, confirmed by Kyle 2026-10-15; floor $25k
DAYS = 252
HALF_SPREAD = 0.5 * TICK_VALUE
# Commission plus exchange, clearing and regulatory fees per side, confirmed by Kyle
# 2026-10-15; stage 4 requires positive results at 2x.
FEES_PER_SIDE = 2.25
COST_PER_SIDE = HALF_SPREAD + FEES_PER_SIDE
PRIMARY_K = 2
SENSITIVITY_KS = (3, 5)
JS = (0, 2, 4)


def development_front(end: pd.Timestamp = DEV_END) -> pd.DataFrame:
    if end > DEV_END:
        raise ValueError(f"{end.date()} is past the development window end {DEV_END.date()}")
    return build_front(end=end)


@dataclass
class Events:
    """Per-anchor trading-day indices into the front frame."""
    table: pd.DataFrame   # columns: cluster, auc_i, last_i, ann_i, first_auction, last_auction
    dropped: pd.DataFrame | None = None   # anchors with an auction date that is not a ZN trading day

    def __len__(self) -> int:
        return len(self.table)


def build_events(days: pd.DatetimeIndex) -> Events:
    """Anchors inside the sample. An anchor whose first or last auction is not a ZN trading day
    has no settle to trade at (2020-02-27: Databento has no settlement that day, D9); it is
    dropped and reported in `Events.dropped`, never shifted to a neighbouring day."""
    a = anchors()
    a = a[(a.first_auction >= days[0]) & (a.last_auction <= days[-1])].copy()
    on_day = a.first_auction.isin(days) & a.last_auction.isin(days)
    dropped = a[~on_day][["ym", "cluster", "first_auction", "last_auction"]].reset_index(drop=True)
    a = a[on_day].copy()
    a["auc_i"] = days.searchsorted(a.first_auction)
    a["last_i"] = days.searchsorted(a.last_auction)
    a["ann_i"] = days.searchsorted(a.announce)
    return Events(a[["cluster", "first_auction", "last_auction", "auc_i", "last_i", "ann_i"]]
                  .reset_index(drop=True), dropped)


def usable(ev: Events, k: int, j: int, n: int, pit_only: bool = False,
           cluster: str | None = None, keep: pd.Index | None = None) -> pd.DataFrame:
    """Events whose whole path fits the sample; `pit_only` keeps those public at entry;
    `cluster` ('mid' or 'end') keeps one family (the pre-committed cluster split)."""
    t = ev.table.copy()
    if cluster:
        t = t[t.cluster == cluster].copy()
    if keep is not None:  # an event-level filter chosen by the caller (refine.py)
        t = t.loc[t.index.intersection(keep)].copy()
    t["entry_i"] = t.auc_i - k
    t["end_i"] = t.last_i + j
    t["pit_ok"] = (t.auc_i - t.ann_i) >= k
    t = t[(t.entry_i >= 1) & (t.end_i < n)]
    return t[t.pit_ok] if pit_only else t


def positions(t: pd.DataFrame, n: int, j: int) -> np.ndarray:
    """Position (contracts) held overnight after each day's settle."""
    pos = np.zeros(n)
    for entry, cover, end in zip(t.entry_i, t.last_i, t.end_i):
        pos[entry:cover] -= 1.0
        if j:
            pos[cover:end] += 1.0
    return pos


def simulate(front: pd.DataFrame, pos: np.ndarray, cost_mult: float = 1.0) -> pd.DataFrame:
    """Daily gross, cost and net P&L ($) for a position path. Trades fill at the day's settle."""
    prev = np.concatenate([[0.0], pos[:-1]])
    rolled = front.rolled.to_numpy()
    sides = np.where(rolled, np.abs(prev) + np.abs(pos), np.abs(pos - prev))
    gross = prev * front.dpnl.to_numpy()
    cost = sides * COST_PER_SIDE * cost_mult
    return pd.DataFrame({"gross": gross, "cost": cost, "net": gross - cost, "sides": sides,
                         "pos": pos}, index=front.index)


def event_pnl(front: pd.DataFrame, t: pd.DataFrame, j: int, cost_mult: float = 1.0) -> pd.DataFrame:
    """Per-event gross and net $ for 1 contract, path-independent (no netting across events)."""
    c = front.dpnl.cumsum().to_numpy()
    r = front.rolled.to_numpy().astype(int)
    out = []
    for entry, cover, end in zip(t.entry_i, t.last_i, t.end_i):
        gross = -(c[cover] - c[entry])
        if j:
            gross += c[end] - c[cover]
        stop = end if j else cover
        # rolled days strictly inside the hold, excluding the switch day (already two sides)
        inside = r[entry + 1:stop].sum() - (r[cover] if j and entry + 1 <= cover < stop else 0)
        sides = (4 if j else 2) + 2 * inside
        out.append((gross, gross - sides * COST_PER_SIDE * cost_mult, sides))
    return pd.DataFrame(out, columns=["gross", "net", "sides"], index=t.index)


def sharpe(net: pd.Series) -> float:
    r = net / EQUITY
    return float(r.mean() / r.std() * np.sqrt(DAYS)) if r.std() > 0 else float("nan")


def summarize(sim: pd.DataFrame, n_events: int) -> dict:
    net = sim.net
    eq = EQUITY + net.cumsum()
    years = net.groupby(net.index.year).sum()
    n_years = len(net) / DAYS
    traded = sim.sides.sum()
    return {
        "net_sharpe": sharpe(net),
        "ann_return_pct": 100 * net.sum() / EQUITY / n_years,
        "max_dd_pct": 100 * float((eq - eq.cummax()).min()) / EQUITY,
        "worst_day_pct": 100 * float(net.min()) / EQUITY,
        "events_per_yr": n_events / n_years,
        "years_positive": f"{int((years > 0).sum())}/{len(years)}",
        "top2_years_share": (years.sort_values(ascending=False).head(2).sum() / years.sum()
                             if years.sum() > 0 else float("nan")),
        "breakeven_per_side": sim.gross.sum() / traded if traded else float("nan"),
    }


def release_tags(days: pd.DatetimeIndex, t: pd.DataFrame) -> pd.DataFrame:
    """Per event: scheduled macro releases inside the held window [entry, end]."""
    cpi = set(headline("cpi").event_date)
    nfp = set(headline("empsit").event_date)
    fomc_df = load_fomc()
    fomc = set(fomc_df[fomc_df.scheduled].event_date)
    rows = []
    for entry, end in zip(t.entry_i, t.end_i):
        w = set(days[entry:end + 1])
        rows.append((bool(w & cpi), bool(w & nfp), bool(w & fomc)))
    tags = pd.DataFrame(rows, columns=["cpi", "nfp", "fomc"], index=t.index)
    tags["macro"] = tags.any(axis=1)
    return tags


def auction_day_flags(days: pd.DatetimeIndex) -> np.ndarray:
    """1 on every ZN trading day that is a coupon auction day (any term)."""
    a = load()
    ad = set(a[a.cluster != "other"].auction_date)
    return np.array([d in ad for d in days], dtype=int)


def _window_net(c: np.ndarray, r: np.ndarray, rc: np.ndarray, starts: np.ndarray, pre: np.ndarray,
                j: int, cost_mult: float = 1.0) -> np.ndarray:
    """Net $ for 1 contract of windows [start, start + pre + j]: short `pre` days, long `j`.
    `c` is the cumulative dpnl, `r` the rolled flags and `rc` their cumulative sum."""
    cover = starts + pre
    end = cover + j
    gross = -(c[cover] - c[starts]) + (c[end] - c[cover] if j else 0.0)
    stop = end if j else cover
    # rolled days in (start, stop), minus the switch day when there is a post leg
    inside = (rc[stop - 1] - rc[starts]) - (r[cover] if j else 0)
    sides = (4 if j else 2) + 2 * inside
    return gross - sides * COST_PER_SIDE * cost_mult


def _arrays(front: pd.DataFrame):
    c = front.dpnl.cumsum().to_numpy()
    r = front.rolled.to_numpy().astype(int)
    return c, r, np.cumsum(r), np.cumsum(auction_day_flags(front.index))


def placebo(front: pd.DataFrame, t: pd.DataFrame, j: int, n_draws: int = 1000, seed: int = 0,
            cost_mult: float = 1.0) -> np.ndarray:
    """Total net $ of `n_draws` placebo books: the same number of windows with the same lengths,
    started on random days whose whole window holds no coupon auction day (workflow 2.3).
    Those days cluster late in the month, so this control inherits the month-end rally;
    `local_placebo` is the month-phase-matched control."""
    n = len(front)
    c, r, rc, ac = _arrays(front)
    rng = np.random.default_rng(seed)
    pre = (t.last_i - t.entry_i).to_numpy()
    cache: dict[int, np.ndarray] = {}

    def valid_starts(pre_len: int) -> np.ndarray:
        if pre_len not in cache:
            ln = pre_len + j
            s = np.arange(1, n - ln)
            cache[pre_len] = s[ac[s + ln] - ac[s - 1] == 0]
        return cache[pre_len]

    totals = np.zeros(n_draws)
    for p in pre:
        starts = rng.choice(valid_starts(int(p)), size=n_draws)
        totals += _window_net(c, r, rc, starts, np.full(n_draws, p), j, cost_mult)
    return totals


def local_placebo(front: pd.DataFrame, t: pd.DataFrame, j: int, n_draws: int = 1000, seed: int = 0,
                  max_shift: int = 12, cost_mult: float = 1.0) -> tuple[np.ndarray, int]:
    """Month-phase-matched control: each event's window (same lengths) moved by a random shift of
    1 to `max_shift` trading days either way, onto a window with no coupon auction day. Returns
    the mean net $ per event for each draw, and the number of events with no valid shift
    (left out of every draw)."""
    n = len(front)
    c, r, rc, ac = _arrays(front)
    rng = np.random.default_rng(seed)
    total, used = np.zeros(n_draws), 0
    for entry, cover in zip(t.entry_i, t.last_i):
        pre = int(cover - entry)
        ln = pre + j
        shifts = np.array([d for d in range(-max_shift, max_shift + 1) if d != 0])
        s = entry + shifts
        s = s[(s >= 1) & (s + ln <= n - 1)]
        s = s[ac[s + ln] - ac[s - 1] == 0]
        if not len(s):
            continue
        used += 1
        total += _window_net(c, r, rc, rng.choice(s, size=n_draws), np.full(n_draws, pre), j, cost_mult)
    return total / max(used, 1), len(t) - used


def unconditional_short(front: pd.DataFrame, t: pd.DataFrame, j: int, cost_mult: float = 1.0) -> float:
    """Net $ of shorting 1 ZN for the same number of pre-leg days at the all-days average
    daily P&L, paying the same event costs: the 'same exposure, no timing' benchmark (1.8)."""
    days_short = int((t.last_i - t.entry_i).sum())
    mean_short = -front.dpnl.mean()
    return float(mean_short * days_short - len(t) * (4 if j else 2) * COST_PER_SIDE * cost_mult)


LEDGER = Path(__file__).with_name("TRIAL_LEDGER.md")
DEGRADED_CACHE = Path(__file__).resolve().parents[2] / "data" / "raw" / "databento" / "zn" / "degraded_days.csv"


def degraded_days() -> set[pd.Timestamp]:
    """Days Databento marks degraded (free metadata call, cached)."""
    if not DEGRADED_CACHE.exists():
        from research.killed.stress_residual_reversal.databento_scope import _client
        r = _client().metadata.get_dataset_condition(dataset="GLBX.MDP3", start_date="2010-06-06",
                                                     end_date="2026-10-14")
        d = pd.DataFrame(r)
        d[d.condition != "available"][["date", "condition"]].to_csv(DEGRADED_CACHE, index=False)
    return set(pd.to_datetime(pd.read_csv(DEGRADED_CACHE).date))


def run_config(front: pd.DataFrame, ev: Events, k: int, j: int, pit_only: bool = False,
               n_draws: int = 1000, bad_days: set | None = None, cluster: str | None = None,
               keep: pd.Index | None = None) -> dict:
    n = len(front)
    t = usable(ev, k, j, n, pit_only, cluster, keep)
    row = {"k": k, "j": j, "events": len(t), "pit_only": pit_only}
    if cluster:
        row["cluster"] = cluster
    if t.empty:  # e.g. k = 5 restricted to anchors public at entry
        return row
    sim = simulate(front, positions(t, n, j))
    row.update(summarize(sim, len(t)))
    ep = event_pnl(front, t, j)
    row["win_rate"] = float((ep.net > 0).mean())
    row["mean_net_per_event"] = float(ep.net.mean())
    row["mean_gross_ticks"] = float(ep.gross.mean() / TICK_VALUE)
    row["sharpe_2x_cost"] = sharpe(simulate(front, positions(t, n, j), cost_mult=2.0).net)
    for cl, g in ep.groupby(t.cluster):
        row[f"mean_net_{cl}"] = float(g.net.mean())
    tags = release_tags(front.index, t)
    row["mean_net_no_macro"] = float(ep.net[~tags.macro].mean())
    row["mean_net_macro"] = float(ep.net[tags.macro].mean())
    row["events_no_macro"] = int((~tags.macro).sum())
    bad = bad_days if bad_days is not None else degraded_days()
    hit = np.array([bool(set(front.index[a:b + 1]) & bad) for a, b in zip(t.entry_i, t.end_i)])
    row["mean_net_no_degraded"] = float(ep.net[~hit].mean())
    row["events_degraded"] = int(hit.sum())
    if n_draws:
        tot = placebo(front, t, j, n_draws=n_draws)
        row["placebo_p95_total"] = float(np.quantile(tot, 0.95))
        row["strategy_total"] = float(ep.net.sum())
        row["placebo_pctile"] = float((tot < ep.net.sum()).mean())
    row["uncond_short_total"] = unconditional_short(front, t, j)
    row["_sim"] = sim
    return row


def require_ledger_row(num: int, script: str | None = None) -> None:
    """Every return-touching run is logged BEFORE it runs (RESEARCH_PROCESS.md). The row must
    exist and, when `script` is given, name that script, so another run's row cannot unlock it."""
    row = re.search(rf"^\|\s*{num}\s*\|.*$", LEDGER.read_text(), flags=re.M)
    if not row:
        raise SystemExit(f"No ledger row {num} in {LEDGER.name}: log the run before running it")
    if script and script not in row.group(0):
        raise SystemExit(f"Ledger row {num} does not name {script}: it logs a different run")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger-row", type=int, required=True)
    ap.add_argument("--draws", type=int, default=1000)
    args = ap.parse_args()
    require_ledger_row(args.ledger_row, "study.py")

    front = development_front()
    ev = build_events(front.index)
    bad = degraded_days()
    pd.set_option("display.width", 220)
    print(f"Development {front.index[0].date()} to {front.index[-1].date()}, {len(front)} days, "
          f"{len(ev)} anchors ({len(ev.dropped)} dropped, no settle on an auction day); cost ${COST_PER_SIDE:.2f}/side; equity ${EQUITY:,.0f}; 1 ZN\n")
    # Primary k = 2 trades only anchors public at entry (D7); sensitivities trade every anchor
    rows = [run_config(front, ev, k, j, pit_only=(k == PRIMARY_K), bad_days=bad, n_draws=args.draws)
            for k in (PRIMARY_K, *SENSITIVITY_KS) for j in JS]
    res = pd.DataFrame([{c: v for c, v in r.items() if c != "_sim"} for r in rows])
    per = res.net_sharpe / np.sqrt(DAYS)
    sr_std = float(per.std())
    res["deflated_sharpe"] = [
        deflated_sharpe(float(r.net_sharpe / np.sqrt(DAYS)), len(rows[i]["_sim"]),
                        float(rows[i]["_sim"].net.skew()), float(rows[i]["_sim"].net.kurt()) + 3,
                        len(res), sr_std)
        for i, r in res.iterrows()]
    print(res.round(3).T.to_string())
    print("\nPit-only subsets for the sensitivities (events public at entry):")
    sub = pd.DataFrame([{c: v for c, v in run_config(front, ev, k, j, pit_only=True, bad_days=bad,
                                                   n_draws=0).items() if c != "_sim"}
                        for k in SENSITIVITY_KS for j in JS])
    print(sub.reindex(columns=["k", "j", "events", "net_sharpe", "ann_return_pct",
                               "mean_net_per_event"]).round(3).to_string(index=False))
    print("\nCluster split (pre-committed validation; same configs, each cluster's events alone):")
    for cl in ("mid", "end"):
        sp = pd.DataFrame([{c: v for c, v in run_config(front, ev, k, j, pit_only=(k == PRIMARY_K),
                                                      bad_days=bad, n_draws=0, cluster=cl).items()
                            if c != "_sim"} for k in (PRIMARY_K, *SENSITIVITY_KS) for j in JS])
        print(sp[["cluster", "k", "j", "events", "net_sharpe", "ann_return_pct", "max_dd_pct", "win_rate",
                  "mean_net_per_event", "mean_gross_ticks", "years_positive", "sharpe_2x_cost"]]
              .round(3).to_string(index=False))
    print("\nYear by year, primary k=2 (net $ per year at 1 ZN):")
    for r in rows[:len(JS)]:
        y = r["_sim"].net.groupby(r["_sim"].index.year).sum()
        print(f"  j={r['j']}: " + " ".join(f"{yr}:{v:,.0f}" for yr, v in y.items()))
    print("\nYear by year, mid cluster only, primary k=2:")
    for j in JS:
        sim = run_config(front, ev, PRIMARY_K, j, pit_only=True, bad_days=bad, n_draws=0, cluster="mid")["_sim"]
        y = sim.net.groupby(sim.index.year).sum()
        print(f"  j={j}: " + " ".join(f"{yr}:{v:,.0f}" for yr, v in y.items()))


if __name__ == "__main__":
    main()


def mid_sizes(ev: Events, days: pd.DatetimeIndex, window: int = 12, min_prior: int = 6) -> pd.DataFrame:
    """Per mid anchor, point-in-time supply size. `known` is the par amount of the cluster's
    auctions already announced by the settle of day `entry_i` for k = 2; `ratio` is that over the
    mean `known` of the previous `window` mid clusters, measured by the same rule so the two are
    like for like (at least `min_prior` of them; else NaN). Only past clusters enter the baseline."""
    a = load()
    a = a[a.cluster == "mid"]
    t = ev.table[ev.table.cluster == "mid"].sort_values("first_auction")
    hist = []
    rows = []
    for idx, row in t.iterrows():
        in_cl = a[(a.auction_date >= row.first_auction) & (a.auction_date <= row.last_auction)]
        entry_day = days[row.auc_i - PRIMARY_K]
        known = in_cl[in_cl.announce_date <= entry_day].offering_amt.sum()
        prior = hist[-window:]
        base = float(np.mean(prior)) if len(prior) >= min_prior else np.nan
        rows.append((idx, known / 1e9, in_cl.offering_amt.sum() / 1e9, base / 1e9))
        hist.append(float(known))
    out = pd.DataFrame(rows, columns=["idx", "known_bn", "total_bn", "baseline_bn"]).set_index("idx")
    out["ratio"] = out.known_bn / out.baseline_bn
    return out


REFUNDING_MONTHS = (2, 5, 8, 11)
