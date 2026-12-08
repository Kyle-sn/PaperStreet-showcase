# Research Process

How a strategy idea goes from a hunch to live capital. This file owns the process; each
candidate gets its own `research/killed/research_notes/RESEARCH_WORKFLOW_<name>.md`, copied from
`RESEARCH_WORKFLOW_template.md`.

The process is built around one idea used across the industry: **iterate freely on development
data, keep a holdout you have not looked at, and count what you tried.** Iteration is how
signals get built. What makes the result believable is not refusing to iterate; it is that the
final test uses data the iteration never saw, and that the number of things tried is known.

---

## Stages

| # | Stage | What happens | Exit |
|---|---|---|---|
| 1 | Idea card | Half a page: the mechanism, instruments, data, capital track | Worth a look, or dropped |
| 2 | Data and split | Pull data, check it, fix the development / holdout split | Split written down |
| 3 | Develop | Iterate on development data, every run logged | A configuration worth freezing, or drop |
| 4 | Freeze | Write the final configuration down; check the promotion bar | Promote to holdout, or back to 3, or drop |
| 5 | Holdout | Run the frozen configuration once on the holdout | Paper, or back to 3 with the holdout burned |
| 6 | Paper | Forward test on new data in the paper account | Live small, or back to 3 |
| 7 | Live | Small size first, scale on evidence | Running |

A candidate can stop at any stage. Dropping an idea quickly is a good outcome, not a failure.

When a candidate is dropped or parked, move its tests from `tests/` to `tests/archive/<strategy>/`. The default `pytest` run ignores that directory; run the tests with an explicit path if the idea is revisited. The research scripts stay in place.

---

## 1. Idea card

Before any data work, write down:

- **Mechanism.** Who is on the other side of the trade and why they pay you: a risk premium,
  a forced flow, a structural friction, a behavioral bias. "The backtest went up" is not a
  mechanism. The mechanism is what lets you reject tweaks that have no reason to work.
- **Instruments**, checked against `STRATEGY.md` -> Instrument Universe Constraint and
  `UNIVERSE.md`.
- **Data needed** and whether it exists here (`DATA_MODEL.md`).
- **Capital track** (`RISK.md` -> Capital Tracks).
- **What would make you drop it** in one or two lines (e.g. "if costs eat more than half the
  gross edge"). This is a guide, not a contract.

## 2. Data and split

Split the history **once**, before running anything that touches returns:

- **Development:** everything before the holdout start. Used up by iteration, freely.
- **Holdout:** the most recent part of the history, untouched until stage 5. Default: the
  last **4 years**, or about 30% of the history, whichever is longer. A shorter holdout is
  allowed when the history is short, but it must contain at least one stress episode
  relevant to the strategy, or the stage 5 result says little.
- **Forward data:** everything after today. It is the cleanest holdout there is, and paper
  trading (stage 6) collects it for free.

Write the split dates in the workflow doc. Do not move them later.

A holdout already used by an earlier candidate on the same instruments is weaker evidence for a
related idea (you have seen how that period behaved). Say so in the workflow doc; prefer a fresh
period or forward data in that case.

## 3. Develop

This is where the work happens, and it is meant to be iterative.

- **Anything goes on development data.** Try variants, look at results, change the idea,
  add a filter, drop a filter. Looking at a bad result and trying something else is normal.
- **Log every run** that computes returns in the candidate's trial ledger: one line with
  what changed and the headline numbers. The ledger is not bureaucracy; it is the trial
  count that stage 4 needs, and the record of what did not work.
- **Validate inside development data**, so you are not fooling yourself before the holdout:
  walk-forward (fit or choose on an earlier window, evaluate on the next) or year-by-year
  results. A configuration that only works in one or two years is fragile, whatever its
  full-sample Sharpe. Use purged cross-validation only when forward-return labels overlap
  (`BACKTESTING.md` -> Validation methods).
- **Use the mechanism as the filter.** Prefer changes you can explain. A tweak that helps
  but has no reason to is usually fitting noise.
- **Costs and lookahead are not optional at any stage.** Model costs from the first run;
  the engine's next-open fill and the lookahead rules in `BACKTESTING.md` apply throughout.
- **Soft budget.** About 50 to 100 logged runs per candidate. Past that, either the idea is
  not there or the search is too wide. It is a prompt to step back, not a hard stop.

## 4. Freeze

Write down the one configuration that goes to the holdout: every parameter, the cost model,
sizing, and the date range. Then check it against the promotion bar. Freezing is the point
where iteration stops for this round.

**Promotion bar (development data, net of costs):**

| Check | Bar |
|---|---|
| Net Sharpe | 0.4 or higher (after the usual 30% to 50% holdout drop, less than this leaves little) |
| Deflated Sharpe | 0.90 or higher, with N = runs in the ledger |
| Consistency | Positive in at least 60% of years, and not dependent on one or two years |
| Neighborhood | Nearby parameter values keep at least half the Sharpe (a plateau, not a spike) |
| Costs | Still positive at 2x the cost model |
| Drawdown | Inside the budget for the capital track (`RISK.md`) |
| Benchmark | Beats the simple alternative it competes with (buy-and-hold, the unconditional version of a filtered signal, the timing-only baseline) |

These are defaults. A workflow doc can set different numbers with a reason, before stage 5. A
candidate that misses the bar goes back to stage 3 or is dropped; nothing is lost but time.

## 5. Holdout

Run the frozen configuration on the holdout **once**, with no changes.

**Pass** if net Sharpe is positive and at least about **half** the development Sharpe, the
drawdown is inside budget, and the trades look like the development trades (similar
frequency, holding time, win rate). Expect the holdout to be worse than development; a 30% to
50% drop is normal and is not a failure.

**If it fails**, the idea is not dead, but this holdout is used up:

- Go back to stage 3 if the mechanism still makes sense. The holdout period now counts as
  development data for that candidate.
- The next deciding test must be on data the new version has not seen: a newly-accrued
  period, a different but relevant market, or paper trading.
- Do not run the holdout again with small changes until it passes. That turns the holdout
  into development data while still calling it a test, which is the one thing this process
  is designed to prevent.

## 6. Paper

Run on the IBKR paper account on live data. This is the forward test.

- **Minimum:** 1 month or 30 round trips, whichever is longer, and longer if the strategy's
  edge depends on conditions (e.g. a stress episode) that have not occurred.
- **Compare** paper fills, costs and trade frequency to the backtest. Slippage well above the
  cost model is a reason to stop or rework.
- **Changes are allowed** during paper, logged in the ledger. Each change restarts the
  comparison clock for whatever it affects.
- The pre-live checklist in the candidate's workflow doc (reconciliation, kill switch,
  restart behavior) is completed here.

## 7. Live

Start at a fraction of target size. Scale after live fills and behavior match paper over a
period set in the workflow doc. Account-level limits in `RISK.md` apply throughout.

---

## Trial ledger

Each candidate keeps a ledger (`research/<candidate>/TRIAL_LEDGER.md` or a CSV next to the
code). One row per return-touching run: date, what changed, data window, net Sharpe, max
drawdown, trade count. The row count is N for the deflated Sharpe.

Ideas in the same family that share instruments and mechanism (e.g. two reversal variants on
SPY) share a ledger, because they draw on the same evidence.

## What stays strict

Most rules are now judgment calls. These are not:

- The holdout is run once per frozen configuration and is not reused as a deciding test after
  it fails.
- Costs are modeled in every run; lookahead rules always apply.
- Every return-touching run is logged.
- The instrument universe constraint (`STRATEGY.md`) and capital-track rules (`RISK.md`).
- Nothing goes live without paper trading and an explicit sign-off by Kyle.

## Optional add-ons

- **Regime-conditional candidates:** add the blocks in `RESEARCH_WORKFLOW_regime_template.md`.
- **Tail-control parameters** (stops, caps, vol targets) are chosen against the drawdown
  budget, not Sharpe (`RISK.md` -> Tail-Control Parameter Selection).
