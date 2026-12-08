# Trial ledger: treasury_auction_cycle

One row per run. Return-touching rows count toward N for the deflated Sharpe
(`docs/RESEARCH_PROCESS.md` → Trial ledger). Add the row before looking at the result.

"Touched returns" means a signal-to-forward-return quantity was computed. Data pulls and
structural checks (row counts, dates, field presence, announcement before auction) are logged
for completeness and count as zero.

| # | Date | Stage | What | Data window | Touched returns | Counts toward N |
|---|---|---|---|---|---|---|
| 1 | 2026-10-15 | 2 pull | Treasury Fiscal Data `auctions_query`, all Note/Bond auctions, raw store `data/raw/treasury/` (`auctions_pull.py pull`) | 2009-01 to latest | No | No |
| 2 | 2026-10-15 | 2 check | Structural checks on the auction store (`auctions_pull.py check`): counts by term, duplicates, announcement date present and before auction, offering size present, both clusters present every month. Found $25M test auctions (5 rows, dropped under $1B) and reopenings whose `security_term` is remaining maturity (cluster taken from `original_security_term`) | 2009-01 to 2026-10 | No | No |
| 3 | 2026-10-15 | 2 probe | Databento `GLBX.MDP3` ZN coverage and cost (`databento_probe.py`); free calls, nothing downloaded | 2010-06-06 to latest | No | No |
| 4 | 2026-10-15 | 2 pull | Databento `GLBX.MDP3` ZN raw store, `data/raw/databento/zn/` (`databento_pull.py`): ohlcv-1d, statistics, definition, `ZN.FUT` parent, 2010-06-06 to 2026-10-14. Streaming API timed out repeatedly; final run is chunked by year with retries, 35 files, sha256 manifest, about $0.39 | 2010-06-06 to 2026-10-14 | No | No |
| 5 | 2026-10-15 | 2 check | Structural integrity of the ZN store (`zn_check.py`): manifest hashes, duplicates, bar range sanity, day gaps, decade-safe contract identity, settlement presence and level ratio (bar close / settle in 0.992 to 1.011). Findings: bars are UTC days (92 of 97 unmatched liquid days are Sunday stubs), definitions carry one-day-apart revisions, 316 (symbol, day) pairs hold only zero settles | Full history, no returns | No | No |
| 6 | 2026-10-15 | 2 pull | FOMC calendar: federalreserve.gov historical year pages 2009-2020 and the calendars page (2021-2027), raw HTML in `data/raw/fomc/` (`macro_calendar.py pull`); check: 8 scheduled meetings every year, unscheduled events kept separate | 2009 to 2027 | No | No |
| 7 | 2026-10-15 | 2 pull | CPI (FRED release 10) and Employment Situation (release 50) release dates, raw JSON in `data/raw/macro/` (`macro_calendar.py pull`); headline rules: CPI keeps the latest date in a month (February seasonal-revision extra), payrolls the earliest (revision extras); 200 headline dates each 2010-01 to 2026-09, gaps only 2025-11 (CPI) and 2025-10 (payrolls) | 2010 to 2026-09 | No | No |
| 8 | 2026-10-15 | 2 check | Point-in-time timing check (`pit_check.py`): for each month and cluster, trading days from the anchor auction's Fiscal Data announcement to the auction, vs entries k = 3 and 5 trading days before it. Dates only | 2010-06 to 2026-10 | No | No |
| 10 | 2026-10-15 | 2 check | Calendar contamination found by structure checks and fixed (`auctions_pull.load`): TIPS (206 rows) and 2-year FRNs (153 rows) removed, tenor taken from the auction's own remaining maturity (`nominal_tenor`) not `original_security_term`, 20y out of the mid family, clusters by contiguity; supersedes rows 8 and 9's anchor counts. Checks: auctions per tenor per month, cluster span 0 to 3 calendar days, pre-leg 2 to 5 trading days, 6 of 266 windows overlap (was 122 of 265) | 2010-06 to 2026-10 | No | No |
| 11 | 2026-10-15 | 2 check | Point-in-time timing recomputed on the corrected calendar (`pit_check.py`): 394 anchors, development k = 2 public for 98.9%, k = 3 for 69%, k = 5 for none; degraded-day windows 18 of 394 (`front_check.py`). Dates only | 2010-06 to 2026-10 | No | No |
| 12 | 2026-10-15 | 3 engine | Study engine `study.py` and `zn_series.py` built; 29 hermetic tests (`tests/archive/treasury_auction_cycle/`). Real-data runs so far are structure only: event counts, window lengths, overlaps, front-series build with no missing settles. No P&L, signal or metric was computed | 2010-06-07 to 2021-06-30 | No | No |
| 13 | 2026-10-15 | 3 first pass | Pre-committed grid (workflow 3) on development data, `study.py --ledger-row 13`: entry lag k = 2 (primary, anchors public at entry only), 3 and 5 (labelled sensitivities, all anchors) x post-auction hold j = 0, 2, 4 = 9 configs. Settle fills; $7.81 half-spread + $2.25 fees = $10.06 per side, rolls charged two sides; 1 ZN on $75k; placebo 1,000 draws (seed 0), unconditional-short benchmark, cluster / macro / degraded splits, 2x-cost Sharpe, deflated Sharpe over these 9 | 2010-06-07 to 2021-06-30 | Yes | Yes: 9 configs |
| 14 | 2026-10-15 | 3 cluster cuts | After row 13: each cluster's events alone for all 9 (k, j) configs = 18 configs (mid and end), printed with Sharpe, return, drawdown, win rate, years positive, 2x-cost Sharpe. The pre-committed validation cut (workflow 3), but the mid cluster was then chosen for the next round after seeing it, so all 18 count | 2010-06-07 to 2021-06-30 | Yes | Yes: 18 configs |
| 15 | 2026-10-15 | 3 refinement | Declared before running (`refine.py --ledger-row 15`), mid cluster only, k = 2, anchors public at entry, j = 0, 2, 4: V1 size (trade only when the par amount announced by the entry day is above the mean of the previous 12 mid clusters, at least 6 prior) and V2 refunding months (Feb, May, Aug, Nov) = 6 configs. Control: local placebo (each window shifted up to +/-12 trading days onto auction-free days, 1,000 draws, seed 0), a control and not a trial. **Stop rule: drop the candidate unless the best refined cell has net Sharpe >= 0.30 and a positive Sharpe at 2x cost.** One stray invocation with `--ledger-row 14` (to test the guard) ran this same computation before the real run; its output was piped through `head -3`, so no result was seen and nothing was decided from it; the guard now requires the row to name the script | 2010-06-07 to 2021-06-30 | Yes | Yes: 6 configs |


Row 13 result (development, 1 ZN, $75k, $10.06/side): **no configuration approaches the bar.** All 9
net Sharpes lie between -0.40 and +0.07, deflated Sharpes at most 0.28. Primary k = 2: j = 0 -0.35, j = 2
+0.02, j = 4 -0.22 (262 events). By cluster (row 14): the mid cluster
is slightly positive, best k = 2 j = 2 Sharpe 0.17, +0.73%/yr, 7/12 positive years, 5.5 ticks gross
per event, Sharpe -> 0.02 at 2x cost; the end cluster loses in every config (-0.57 to -0.07). Random-date placebo
draws must avoid auction days, so they sit mostly in the last third of the month, where ZN
earned +$55/day against about $0 in the rest (month-end rally; H-10): the placebo is centred on
that, so a percentile against it is not a clean test (checked: the vectorized placebo equals a
brute-force per-event P&L on identical draws). The cluster split and the placebo check are not part of
row 13's 9 trials; they are counted in row 14.

Row 15 result (mid cluster, k = 2, 127 events with a size baseline, 44 in refunding months): **stop rule met, drop.**
Best refined cell V2 j = 0: net Sharpe -0.01, -0.06 at 2x cost (needed >= 0.30 and positive). Both filters point the
wrong way: the filtered-in events (size above trend; refunding months) earn less than the rest, at j = 2
-$28 vs +$84 (V1) and -$28 vs +$83 (V2) per event. The better-looking groups are the ones the mechanism says
should be weaker, so they are not pursued. Local placebo (month-phase-matched) medians sit well below zero, so a
percentile against it is easy to clear and is not the deciding evidence here.

**N (return-touching trials): 33** (rows 13: 9, 14: 18, 15: 6; rows 14 and 15 are subsets of the same events, so counting them is conservative)
