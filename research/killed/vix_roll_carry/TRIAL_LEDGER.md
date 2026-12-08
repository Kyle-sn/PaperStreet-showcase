# Trial ledger: vix_roll_carry

One row per run. Return-touching rows count toward N for the deflated Sharpe
(`docs/RESEARCH_PROCESS.md` → Trial ledger). Add the row before looking at the result.

"Touched returns" means a signal-to-forward-return quantity was computed. Data pulls and
structural checks (row counts, dates, settle-in-range, level ratios between sources) are logged
for completeness and count as zero.

| # | Date | Stage | What | Data window | Touched returns | Counts toward N |
|---|---|---|---|---|---|---|
| 1 | 2026-10-14 | 2 pull | Cboe CFE monthly VX contract files (archive + current) and VIX index history, raw store `data/raw/cboe/` (`cboe_pull.py pull`) | VX 2004-03 to 2026-10; VIX 1990 to 2026-10 | No | No |
| 2 | 2026-10-14 | 2 check | Structural integrity checks (`cboe_pull.py check`): counts, duplicates, zero settles, settle in range, expiry calendar, source overlap, multiplier level ratio, date coverage | Full history, no prices printed | No | No |
| 3 | 2026-10-14 | 2 probe | Databento `XCBF.PITCH` metadata and cost (`databento_probe.py`); free calls, nothing downloaded | VX 2018-11-04+, VXM 2020-08+ | No | No |
| 4 | 2026-10-14 | 3 sizing input | Largest adverse (up) 1-day and 5-day settle move of the held contract, per `N_min`, fixing the sizing shock (3.4, D5: 1.5 × the 1-day figure, multiplier committed before measuring) | Development 2007-04-02 to 2020-12-31 | Yes (price changes) | No: a pre-committed rule input, no variant selection |
| 5 | 2026-10-14 | 3 first pass | Pre-committed grid (3.3): θ_in ∈ {0.05, 0.10, 0.15} × `N_min` ∈ {5, 10}, exit at θ_in/2 or backwardation, plus the unconditional short (per `N_min`) and flat. Settle fills primary; worst-of next open / next settle as the robustness axis (not a parameter). Costs: $10 + $1.25 fees per side per VXM (3.6; first written as "2 ticks" on a wrong 0.05 tick, the dollar figure is what ran) | Development 2007-04-02 to 2020-12-31 | Yes | Yes: 6 grid configs + unconditional short at both `N_min` = 8 (flat counts 0) |
| 6 | 2026-10-14 | 3 fill axis correction | Row 5 applied worst-of(next open, next settle) to every fill, including routine rolls; 3.3 pre-committed next open vs next settle as the axis and D7 reserves worst-of for stress-episode exits. Rerun the same 8 trials with next-open fills; keep the worst-of-everywhere result as a reported upper bound on fill pessimism | Development 2007-04-02 to 2020-12-31 | Yes | No: the pre-committed fill axis on the same 8 trials, not a new parameter |
| 7 | 2026-10-14 | 3 walk-forward (3.7) | Expanding window over the 6 conditional cells of row 5 (settle fills): train from 2007-04-02 through the prior year-end (first: 2010-12-31), select the best net Sharpe, trade the next calendar year with that cell's continuous run; OOS years 2011-2020. Compared with the hindsight-best cell, the equal-weight mean of the 6 cells, and the unconditional short over the same years | Development 2007-04-02 to 2020-12-31 | Yes | No: a selection procedure over the row-5 trials, no new variant |
| 8 | 2026-10-14 | 3 margin stress (3.4) | Equity path of every row-5 run at 4 VXM on $75k vs a margin requirement of 1/10 of CFE VX initial margin (actual schedule to 2015-01-13, then 3× the record $10,625); reports minimum excess equity and the headroom multiple of the record margin that the worst point could carry | Development 2007-04-02 to 2020-12-31 | Yes (equity path) | No |
| 9 | 2026-10-14 | 3 equity exposure (3.5) | Daily P&L of every row-5 run (settle fills, 4 VXM, $75k) vs SPY close-to-close return (local IBKR `TRADES` cache, not dividend-adjusted): correlation and beta on all days and on in-position days; conditional on SPY down days, SPY's worst 5% of days, and VIX close ≥ 25 (fixed round threshold) | Development 2007-04-02 to 2020-12-31 | Yes | No: descriptive, no variant selection |
| 10 | 2026-10-14 | 5 holdout | The frozen configuration (workflow 4), once, no changes: `N_min` 10, θ 0.15, 4 VXM at $75k; pass criteria in workflow 5 committed before the run (`holdout.py`) | Holdout 2021-01-01 to latest | Yes | Holdout run (not a development trial) |

**N (return-touching trials): 8**

Rows 5-6 results (settle fills, $75k, 4 VXM): net Sharpe 0.28-0.29 unconditional, 0.65-1.11
conditional; max drawdown −40% to −43% unconditional, −5% to −15% conditional. Full table:
`first_pass_results.csv`; summary in workflow 3.8.

Row 7 result: `N_min` 10, θ 0.15 selected in every year 2011-2020; walk-forward net Sharpe 0.75,
max drawdown −4.6% (2011-2020). Row 8 result: minimum excess equity $67k (conditional cells),
headroom 17× the 2008 record margin at the tightest point.
Row 9 result: in position, correlation ~0.75 and beta ~0.4 to SPY in every cell; unconditional
alpha net of beta −0.6%/yr, conditional +1.6 to +2.1%/yr.
Row 10 result (holdout 2021-01-04 to 2026-09-29): **fail.** Net Sharpe 0.15 (criterion ≥ 0.55),
max drawdown −4.5%, 4.9 entries a year, 13.6-day average hold, 61% win rate. Unconditional short
over the same period: Sharpe 0.69. The holdout is used up; 2021 onward is development data for
any revision of this candidate.
