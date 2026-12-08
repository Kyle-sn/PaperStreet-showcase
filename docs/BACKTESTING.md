# Backtesting

Design notes and conventions for PaperStreet's backtesting harness.

---

## Purpose

The `backtesting/` module provides a way to evaluate strategy logic against historical bar data
without connecting to TWS or submitting real orders. A strategy that passes backtest validation
is a prerequisite for running it in paper trading.

Backtesting in PaperStreet is intentionally simple — no order book simulation, no intraday
tick replay, no multi-asset portfolio optimization. The goal is fast iteration on signal quality
and basic parameter validation at mid-frequency bar resolution.

---

## Frequency and Data

Strategies target **minutes-to-days** hold times, so the primary testing resolution is:

- **1-minute bars** for intraday strategies
- **Daily bars** for multi-day / swing strategies

Bar data comes from the local `bars` database table (see `DATA_MODEL.md`). If data is not
available locally, it can be fetched from IBKR via `reqHistoricalData` and stored before
running a backtest. `backtesting/data.py::load_bars` is agnostic to which `formatDate` fetched
a symbol's cached intraday bars — it reads whatever `market_data.get_bars` returns, which is
normalized to ISO on write.

IBKR historical data availability (approximate):
- 1-min bars: up to 30 days back
- 5-min bars: up to 6 months back
- Daily bars: up to 20 years back (for most liquid instruments)

For deeper history, alternative sources (Yahoo Finance via `yfinance`, Polygon.io, etc.) can
supplement IBKR data. Store everything in the same `bars` table schema for uniformity.

---

## Architecture

The backtesting harness is a lightweight event loop that replays bars in chronological order
and calls the same strategy interface used in live trading. A strategy should not know whether
it is running live or in a backtest.

It is deliberately an **event loop**, not a vectorized engine. Every PaperStreet strategy is
inventory-aware (see `STRATEGY.md` → Position Awareness): signals are gated on the position
realized by prior fills, so the strategy is path-dependent. A bar-by-bar loop that feeds
`portfolio.position` back into `on_bar` is the natural fit. Vectorized backtesters are not used —
see `ROADMAP.md` → Decided Against for the full rationale. When research needs parameter sweeps,
loop this engine rather than reaching for one of those libraries.

A run is fully described by a single `BacktestConfig` (`backtesting/config.py`) — strategy
name + params, symbol, data window, and cost/fill model. `run_backtest(config)`
(`backtesting/runner.py`) is the one-call entry point; it builds the strategy by name from the
same registry the live loop uses, so swapping anything is a config change, not an engine edit.

```
  BacktestConfig  (strategy name + params, symbol, window, costs, fill model)
        │
        ▼
  BarDataSource (backtesting/data.py)        cache-first: market_data_bars → IBKR on miss
        │  DataFrame: datetime + OHLCV
        ▼
  BacktestEngine (backtesting/engine.py)
        │  per bar: fill prior signal → strategy.on_bar(bar, portfolio.position) → queue
        ▼
  SimBroker (backtesting/broker.py)          fills + commission + slippage → Fill
        │
        ▼
  Portfolio (backtesting/portfolio.py)       long/short cash + position + realized PnL
        │
        ▼
  compute_metrics → BacktestResult           equity curve + trades + metrics; .summary()
```

Module map:

| File | Responsibility |
|---|---|
| `config.py` | `BacktestConfig` — the declarative run spec |
| `data.py` | `load_bars()` — cache-first loader (`db` / `ibkr` / `auto`) |
| `broker.py` | `SimBroker` — fill model, commission, slippage; emits `Fill` |
| `portfolio.py` | `Portfolio` — cash/position accounting with long & short support |
| `engine.py` | `BacktestEngine` — the replay loop (enforces no-lookahead) |
| `metrics.py` | `compute_metrics()` — the output-metrics table below |
| `result.py` | `BacktestResult` — equity + trades + metrics, `.summary()` / frames |
| `runner.py` | `run_backtest(config, signal_hook=None, trade_start=None)` — orchestration entry point |
| `run_backtest.py` | thin CLI with a `CONFIG` block, like `run_live.py` |
| `parity.py` | nightly canary parity/oracle job |

### SimBroker fill assumptions

`SimBroker` handles `OrderRequest`s with simple, conservative assumptions:

- **Market orders**: fill at the next bar's open (`fill="next_open"`, the default and only
  lookahead-safe model), then pay `slippage_bps` of that price — buys fill higher, sells lower.
- **Limit orders**: fill only if the bar trades through the limit (buy: low ≤ limit; sell:
  high ≥ limit), at the better of the limit and the reference price. Limit fills pay no slippage.
- Commission is `max(commission_min, commission_per_share × qty)` per fill.
- Good-for-one-bar: an unfilled limit is dropped, not carried forward. No partial fills, no
  queue position.
- `SimBroker.queue()`/`fill_pending()` hold a **per-bar list**, not a single slot, so a second
  `queue()` call before the next `fill_pending()` never overwrites the first queued order; every
  queued order is attempted against the next bar. In practice a single-symbol strategy queues at
  most one order per bar (`on_bars`'s dispatch caps it at one per `on_bar` return).
  `fill_pending()` returns `list[Fill]` (possibly empty).

These are optimistic assumptions. Real fill quality at mid-frequency will be worse, especially
in illiquid names or around data releases. A `fill="close"` model (fill on the signalling bar's
own close) exists for quick comparisons only — it is optimistic and not lookahead-safe.

---

## Parity/oracle replay hook (`signal_hook` / `trade_start`)

`BacktestEngine` takes two optional constructor parameters, used by the nightly canary parity
job (`backtesting/parity.py`) and passed straight through by
`run_backtest(config, signal_hook=None, trade_start=None)`. Every other caller omits both and
sees no behavior change.

- **`trade_start`** — bars with `bar["datetime"] < trade_start` still run through the strategy
  (so indicator state warms up) but their orders are discarded — never queued, never filled —
  and `signal_hook` is not called for them. This exactly mirrors `run_live.py::warm_up_strategy`
  replaying trailing bars through `on_bars` and discarding the outputs before the live cursor
  starts. `None` (the default) means every bar trades.
- **`signal_hook(bar, position_in, orders, decision_state)`** — called once per *trading* bar,
  right before the broker is handed that bar's new orders. `position_in` and `decision_state`
  are exactly what the strategy itself saw/produced for this bar (under `next_open`,
  `position_in` already reflects the previous bar's fill, same as what was passed into
  `on_bars`) — this is the parity job's replay-side half of the comparison; the live-side half
  is the `strategy_signals` ledger, not `orders` (post-gate/post-dedup, can't
  represent a no-op bar).

See `backtesting/parity.py` for the comparison itself: bar coverage, `decision_state`
match, and emitted-order match, all skipped for a bar where the live and simulated position
disagree (an expected divergence source — a cancelled passive LMT, the one-bar LMT expiry, the
metronome's DAY-probe fill — reported informationally, not as a failure). Scheduled nightly via
`deploy/vm/systemd/paperstreet-parity.timer` (15:45 CT, after the engines stop for the day); run
by hand with `python -m backtesting.parity [--date YYYY-MM-DD]`.

---

## Transaction Costs

Always include transaction costs. IBKR charges approximately:
- **Equities**: $0.005/share, minimum $1.00, maximum 1% of trade value (tiered pricing)
- **No exchange fees** for most retail orders (payment for order flow / PFOF model varies)

Apply a simple per-share commission in the backtest engine rather than ignoring costs. For
mid-frequency strategies with many small trades, commissions can materially erode returns.

Slippage modeling:
- A conservative default: assume you pay **half the average bid-ask spread** per side
- For liquid large-caps (SPY, AAPL, etc.), spread is negligible at mid-frequency sizes
- For small/mid-caps, spread can be a significant cost

---

## Avoiding Lookahead Bias

The most common backtesting error. Rules:

1. A bar signal is computed **after the bar closes** — you cannot use the close price of bar N
   to trade at the open of bar N. You can only trade at the open of bar N+1 or later.
2. Never use future bar data (N+1, N+2, ...) to compute a signal for bar N.
3. When using pandas, avoid `shift()` mistakes — be explicit about which period's data is
   used for signal generation vs. which period's price is used for fill simulation.
4. Volume-weighted features (VWAP, WAP) from bar N are only known after bar N closes.

The backtest engine enforces rule 1 by design: under the default `next_open` model, each bar
first fills the order queued on the *previous* bar (at this bar's open) and only then calls
`strategy.on_bar` on this bar's close, so a signal can never trade on the same bar that produced
it. Rules 2-4 are the responsibility of the strategy author.

---

## Output Metrics

A backtest run should produce at minimum:

| Metric | Description |
|---|---|
| Total return | Cumulative % return over the period |
| Annualized return | Geometric annualized return |
| Sharpe ratio | Risk-adjusted return (annualized, excess over cash — see cash convention below) |
| Max drawdown | Peak-to-trough decline as % of portfolio value |
| Win rate | % of trades that were profitable |
| Avg win / avg loss | Ratio of average winning trade to average losing trade |
| Total trades | Number of round-trip trades |
| Total commission | Total commissions paid |

### Cash convention (idle cash and the Sharpe risk-free rate)

Two related, separable choices:

- **How idle cash is credited in the equity curve.** `Portfolio.mark` holds uninvested cash at
  **0%** — when a strategy is flat its equity is flat. This is the current default and is what the
  metrics are computed on.
- **The risk-free rate in the Sharpe numerator.** `compute_metrics(..., risk_free_rate=r)` (annual,
  default `0.0`) subtracts a per-bar `r / periods_per_year` from each bar return ("excess over
  cash"). Default `0.0` keeps the historical behavior, which is *self-consistent* with idle cash at
  0% (the realized cash return is 0%, so excess-over-cash = raw return).

These two must agree to be meaningful: a genuine excess-over-cash Sharpe credits idle cash at the
same rate it subtracts as `risk_free_rate`. When they agree, **the Sharpe ratio is nearly invariant
to the cash convention** — only *absolute* return moves (materially so for a strategy that sits in
cash most of the time). So the cash convention is the dominant lever for annualized return, **not**
for Sharpe. Worked both-ways comparison: `research/killed/spy_short_reversal/sensitivity.py` (§5 Task 0 of
the SPY short-reversal notes).

---

## Benchmarking

**Benchmark-attribution principle.** The binding benchmark is always the candidate with the one
component whose contribution is in question removed — beating buy-and-hold but not *that*
benchmark means the removed component did the work, not the signal under test.

For a long-only strategy that pulls to cash below a trend filter, that's `timing_sma` (entry signal
removed, timing kept): does the signal beat a pure trend timer? For a regime-gated strategy it's the
unconditional strategy (gate removed, signal kept): does conditioning beat always-on? Commit the
comparison metric (Sharpe, drawdown) **before** looking.

A strategy's metrics mean nothing in isolation — they must beat doing something simpler.
`strategy/benchmarks.py` provides two baselines that run through the **same** engine, broker,
and cost model (so the comparison is apples-to-apples, not a hand-rolled equity curve):

- **`buy_and_hold`** — always invested. Usually the highest raw return (it compounds and never
  sits in cash); the case against it is risk-adjusted (drawdown, Sharpe).
- **`timing_sma`** — long only while `close > SMA(n)`, cash otherwise, with **no** reversion
  signal. For any long-only strategy that pulls to cash below a trend filter, this is the
  **binding** benchmark — attribute the edge to the signal by subtracting the timing-only baseline.

Worked example: `research/killed/spy_short_reversal/is_backtest.py` runs the three-way
(candidate / buy-and-hold / timing-only) comparison on one ADJUSTED_LAST basis.

## Data basis (`what_to_show`)

`BacktestConfig.what_to_show` selects the data series. `"TRADES"` (split-adjusted only, price
return) is the project default; `"ADJUSTED_LAST"` (split *and* dividend adjusted, total-return) is
opt-in per strategy. For SPY the TRADES/ADJUSTED_LAST ratio runs ~1.45→1.00 over 1996→2026 —
price-return drops the entire dividend stream.

`what_to_show` is a first-class, configurable parameter (not a hardcoded constant): it threads
through the IBKR request and cache upsert, `MarketDataService.get_*`, `BacktestConfig.what_to_show`,
and the `run_live.py` fetch. It is also part of the `market_data_bars` cache key, so a TRADES
series and an ADJUSTED_LAST series for the same symbol/bar_size coexist without colliding.

**Keep research, backtest, and live on one basis per strategy.** Return-based signals (RSI, SMA)
barely move between bases, but the equity curve and any total-return benchmark are off by the whole
dividend stream if research/backtest/live don't agree — live fills at raw price plus
dividends-as-cash sum to the same total return the adjusted backtest shows. A deviation from this
(e.g. `overnight_drift`'s TRADES-plus-explicit-dividend-overlay basis) must be justified and
documented at the basis's configuration site.

See `IBKR_NOTES.md` for the IBKR API parameter itself.

## Validation methods (select by strategy structure)

The research process (development / holdout split, iteration, promotion bar, holdout and paper
stages) is in `RESEARCH_PROCESS.md`. This section covers which validation technique to use
inside the development data.

- **Year-by-year and walk-forward — default.** Report results per year, and where a parameter
  is chosen from the data, choose it on an earlier window and evaluate on the next. Sound for
  path-dependent event-loop strategies trading on realized signals bar by bar: the engine
  already enforces no lookahead via the `next_open` fill, so adjacent-bar leakage is not a
  concern.
- **Purged and embargoed cross-validation — only when labels overlap.** When a study builds
  *overlapping forward-return windows* (a notebook signal-research pattern more than an
  event-loop one), naive splits leak across the boundary. Purge the observations whose label
  windows straddle a split and embargo a buffer after each test block.
- **Per-episode reporting — regime and low-episode candidates.** Report each distinct episode
  of each state, not a pooled per-regime Sharpe, and show which folds contained each state. A
  fold with zero instances of a state says nothing about it; with only a few episodes the
  estimates carry wide intervals, so say so.
- **Deflated Sharpe — whenever more than one configuration was run.** Deflate the selected
  Sharpe for N = return-touching runs in the candidate's ledger, including any detector or
  filter search (5 regime definitions x 6 lookbacks = 30, not 6). With N = 1 it equals the raw
  Sharpe, so applying it always costs nothing.

> **Harness note.** The current event-loop engine does not implement walk-forward or purged
> CV out of the box. Doing this here means block-wise event-loop replay over time
> partitions, purging boundary bars whose signal/label windows straddle a split, plus
> per-period metric aggregation. Build it when a candidate needs it, not speculatively.

Risk-control parameters (stops, caps, vol targets) are selected against a drawdown budget, not
Sharpe — see `docs/RISK.md` -> "Tail-Control Parameter Selection: Drawdown Budget, Not Sharpe."

---

## What Backtesting Does Not Validate

- **Execution risk**: slippage, partial fills, order rejections
- **Connectivity risk**: what happens if TWS disconnects mid-trade
- **IBKR-specific behavior**: paper fills ≠ real fills ≠ backtest fills
- **Regime change**: a strategy that worked 2019-2022 may not work in a different
  volatility regime. For a regime-conditional candidate, validate with walk-forward / CPCV
  and per-episode reporting (see Validation methods above), not a single pooled backtest.
- **Overfitting**: running many parameter combinations on the same dataset produces
  spurious results. Count every run, report a deflated Sharpe, and test the frozen
  configuration on a holdout it has not seen (`RESEARCH_PROCESS.md`).

Portfolio-level evaluation across multiple strategies is not currently built. Each strategy is backtested in isolation. When multiple strategies are candidates for concurrent live operation, combining their equity curves and computing portfolio-level metrics (combined Sharpe, joint drawdown, cross-strategy correlation) becomes necessary — see ROADMAP.md backlog. Computing those metrics as post-processing on independent backtest results is much lighter work than a full multi-symbol backtester, but it assumes the strategies do not compete for capital — and at the $100k default base capital (`BacktestConfig.starting_cash`, `backtesting/config.py`) that assumption is exactly where it breaks, not a free pass. On a small account, two or three concurrent strategies' notionals are a large fraction of equity, so capital *is* likely binding: independent post-processing then overstates what the book can actually hold simultaneously, and the gap between it and the truth is wide precisely at deployable capital. The faithful version is a shared-cash replay: run all strategies against a single Portfolio with one cash account, so the combined equity curve respects the real budget constraint. Pure post-processing is an upper bound on achievable combined performance, not an estimate of it — it is only a safe approximation on the large-capital research track, where per-strategy notionals are small relative to equity and capital does not bind for a handful of strategies.

---

## Usage

Programmatic (notebooks, scripts):

```python
from backtesting import BacktestConfig, run_backtest

result = run_backtest(BacktestConfig(
    strategy_name="spy_short_reversal", symbol="SPY",
    bar_size="1 day", starting_cash=100_000, slippage_bps=1.0,
    what_to_show="ADJUSTED_LAST",
))
print(result.summary())          # metrics table
result.equity_frame().plot()     # equity curve
result.trades_frame()            # trade log
```

CLI: edit the `CONFIG` block in `backtesting/run_backtest.py`, then
`python backtesting/run_backtest.py`.

Data is read from the local `market_data_bars` cache by default (`data_source="auto"`) and
only fetched from TWS on a miss. Pre-warm a symbol for fully offline iteration with
`python -m backtesting.data SYMBOL [bar_size] [duration]`.

## Status

The **bar-strategy** harness is built (`backtesting/`, see the module map above) with hermetic
tests in `tests/test_backtest.py`. A separate **quoting-family** (event-replay) backtester for
`BaseQuotingStrategy` is not yet built (see `ROADMAP.md`).
