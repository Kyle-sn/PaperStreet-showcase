# Research Workflow: `vix_roll_carry`

| Field | Value |
|---|---|
| Status | **Dropped** 2026-10-14 after failing the holdout (Sharpe 0.15 vs ≥ 0.55). Ledger N = 8 + holdout. |
| Class | Risk premium (insurance), with a structural forced-flow component |
| Instruments | VXM (Mini VIX futures, CFE) to trade; VX for research history; VIX spot index as signal input |
| Capital track | Deployable. **$75k pending** (see D1). Floor $25k. |
| Ledger | `research/killed/vix_roll_carry/TRIAL_LEDGER.md` (new family, N starts at 0) |
| Last updated | 2026-10-14 |

> Follows `RESEARCH_WORKFLOW_template.md` and the 7-stage process in `RESEARCH_PROCESS.md`.

---

## 1. Idea card

### 1.1 Mechanism

The short side of the VIX futures curve is paid an insurance premium.

- **Who pays.** Equity hedgers buy VIX exposure as crash protection. Long-volatility ETPs
  are forced buyers: each day they sell front-month and buy second-month exposure on a
  published schedule, regardless of price. Both demand convexity and pay for it.
- **What it does to price.** In normal conditions, VIX futures trade above expected future spot
  VIX (contango). As expiry approaches, the future converges toward spot. A short position
  collects that convergence.
- **Why it persists.** The short loses badly in equity crashes, which are exactly the states
  where marginal utility is highest. The premium is compensation for bearing that risk. It is a
  risk premium, not a mispricing, so publication should not decay it. Expect it to keep being
  paid, and expect it to keep losing in crashes.
- **Literature.** Simon & Campasano (2014): the VIX futures basis predicts subsequent *futures*
  price changes, not changes in spot VIX. That is the convergence claim stated as a test.
  Their strategy hedged equity beta with index futures. This candidate is single-symbol and
  unhedged (D4), so it carries equity beta and crash convexity that their results did not.

### 1.2 Hypothesis

**H1:** When the held VIX future trades at a premium to spot VIX above a pre-committed
daily-roll threshold, a short position earns a positive net return. That return is explained by
the basis (convergence), not by subsequent declines in spot VIX.

**H0:** Conditional short returns are indistinguishable from the unconditional short, or are
negative net of costs, or the convergence component is absent once spot VIX changes are
controlled for.

### 1.3 Instruments and admissibility

VX/VXM are `UNIVERSE.md` Tier 2 (data caveat, resolved in 1.4 pending the stage-2 probe) and in scope per `STRATEGY.md` (single-instrument vol term-structure). The strategy trades one symbol.

| Instrument | Role | Rationale |
|---|---|---|
| VXM ($100 × VIX, tick 0.01 = $1 per IBKR market rule 32) | Trade | The only VIX future sizable at this capital. |
| VX ($1,000 × VIX) | Research history only | One VX contract at VIX 18 is ~$18k notional; a doubling of the future loses ~$18k, which is 24% of $75k. Unholdable. |
| VIX spot index | Signal input (basis) | Not tradeable. Needed for the basis. |
| VXX, SVXY, UVXY | **Excluded** | `UNIVERSE.md` Tier 3: reissued note, mid-sample leverage changes. |

VXM and VX reference the same index and settle to the same value, so price dynamics transfer.
Costs do **not** transfer: VXM is far less liquid (D6).

### 1.4 Data

**This resolves the `UNIVERSE.md` Tier 2 "data-blocked" caveat for VX/VXM.** Update that doc
when the data probe in stage 2 confirms coverage.

| Source | Coverage | Use |
|---|---|---|
| Cboe CFE historical data (free CSVs, one file per contract month) | VX daily OHLC, settle, volume, open interest, 2004 onward | **Primary research series.** Settlement prices per contract, no continuous-series adjustment needed. |
| Cboe VIX index history (free) | Daily from 1990 | Spot VIX for the basis. |
| Databento `XCBF.PITCH` | VX from 2018-11, VXM from 2020-08; OHLCV-1d, trades, BBO | Source parity and, only if needed, a sampled VXM cost check. Pay-as-you-go; **deferred** (D9). |
| IBKR | Shallow | Live only. |

**Data integrity checks (before any return computation):**

1. **Contract multiplier change on 2007-03-26.** Before that date VX had a $100 multiplier
   and prices were displayed ×10. Start development after it (2.1), or rescale and document.
2. **Monthly contracts only.** Weekly VIX futures exist; exclude them from the curve.
3. **Expiration calendar.** VIX futures expire on a Wednesday tied to the following month's SPX
   option expiry, with holiday exceptions. Reproduce the calendar from the contract files'
   last-trade dates and check it against Cboe's published history.
4. **Asynchronous closes.** The VX daily settlement and the VIX index close are not taken at
   the same instant. Document the exact times. The basis is computed from asynchronous prices,
   which adds noise, and must never use a spot VIX value printed after the decision time.
5. **Final settlement.** Expiring contracts settle to a special opening quotation (SOQ), not
   the prior close. Never hold into final settlement (3.2 handles this).
6. **Source parity.** On the 2018-11 onward overlap, compare Cboe CSV settles to Databento daily
   bars. Any disagreement is a stage-2 blocker.

### 1.5 Capital track and sizing frame

- **Track:** deployable. Sizing assumes **$75k** once the deposit lands and the docs are updated
  (D1). Every sizing result is also reported at $50k.
- **The $25k floor is the binding constraint.** For a short-convexity position, the relevant
  risk is a single overnight gap, not daily volatility. Sizing is set by stress loss (3.4), not
  by a volatility target.

### 1.6 Drop it if

- At any position size whose stress loss stays inside the budget (3.4), net expected return is
  too small to clear the stage-4 bar. This is the "unholdable at any size that pays" kill.
- The conditional signal does not beat the unconditional always-short on risk-adjusted return
  **and** stress loss. If the filter adds nothing, this is just short volatility.
- Realistic VXM costs (spread plus fees on monthly rolls) consume more than half of gross
  carry.
- Margin increases during spikes would have forced liquidation at the worst point in any
  development episode, at the chosen size.

### 1.7 Priors (from literature and structure, not our data)

| Item | Prior |
|---|---|
| Signal decay | None expected from publication (risk premium). Expect the premium to compress in calm, crowded periods and widen after crashes. |
| Capacity | Not a constraint. VXM volume is thin relative to VX but far above a few contracts. |
| Net Sharpe | 0.3–0.6 for an unhedged, tail-sized, conditional short. **Sharpe is a misleading summary here**: returns are strongly negatively skewed, so a respectable Sharpe can coexist with a ruinous left tail. Stress loss is the primary gate. |
| Max drawdown | Set by the sizing rule, not by the signal. Target worst historical episode ≤15% of equity. |
| Return contribution | Small. Tail-safe sizing gives roughly 3 VXM at $75k (3.4). If the held contract rolls down on the order of 1 VIX point per month in contango, gross carry is ~$300/month before spike losses and costs. This sleeve contributes a few percent per year. That is acceptable within the multi-strategy design but should not be mistaken for a core return engine. |
| IS Sharpe > 1.5 | Treat as a bug: most likely lookahead in the basis, settlement-day handling, or a development window that misses the big spikes. |

### 1.8 Contamination statement

- No prior PaperStreet candidate has used VIX futures data.
- `spy_short_reversal` consumed the SPY 2015+ holdout. VIX futures are strongly negatively
  correlated with SPY in stress, so we have seen how 2015+ equity stress played out. The
  mechanism here is different (insurance premium, not price reversal) and the instrument is
  different, so the holdout below is treated as usable, with this caveat stated.
- Everyone, including us, knows when the big VIX spikes happened. Any rule that looks like it
  was designed to avoid February 2018 specifically (e.g. a threshold that happens to sit just
  above the pre-spike basis) is suspect by construction. Prefer coarse, round-number thresholds
  and report the full grid.

---

## 2. Data and split

- **History available:** VX 2004 to latest (Cboe CSVs); usable from 2007-04-02 after the multiplier change.
- **Holdout previously used by a related candidate?** No. No prior candidate has used VIX futures; see 1.8 for the `spy_short_reversal` equity-stress caveat.

### 2.1 Committed split (2026-10-14; do not move)

| Segment | Dates | Notes |
|---|---|---|
| Development | **2007-04-02 to 2020-12-31** | Post-multiplier change. Contains 2008, the 2010 flash crash, 2011-08, 2015-08, 2018-02, 2020-03. |
| Holdout | **2021-01-01 to latest available** | ~5.8 years, ~30% of the post-2007 history. Contains the 2022 bear market, 2024-08-05 and 2025-04 spikes. Satisfies "at least one relevant stress episode". |
| Forward | After stage 5 | Paper trading. |

Holdout data is already in the raw store (it came with the full-history download). Only
structural checks have read it (2.3: counts, dates, zero settles); no returns or signal values
have been computed on it, and none may be until stage 5.

VXM quotes exist only from 2020-08, so any quote-based VXM cost evidence falls mostly in the
holdout. Spread and depth do not reveal returns, so using them is allowed, but say so in the
stage-4 freeze record.

### 2.2 Stage 2 exit

- [x] Cboe per-contract files pulled for all monthly VX contracts, stored raw and immutable
  under `data/raw/cboe/` with a sha256 `MANIFEST.json` (`research/killed/vix_roll_carry/cboe_pull.py`).
- [x] VIX spot history pulled (dated snapshot).
- [x] Integrity checks (1.4) written here (2.3): 1, 2, 3, 4 and 5 pass; 6 (source parity)
  deferred to the pre-paper checklist (D9). Cboe is the exchange's own record, and its two file
  sets agree exactly where they overlap.
- [x] Databento `XCBF.PITCH` probe: coverage and cost confirmed from metadata (2.3). Nothing
  bought yet.
- [x] `UNIVERSE.md` Tier 2 entry updated: source confirmed, caveats listed.
- [x] Split dates committed (D2), 2026-10-14.

### 2.3 Stage 2 results (2026-10-14)

Structural checks only: no returns computed, no prices printed (ledger rows 1-3).

**Raw store.** Cboe publishes VX history in two places. Contracts expiring 2004-05 to 2013-06
are one CSV each in the archive (`CFE_<month code><yy>_VX.csv`, 106 files). Contracts
expiring 2013-01 onward are named by a product-list JSON (174 monthly files; 455 weekly
contracts in the same list are skipped). Same columns in both: trade date, OHLC, settle,
change, volume, EFP, open interest. 2004-05 files end some rows with a trailing comma; harmless.

**Integrity checks (1.4):**

1. **Multiplier change: pass.** The median settle level in the archive drops by a factor of
   9.98 across 2007-03-26, so the archive carries the ×10 display before the change. The
   development start (2007-04-02) is after it; no rescaling is needed.
2. **Monthlies only: pass.** Weeklies are excluded at download (`duration_type == "W"`).
3. **Expiry calendar: pass, with documented exceptions.** Every expired current-format
   contract's last trade date equals its published expiry. Published expiries differ from the
   rule (Wednesday 30 days before the next month's third Friday) on 7 contracts, all moved to a
   Tuesday by a holiday: 2014-03, 2019-03, 2022-03, 2025-03 (Good Friday), 2024-06 (Juneteenth),
   2026-05 and 2027-05. Archive contracts have no published date; their last trade date
   matches the rule except 2008-02 (Tuesday 2008-02-19, Good Friday 2008-03-21) and two 2004
   contracts (pre-development). **Use the published expiry for current-format contracts and the
   last trade date for archive contracts. Never compute expiries from the rule.**
4. **Asynchronous closes: pass.** VX daily settlement is at 3:00 p.m. Chicago (4:00 p.m. ET)
   on a normal day, per CFE rule filings (settlement hierarchy: qualifying VWAP, then the
   average of the best bid and offer, then fallbacks). The VIX index official daily close is
   the last regular-session value, at 4:15 p.m. ET (confirmed by Kyle, 2026-10-14). The basis
   therefore pairs a futures settle with an index value printed 15 minutes later: noise, and a
   one-way timing gap that never matters under 3.3's fill rule, because the signal uses day-t
   values and fills at t+1, after both prints. The "next open" fill variant must mean the t+1
   regular-hours open (8:30 a.m. Chicago), not the 5:00 p.m. extended-session open on day t.
   Still worth confirming the settle time over the whole development window (the rule may have
   been amended in 2014); a few minutes either way does not change the conclusion.
5. **Final settlement: pass by design.** `N_min` (3.2) keeps the held contract away from the
   SOQ; no expiry-day prices are used.
6. **Source parity: deferred** to the pre-paper checklist (D9).

**Other findings:**

- **Current-format files carry zero settles from 2013-01-02 to 2013-05-17** for every contract
  (842 rows with volume and a close). The archive has valid settles for contracts expiring
  through 2013-06, and on the overlap the two sources agree exactly (383 rows: settle,
  volume and open interest identical). Merge with the archive taking precedence. After the
  merge, every trade date from 2007-04-02 has valid settles for the nearest two monthlies; the
  only hole is the 2013-07 contract as third-nearest from 2013-04-18 to 2013-05-17, which the
  held-contract rule never reaches.
- **Other zero settles** (335 archive rows) are far-dated contracts on no-volume days; none in
  the nearest two.
- **Settle outside the day's high/low** on 1.3% (archive) and 4.0% (current) of nearest-two
  rows. Expected: the settle is a bid/offer or VWAP construct, not a trade. Not a defect; it
  does mean the day's high/low cannot bound a fill model around the settle.
- **Date alignment.** The VIX file has rows on 32 US holidays from 2022-05-30 onward, when VX
  does not trade; VX traded on 2015-04-03 and 2018-12-05 with no VIX row. Align on VX trade
  dates and skip decisions on days with no same-day VIX value.
- **Listed monthlies per trade date** from 2007-04-02: minimum 6, median 9.

**Databento `XCBF.PITCH` (metadata, nothing bought).** Dataset range 2018-11-04 to present, all
schemas. Quoted costs: VX statistics (settles) 2018-11-04 to now $5.64; VX daily bars $67.26;
VXM statistics $3.10; VXM definitions $5.43; VXM daily bars $12.80; VXM 1-minute BBO $497.61;
VXM TBBO $542.34. The cost model does not need every minute (D6, D9).

---

## 3. Develop (pre-committed design)

The design below (3.1-3.7) was committed before stage 3. Results and running notes are in 3.8.

### 3.1 Signal

Daily roll on the held contract:

```
roll_t = (F_held,t − VIX_t) / bdays_to_expiry_t     # VIX points per business day
```

- Positive `roll_t` means contango: the future is expected to drift down toward spot.
- Uses only values known at the decision time (see integrity check 4).

### 3.2 Held contract

Hold the nearest monthly contract with at least `N_min` business days to expiry. When the front
contract falls below `N_min`, switch to the next one. This keeps the position away from SOQ
settlement and the end-of-life roll spike.

- Pre-committed grid: `N_min ∈ {5, 10}`. Default 10.

### 3.3 Entry and exit (pre-committed coarse grid)

- **Enter short** when `roll_t ≥ θ_in`, with `θ_in ∈ {0.05, 0.10, 0.15}` VIX points per
  business day. Simon & Campasano used thresholds of this order; verify against the paper
  before freezing, do not tune toward it.
- **Exit to flat** when `roll_t < θ_in / 2`, or when the curve is backwardated (`F_held < VIX`).
- **Long side:** excluded in v1 (D3).
- **Fills:** signal on day t's settle; fill at day t+1's settle plus the cost model. Sweep the
  fill assumption (next open vs next settle) as a robustness axis, not a parameter.
- **Grid size:** 3 θ × 2 `N_min` = 6 configurations, plus 2 benchmarks. Expected ledger N
  after the first pass: ~8–12.

### 3.4 Sizing (tail control, chosen against drawdown, not Sharpe)

Per `RISK.md` → Tail-Control Parameter Selection. Contracts held:

```
N = floor( stress_budget / (shock_pts × $100) )
stress_budget = 15% of equity
shock_pts     = 1.5 × the largest adverse 1-day move of the held contract in the development sample
                (computed on development data only; report the 5-day figure too)
```

Worked example with a **placeholder** shock of 30 VIX-futures points (replace with the
measured development value):

| Equity | Stress budget (15%) | Loss per VXM at 30-pt shock | N | Equity after shock |
|---|---|---|---|---|
| $75,000 | $11,250 | $3,000 | 3 | ~$66k |
| $50,000 | $7,500 | $3,000 | 2 | ~$44k |

Both leave equity far above the $25k floor. Also stress margin: model IBKR margin per VXM
rising several-fold in a spike (the CFE margin archive gives historical exchange margins) and
confirm the position never triggers a forced liquidation at the chosen N.

`N` must be at least 1 at the target equity, or the candidate is unholdable as specified (kill
criterion 1.6).

### 3.5 Benchmarks

| Benchmark | Why |
|---|---|
| Unconditional short (always short the held contract, same sizing) | **Binding.** The filter must earn its place. |
| Flat (cash at risk-free) | Baseline. |
| Report correlation and beta to ES, overall and on down-market / high-VIX days | Single-symbol unhedged: know how much of the return is disguised short equity beta. Feeds the joint-behavior gate in `STRATEGY.md` later. |

### 3.6 Costs

- **Baseline (pessimistic, committed before stage 3):** $10 per side per VXM (0.10 VIX points)
  for spread and slippage, plus $1.25 for IBKR commission ($0.85) and CFE exchange ($0.20) and
  NFA ($0.02) fees with room for clearing pass-through. The 2× stage-4 stress is therefore $20
  per side plus fees. (First written as "2 ticks", assuming a 0.05 tick; IBKR reports VXM's tick
  as 0.01, so $10 is 10 VXM ticks. The committed dollar figure is unchanged.)
- **Report the break-even cost with every result:** the per-side cost per contract, rolls
  included, at which net return is zero. This decides whether measured VXM costs are worth
  buying (D9): far above the baseline, no purchase before paper; below the baseline even at
  zero cost drag, drop; close to it, buy a sampled quote pull then.
- Monthly roll: either two outright legs or one calendar spread order. Model both; use the more
  expensive unless the spread order's fill is verified in paper.
- Cost stress at 2× is a stage-4 requirement. Cost count is dominated by rolls (~12 per year
  while in position), not by signal entries.

### 3.7 Development validation

- Year-by-year results, positive in ≥60% of years.
- **Per-episode reporting** for every spike in development (2008, 2010, 2011, 2015, 2018,
  2020): position on entry, worst mark, exit, loss in dollars at the chosen N.
- Walk-forward over development for the θ choice, to show the chosen θ was not hindsight.

### 3.8 Development results

**First pass (2026-10-14, ledger rows 4-6, N = 8).** Code: `research/killed/vix_roll_carry/curve.py`
(merged curve, development slice only) and `study.py`; full table in `first_pass_results.csv`.
Engine tie-out: always-short gross P&L equals the direct sum of held-contract settle changes to
the dollar, and traded sides equal 1 entry + 2 per roll.

- **Sizing (3.4).** Largest 1-day rise of the held contract: 17.60 pts (`N_min` 5), 15.25 pts
  (`N_min` 10); 5-day: 28.25 and 31.90. Shock = 1.5× the 1-day: 26.4 and 22.9 pts.
  Contracts: 4 at $75k for both; at $50k, 2 (`N_min` 5) and 3 (`N_min` 10). The placeholder
  30-pt shock in 3.4 was close.
- **Results at $75k, settle fills (next-open in brackets):**

  | `N_min` | θ_in | Net Sharpe | Deflated | Ann. return | Max DD | Positive years | Break-even ($/side) |
  |---|---|---|---|---|---|---|---|
  | 5 | uncond | 0.29 (0.25) | 0.34 | 3.3% | −40% | 8/14 | 35 |
  | 5 | 0.05 | 0.66 (0.63) | 0.82 | 3.7% | −8% | 9/14 | 29 |
  | 5 | 0.10 | 0.68 (0.74) | 0.84 | 3.4% | −9% | 10/14 | 31 |
  | 5 | 0.15 | 0.87 (0.74) | 0.95 | 3.4% | −5% | 10/14 | 41 |
  | 10 | uncond | 0.28 (0.26) | 0.32 | 2.9% | −43% | 9/14 | 32 |
  | 10 | 0.05 | 0.65 (0.67) | 0.80 | 3.5% | −11% | 9/14 | 29 |
  | 10 | 0.10 | 0.78 (0.86) | 0.90 | 3.6% | −15% | 10/14 | 37 |
  | 10 | 0.15 | 1.11 (1.14) | 0.99 | 3.4% | −5% | 13/14 | 67 |

  Break-even is the per-side spread-and-slippage cost (beyond the $1.25 fees) at which net
  P&L is zero, against the $10 baseline.
- **The filter earns its place.** Every conditional cell beats the unconditional short on
  Sharpe and on drawdown. The unconditional short loses 25% of equity in late 2008 and 16-18%
  in 2020-03 at this size; the conditional cells stay within about 5% in every episode, even
  with worst-of fills on every trade, because they are flat in backwardation.
- **Costs are not the binding risk (D9).** Break-even is $29-67 per side against the $10
  baseline, so no quote data is needed before paper.
- **Fill timing is robust, execution quality is not.** Next-open and settle fills agree.
  Worst-of on *every* fill (an intraday move of 0.65 VIX points, $65, per side on average)
  turns all but one cell negative. Routine rolls must be worked carefully, and paper fills
  (3.6) are the real test. See the execution findings below.
- **Return is small, as the prior said:** about 3.4% a year on $75k at 4 contracts (~$2.5k a
  year), in the market 20-66% of the time.
- **Caveats.** The best cell (`N_min` 10, θ 0.15) is at the grid corner: do not extend the
  grid to chase it. Its neighbour (θ 0.10) keeps 70% of its Sharpe, which clears the
  half-Sharpe bar. It trades ~3 entries a year, about 44 over development, so its Sharpe
  rests on few trades.

**Walk-forward (2026-10-14, ledger row 7; `robustness.py`).** Expanding window over the 6
conditional cells, selecting by net Sharpe on data to the prior year-end, trading the next
year, 2011-2020. **`N_min` 10, θ 0.15 is selected from the first training window (2007-04 to
2010-12) and every year after**, so the choice is not hindsight. But its training Sharpe falls
every year (1.91 on 2007-2010, 1.16 on the full window), and over 2011-2020 alone:

| 2011-2020, $75k | Net Sharpe | Ann. return | Max DD | Positive years |
|---|---|---|---|---|
| Walk-forward (= `N_min` 10, θ 0.15 throughout) | 0.75 | 2.1% | −4.6% | 9/10 |
| Equal-weight mean of the 6 cells | 0.58 | 2.3% | −6.4% | 7/10 |
| Unconditional short, `N_min` 10 | 0.43 | 4.2% | −32.6% | 7/10 |

The full-development Sharpe of 1.11 leans on 2007-2010; 0.75 is the better estimate of what
the rule did afterwards. It still clears the 0.4 bar and beats the unconditional short, which
earns more per year only by carrying a −33% drawdown.

**Margin stress (2026-10-14, ledger row 8).** VXM margin = 1/10 of CFE VX initial margin:
Cboe's since-inception schedule to 2015-01-13 (transcribed to `vx_margin_history.csv`; source
PDF in `data/raw/cboe/margins/`), then 3× the record ($10,625 per VX, 2008-10-24) because the
2015-2020 schedule is not transcribed. At 4 VXM on $75k the peak requirement is $12,750 and
excess equity never falls below $67k for any conditional cell ($39k for the unconditional
short). At the tightest point (December 2008) the account could carry **17× the 2008 record
margin** (10× for the unconditional short). **Margin is not a constraint at this size**,
including any 2018 or 2020 margin increase short of a 17-fold record, and leaves room for
IBKR house margin above the exchange minimum.

**Equity exposure (2026-10-14, ledger row 9; `equity_exposure.py`).** Daily P&L at 4 VXM on
$75k against SPY close-to-close returns (local IBKR cache, not dividend-adjusted; the SPY close
and the VX settle are simultaneous). Beta is in SPY units of equity.

| Run | Corr / beta, all days | Corr / beta, in position | Mean on SPY's worst 5% days | Alpha net of beta, in position |
|---|---|---|---|---|
| Unconditional, `N_min` 10 | 0.77 / 0.38 | 0.77 / 0.38 | −146 bp | −0.6%/yr (all of the return is beta) |
| `N_min` 10, θ 0.15 | 0.21 / 0.03 | 0.74 / 0.37 | −8 bp | +2.1%/yr (58% of in-position return) |
| `N_min` 10, θ 0.10 | 0.32 / 0.07 | 0.76 / 0.40 | −22 bp | +2.0%/yr (49%) |
| `N_min` 5, θ 0.15 | 0.25 / 0.05 | 0.76 / 0.44 | −14 bp | +1.6%/yr (43%) |

- **In position, this is a levered equity bet:** about 0.4× equity of SPY, correlation 0.75,
  in every cell. That is the "disguised short equity beta" the idea card warned about.
- **The filter is what separates it from beta.** The unconditional short earns nothing beyond
  its beta and loses 1.5% of equity on SPY's worst days. The conditional cells are mostly flat on
  those days and keep roughly half their in-position return as alpha. That alpha is the
  convergence premium H1 claims, though part of it may be the filter timing calm, rising markets
  (it is in the market on the days SPY did well), which a beta split cannot separate.
- **Joint-behavior gate (`STRATEGY.md`):** in position, it shares equity's left tail. Any
  long-equity strategy run alongside must be judged on tail-conditional correlation with this.

**Execution at IBKR (2026-10-14, `ibkr_contract_probe.py`, contract details only).**

- VXM: symbol `VXM`, exchange CFE, multiplier 100, **tick 0.01** (market rule 32, flat), six
  monthly expiries listed. VX is listed under symbol `VIX` (trading class `VX`, tick 0.05,
  multiplier 1000), alongside weekly classes (`VX41` etc.). Trading hours 5:00 p.m. to 4:00 p.m.
  Chicago, liquid hours 8:30 a.m. to 3:15 p.m., so the 3:00 p.m. settle falls in liquid hours.
- **No trade-at-settlement.** IBKR lists no TAS order type for VXM or VX and returns no VXT
  trading class. The backtest's settle fill is therefore an approximation of working the order
  near 3:00 p.m. Chicago, not something an order type guarantees. The next-open variant gives
  similar results, so the edge does not depend on the exact fill time; what it depends on is
  not paying the day's range (the worst-of result).
- **Calendar spreads are non-guaranteed combos** (`NGCOMB`): IBKR may fill the two legs
  separately, so a spread order does not remove leg risk. Whether CFE lists a VXM calendar on
  its own book is not visible from contract details.
- **Live execution plan to carry into paper (not a backtest change):** decide after the VIX
  close (4:15 p.m. ET) on day t; on day t+1, work limit orders at or inside the mid in the hour
  before the 3:00 p.m. Chicago settle, rolls as a combo first and legs only if it does not
  fill; record every fill against that day's settle. Paper's cost check (pre-live checklist) is
  slippage against the settle.

**Stage 3 complete.** Ready for the stage-4 freeze decision.

---

## 4. Freeze: promotion bar (overrides stated before stage 5)

Default bar from `RESEARCH_PROCESS.md`, with these candidate-specific changes:

| Check | Bar |
|---|---|
| Net Sharpe | ≥ 0.4 on development (default) |
| Deflated Sharpe | ≥ 0.90 with N = ledger rows (default) |
| Consistency | Positive in ≥ 60% of years (default); report top two years' share of P&L |
| Max drawdown | Worst development episode at frozen N ≤ 15% of equity (see stress loss) |
| **Stress loss (added, primary)** | Worst development episode at the frozen N ≤ 15% of equity, with fills at worst-of next open / next settle |
| **Margin (added)** | No episode in which modelled margin exceeds available funds at the frozen N |
| **Skew (added, report only)** | Report return skew and the 1%/5% daily tail. Not a pass/fail gate. |
| Benchmark | Beats unconditional short on Sharpe **and** stress loss |
| 2x costs | Positive at 2× cost model |
| Neighborhood | Adjacent θ keeps ≥ half the Sharpe |

**Frozen configuration (2026-10-14, Kyle):**

| Item | Frozen value |
|---|---|
| Instrument | VXM, short only |
| Held contract | Nearest monthly with ≥ 10 trade dates to expiry (`N_min` 10) |
| Signal | roll_t = (F_held,t − VIX_t) / bdays_to_expiry_t, VX settle and VIX official close (4:15 p.m. ET) |
| Entry / exit | Short when roll_t ≥ 0.15; flat when roll_t < 0.075 or F_held,t < VIX_t; no decision on a day with no VIX close |
| Execution | Signal on day t, trade on t+1; settle fills primary, next-open and worst-of reported |
| Sizing | 15% of equity / (1.5 × 15.25 = 22.875 VIX points × $100): **4 VXM at $75k, 3 at $50k**. Shock fixed at the development value, not re-measured |
| Costs | $10 + $1.25 per side per VXM |
| Development | 2007-04-02 to 2020-12-31 |
| Holdout | 2021-01-01 to the latest Cboe settle on the run date; starts flat |
| Code | `research/killed/vix_roll_carry/holdout.py` (frozen constants), `study.py`, `curve.py` |

| Check | Bar | Development result |
|---|---|---|
| Net Sharpe | ≥ 0.4 | 1.11 (0.75 on 2011-2020) |
| Deflated Sharpe (N = 8) | ≥ 0.90 | 0.99 |
| Consistency | ≥ 60% positive years | 13/14; top two years 52% of P&L |
| Neighborhood | adjacent θ keeps ≥ half | θ 0.10 keeps 70% |
| 2x costs | positive | break-even $67/side vs $20 |
| Max drawdown | ≤ 15% | −4.6% (−11.6% with worst-of on every fill) |
| Stress loss, worst-of fills | worst episode ≤ 15% | ≤ 0.8% |
| Margin | never exceeds funds | 17× headroom over the 2008 record |
| Benchmark: unconditional short | beaten on Sharpe and stress loss | 1.11 vs 0.28; −4.6% vs −43% max DD |
| Skew / tail (report only) | | skew −0.37; 1% daily tail −0.59% |

Bars changed from the defaults, with the reason: stress loss, margin and the benchmark pairing
added at stage 1 for a short-convexity position (see above). None loosened.

Development trade profile (`holdout.py --dev-only`): 43 trades, average hold 16.4 trade days,
win rate 72%, 3.1 entries and 2.4 rolls a year, in the market 20% of days.

**Decision: promote to holdout** (Kyle, 2026-10-14), with the known weaknesses on record: the
Sharpe decayed after 2010, the return is small (~2-3%/yr), the sample is ~44 trades, the
position carries ~0.4 SPY beta while open, and live execution is unproven (no TAS at IBKR).

---

## 5. Holdout

One shot on 2021-01-01 to latest, frozen configuration, no changes. Report the 2022, 2024-08
and 2025-04 episodes individually.

**Pass criteria, committed before the run** (`RESEARCH_PROCESS.md` stage 5, made numeric):

1. Net Sharpe (settle fills) positive and **≥ 0.55**, half the development 1.11. (Half of the
   2011-2020 0.75 would be 0.38; the stricter full-development figure is used.)
2. Max drawdown (settle fills) ≤ 15% of equity at 4 VXM on $75k, and the worst listed episode
   with worst-of fills ≤ 15%.
3. Trades look like development: entries per year 1.6-6.3 (0.5×-2× of 3.1), average hold
   8-33 trade days (0.5×-2× of 16.4), win rate ≥ 52% (development 72% less 20 points).

All three must hold. Next-open fills, the $50k sizing and the unconditional short are reported,
not gated.

### 5.1 Holdout result (2026-10-14, ledger row 10): **FAIL**

Run once, frozen, 2021-01-04 to 2026-09-29 (5.7 years). Output saved in
`research/killed/vix_roll_carry/holdout_output.txt`.

| At $75k, 4 VXM | Development | Holdout | Criterion |
|---|---|---|---|
| Net Sharpe, settle fills | 1.11 | **0.15** | ≥ 0.55: **fail** |
| Net Sharpe, next-open fills | 1.14 | −0.19 | reported |
| Net Sharpe, worst-of fills | 0.43 | −0.95 | reported |
| Annual return | 3.4% | 0.5% | |
| Max drawdown, settle fills | −4.6% | −4.5% | ≤ 15%: pass |
| Worst episode, worst-of fills | ≤ 0.8% | −7.4% (2022) | ≤ 15%: pass |
| Entries per year | 3.1 | 4.9 | 1.6-6.3: pass |
| Average hold (trade days) | 16.4 | 13.6 | 8-33: pass |
| Win rate | 72% | 61% | ≥ 52%: pass |
| Break-even cost per side | $68 | $17 | vs $10 baseline |
| Positive years | 13/14 | 4/6 | |
| Skew | −0.37 | −4.06 | |

Episodes at settle fills: 2022 −3.0% of equity (worst drawdown −4.0%); flat through 2024-08 and
2025-04.

**Unconditional short over the same holdout: Sharpe 0.69, 6.2% a year, max drawdown −12%,
6/6 positive years.** The filter that separated this candidate from beta in development lost to
the plain short in the holdout: it avoided the 2024-08 and 2025-04 spikes, but those were short
and the unconditional short absorbed them, while the filter gave up carry in between.

**Data note.** The run ends 2026-09-29, not the 2026-10-13 latest settle: `bdays_to_expiry`
counts only trade dates already in the data, so in the last two weeks no contract shows 10
remaining dates and no contract qualifies to hold. This truncation is not lookahead and does not
affect the verdict: lifting the holdout Sharpe to 0.55 would need about $5.6k more P&L in nine
trade days on 4 VXM, a ~14-point VIX futures move in the position's favour. Fix the calendar
(extend it with the exchange calendar) before any further use of `curve.py`.

**What the failure says.** The trades look like development's (frequency, holding time, win
rate all inside range), so the rule behaved as designed; what changed is what it earned. The
Sharpe has fallen in each period: 1.9 on 2007-2010, 0.75 on 2011-2020, 0.15 on 2021-2026.
Costs went from comfortably covered to fragile ($17 break-even; negative at next-open fills).

**Per `RESEARCH_PROCESS.md`, this holdout is used up.** 2021-2026 now counts as development data
for any revised version, and the next deciding test must be on data the new version has not
seen: newly accrued data or paper trading. At ~3-5 trades a year that takes years to say
anything.

**Decision: drop** (Kyle, 2026-10-14). Reasons: the Sharpe declined in every period
(1.9, 0.75, 0.15), which reads as the premium compressing rather than one bad window; a revised
version could only be judged on forward data at ~4 trades a year, which would take years; and
switching to the unconditional short because it won the holdout would be fitting the holdout
(it lost 43% in development). Reusable: the Cboe raw store and loader (`cboe_pull.py`, `curve.py`
once its calendar is extended), the VX margin history, the study engine, and the IBKR contract
probe.

---

## 6. Paper

- Minimum: **3 months and at least 3 rolls**, longer than the 1-month default because rolls
  dominate cost and fills.
- Compare VXM fills, spread paid, roll execution and margin to the backtest.
- Standard pre-live checklist applies (`RESEARCH_WORKFLOW_template.md` §6): reconciliation against the broker, kill switch and drawdown guard tested, restart behavior verified, sign-off by Kyle. Additions are listed under "Pre-live checklist" below.
- A spike during paper is valuable, not a failure. Do not wait for one; the stress-loss model
  covers that.

---

## 7. Live

- **Initial size:** 1 VXM. **Scale-up condition:** see below.

Start at 1 VXM regardless of the computed N. Scale to N after live fills and roll costs match
paper over at least 3 rolls. Sign-off by Kyle required.

---

## Infrastructure prerequisites (confirm in Claude Code; do not assume)

These come from the docs, not the code. Each needs to be checked against the actual
implementation.

1. **Short positions.** `RISK.md` says current strategies are long-only. This candidate is
   short by construction. Signal gating, `role` tagging and reconciliation need to handle a
   negative position.
2. **CFE contracts in the IBKR layer.** VXM is listed on CFE with its own trading hours and
   expiration calendar. Contract construction, market data subscription and session calendar
   need support.
3. **Live futures roll.** `DATA_MODEL.md` describes research-side rolls. Live roll execution
   (close expiring, open next, or calendar spread) needs to exist.
4. **Kill switch and loss latch let exits through: done.** A `role="reduce"` order validated
   against the broker position and working reduces passes the kill switch, the daily-loss latch,
   a failed latch read and a stale heartbeat (`RISK.md` → Pre-trade RiskGate). Still to verify on
   paper with a forced trip (checklist below). Items 1-3 are deferred until this candidate passes
   stage 4.
5. **Aggregate exposure and margin.** No max-exposure check exists (`RISK.md` Known Gaps).
   Margin monitoring for futures should be in place before live.

### Pre-live checklist (additions to the standard list)

- [ ] Short-position handling verified end-to-end on paper (entry, roll, cover, reconciliation).
- [ ] Kill switch and daily loss latch let `reduce` orders through; tested with a forced trip.
- [ ] Source parity (check 6): Cboe settles vs Databento VX settles on the 2018-11 onward overlap (~$6), or an equivalent second source.
- [ ] Paper VXM fills and spread paid compared with the cost baseline (3.6).
- [ ] VXM roll executed on paper at least 3 times; costs within the 2× cost model.
- [ ] Margin alerting tested.
- [ ] `RiskConfig` limits re-derived for $75k (D1).

---

## Open decisions

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Capital base.** Docs say $50k; you're adding $25k this month. | Update `RISK.md` Capital Tracks, `BacktestConfig.starting_cash` and `RiskConfig` (daily loss limit, notional cap) to $75k **once the deposit settles**, as an explicit doc change. The floor stays $25k, so the cushion doubles from $25k to $50k. That matters most for exactly this kind of strategy. Until then, report every sizing result at both. |
| D2 | Split dates | **Resolved 2026-10-14:** committed as in 2.1. |
| D3 | Long side in backwardation | Exclude in v1. The insurance-premium mechanism is about the short; the long side is a different bet (momentum in a crisis) and needs its own hypothesis. |
| D4 | Hedging equity beta | Not possible single-symbol. Accept unhedged and report beta. Revisit only if the joint-behavior gate shows this shares its left tail with other strategies. |
| D5 | Shock size for sizing | 1.5 × worst development 1-day move, as in 3.4. Commit the 1.5 before measuring. |
| D6 | VXM cost model | **Resolved:** pessimistic baseline of $10 per side plus $1.25 fees, with break-even cost reported (3.6). Never substitute VX costs. Measured VXM costs come from paper fills, or from a sampled Databento pull only if break-even is close to the baseline. |
| D7 | Fill model for exits in a spike | Worst-of next open and next settle, per `RISK.md`. |
| D8 | Data storage | **Resolved:** raw Cboe files under `data/raw/cboe/` (git-ignored, sha256 `MANIFEST.json`); derived parquet only. |
| D9 | Databento purchase | **Deferred 2026-10-14.** Nothing is bought before the strategy shows a feasible edge. Parity (~$6) moves to the pre-paper checklist; VXM definitions come from IBKR contract details for free; a sampled VXM quote pull (well under the $498 full history) only if the stage-3 break-even cost is close to the 3.6 baseline. |

---

## Most likely ways this backtest will lie

1. **The tail is under-sampled.** About six real spikes in development. A smooth equity curve
   between them says nothing about the next one. Stress loss, not Sharpe, decides.
2. **Fill at the trigger in a gap.** On 2018-02-05 the move happened after the cash close.
   Any exit modelled at the close it was signalled on is fiction. Use worst-of fills.
3. **Basis lookahead.** Using a spot VIX value printed after the futures settle inflates the
   signal. Check timestamps.
4. **Settlement-day prices.** Holding into SOQ settlement or using expiry-day prices creates
   fake convergence returns. `N_min` exists to prevent this.
5. **VX costs applied to VXM.** VXM spreads are wider per unit. Using VX costs flatters the
   result.
6. **Hindsight thresholds.** A θ that sits just above the pre-February-2018 basis is fitting the
   known history. Coarse grid, report everything.
7. **Ignoring margin.** A strategy that survives on paper but would have been margin-called at
   the worst point did not survive.

---

## Change log

| Date | Change |
|---|---|
| 2026-10-14 | Idea card drafted. Data source for VX/VXM identified (Cboe CSV + Databento `XCBF.PITCH`). |
| 2026-10-14 | Stage 2: Cboe raw store pulled, structural checks run (2.3), Databento costs quoted. Ledger N = 0. |
| 2026-10-14 | **Dropped** (Kyle). |
| 2026-10-14 | Holdout run once: **fail** (Sharpe 0.15 vs ≥ 0.55; drawdown and trade profile pass). Unconditional short beat the filter (0.69). Holdout used up. |
| 2026-10-14 | Frozen (section 4); holdout pass criteria committed before the run. |
| 2026-10-14 | IBKR contract probe: VXM tick 0.01, no TAS, spreads non-guaranteed; cost baseline restated in dollars (unchanged). Stage 3 complete. |
| 2026-10-14 | Stage 3 equity exposure (3.8): ~0.4 SPY beta in position; filter keeps about half the return as alpha. Check 4 closed (VIX close 4:15 p.m. ET). |
| 2026-10-14 | Stage 3 walk-forward and margin stress (3.8): selection not hindsight, 2011-2020 Sharpe 0.75; margin not binding. |
| 2026-10-14 | Stage 3 first pass: 8 trials on development (3.8). Conditional short beats the unconditional short in every cell; costs not binding. |
| 2026-10-14 | Split committed (D2). Databento purchase deferred; pessimistic cost baseline and break-even reporting committed (3.6, D6, D9). Stage 2 complete. |