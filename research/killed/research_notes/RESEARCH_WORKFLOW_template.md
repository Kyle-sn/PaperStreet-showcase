# RESEARCH_WORKFLOW: `<name>`

Copy this file to `RESEARCH_WORKFLOW_<name>.md` and fill it in as you go. The process it follows
is `docs/RESEARCH_PROCESS.md`. Keep it short: the ledger holds the run-by-run detail, and this
doc holds the decisions.

| | |
|---|---|
| **Status** | `<Idea / Developing / Frozen / Holdout / Paper / Live / Dropped>` |
| **Instruments** | `<enumerated list>` |
| **Capital track** | `<$100k default / large-capital: $X and why>` |
| **Ledger** | `research/<name>/TRIAL_LEDGER.md` |

---

## 1. Idea card

- **Mechanism:** `<who is on the other side and why they pay>`
- **Instruments and admissibility:** `<checked against STRATEGY.md and UNIVERSE.md>`
- **Data:** `<what is needed, what exists>`
- **Drop it if:** `<one or two lines>`

## 2. Data and split

- **History available:** `<start> to <end>`
- **Development:** `<start> to <holdout start - 1>`
- **Holdout:** `<holdout start> to <end>` (`<years>`; stress episodes it contains: `<list>`)
- **Holdout previously used by a related candidate?** `<no / yes: which, and how that weakens it>`

## 3. Develop

Running notes. What was tried, what was learned, what changed and why. Link ledger rows rather
than copying numbers.

- `<note>`

## 4. Freeze

**Frozen configuration:** `<every parameter, cost model, sizing, hedge, date range>`

| Check | Bar | Development result |
|---|---|---|
| Net Sharpe | 0.4 | |
| Deflated Sharpe (N = `<ledger rows>`) | 0.90 | |
| Consistency (share of positive years; top two years' share of P&L) | 60% | |
| Neighborhood (nearby values keep half the Sharpe) | yes | |
| 2x costs | positive | |
| Max drawdown | `<budget>` | |
| Benchmark: `<name>` | beaten | |

Bars changed from the defaults, with the reason: `<none / list>`

**Decision:** `<promote / back to develop / drop>`

## 5. Holdout

| | Development | Holdout |
|---|---|---|
| Net Sharpe | | |
| Max drawdown | | |
| Trades per year / avg hold | | |

**Decision:** `<paper / back to develop (holdout burned) / drop>`

## 6. Paper

- **Start:** `<date>`; minimum `<1 month or 30 round trips>`
- **Fills and slippage vs cost model:** `<...>`
- **Pre-live checklist:** reconciliation against the broker, kill switch and drawdown guard
  tested, restart behavior verified, sign-off by Kyle.

## 7. Live

- **Initial size:** `<fraction of target>`; **scale-up condition:** `<...>`
