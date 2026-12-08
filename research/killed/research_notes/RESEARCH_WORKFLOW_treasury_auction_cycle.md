# Research Workflow: `treasury_auction_cycle`

| Field | Value |
|---|---|
| Status | **Dropped at stage 3 (2026-10-15).** Nothing cleared the promotion bar on development data, and the one declared refinement round met its stop rule. Holdout never opened (2021-07-01 onward is untouched). |
| Class | Structural (dealer inventory / limited risk-bearing capacity) |
| Instruments | ZN (10-year Treasury note futures, CBOT) |
| Capital track | Deployable. $75k (confirmed 2026-10-15). Floor $25k. |
| Ledger | `research/killed/treasury_auction_cycle/TRIAL_LEDGER.md` (new family, N starts at 0) |
| Last updated | 2026-10-15 |

> Follows `RESEARCH_WORKFLOW_template.md` and the 7-stage process in `RESEARCH_PROCESS.md`.

---

## 1. Idea card

### 1.1 Mechanism

- **Who is forced.** The Treasury issues notes and bonds on a calendar announced in advance,
  in sizes set by its financing needs, not by market conditions. Primary dealers are required
  to bid at every auction.
- **What it does to price.** Dealers and other intermediaries have limited balance sheet. To
  absorb a known supply wave, they demand a concession: yields rise (futures fall) in the days
  before the auction. After the auction, the supply distributes to end investors over several
  days and yields drift back down.
- **Why it persists.** It is compensation for warehousing inventory risk. It should scale with
  issuance size and with dealer balance-sheet constraints, not disappear because it's known.
  Anyone front-running it is providing the same balance sheet and earns the same premium.
- **Literature.** Lou, Yan & Zhang (2013), on anticipated and repeated supply shocks in
  Treasuries. They report a pre-auction rise and post-auction reversal in yields of a few basis
  points around each auction.

### 1.2 Hypothesis

**H1:** ZN futures underperform over a pre-committed window ending at the auction, and
outperform over a pre-committed window after it, net of costs. The effect is stronger when
issuance size is larger relative to recent issuance.

**H0:** Returns in the auction windows are indistinguishable from a random-date placebo with
the same number and length of windows.

### 1.3 Instruments and admissibility

ZN is `UNIVERSE.md` Tier 1 (CBOT, GLBX.MDP3 from 2010-06). The strategy trades one symbol.

| Instrument | Role | Rationale |
|---|---|---|
| ZN | Trade | DV01 ~$65/bp. Full size is appropriate at this capital (`UNIVERSE.md`: size rates on DV01). |
| ZF | Possible second instance (D3) | Closer tenor match to 2/5/7y supply. Would run as a separate single-symbol strategy. |
| IEF (7-10y Treasury ETF) | Possible auxiliary development series (D4) | History from 2002, reaching pre-QE dealer conditions that GLBX data (from 2010-06) cannot. |
| CME Micro Treasury Yield (10Y etc.) | **Not used** | Yield-settled, inverted sign, no CTD. `UNIVERSE.md` Tier 2 warns a price-based signal ported to these is wrong in ways that won't look wrong. |

### 1.4 Data

| Source | Coverage | Use |
|---|---|---|
| Databento `GLBX.MDP3` | ZN daily from 2010-06 | Primary price series. Already in the futures pipeline (`DATA_MODEL.md`). Ratio-adjusted series for signals, actual contracts with explicit rolls for PnL. |
| TreasuryDirect / Fiscal Data auction records | Historical auctions: security term, auction date, announcement date, offering size, reopening flag | Event calendar. **Verify field availability and history depth at stage 2.** |
| Treasury tentative auction schedules (quarterly refunding) | When auction dates became public | Point-in-time check: an entry k days before an auction must use an auction that was already scheduled. |

**Point-in-time requirement.** Coupon auction dates are scheduled well in advance and rarely
move, but debt-ceiling episodes (2011, 2013, 2023) did disrupt the calendar. Every event must
carry the date it became known, and the backtest may only trade events known at entry.

### 1.5 Which auctions

Coupon auctions cluster into two weeks a month:

- **Mid-month / refunding week:** 3y, 10y, 30y. The 20y is excluded (D10).
- **Last week of month:** 2y, 5y, 7y.

Nominal Treasury notes and bonds only: TIPS and the 2-year FRN, which Fiscal Data files under the
same types, are different instruments on their own calendars and are excluded (D10). A cluster is
a run of auctions in one family with no gap over 4 calendar days, not a calendar month.

That's about 2 clusters a month, ~24 events a year, ~380 over 16 years. Enough for inference if
each cluster counts as one event. Default: trade ZN around **both clusters**, sized on
duration-weighted supply (D2).

### 1.6 Drop it if

- The effect is absent or reversed in the 2013+ sub-period (post-publication and post-taper).
- It does not beat the random-date placebo (2.3).
- Costs consume more than half the gross.
- The post-auction leg is fully explained by month-end index extension (H-10) or scheduled
  macro releases (1.8). In that case the mechanism being tested is not this one.

### 1.7 Priors (from literature and structure, not our data)

| Item | Prior |
|---|---|
| Signal decay | Low (structural). Expect regime dependence: weaker when the Fed is a large buyer (QE: 2010–2014, 2020–2022), stronger when issuance is heavy and the Fed is shrinking its balance sheet (2022+). |
| Capacity | Not a constraint. |
| Edge vs cost | If the concession is ~2–4 bp, that's ~$130–260 per ZN per event gross, against a round trip of roughly one tick ($15.625) plus fees. Workable on paper. |
| Net Sharpe | 0.3–0.6. The gross effect in the literature implies more; expect decay toward this range after costs and confound controls. |
| Max drawdown | Small per trade (1–3 ZN, a few days' exposure), but rate shocks during an auction window (CPI surprise, FOMC) can dominate any single event. |
| IS Sharpe > 1.5 | Treat as a bug or a confound, most likely macro-release timing (1.8) or the 2022 bond bear market making any short look good. |

### 1.8 Known confounds (must be controlled, not discovered later)

1. **Scheduled macro releases.** CPI, payrolls and FOMC often fall in or near auction weeks.
   Tag every event window with releases inside it, and report results with and without them.
2. **Month-end index duration extension (H-10).** The 2y/5y/7y auctions sit in the last week of
   the month, right before bond indices extend duration at month-end. A post-auction rally in
   that cluster may be index buying, not auction distribution. Report the two clusters
   separately; the mid-month cluster is the cleaner test of the auction mechanism.
3. **Trend in rates.** 2022–2023 was a severe bond bear market. A short-biased rule looks good in
   that period for reasons unrelated to auctions. The placebo test handles this; the
   unconditional short over the same exposure time is the second check.
4. **Futures roll.** ZN rolls quarterly before first notice (`DATA_MODEL.md`). A roll inside an
   event window adds cost and a CTD switch. Handle explicitly.

### 1.9 Contamination statement

No prior PaperStreet candidate has used ZN or any Treasury instrument. The diversified-trend
work (`RESEARCH_WORKFLOW_diversified_trend.md`) included ZN in its universe at multi-week
horizons; it did not examine auction windows. State this in the stage-2 sign-off.

---

## 2. Data and split

- **History available:** ZN 2010-06 to latest (Databento GLBX.MDP3).
- **Holdout previously used by a related candidate?** No holdout opened. `diversified_trend` used ZN on 2011-2022 development data at multi-week horizons and left 2023+ quarantined and unopened. Development data has been seen; the proposed holdout has not.

### 2.1 Split (committed 2026-10-15, before any return was computed; not to be moved)

| Segment | Dates | Notes |
|---|---|---|
| Development | **2010-06-07 to 2021-06-30** | Mostly QE era. Includes 2013 taper tantrum and 2020 dash for cash. |
| Holdout | **2021-07-01 to latest** | ~5.3 years, ~32% of history. Contains the 2022 rate shock, 2023 heavy-issuance refunding, 2023 debt ceiling. |
| Forward | After stage 5 | Paper. |

The development and holdout periods differ in regime (QE vs QT and heavy issuance). That is a
feature: it tests whether the mechanism holds across dealer-capacity regimes. It also means the
holdout may look *better* than development; that would not by itself be evidence of overfitting.

### 2.2 Stage 2 exit

- [x] ZN daily series confirmed in the Databento store, 2010-06 onward. `data/raw/databento/zn/` (35 files, sha256 in `MANIFEST.json`, checked by `research/killed/treasury_auction_cycle/zn_check.py`). Handle at load time: (a) daily bars are UTC days, not CME trade dates, so P&L uses statistics settlements (stat_type 3, keyed by `ts_ref`) and the bars serve only for volume; (b) `ZN.FUT` also returns user-defined spreads, so filter to `^ZN[HMUZ]\d$`; (c) one-digit years repeat every decade, so a contract is (symbol, expiry), never the symbol; (d) definitions contain one-day-apart expiry revisions, dedupe on expiry month; (e) 316 (symbol, day) pairs carry only `0.0` settle placeholders, confirm they are non-front before use; (f) Databento marks 32 days degraded (free `get_dataset_condition`); 21 land on front-contract trading days, and on all 21 the front settle is within 0.16% of the bar close, so the settlement series is used as is. 20 of 393 auction windows touch one; they are tagged (D8). `front_check.py` confirms every front-contract trading day 2010-06-07 to 2026-10-14 has a positive settle, and the 0.0 placeholders are all on non-front contracts.
- [x] Auction calendar built: term, auction date, announcement date, size, reopening flag. Treasury Fiscal Data `auctions_query` in `data/raw/treasury/` (`research/killed/treasury_auction_cycle/auctions_pull.py`). After D10 the nominal set is 1,355 auctions 2009-01 to 2026-10 (213 to 214 each of 2, 3, 5, 7, 10 and 30-year since 2009), exactly one of each tenor in every month since 2010-06 bar one 2-year month, all announced 2 to 8 days ahead. The first calendar I built here mislabelled reopenings (by the tenor the reopened security was first issued at), and included TIPS and FRNs; the figures it produced (393 anchors, entry-lag shares) were wrong and are replaced below. Tenor is now the auction's own (remaining maturity rounded to the nearest standard tenor, `nominal_tenor`, with tests).
- [x] Macro release calendar (CPI, payrolls, FOMC) built for confound tagging (`research/killed/treasury_auction_cycle/macro_calendar.py`). FOMC from the Fed's pages (`data/raw/fomc/`): 8 scheduled meetings per year 2009-2027, unscheduled calls and notation votes flagged `scheduled=False` and not usable for entry-time exclusion. CPI and payrolls from FRED release dates (`data/raw/macro/`; BLS refuses scripted requests): one headline release per month via explicit rules (see `headline`), none in 2025-11 (CPI) and 2025-10 (payrolls). FRED records the date a release actually came out, so shutdown-delayed releases (2013, 2025) sit at their delayed date and the original schedule is not recoverable; tag them as moved events (D6).
- [x] Point-in-time check (`pit_check.py`, corrected calendar): 394 cluster anchors 2010-06 to 2026-10; the per-auction announcement comes 1 to 4 ZN trading days before the first auction of the cluster (median 3). Development, 267 anchors: k = 2 is public for 98.9% (3 not, all holiday-week end clusters announced one trading day ahead: 2015-12-28, 2016-03-28, 2020-12-28), k = 3 for 69%, k = 5 for none. The primary k = 2 run trades only anchors public at entry and reports the skipped ones (D7). The quarterly tentative schedules might have published dates earlier, but no historical series of them is retrievable (Treasury pages show current data only). Limit: Fiscal Data records only the final auction date, so an auction whose date moved after its announcement cannot be detected here; with entry at most 2 trading days ahead this is rare, but D6 stays an open caveat.
- [x] Split committed (2.1), 2026-10-15.

### 2.3 Placebo design (pre-committed)

1,000 draws of the same number of windows, same lengths, on random non-auction dates within the
same period, same sizing. The strategy's net return must exceed the 95th percentile of the
placebo distribution.

---

## 3. Develop (pre-committed design)

- **Pre-auction leg:** short ZN at close `k` ZN trading days before the anchor auction, cover at
  the auction-day close. **Primary `k = 2`**, the longest lag whose date was public for every
  anchor (2 to 5 trading days from announcement; D7). `k ∈ {3, 5}` are labelled sensitivities:
  reported, counted in the ledger, not eligible for promotion.
- **Post-auction leg:** long ZN from the auction-day close for `j` business days.
  `j ∈ {0, 2, 4}` (0 means no post-auction leg).
- **Cluster handling:** one event per cluster, anchored on the cluster's first auction for entry
  and its last auction for the switch to the post leg.
- **Sizing:** fixed DV01 per event, computed point-in-time (not hardcoded). Default 1 ZN-
  equivalent DV01. Stress-test against the largest one-day ZN move in development.
- **Costs:** half-spread plus IBKR commission plus CME fees per side, from the current fee
  schedule. 2× stress at stage 4.
- **Grid:** primary `k = 2` × `j ∈ {0, 2, 4}` = 3 configurations, plus the `k ∈ {3, 5}` sensitivities × 3 `j` = 6 more (9 logged), plus placebo and unconditional benchmarks.
- **Validation:** year-by-year, mid-month vs end-of-month cluster separately, with and without
  macro-release events.

### 3.1 First pass (ledger row 13, 2026-10-15)

Development 2010-06-07 to 2021-06-30, 1 ZN on $75k, $10.06 per side, settle fills, 9 configurations.
**Fails the stage 4 bar everywhere:** net Sharpe between -0.40 and +0.07, deflated Sharpe at most 0.28.

| | primary k = 2 (262 events) | j = 0 | j = 2 | j = 4 |
|---|---|---|---|---|
| Both clusters | net Sharpe | -0.35 | +0.02 | -0.22 |
| Mid cluster | net Sharpe | +0.03 | +0.17 | -0.07 |
| End cluster | net Sharpe | -0.57 | -0.15 | -0.25 |

- **The effect is small and sits in the mid-month cluster only.** The best cell (mid, k = 2, j = 2) earns
  5.5 ticks gross per event ($86), costs run about 4 sides x $10, Sharpe 0.17, +0.73%/yr, 7/12 positive years,
  0.02 at 2x cost. 2014 loses in every configuration (the 2014 bond rally).
- **The end cluster loses everywhere**, consistent with month-end index duration extension (1.8 item 2,
  H-10) rather than an auction concession: ZN earned about +$55/day in days 22-31 of the month against about
  $0 elsewhere, which is exactly when the end-cluster short is on.
- **The placebo is not a clean control here.** Placebo windows must avoid auction days, so they fall mostly in
  that late-month rally and centre well below zero. Beating its 95th percentile is therefore easy for any
  short elsewhere in the month and says little (verified correct against a brute-force calculation). A
  month-phase-matched placebo would be the right control if the idea continues.
- **Macro tagging:** events with no scheduled release inside the window are no better than events with one, so
  macro releases are not what drives the loss.
- **Drop-it guide (1.6):** costs are about half the gross in the best cell, and the end-cluster result does not
  look like the auction mechanism. Not met in full (the mid cluster is positive), but nothing here clears the bar.

### 3.2 Refinement round (ledger row 15) and drop

One mechanism-driven round on the mid cluster, declared in the ledger before it ran, with a stop rule
(best refined cell net Sharpe >= 0.30 and positive at 2x cost, else drop): V1 size above trend (announced par
amount vs the previous 12 clusters, point in time) and V2 refunding months. **Result: both filters point the
wrong way.** Filtered-in events earn less than the rest (j = 2: -$28 vs +$84 per event for V1, -$28 vs +$83
for V2); the best refined cell has net Sharpe -0.01 and -0.06 at 2x cost. The groups that look better are
the ones the mechanism says should be weaker, so they are not pursued. **Decision: dropped.** Total trials
counted: 33 (rows 13 to 15).

What the study does say: in 2010 to 2021 a ZN short into coupon auctions earned no premium net of costs; the
mid-month cluster is about flat (best cell Sharpe 0.17, 0.02 at 2x cost) and the end-of-month cluster loses
because ZN rallies about $55 a day in the last third of the month (H-10), which is when that short is on.
This is dev-period evidence in a QE-dominated sample; the 2022-onward regime (heavy issuance, QT) was not
examined and remains untested.

## 4. Freeze

Default bar from `RESEARCH_PROCESS.md` (net Sharpe 0.4, deflated Sharpe 0.90, 60% positive years, neighborhood keeps half the Sharpe, positive at 2x costs, max drawdown within budget, benchmark beaten). Changes: the frozen configuration must use `k = 2` (D7); also beats the placebo (2.3), and the effect is present in the mid-month cluster on its own. The benchmark is the unconditional short over the same exposure time (1.8 item 3).

**Frozen configuration:** recorded here at freeze (`k`, `j`, cluster rule, DV01 sizing, costs, date range). **Decision:** pending.

## 5–7. Holdout, paper, live

As in `RESEARCH_PROCESS.md` and the template. Paper minimum: 3 months (~6 events), plus the standard pre-live checklist (broker reconciliation, kill switch and drawdown guard tested, restart behavior verified, sign-off by Kyle). Live initial size: 1 ZN; scale-up condition to be set at paper sign-off.

---

## Infrastructure prerequisites (confirm in Claude Code)

1. **Short positions.** Same requirement as `vix_roll_carry`; build once, use for both.
2. **Event calendar input.** The strategy needs a point-in-time auction calendar at runtime, not
   just in research. Decide where it lives and how it's refreshed.
3. **ZN live roll.** Same live-roll requirement as the VIX candidate.

---

## Open decisions

| # | Decision | Recommendation |
|---|---|---|
| D1 | Capital base | **$75k, confirmed 2026-10-15.** Fees $2.25 per side (commission plus exchange, clearing and regulatory), also confirmed; half-spread is half a tick. |
| D2 | Which auctions trigger | Both clusters, reported separately. Mid-month cluster is the primary test. |
| D3 | ZF as second instance | Defer until ZN passes stage 4. |
| D4 | IEF as auxiliary development series (2002–2010) | Recommended. It adds pre-QE data but it's a different instrument (cash ETF, close-to-close). Treat it as supporting evidence, not part of the headline. |
| D5 | Long-only post-auction variant | If the short leg fails on costs but the post leg survives, a long-only version avoids the short-position dependency. Decide before stage 3; do not pivot to it after seeing results. |
| D7 | Entry lag vs what was public | **Decided 2026-10-15 (option c), amended same day:** primary `k = 2`, trading only anchors whose date was public at entry (about 98.9% of development anchors); `k = 3` and `5` as labelled sensitivities that trade every anchor and are not eligible for promotion. Made before any return was computed. Reason: announcement dates cover `k <= 2` for almost every anchor. The first version of this decision cited "every anchor" from a calendar that was later corrected (D10). |
| D8 | Degraded-data days | Keep the 18 of 394 auction windows that touch a Databento-degraded front day in the main results (the settles agree with bar closes), tag them, and report results with and without them, as for macro releases. Decided before any return was computed. |
| D9 | Auction day with no ZN settlement | Databento has no settlement for 2020-02-27 (3.5M contracts traded; the day the end-of-February 2020 cluster's last auction fell on) and none for 2020-06-30 (no auction). An anchor whose first or last auction is not a ZN trading day is dropped and reported, never shifted to a neighbouring day (`study.build_events`, tested). This removes one event, the end cluster at the COVID onset, so the development sample under-represents that episode. |
| D10 | Calendar definition | Nominal notes and bonds only (TIPS and the 2-year FRN excluded); tenor is the auction's own, not the reopened security's origin; mid family is 3y/10y/30y with the 20y excluded (it auctions about a week after the refunding week and exists only from 2020-05); clusters are contiguous runs, gap over 4 calendar days starts a new one. Decided before any return was computed, after the structure checks showed windows of up to 17 days and 117 overlaps under calendar-month grouping. |
| D6 | Holiday and debt-ceiling disrupted events | Exclude events whose date moved after the entry date. Pre-commit this. |

---

## Most likely ways this backtest will lie

1. **Macro releases doing the work.** A CPI print inside the window will dominate a 3 bp effect.
2. **The 2022 bear market.** Any short-tilted rule looks good. The placebo exists for this.
3. **Month-end index buying** mislabelled as post-auction recovery.
4. **Using the auction result date instead of the date the auction became known.** Lookahead on
   the event itself.
5. **Roll inside the window** booked at a favorable price, or ignored.

---

## Change log

| Date | Change |
|---|---|
| 2026-10-14 | Idea card drafted. Queued behind `vix_roll_carry`. |
| 2026-10-15 | Stage 2 started: auction calendar pulled and checked; ZN cost probed ($0.40 for bars, settles and definitions). |
| 2026-10-15 | Point-in-time check found announcements only 2 to 5 trading days ahead; D7 decided: primary k = 2, k = 3 and 5 as non-promotable sensitivities. |
| 2026-10-15 | ZN raw store pulled (about $0.39) and structure-checked. Remaining stage 2 items: macro release calendar, point-in-time check against refunding schedules, split commit. |
| 2026-10-15 | Refinement round (row 15) met its stop rule; candidate dropped at stage 3, holdout unopened (3.2). |
| 2026-10-15 | First pass on development data (ledger row 13): nothing approaches the promotion bar; see 3.1. |
| 2026-10-15 | Calendar corrected before any return was computed: TIPS and FRNs excluded, tenor taken from the auction's own maturity, 20y out of the mid family, clusters by contiguity (D10); anchors 393 to 394, windows 2 to 5 days. D7 amended (primary trades anchors public at entry), D8 count updated, D9 added (no ZN settle on 2020-02-27). Study engine `study.py` built with tests. |
