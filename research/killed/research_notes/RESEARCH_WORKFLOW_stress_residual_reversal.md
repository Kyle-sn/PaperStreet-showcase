# RESEARCH_WORKFLOW: stress_residual_reversal

Status: **KILLED at the in-sample stage (Step 4).** The full configuration (VIX ramp, vol-scaled sizing, SPY hedge, pre-declared costs) failed the Sharpe, drawdown, deflated-Sharpe and 2x-cost gates on the primary cell; see 5.4 and 5.5. The OOS window (2022 onward) was never opened. Under the anti-pivot rule there is no re-tuning. Sections 1 to 4 and 10 are kept as the pre-registration record; the engine, universe build and IBKR daily pull remain as reusable tooling.

---

## 0. One-paragraph summary

A cross-sectional, beta-neutral, holding-period 3 to 10 trading days reversal strategy on a basket of liquid, high-beta US large-cap equities. Exposure is scaled up when trailing VIX percentile rank is high, which is when liquidity-providing capital is most constrained and forced sellers (vol-targeting and risk-parity deleveraging, margin liquidations, redemptions) are most active. Market beta is neutralized by construction through beta-weighted sizing. A small ETF hedge trims any residual net beta beyond a pre-set bound. The target outcome is a net Sharpe of 0.3 to 0.5 out of sample, with drawdown inside the 20% cap.

---

## 1. Framing

### 1.1 Forcing question

Who is required to trade at a time and in a direction not of their choosing, and what does that do to price?

Candidate forced actors during high-VIX periods:
- Vol-targeting and risk-parity funds that mechanically cut gross as realized vol rises.
- Leveraged accounts hitting margin calls, who sell what is liquid.
- Redemption-driven selling by funds.
- Dealers and market makers whose balance-sheet and inventory limits shrink in stress, which reduces liquidity provision.

The claim is that prices move away from fundamental value in the direction of the forced flow, and revert as the flow subsides and capital returns. The liquidity provider is compensated for holding the inventory.

### 1.2 Mechanism class

Risk premium (compensation for liquidity provision, time-varying with the capital constraint of liquidity providers). It is not a behavioral anomaly, so published documentation alone is not an objection. Post-publication decay evidence in large caps still has to be taken seriously and tested for explicitly.

### 1.3 Two hypotheses, kept separate

- **H1 (primary, cross-sectional):** after removing market beta and sector effects, stocks with large negative cumulative residual returns over the past n days (n small) earn positive beta-neutral returns over the next 3 to 10 days, and the magnitude increases with trailing VIX percentile rank.
- **H2 (explicitly NOT being tested):** buying high-beta names after VIX spikes without a hedge. This is market timing, has only a handful of independent episodes, and the SPY OOS window is spent. If the strategy ends up with net long beta, that is a bug, not a result.

### 1.4 Null hypotheses

- **N1:** the unconditional beta-neutral residual reversal return, net of costs, is zero or negative.
- **N2:** the interaction slope of reversal return on VIX percentile rank is not positive.

The strategy proceeds only if N2 is rejected, with N1 possibly retained. Interpretation of the case where N1 holds and N2 is rejected: the edge exists only under stress, which is the stated claim, and it must be judged on the full calendar (see 1.6).

### 1.5 Expected characteristics (priors, not results)

- Signal decay: a reversal signal of this kind is expected to have a half-life of one to a few days, hence the 3 to 10 day hold band. The edge is expected to be concentrated in the first days after the signal.
- Net Sharpe if it survives: 0.3 to 0.5 on the full calendar.
- In-sample Sharpe above 1.5 is treated as a bug or overfit, not a success.
- Capacity: not binding at $50k in large caps.
- Active share of days: expected to be low, since exposure scales up only at high VIX percentile. This makes trade count and Sharpe accounting central (see 1.6 and 5).

### 1.6 Sharpe accounting rule

- The headline Sharpe is computed on the full calendar, with zero return on flat or low-exposure days.
- Return on deployed capital is reported separately and labeled as such.
- Active-day Sharpe is never reported as the headline metric.

### 1.7 Most likely ways a backtest of this lies

1. **Survivorship (concentrated in the traded tail):** the strategy buys the largest decliners in stress, which is where delistings and distress concentrate. Handling is in section 2.3.
2. **Regime selection:** the Databento window since mid-2024 contains mainly V-shaped recoveries. A positive result there says little about grinding drawdowns.
3. **Detector overfit:** the VIX conditioner is a search dimension. It counts toward trial multiplicity.
4. **Calm-day cost model:** stress spreads and fills are far worse than average-day assumptions.
5. **Look-ahead in beta:** beta estimates that use the same window as the signal or the forward period.
6. **Look-ahead in universe:** membership or liquidity filters computed using future information.
7. **Close-to-close fantasy fills:** signals computed on the close and filled at the close.
8. **Adjustment errors:** splits, dividends, and adjusted versus unadjusted bars used inconsistently across sources.

### 1.8 Prior kills and OOS accounting

- `spy_short_reversal` is the adjacent kill. This candidate is a cross-sectional strategy on individual stocks, which is an economically distinct hypothesis (liquidity provision across names with stress conditioning, not an index-level timing rule). It is still the same family, so it is subject to the anti-pivot rule: no re-querying a fixed sample after a null.
- The SPY OOS window is spent and QQQ is partially contaminated. SPY or QQQ may be used as hedge instruments, but no signal is built from their price behavior.
- Prior work on the EQUS.SUMMARY daily data exposed some equity names and the post-mid-2024 period to cointegration analysis, not return-reversal analysis. Contamination is low but is recorded here for honest accounting.
- Stat arb and TSMOM kill gates are unaffected.

---

## 2. Universe and data

### 2.1 Universe rules **[CONFIRMED 2026-10-13]**

The rules produce the names; no tickers are listed. Every number below is a single pre-committed value. Alternatives may be reported as sensitivities (at most two per parameter), never as selections, and each counts as a trial in the ledger (3.1).

1. **Pool.** All common-stock instruments resolvable in IBKR or the equity cache, keyed by instrument ID (not ticker, to avoid symbol reuse). No size filter beyond a minimum floor on median dollar volume if pull cost forces one; record the floor as a known survivorship contributor.
2. **Type whitelist.** Common stock only (IBKR `stockType` COMMON; CFI `ES` where available). Excludes ADRs, REITs (decided 2026-10-13), ETFs, ETNs, MLPs, closed-end funds, preferreds, units, rights, warrants. If no type field exists in a source, a fallback ticker-pattern rule must be frozen before any returns are loaded.
3. **History and data quality.** At least 504 trading days of bars before the date, and a valid close with non-zero dollar volume on at least 95% of the last 252 days.
4. **Timing.** Rebuild the eligible set on the first trading day of each month using data through the prior close.
5. **Liquidity.** 252-day median raw dollar volume (raw close x raw shares, never split-adjusted price x as-reported volume); keep rank <= K = 600 among names passing rules 2 and 3.
6. **Price floor.** 252-day median close >= $10.
7. **Beta.** 252-day daily beta to one fixed market ETF through t-1, at least 200 valid observations, Blume-shrunk with fixed constants (0.67 x raw + 0.33 x 1). The universe is the top tercile among rule-6 survivors. No persistence filter or downside beta.
8. **Minimum size.** If the tercile has fewer than 120 names, no new entries that month.
9. **Mid-hold.** No exits for universe changes; new names enter only at the next rebalance. Operational exits (halt, delisting notice, corporate action) are execution rules, not universe rules.
10. **Borrow.** No point-in-time borrow data exists. Backtest at a flat general-collateral fee fixed in advance and cost-stressed at 2x and 3x (section 8). Live, skip any short that fails IBKR's shortable check and log the blocked fraction; a gate on that fraction is pre-registered.
11. **Survivorship haircut (separate module, section 2.3).** Long trades are charged `p_fail x L` and short trades `p_acq x J` (acquired names are missing too, which is a short-leg loss). Adverse charges only, with the symmetric version reported as a sensitivity. `p_fail, L, p_acq, J` are set as max(external prior, delisting-inclusive cache count) and a break-even charge is reported. A terminal-loss charge understates the bias because failing names also drift down before delisting.

Target book at $50k gross: roughly 8 to 10 names per side (~$2.5k each), which is about the 5% tails of a ~200-name tercile.

Free parameters (each a trial), with the committed value first: K 600 (500 / 800); beta window 252 (126 / 504); tercile (quartile); cadence monthly (quarterly); price floor $10; history 504 days; market proxy SPY; the `p_fail` enrichment assumption if set by judgment. Tails of the cross-section over-select news-driven moves that continue rather than revert; that is a signal-design risk, not a universe one.

**Feasibility notes from the inventory (2.5).** The equity daily-close cache has no security-type or CFI field and no instrument ID (columns: symbol, first_date, last_date), so rule 2 needs IBKR contract details or a frozen ticker-pattern fallback, and symbol reuse cannot be ruled out from it. The cache holds 518 sessions, so rule 3 (504 days of history plus 252-day windows) means no month-start in the cache has 504 prior sessions (the first date that does is mid-July 2026, before the next month-start), so the full rule cannot be reproduced on it at all. A mechanics check would need the history requirement shortened for that check only, which must be declared as a mechanics test and not a rule change. Before mid-2024 the pool must come from per-name IBKR pulls, which cover surviving names only (the accepted bias).

### 2.1.1 Candidate pool and volume basis (Kyle, 2026-10-13)

- **Pull-cost floor (rule 1).** IBKR cannot enumerate listings, so the pool is cache symbols ranked by peak 252-day median dollar volume in the cache window, typed through `reqContractDetails`, and the first 1,000 COMMON names are kept (the scan reached candidate rank 1,512; 48 of 1,512, 3%, did not resolve because they were renamed, acquired or taken private). Names that were large before 2024-07 and small since are absent, and so are all names IBKR no longer serves. Both are survivorship contributors.
- **Rule 5 on IBKR volume.** IBKR volume is in shares, split-adjusted, and undercounts consolidated volume by a varying factor (`IBKR_NOTES.md` -> Equity daily volume). Rule 5 stays as written (rank on `close x volume`); the noise is quantified by comparing membership against the cache's own dollar-volume rank on the overlap (mechanics test, `universe_build.py mechanics`, history shortened to 252 days and declared as a mechanics test only).

**Mechanics result.** Rules 3-8 run on the IBKR panels and on the cache's own close and dollar volume for the same pool, 12 month-starts 2025-08-01 to 2026-07-01, history shortened to 252 days (mechanics test only). Final membership is 191-195 names on IBKR against 195-197 on the cache; 170-178 are in both, Jaccard 0.78-0.85 (mean about 0.81), with no month where agreement collapses. About 20 names a month therefore differ between the two volume bases: the rule 5 noise from IBKR undercounting consolidated volume is a stable proxy bias of that size, not an intermittent error. Rule 5 is unchanged.

**Full build.** `universe_build.py build` (504-day history) covers 1,000 names, 1993-01-29 to 2026-10-13, 393 month-starts. Rule 8 blocks 61 months, all 1994-02 to 1999-04, when the surviving pool is too small (1999 median 392 names after rules 3 and 5, tercile 120). From 1999 onward the tercile holds about 120 (1999) to 195 (2015) names, 175-199 at the median across the whole build. The pool is survivors only (section 2.1.1), so the early-year universe is the most biased.

### 2.2 Data requirements

| Item | Source | Notes |
|---|---|---|
| Daily OHLCV for the universe | IBKR historical, Databento | Adjusted-for-splits-and-dividends consistency is required. Choose one adjustment convention and reconcile sources against it. |
| VIX daily history | IBKR or other | Needed back as far as the stock history. Confirm entitlement and depth. |
| Sector and market ETFs | IBKR | For hedge instruments and sector neutralization. |
| Minute bars, spreads/quotes on stress days | Databento (existing holdings) | For cost calibration only, see 3.2. |
| Delisted names | Unknown | See 2.3. |

IBKR notes: probe depth empirically for every instrument and entitlement before assuming coverage (documented in `IBKR_NOTES.md`). Respect pacing limits when pulling.

### 2.3 Survivorship handling (decision recorded)

Decision: the survivorship bias is accepted and bounded, not eliminated.

- Restrict to large, liquid names with low distress risk.
- Pre-commit a haircut: a stated fraction of stress-window bottom-decile losers is assumed to deliver a large terminal loss on the position. The headline result must survive this haircut. The fraction and loss magnitude are set before any result is seen. **[PROPOSED]**
- Establish whether the existing Databento holdings include delisted names. If they do, run a delisting-inclusive check as a secondary analysis.
- State the bias direction in every result write-up: it inflates a buy-the-loser strategy.
- Note that bias also enters through current-membership selection: names that crashed and recovered are present, names that crashed and did not are absent.

### 2.4 Data inventory (first Claude Code task, no signal work)

- Symbols, schemas, date ranges, and gaps of all saved Databento files.
- Whether delisted names are present.
- Whether quote or spread schemas exist for stress days.
- IBKR depth probes for daily bars and VIX.
- Reconciliation of adjusted prices between sources on a sample of names with splits and dividends.

### 2.5 Data inventory result (read-only, 2026-10-13)

Checked the Mac dev checkout and the EC2 VM (`paperstreet-ats`). No signal work, nothing modified.

| Surface | Finding |
|---|---|
| `data/raw/` (Mac and VM) | Only `MANIFEST`. The `data/raw/databento/` tree it describes is not on disk on either machine. |
| `MANIFEST` contents | Databento GLBX.MDP3 `definition` and `statistics` for CME futures only (ES, ZN, 6E, 6J, 6A, CL, GC, HG; 2010-06-06 to 2026-06-19). No equity symbols, no minute/OHLCV/quote/trades schemas. |
| Delisted names | None. No equity data of any kind exists in this repo or on the VM. |
| Quote/spread/minute data for stress days | None. |
| `market_data_bars` (Mac) | 0 rows. |
| `market_data_bars` (VM) | SPY and QQQ 5-min, 2026-10-01 to 2026-10-13 (702 bars each); SPY daily 2026-08-25 to 2026-09-30 (26 bars). All TRADES. Nothing usable for research depth. |
| Gateway | Not listening on the VM at inventory time (shut down after the close), so no IBKR probes ran. |
| Google Drive off-site archive (`DEPLOYMENT.md` §6.4) | `databento/` folder holds GLBX.MDP3 futures files (`*.statistics.dbn.zst`, job manifests) only. Searches for EQUS / XNAS / ohlcv / mbp / tbbo / equities found nothing. |
| `data/cached_equity_data/daily_closes/` (copied from the Windows dev box, verified) | Derived from Databento EQUS.SUMMARY ohlcv-1d. **Close-only**: `symbol, date, close_adj, close_split, raw_close, dollar_volume` (no open/high/low/volume). 6,074,715 rows, 15,941 symbols incl. preferreds/warrants/units, 518 sessions 2024-07-01 to 2026-07-24, no gaps beyond holidays, no nulls or duplicate keys. **Includes delisted/renamed symbols** (2,879 end before window end; 4,867 start after window start). Covers 2024-08-05 (11,070 rows) and April 2025 at daily resolution only. 208,255 rows (3,342 symbols) have all prices `0.0` with `dollar_volume` 0: no-trade filler days, not prices; mask them. |
| `data/cached_equity_data/corp_actions/` (copied from the Windows dev box, verified) | Per-ticker `<SYM>.splits.parquet` and `<SYM>.dividends.parquet` (31,882 files plus a `manifest.json`, 222 MB), with `historical_adjustment_factor`. Not Databento (third-party corporate-action data). Basis of `close_split` / `close_adj` in the daily closes. |
| EQUS.MINI minute file (Windows dev box only, not copied) | ohlcv-1m, raw, 18 symbols (GOOGL, GOOG, XOM, KO, JPM, PFE, WMT, NEE, CAT, VZ, HD, DUK, MCD, LMT, PG, CSCO, T, BMY), 2025-06-02 to 2026-05-29. Mostly low-beta names, so a poor proxy for the high-beta basket. No April 2025 or 2024-08-05; includes 2025-10-10. 12 days flagged degraded in `condition.json`. |
| Quote / bid-ask / spread data anywhere | **None.** No mbp-1, tbbo, bbo or trades files on any machine checked. Spread cost cannot be measured from existing holdings. |

Consequences:
- The EQUS.SUMMARY daily cache is only two years deep. It cannot carry the 2022 OOS / pre-2022 IS split in 5.1, so IBKR daily history is required for the research itself. The cache is useful as (a) a delisting-inclusive base for the survivorship haircut in 2.3 (2024-07 onward only) and (b) a second source for price reconciliation on the overlap: its `close_split` (split-adjusted) lines up with IBKR `TRADES` and its `close_adj` (split and dividend adjusted) with IBKR `ADJUSTED_LAST`. Being close-only, it cannot supply intraday range or open-fill checks.
- Cost calibration (3.2) cannot run: there is no quote data, and the only minute data is 18 mostly low-beta names. The 3.2 input has to be pulled (Databento equities, e.g. `EQUS.SUMMARY` / `XNAS.ITCH` OHLCV-1m or `mbp-1`/`tbbo` for stress days only) after a `metadata.get_cost` estimate is approved.
- IBKR depth probes (daily bars for the proposed names, VIX index, sector/hedge ETFs) are still to do and need Gateway up. `research/killed/petroleum_status_drift/ibkr_depth_probe.py` is the reusable pattern.
- The adjusted-price reconciliation has its second source (the daily closes above) but only for 2024-07 onward, and it still has to be run against IBKR pulls.

### 2.6 IBKR depth probes (2026-10-13, read-only, Gateway paper)

Details in `IBKR_NOTES.md` -> Equity and VIX Daily Depth. Summary against the plan:
- Daily equity and ETF depth is not a constraint: SPY/AAPL/MSFT to the 1990s, QQQ and the sector ETFs to 1998-99, NVDA to 1999, TSLA to 2010. `TRADES` and `ADJUSTED_LAST` both work.
- **VIX starts 2005-10-03** at IBKR, whatever duration is requested. With a 252-day percentile lookback the first usable conditioning date is about 2006-10. IS can therefore include 2008-09, 2011, 2015-16, 2018 and 2020, but not 2000-02. Section 5.1 gates are scoped accordingly.
- Closed names (SIVB, FRC) return nothing, so the pool is survivors-only before the cache window, as accepted in 2.3.
- Holiday placeholder rows exist (one zero-volume bar on 2005-02-21 for four of the probed names) and must be masked.
- **Type whitelist (rule 2) is available from IBKR.** `reqContractDetails.stockType` resolved 596 of the 600 names the cache ranks highest by dollar volume at 2026-07-01 (rules 3, 5, 6; no type filter): COMMON 433, ETF 129, ADR 18, REIT 11, NY REG SHRS 2, CLOSED-END FUND 1, ETN 1, MLP 1. The unfiltered rank is therefore 21.5% ETFs, so rule 5 must rank after rule 2 (as written) and the 433 is not the common-stock pool size at K=600. COMMON-only drops REITs, ADRs, NY REG SHRS (ASML, STM), ETNs, MLPs and closed-end funds by construction; whether to keep REITs is a decision (they are a separate `stockType`, so no regex is needed). Limits: `stockType` is today's classification, not point-in-time, and the 4 unresolved names (BRK.B, WBD, SATS, EA) are ones that renamed, merged or went private, so IBKR cannot type names that have left. The check in 2.7 ran on the unfiltered pool for this reason and its 7 disappearances cannot be re-typed (SPLG is an ETF; the rest were common stocks). `BRK.B` is stored as `BRK B` at IBKR.
- **Price reconciliation passes for 2024-07 onward.** Across 14 names with splits and/or regular dividends (AVGO, ANET, LRCX, SMCI, NFLX, NOW, ORLY, CTAS, FAST, KO, XOM, JPM, SPY, QQQ) and 518 sessions each, IBKR `TRADES` closes match the cache `close_split` and IBKR `ADJUSTED_LAST` matches `close_adj`: median difference 0.000%, worst single-day gap 0.028% (ANET 2024-12-04, the day of its 4:1 split), no day over 0.1%. `ADJUSTED_LAST` is compared by constancy of the IBKR/cache ratio, because IBKR adjusts through today and the cache through 2026-07-24. IBKR daily history can therefore be used in place of the cache wherever they overlap, and the cache's `close_adj`/`close_split` convention is the same as IBKR's.
- Not yet probed: shortable status (live tick) and borrow fee.

### 2.7 Universe-rule checks on the daily cache (no returns computed)

**Dollar volume is raw price x raw shares.** The cache has no share-volume column, so this was tested by continuity of `dollar_volume` across split dates (10 sessions before vs after) for 234 split events among names with median dollar volume >= $20M. If it were split-adjusted price x raw volume it would jump by the split ratio. Of 187 events with a split of 2x or more, 163 were closer to 1 than to the split ratio, and all 32 forward splits of 5x or more were (median ratio 0.81 against a split-scaled value of 5x or more). The ranking in rule 5 can use `dollar_volume` as is. The exceptions are mostly leveraged-ETF reverse splits with a volume collapse, not a scaling error.

**Disappearance rate among rule-qualifying names.** Rules 3 (252-day history instead of 504, which the cache cannot supply), 5 and 6 applied at 12 month-start dates from 2025-08-01; the type whitelist (rule 2) could not be applied, so ETFs and ADRs are in the pool, and the beta tercile (rule 7) was not applied because it needs returns. 11 rebalances with a full following month give 6,600 name-months (550 name-years).

| Rank band | Name-years | Names that stopped trading | Per name-year |
|---|---|---|---|
| 1-100 | 92 | 0 | 0.0% |
| 101-300 | 183 | 3 | 1.6% |
| 301-600 | 275 | 4 | 1.5% |
| All | 550 | 7 | 1.3% |

Of the 7 (SPLG, FI, K, MMC, CYBR, BK, SATS), FI to FISV, MMC to MRSH and SATS to ECHO are renames (successor starts as the old symbol ends at a price ratio of 0.96 to 1.01). SPLG, K, CYBR and BK have no price-continuous successor in the cache; the cache cannot say why they stopped (acquisition, ticker change, or other). None is a large-cap that stopped trading at a distressed price, but the cache has no returns by design, so this is a count, not a terminal-loss estimate. Consequences for 2.3 and rule 11:
- Observed distress-type failures among liquid names: 0 in 550 name-years, i.e. a 95% upper bound of about 0.5% per name-year (rule of three) on the broad top-600 pool. Disappearances including acquisitions and unclassified cases: up to 1.3% per name-year.
- This is a 12-month sample in a benign window and a pool that is not high-beta filtered, so it is a floor for `p_fail` and `p_acq`, not an estimate. The rule 11 `max(external prior, cache count)` clause binds on the external prior.
- Classifying the four unexplained cases (acquisition vs rename vs other) needs a corporate-action or listing-events source; it was not attempted.

---

## 3. Safe pre-strategy work (allowed before the signal notebook)

Allowed:
- Data acquisition and the inventory in 2.4.
- Computational primitives (beta estimation, residual-return construction, percentile rank, position sizing) validated on synthetic data.
- Cost calibration (3.2).

Not allowed:
- Computing signal-to-forward-return correlations or any return-prediction diagnostic outside the pre-registered flow.

### 3.1 Trial ledger

The ledger is `research/killed/stress_residual_reversal/TRIAL_LEDGER.md`; open it before step 4 (done). Every parameter, universe, and detector variant evaluated is recorded with its count. The ledger feeds the deflated Sharpe calculation.

### 3.2 Cost calibration (no forward returns involved)

- Average and stress-day commissions given $2.5k clips and the IBKR minimum structure.
- Spreads and intraday ranges for the universe on high-VIX days versus calm days, from the minute or quote data.
- Output: a stress-calibrated per-round-trip cost in bps, and a break-even edge per trade for each holding period in {3, 5, 10}.

#### 3.2.1 Quote pull scope and price (Databento EQUS.MINI, priced 2026-10-13, not purchased)

Sample fixed in `research/killed/stress_residual_reversal/databento_scope.json`: 219 days chosen by VIX percentile alone (87 stress, 45 mid, 87 calm; 2024-07-01 to 2026-07-24, inside the cache window) by 49 COMMON-only names stratified by liquidity rank. EQUS.MINI covers 2023-03-28 onward and offers `mbp-1`, `tbbo`, `trades`, `bbo-1s`, `bbo-1m` and OHLCV schemas.

Cost from Databento's metadata endpoint, extrapolated from 8 evenly spaced days per group (estimates, to be re-read exactly before any purchase):

| Schema | 09:30-10:00 ET only | Full session |
|---|---|---|
| `bbo-1m` (BBO snapshot each minute) | $0.09 | $1.18 |
| `tbbo` (BBO at each trade) | $2.15 | $20.94 |
| `mbp-1` (every top-of-book update) | $11.91 | $111.30 |

Recommended pull: `bbo-1m` full session plus `tbbo` full session, about $22. `bbo-1m` gives the time-weighted quoted spread through the day, and `tbbo` gives the spread at executed trades, which is what a market order actually pays. `mbp-1` adds depth the strategy does not use at $2.5k clips. Fills are market-on-open (10.1 item 8), so the open window is the one the break-even analysis leans on; the full session is nearly free to add and gives the calm-versus-stress intraday range comparison. Limitation: BBO data does not measure the opening-auction price itself, so the opening-auction slippage must be modeled as quoted spread at the open plus a documented allowance, not measured.

#### 3.2.2 Cost model: pre-declared assumptions, not measurements (Kyle, 2026-10-13)

The quote pull in 3.2.1 is **deferred, not bought**: it is a backlog purchase to make only if the strategy passes the in-sample gates and the 2x-cost gate. Until then the cost model is these assumptions, fixed before any result is seen, for market-on-open clips of about $2.5k:

| Component | Per side |
|---|---|
| Commission (IBKR tiered, minimum-order bound at this clip) | 1.4 bps |
| Half-spread | 1 bp at zero exposure scale, rising linearly to 4 bps at exposure scale 1 (i.e. with the VIX ramp, 50th to 90th percentile) |
| Opening-auction / fill allowance | 3 bps |

Per side: 5.4 bps at zero exposure scale, 8.4 bps at full scale. **Round trip: about 10.8 bps calm, about 16.8 bps at full stress.** Section 8 re-runs at 1x, 2x and 3x of these (2x and 3x of the full-stress round trip are about 34 and 50 bps). Borrow on the short leg is a flat 0.5%/yr of short notional **[PROPOSED, not yet confirmed]**. These numbers are judgment, informed by public large-cap spread levels, not data in this repo; paper trading (9.2) is the measurement.

### 3.3 Cost gate (superseded for now)

Because the cost data is not being bought, the 3.3 gate (drop 3-day holds before signal work if break-even edge exceeds 50% of a gross-edge prior) is **not run**, and the gross-edge prior is not needed. All nine lookback x hold cells (section 4 grid) are evaluated and judged by the section 8 cost stress; the trial count is unchanged because those nine cells were already counted. If the quote pull is bought later, 3.3 is reinstated as a diagnostic only, not a pre-screen.

### 3.3 Cost gate (original text) **[CONFIRMED 2026-10-13]**; multiple in 10.1 item 11, gross-edge prior unset

If the break-even edge per trade at a 3-day hold exceeds a pre-set multiple of the plausible gross edge from published work, drop 3-day holds before any signal work. The ledger records the drop.

---

## 4. Signal in a notebook (step 3 of the 9-step template)

Signal sketch (pseudocode level only):

```
residual_ret[i, t]  = ret[i, t] - beta[i, t-1] * mkt_ret[t]   # optionally sector-adjusted
cum_resid[i, t, n]  = sum of residual_ret over the last n days, n in {1, 3, 5}
score[i, t]         = -cum_resid[i, t, n]    # long recent residual losers, short winners
size[i, t]          = rank-based weights, beta-weighted so that sum(size * beta) ~ 0
exposure_scale[t]   = f(VIX percentile rank at t-1), linear from 0 at the 50th pct to 1 at the 90th
```

Rules:
- Beta at time t uses only data through t-1.
- The VIX percentile rank at t uses trailing 252 days only.
- Decisions at close t are filled at the next available price, with the fill assumption declared in advance (see open decisions).
- The signal grid is coarse: lookback n in {1, 3, 5}, holding period h in {3, 5, 10}. That is a maximum of 9 cells, all logged.

---

## 5. In-sample backtest (step 4)

### 5.1 Splits (candidate decision, confirm before data is touched)

- Out-of-sample window: 2022 to present, reserved as a one-shot. It includes a grinding drawdown (2022) and the V-shaped recoveries of Aug 2024 and Apr 2025.
- In-sample: everything before 2022, subject to actual data depth from the inventory. IS would include 2008-09, 2011, 2015-16, 2018, and 2020 if depth permits.
- If depth does not reach those periods, the stress-episode count in IS falls, and the gates in 5.3 are re-scoped before any result is viewed.

### 5.2 Primary tests (pre-declared)

1. **Unconditional baseline** (N1): full-calendar net Sharpe, mean net return per trade, trade count.
2. **Interaction slope** (N2): regression of daily beta-neutral long-short return on prior-day VIX percentile rank. One-sided, null slope ≤ 0. Standard errors must account for overlapping holding periods and cross-sectional clustering by date.
3. **Trading rule:** the single linear exposure scaling in section 4, net of stress-calibrated costs, full-calendar Sharpe.

### 5.3 In-sample acceptance gates **[CONFIRMED 2026-10-13]**; thresholds in 10.1 item 11

- Interaction slope: positive and significant at a pre-declared level, after trial-count adjustment.
- Full-calendar net Sharpe in IS in the range 0.3 to 1.0. Above 1.5 triggers a bug hunt, not celebration.
- Maximum drawdown at or under the 20% cap, using the sizing rule in section 7.
- Trade count above a pre-declared minimum such that the mean net return per trade has a usable standard error.
- Results hold under the survivorship haircut in 2.3.
- Net beta stays inside the pre-set bound on all days, verified directly, not assumed.

### 5.4 In-sample results (primary cell n=3, h=5; 2006-10-03 to 2021-12-30)

Run once, after the declarations in 10.2. Unlevered gross-1 book, no vol-scaled sizing (section 7) and no ETF hedge simulated.

| Gate | Result | Status |
|---|---|---|
| Interaction slope, one-sided, Newey-West lag 10 | 0.0009 (t 1.87), raw p 0.031; Bonferroni over 13 trials p 0.40 | Raw pass, fails after trial adjustment |
| Deflated Sharpe (N 13) | 0.77 (needs >= 0.95) | Fail |
| Net Sharpe, 0.3 to 1.0 | 0.37 (0.35 after survivorship haircut); gross 0.67 | In band |
| Max drawdown <= 20% | -32.5% (worst 2020-03-18), unlevered, no vol-scaled sizing | Fail as run; sizing not applied |
| Round trips >= 150, active days >= 60 | 35,020 and 1,415 | Pass |
| Net beta | Unhedged max 0.175 of gross, 95th pct 0.008 | Max above the 15% bound; hedge not simulated |
| 2x cost (section 8) | Sharpe 0.08 (positive); 3x -0.21 | Pass, barely |

Surface (rule net Sharpe, n by h): n=1: 0.38 / 0.53 / 0.24; n=3: 0.43 / 0.37 / 0.19; n=5: 0.30 / 0.20 / 0.15 (h = 3 / 5 / 10). The unconditional baseline is negative or about zero in 8 of 9 cells (-0.26 to 0.03). Slope raw p is below 0.05 in 5 of 9 cells and weakest at h = 10. Ramp perturbations on the primary cell (start 40 / 60, end 80 / 95): Sharpe 0.33 / 0.41 / 0.33 / 0.39, sign unchanged, drawdown -30% to -36%.

Year concentration: the primary cell's summed daily net return is +0.24 in 2008 and +0.17 in 2020, against about +0.5 over the whole sample, and negative in 2014 and 2016 to 2019.

Read: the conditioning does something (the baseline is flat to negative, the stressed book is positive), but the evidence is concentrated in two crisis years, does not survive trial adjustment, and the drawdown gate is unresolved until sizing is applied.

### 5.5 In-sample results, sized and hedged (10.3; primary cell n=3, h=5; same window)

Run once, as declared in 10.3. The whole idea: signal, VIX ramp, vol-scaled sizing, SPY hedge, costs.

| Gate | Result | Status |
|---|---|---|
| Net Sharpe, 0.3 to 1.0 | 0.05 (0.03 after survivorship haircut); annual return 0.2%, vol 4.4% | Fail |
| Max drawdown <= 20% | -24.7% (worst 2020-03-18) | Fail |
| Net beta, post-hedge | max 8.1% of gross, 100% of days inside 10% | Pass |
| Slope on the sized and hedged unconditional book, one-sided | 0.0003 (t 1.34), raw p 0.09 | Fail before trial adjustment |
| Deflated Sharpe (N 14) | 0.25 | Fail |
| 2x cost | Sharpe -0.35 | Fail |

Sizing was below 1 on 803 days (mean g 0.91). Year sums: 2008 +0.057 (was +0.236 unsized), 2020 -0.006 (was +0.165), 2007 +0.056, 2016 to 2019 each -0.01 to -0.06. The two crisis years that carried the unsized result do not carry this one. Which of the two changes did it (the hedge removing market beta, or the sizing cutting the stress-day exposure) was not separated and would be a further trial.

Read: with the full idea as specified, the in-sample result fails every return gate. The unsized +0.37 Sharpe in 5.4 did not carry over once sizing and the hedge were applied.

---

## 6. Parameter sensitivity (step 5)

- Report the full surface over n and h, not only the best cell.
- Report sensitivity to the VIX exposure ramp endpoints (50th and 90th percentile) by perturbing each, not by searching.
- A result that exists only at one cell of the grid, or depends on a narrow ramp, is a fail.
- Trial counts from the ledger go into the deflated Sharpe, including the detector (VIX ramp) multiplicity.

---

## 7. Sizing, hedging, and drawdown budget

- Position sizing: scaled inversely with realized vol, so dollar risk on high-VIX days is not proportionally larger.
- Beta-neutrality by construction through beta-weighted sizing. Net beta is monitored daily.
- ETF hedge: a short or long position in a liquid market ETF (and optionally sector ETFs) that trims net beta only when it breaches a pre-set bound. This replaces the MES hedge, since a micro future contract is too lumpy at this account size relative to the residual beta. The choice of ETF is an open decision. Using SPY or QQQ as a hedge instrument is allowed; building signals from them is not.
- Drawdown budget: sized against a plausible 3x worst case relative to backtested drawdown, with equity staying comfortably above the $25,000 PDT floor from a $50,000 start. A breach of the floor is a system failure, not a P&L event.
- Known failure mode: reversal strategies lose most when a stress move continues (trend continuation) before the bottom. The grinding-drawdown episodes in IS and the 2022 OOS are the relevant tests, and the write-up must report performance on them separately.
- Shorting: confirm borrow availability and margin treatment for the short leg at IBKR, and confirm that overnight holds avoid PDT day-trade counts.

---

## 8. Cost stress (step 6)

- Re-run the final configuration with costs multiplied by 1x, 2x, and 3x the stress-calibrated assumption.
- Re-run with a degraded-fill assumption: fills at a pre-declared adverse fraction of the daily range on high-VIX days.
- Gate **[CONFIRMED 2026-10-13]**: the strategy retains a positive net Sharpe at 2x cost. If it dies at 2x, it is not robust to the fill risk in stress.

---

## 9. OOS one-shot, paper, pre-live, live small

### 9.1 OOS one-shot (step 7)

- The configuration, gates, and the survivorship haircut are frozen and committed before the OOS window is touched.
- The OOS window is evaluated once. A result below the gates is a kill. No re-tuning and no re-querying, per the anti-pivot rule.
- Report: full-calendar net Sharpe, maximum drawdown, trade count, performance in the grinding episode versus the V-shaped episodes, and net beta compliance.

### 9.2 Paper trading (step 8)

- Run in paper on IBKR for a pre-declared minimum period that includes at least one VIX excursion above the 80th percentile if one occurs. If no stress occurs, the paper period is extended, and the strategy is not scaled on calm-period paper results.
- Compare paper fills to backtest fill assumptions and log the slippage, especially on high-VIX days.
- Observability: log signal values, exposure scale, net beta, hedge state, orders, fills, and cost per round trip daily.

### 9.3 Pre-live checklist (step 9)

Items to be completed and signed off before any live capital:
- Gate results from IS, sensitivity, cost stress, and OOS recorded and frozen.
- Paper slippage within tolerance of the backtest model.
- Net beta bound and hedge logic verified in paper.
- Drawdown kill-switch and equity-floor guard tested, including a simulated breach.
- Reconciliation of positions against the broker (the broker is the source of truth).
- Borrow, margin, and PDT behavior confirmed for the short leg and overnight holds.
- Restart and failure behavior verified (the engine runs on EC2 and uses a local DB).
- Explicit sign-off by Kyle. There is no move to live without it.

### 9.4 Live small (step 10)

- Start at a fraction of target size, with the drawdown budget scaled to match.
- Scale only after the live fills and net beta compliance match paper, over a pre-declared period.

---

## 10. Open decisions

1. **VIX conditioning form (resolved with the rules, 2026-10-13):** the linear ramp from the 50th to the 90th percentile is recommended. Confirm, or specify an alternative to pre-commit.
2. **Percentile lookback (resolved, 2026-10-13):** 252 trading days.
3. **Hedge instrument:** SPY, QQQ, sector ETFs, or a combination. Residual beta bound for triggering the hedge.
4. **Residual definition:** market-beta-only, or market plus sector adjustment. Sector adjustment requires sector ETF history.
5. **Beta estimation (resolved: 252 days, Blume-shrunk, monthly universe, daily beta through t-1):** window length, shrinkage, and update frequency. Must be strictly lagged.
6. **Universe construction (resolved, section 2.1):** the liquidity threshold, the beta tercile cut, and exclusions.
7. **Book size:** names per side, for example 8 to 10, and sizing scheme (equal versus rank-weighted).
8. **Fill convention:** signals at the close and fills at the next open, versus next-day VWAP, versus MOC orders. The choice drives the cost model.
9. **OOS split date:** confirm 2022 start, conditional on data depth.
10. **Survivorship haircut parameters:** fraction of bottom-decile stress-window losers and assumed terminal loss.
11. **Gate thresholds:** the specific significance level, the minimum trade count, and the cost multiples in 3.3, 5.3, and 8.
12. **Short-borrow availability:** a data question for IBKR. If the short leg is not reliably borrowable in stress, the design needs a long-only variant with an ETF hedge, which changes the economics.
13. **Active-day floor:** whether a minimum number of active days or trades is required for the estimate to be meaningful, and what happens if the stress-gated version fails that floor.

### 10.1 Decisions recorded (Kyle, 2026-10-13)

| # | Decision |
|---|---|
| 3 | Hedge with SPY; trim when \|net beta-dollars\| exceeds 10% of gross. |
| 4 | Residual is market-beta only. Sector adjustment is a possible variant and would be a trial. |
| 7 | 10 names per side, equal-weighted (about $2.5k each at $50k gross). Rank-weighting is a sensitivity only. |
| 8 | Fills are market-on-open (MOO) on both entry and exit (signal on the close, trade the next open), because there is no real-time data subscription. Cost calibration therefore focuses on the 09:30-10:00 ET window. |
| 9 | OOS one-shot window is 2022-01-01 onward. In-sample runs from the first usable VIX-percentile date (about 2006-10, since IBKR VIX starts 2005-10-03) to 2021-12-31. |
| 10 | Survivorship haircut (section 2.3, rule 11): longs charged a 1.0%/yr failure probability with a 60% terminal loss; shorts charged a 1.5%/yr acquisition probability with a 25% takeover pop; both prorated by hold length (days / 252). Judgment priors informed by the cache counts in 2.7, which are floors. Report the break-even charge and the symmetric version as a sensitivity. |
| 11 | One-sided p < 0.05 on the interaction slope after trial adjustment (deflated Sharpe); at least 150 in-sample round trips; the 2x-cost gate in section 8 stands; the 3-day hold is dropped if its break-even edge exceeds 50% of the plausible gross edge. **The gross-edge prior itself is not yet set** and must be fixed by Kyle before the 3.3 comparison is made. |
| 12 | Short borrow is checked in paper (shortable tick, blocked-short fraction); no backtest dependency beyond the flat fee in 2.1 rule 10. |
| 13 | Active-day floor: at least 60 active days (exposure scale above 0.25) and the 150 round trips. Failing it fails the gate and is not relaxed. |

### 10.2 Remaining gaps, declared before the signal notebook **[CONFIRMED, Kyle]**

Items 9 and 11 are already decided in 10.1. These are what the text still leaves undeclared.

| # | Gap | Proposal |
|---|---|---|
| P1 | Primary cell | The gates in 5.3 are judged on one pre-declared cell, n = 3, h = 5 (the grid midpoint). The other eight cells are reported as the surface (section 6), not as alternatives to pick from. |
| P2 | Interaction regression | Daily beta-neutral long-short return on prior-day VIX percentile rank, OLS, Newey-West standard errors with lag 10 (the longest hold). One-sided test, null slope <= 0, p < 0.05 after deflation. |
| P3 | Deflation trial count | N = the ledger's return-touching trials at the time of the test: the 9 grid cells plus the 4 ramp perturbations in P4. Any variant added later raises N before the test is re-read. |
| P4 | Ramp sensitivity | One endpoint at a time: start 40th and 60th, end 80th and 95th percentile (4 runs, 2 per endpoint, all logged). Fail if the sign or the gates flip under any of the four. |
| P5 | Sharpe band | Gate band stays 0.3 to 1.0. 1.0 to 1.5 passes but triggers a review before OOS. Above 1.5 is a bug hunt, as in 5.3. |
| P6 | Net-beta bound | Hedge trigger stays at 10% of gross (10.1 item 3). The "verified directly" check in 5.3: post-hedge net beta-dollars within 15% of gross on every day, and within 10% on at least 95% of days. |
| P7 | Degraded fill (section 8) | Fills on days with VIX percentile >= 0.8 move against us by 10% of that day's high-low range per side. Reported, not a gate; the 2x-cost gate is the gate. |
| P8 | Short borrow | Keep the flat 0.5%/yr of short notional (3.2.2) as confirmed. |
| P9 | Round-trip count | One round trip is one name's entry and its exit. The 150 minimum counts these on the primary cell only. |
| P10 | Gross-edge prior | Not needed while 3.3 is superseded (no quote pull). Left unset on purpose. |

Order: write the signal notebook against the primary cell and the surface, and log each return-touching run in the ledger before its result is read.

### 10.3 Sizing and hedge rule, declared before it was run **[Kyle: test the whole idea]**

One configuration, no search. It applies to the primary cell (n=3, h=5) only; the surface and ramp runs are repeated on it only if it passes the section 5.3 gates.

- **Vol-scaled sizing (section 7).** Each signal-day cohort is multiplied by `g = min(1, 6% / sigma)`, where `sigma` is the annualized 21-day standard deviation of the same strategy's own unsized net daily return (the section 5.4 book), lagged one day. `g` never exceeds 1, so the book is never levered above gross 1. 6% sits below the unsized book's long-run realized vol (about 8%), so it binds mostly in stress. Window 21 days and target 6% are fixed here, not tuned.
- **SPY hedge (10.1 item 3).** The net beta of the held book is known at the prior close. If the book plus the current hedge has |net beta-dollars| above 10% of the book's gross, the hedge is reset at the next open to cancel the book's net beta (hedge = -book net beta, SPY beta 1); otherwise it is held. SPY costs 2 bps per side on traded notional; its P&L is included, and it carries no borrow or survivorship haircut.
- **Gates.** As in 5.3: max drawdown <= 20% on this configuration; post-hedge net beta within 15% of gross on every day and within 10% on at least 95% of days; Sharpe in 0.3 to 1.0; deflated Sharpe and the one-sided slope as before with the ledger count including this run.

---

## 11. Handoff notes for Claude Code

- First task: the data inventory in 2.4. Scope is read-only on the data directory and `IBKR_NOTES.md`. No signal computation.
- Second task: cost calibration in 3.2 from the existing minute or quote data. No forward returns.
- Do not infer implementation details of the existing codebase from this document. Anything that depends on what is in the `.py` files needs to be read in Claude Code.