# Strategy

Design guidelines, conventions, and constraints for strategy development in PaperStreet.

---

## Frequency and Scope

PaperStreet targets **mid-frequency strategies**. This means:

- Signal horizons of **minutes to days** — not tick-by-tick, not monthly rebalancing
- Primary data resolution: **1-minute to 1-day OHLCV bars**
- Acceptable latency for signal computation and order submission is on the order of seconds
- Strategies are not latency-sensitive; a few seconds of slippage between signal and execution
  is acceptable and expected at this frequency

This scope is a deliberate constraint. The infrastructure (Python, IBKR API, SQLite) is well-suited
to mid-frequency and would require significant re-architecture for HFT.

---

## Instrument Universe Constraint

PaperStreet does not purchase corporate-action, delisting, or point-in-time universe data. This is a standing budget decision, not a technical limitation, and it is the binding constraint on candidate admissibility.

Consequence: strategies trading shares of individual companies are out of scope. Without a delisting-inclusive source, any single-name universe built from IBKR is survivor-only by construction, which inflates backtested returns most for exactly the mean-reverting and buy-weakness strategies that look most attractive. This is not a bias that can be bounded or disclosed away.

Admissible instruments:

Exchange-traded funds and notes, enumerated by name in the candidate's workflow doc.
Listed futures, per the roll and continuous-series methodology in DATA_MODEL.md.

Universe construction rule (applies to both): the universe must be a short, explicitly enumerated list, committed in the workflow doc before any data is pulled, with a written economic rationale per instrument and a verified listing history covering the full IS and OOS window. Screening, ranking, or selecting instruments from a broader candidate set reinstates survivorship bias regardless of asset class. Over a hundred US ETFs liquidate annually and IBKR does not serve history for closed funds.

Futures note: futures have no corporate actions but carry the structural equivalent (rolls, continuous-series construction, spec changes). That cost is already paid via Databento GLBX.MDP3 and the two-series construction in DATA_MODEL.md. Futures research is not cheaper than ETF research; the cost is capitalized rather than absent.

Futures sizing at $100k: prefer CME micros (MES, MNQ, M2K, MYM, MGC, MCL) where full-size contract risk is too large a fraction of the account. This is a sizing guideline, not a universe restriction. Two exceptions: (a) rates should be sized on DV01, not notional, and full-size ZN or ZF may be appropriate at $100k; (b) CME Micro Treasury Yield futures (2YY/5YY/10Y/30Y) are yield-settled with fixed $10/bp DV01 and are a structurally different instrument from ZN, not a smaller version of it. Do not substitute one for the other.

Cboe products: VIX futures (VX, VXM) are listed on CFE, not CME, and remain in scope. Single-instrument vol term-structure strategies are explicitly listed as a fitting family above.

Live-side requirement: ETFs still generate position changes not caused by fills (splits, reverse splits, fund mergers). Startup and periodic position reconciliation against broker-reported positions is required regardless of this constraint.

Named exception: `stress_residual_reversal` (cross-sectional reversal on a pre-enumerated basket of liquid high-beta US large caps) is admitted as a bounded exception by explicit owner decision, not because the bias is eliminated. The bias still inflates buy-the-loser returns, and the exception holds only under the conditions pinned in `RESEARCH_WORKFLOW_stress_residual_reversal.md` §2.3: the universe is enumerated a priori (no screening), a survivorship haircut is pre-committed and the headline result must survive it, and every write-up states the bias direction. Any other single-name candidate is still killed at framing.

Re-entry condition: this constraint lifts only on an explicit decision to fund a delisting-inclusive data source (Norgate, Sharadar, or equivalent) plus a point-in-time universe builder and permanent-identifier keying (see `ROADMAP.md` Backlog → Basket-family prerequisites). Until then, a candidate requiring individual company shares is killed at framing, before any data work.

See `UNIVERSE.md` for the standing admissibility fence: the tiered list of instruments this rule currently admits, with data-depth and structural-continuity notes per instrument. This section owns the rule; `UNIVERSE.md` owns the list.

---

## Multi-Strategy Operation

PaperStreet is designed to run multiple single-symbol strategies concurrently. Each strategy instance trades one symbol (existing constraint). Portfolio-level diversification emerges from running several uncorrelated strategies in parallel — not from any single strategy being internally diversified. 

Concurrent strategies must trade disjoint symbol universes. IBKR reports one position per symbol, so two strategies sharing a symbol cannot have their inventory attributed separately, which breaks broker-authoritative position injection (on_bar(bar, position)). Per-strategy position attribution is explicitly out of scope; the universe-disjointness rule is the substitute.

Joint-behavior gate. Before a second (or Nth) strategy is allocated capital alongside the live book, evaluate it jointly against the existing strategies — not just on standalone Sharpe. Compute cross-strategy return correlation, joint drawdown (depth and timing of shared worst periods), and combined Sharpe on overlapping windows. Critically, use tail-conditional correlation (correlation on down-market days / high-VIX subsamples), not full-sample Pearson — long-biased strategies decorrelate in calm markets and converge in selloffs, so full-sample correlation understates the risk that matters. A candidate that is Sharpe-positive standalone but shares its left tail with the existing book adds little diversification and may not warrant allocation. This is a gate on the allocation decision, not a stage in the per-strategy research process (`RESEARCH_PROCESS.md`).

Implications:

- Each strategy must be Sharpe-positive on its own. Do not pursue strategies that depend on cross-sectional effects (inverse-vol weighting across instruments, basket-level vol targeting, cross-asset relative value) — those require multi-symbol infrastructure not yet built.
- Strategies are selected for standalone viability. Naturally single-symbol strategies (intraday patterns, mean reversion, calendar effects, single-instrument vol/term-structure trades) fit. Cross-sectional strategies (TSMOM on a basket, pairs, cross-asset RV) do not.
- Account-level constraints apply across all running strategies, not per-strategy — see `RISK.md`.
- Capital allocation between strategies is currently implicit. When more than one strategy reaches paper trading, an explicit allocation rule needs to be committed.

---

## Regime-Switching and Adaptive Strategies (optional family)

This is one strategy family among several, and an **opt-in** one. The default PaperStreet
strategy is unconditional — it runs the same logic in all states. Nothing here changes
that default; this section applies only to a candidate whose thesis is explicitly
regime-conditional.

**Two things called "regime" are not the same:**

- **Adaptive (continuous).** Parameters update smoothly with recent data — e.g.
  vol-targeted position sizing off a trailing realized-vol estimate. This is already in
  use, uncontroversial, and in scope. It does not partition the sample into discrete
  episodes, so the discipline below does not apply to it.
- **Regime-switching (discrete).** The strategy occupies one of a small number of states
  and behaves differently per state — changing signal direction, or turning on/off. This
  is where the statistical danger concentrates, and what the rules below govern.

**Design rules for a regime-switching candidate:**

- **Separate the detector from the in-regime signal.** Build them as two objectives in
  the notebook. The split is for interpretability and prior-pinning — it does **not**
  reduce the search burden, it relocates it.
- **Prefer a detector pinned by an economic/structural prior, not fitted.** If it is
  searched, every configuration counts in the trial ledger (`RESEARCH_PROCESS.md`). The
  total search space is (detector configs) × (signal configs), and the detector is the more dangerous half because each configuration *repartitions the data*.
  A two-parameter in-regime signal can still overfit catastrophically through a tuned
  threshold. Prefer a regime variable exogenous to the strategy's own P&L (the
  underlying's trend or realized vol, a published term-structure sign) with a threshold
  set from a structural argument, not a grid search over conditional Sharpe.
- **Keep the in-regime signal to ≤2–3 parameters and the taxonomy to ≤3 states.** The
  binding constraint is the number of independent *episodes*, not trading days: a decade
  of daily data may contain only a handful of distinct risk-off episodes, so a per-regime
  Sharpe rests on N≈few and a five-state model cannot be estimated.
- **The binding benchmark is the *unconditional* strategy, not cash.** A regime filter
  that flattens you in "bad" states is a market-timing overlay — structurally the
  `timing_sma` case already in `BACKTESTING.md`. The regime-gated version must beat the
  same base signal run always-on, net of the extra turnover the gating creates and net of
  the multiple-testing for the gate. Beating cash (or buy-and-hold) while failing to beat
  the unconditional strategy means the gate did nothing.

**Scope.** Single-symbol regime-switching is in scope (no cross-sectional infrastructure
needed). Cross-sectional strategies remain out of scope per Multi-Strategy Operation
above.

---

## Strategy Interface

There are two strategy families, kept deliberately separate because they consume different
inputs and cannot be used interchangeably:

- **Bar strategies** (`strategy/base_strategy.py::BaseStrategy`) — consume OHLCV bars via
  `on_bars` and emit a list of `OrderRequest`s. This is the default family.
- **Quoting strategies** (`strategy/base_quoting_strategy.py::BaseQuotingStrategy`) — consume
  fair-value estimates via `on_estimates` and return a per-symbol mapping of two-sided quote
  dicts (e.g. an ERCOT market maker, which lives in the private working repo and is not
  included in this mirror).

### Symbol universe — single-symbol is N=1

A strategy instance trades a *list* of symbols (`self.symbols`, set by the registry factory).
Single-symbol is the degenerate N=1 case and stays the common shape today. The general entry
points take a per-symbol dict (`on_bars(bars, positions)`, `on_estimates(estimates, positions)`)
keyed by symbol, and single-symbol strategies implement only the convenience method (`on_bar` /
`on_estimate`) that the base class dispatches to when `len(symbols) == 1`. `self.symbol` remains
a single-symbol convenience that returns `symbols[0]` (and raises for a multi-symbol instance).

> This is the **strategy-interface** generalization. The *operational* "Concurrent strategies
> must trade disjoint symbol universes" rule above is a separate concern and stays in force until
> it is retired deliberately (an open decision, see `ROADMAP.md` Backlog → Disjoint-universe rule
> for baskets). Generalizing the interface does not by itself relax that rule.

### BaseStrategy (bar family)

```python
class BaseStrategy(SymbolsMixin, ABC):
    name: str                          # unique id; set by @register_strategy; used for DB tagging
    symbols: list[str]                 # set by build_strategy() at construction (self.symbol = N=1)
    warmup_bars: int = 0                # trailing bars to replay (outputs discarded) before the live cursor starts
    harness: bool = False               # True marks a harness/canary strategy (see Canary Strategies below)

    # General entry point (engine + live loop call this); default dispatches to on_bar for N=1:
    def on_bars(self, bars: dict[str, dict],
                positions: dict[str, float]) -> list[OrderRequest] | None: ...

    # Single-symbol convenience — override this for the common case:
    def on_bar(self, bar: dict, position: float = 0.0) -> OrderRequest | None: ...

    # Order-construction helpers (auto-tag symbol + strategy name; pass symbol= for multi-symbol):
    def buy(self, quantity, order_type="MKT", limit_price=None, tif="DAY",
            role="open", cancel_after_s=None, blocking=True, symbol=None) -> OrderRequest: ...
    def sell(self, quantity, order_type="MKT", limit_price=None, tif="DAY",
             role="open", cancel_after_s=None, blocking=True, symbol=None) -> OrderRequest: ...

    # Lifecycle hooks — default to no-ops, override as needed:
    def on_start(self): ...            # load warm-up history here
    def on_stop(self): ...             # clean up here
    def on_fill(self, action, quantity, price): ...

    # Called once per bar, right after on_bar/on_bars returns; feeds the signal
    # ledger (strategy_signals.decision_state) and the nightly parity job:
    def decision_state(self) -> dict: ...   # default {}; override for a stateful strategy
```

`on_bars` returns a **list** of `OrderRequest`s (empty for no action). A single-symbol strategy
implements `on_bar` and returns one `OrderRequest` (or `None`); the base `on_bars` wraps it in a
one-element list. Build orders with `self.buy()` / `self.sell()` so `symbol` and `strategy` are
tagged automatically — a multi-symbol strategy passes `symbol=` to tag the right leg.

### OrderRequest

Strategies never build IBKR `Order` objects directly. They return `OrderRequest` objects
(`strategy/signal.py`, a plain dataclass) that the execution layer translates: `Portfolio`
in backtest, `orders/order_types.py::order_from_request` → `placeOrder` in live.

```python
@dataclass
class OrderRequest:
    action:         str        # 'BUY' or 'SELL'
    quantity:       float
    order_type:     str = 'MKT'   # 'MKT' or 'LMT'
    limit_price:    float | None = None
    tif:            str = 'DAY'
    role:           str = 'open'    # 'open' (may increase exposure) or 'reduce' (only ever flattens)
    cancel_after_s: float | None = None  # LMT only; seconds after placement to auto-cancel if still working
    blocking:       bool = True      # suppress a new same-symbol 'open' signal while this kind is still working
    symbol:         str = ''   # populated automatically by buy()/sell()
    strategy:       str = ''   # populated automatically from strategy.name
```

The field is `action` (not `side`) to match `orders/order_types.py` and `Portfolio`, so it
threads through to IBKR without remapping. `__post_init__` validates action, order_type,
limit_price presence, positive quantity, `role`, and that `cancel_after_s` is only set on a
`LMT` order.

`role`/`cancel_after_s`/`blocking` exist for the live loop, not the backtester: `role='reduce'`
marks an order that only reduces exposure — the working-order guard never suppresses it, and it
is meant for the intended "kill switch still lets flatten orders through" policy (recorded on
every order, but the `RiskGate` bypass is not yet wired — see `RISK.md` → Known Gaps);
`cancel_after_s` drives `orders/order_handler.py::cancel_due_orders`, a DB-driven scheduler
checked once per live-loop iteration (restart-safe: the deadline is persisted as an absolute
`orders.cancel_at`, not held in memory); `blocking` (default `True`) feeds the working-order
guard below. A strategy that fires a fire-and-forget order not meant to suppress its own
next-bar signal (e.g. a daily DAY-expiry probe) sets `blocking=False`.

---

## Data Flow Into a Strategy

Strategies receive data through `on_bars()` callbacks (one bar per symbol, keyed by symbol;
single-symbol strategies see a one-key dict and usually read it via the `on_bar` convenience).
Each bar dict has the same shape as what comes out of `IBApp.historicalData` (see `DATA_MODEL.md`):

```python
{
    "datetime":  str,
    "open":      float,
    "high":      float,
    "low":       float,
    "close":     float,
    "volume":    Decimal,
    "wap":       float,
    "bar_count": int,
}
```

Strategies maintain their own internal bar history (e.g. a `deque` or pandas `DataFrame`) and
compute signals from it. They should not reach into `IBApp` directly for market data.

---

## Position Awareness

**Inventory awareness is a requirement, not an option — every PaperStreet strategy is
inventory-aware.** Signals are gated on the current position (e.g. `position < max_position`
before adding, `position > 0` before selling) so the strategy never double-enters or oversizes
an exit. This is a deliberate, system-wide design constraint with two consequences worth stating:

- Strategies are **path-dependent**: the decision on bar N depends on fills realized over bars
  1…N-1. This is why backtesting uses the custom event-loop engine rather than a vectorized
  library (see `BACKTESTING.md` → Architecture, and `ROADMAP.md` → Decided Against for the full
  rationale).
- Position must come from an authoritative source, injected per call (below), so the strategy's
  view of inventory matches reality in both live and backtest.

A strategy should know its current position to avoid double-entry and to size exit orders
correctly. There are two approaches:

1. **Track internally**: maintain a `self._position` counter updated by `on_fill()`. Simple,
   but can drift if fills come from outside the strategy (e.g. manual trades, liquidations).
2. **Query IBApp**: call `ib_app.get_position(symbol)` as the authoritative source. Slightly
   more latency, but always reflects broker-confirmed state.

Recommended (and what the shipped strategies do): do not self-track. Position is injected into
`on_bar(bar, position)` by the caller — `session.get_position(symbol)` live, `Portfolio.position`
in backtest. This eliminates drift when a signal is rejected downstream.

---

## Risk Controls

Risk is enforced at two layers (strategy layer, then a system-wide orders layer). The full model
and the division of responsibility live in `RISK.md` → Where Risk Checks Belong. A strategy author
is responsible only for the **strategy layer**:

- Per-strategy position cap: never emit an `OrderRequest` that pushes inventory past the strategy's
  `max_position`.
- Flat-at-close (if applicable): exit positions before market close for day-trade strategies.
- More generally: do not emit `OrderRequest`s that violate the strategy's own rules.

System-wide hard limits that no strategy can bypass (per-order size cap, kill switch) live in the
orders layer, not the strategy — see `RISK.md` → Where Risk Checks Belong.

---

## Registry and Selection

Strategies are selected **by name**, not by import. Each concrete strategy registers itself
with a decorator:

```python
@register_strategy("spy_short_reversal")    # bar family
class SpyShortReversalStrategy(BaseStrategy): ...

@register_quoting_strategy("my_quoting_strategy")   # quoting family
class MyQuotingStrategy(BaseQuotingStrategy): ...
```

`strategy/__init__.py` imports every concrete module so the registries are populated on
`import strategy`. Entry points then build by name + config — no imports to edit when swapping:

```python
from strategy.registry import build_strategy
s = build_strategy("spy_short_reversal", symbol="SPY")
```

`run_live.py --instance <name>` drives off `config/strategies/<name>.toml` (`strategy`/`[params]`
keys — see `utils/engine_config.py`); `backtesting/run_backtest.py`
drives off a `CONFIG = BacktestConfig(strategy_name=..., strategy_params=...)` block (see
`BACKTESTING.md`). Both select the strategy by name — no import edits when swapping.

---

## Canary Strategies (harness family, exempt from the research process)

`canary_metronome` and `canary_zrevert` (`strategy/canary/`)
exist to exercise live-trading infrastructure — order types and cancels, EOD reconciliation,
alerting, the working-order guard, the signal ledger — not to make money. This is a deliberate
exception to every other rule in this document: a normal candidate is killed at framing
if it can't clear the research process in `RESEARCH_PROCESS.md` (backtest-first, development and
holdout discipline, the instrument-universe fence, etc.); a canary is exempt because its job
is infrastructure correctness, not alpha, and subjecting it to that workflow would be theater.

Convention enforced together in code, not by either piece alone:
- The strategy class sets `harness = True` (`BaseStrategy.harness`, default `False`).
- The config instance name is prefixed `canary_` (`utils/engine_config.py::HARNESS_PREFIX`).
- `validate_configs()` requires both together: a `canary_*`-named instance must set
  `paper_only = true` and name a `harness=True`-flagged strategy class; either one alone is a
  config error, not a silent pass.

No `is_harness()`-style filtering module exists yet, but one must be added the moment any
performance-reporting or capital-allocation code is written (see `ROADMAP.md` Backlog) — a
canary's PnL is a side effect of exercising order flow, not a signal, and must never be counted
alongside a real candidate's.

Current canaries:
- **`canary_metronome`** (SPY, 5-min bars) — a fully deterministic schedule, not a market signal:
  cycles a target position through every two-state inventory transition
  (buy / sell / sell-through-flat-to-short / buy-through-flip / sell-through-flip / buy) on a
  fixed 30-minute cadence (10:00-15:30 ET), rotating order type (MKT / marketable-LMT /
  passive-LMT, the latter with `cancel_after_s` set) independently so every
  (transition, order-type) pair eventually gets exercised, plus a once-daily 1-share
  `blocking=False` DAY-tif probe order at the session open to exercise IBKR's own DAY-expiry
  handling.
- **`canary_zrevert`** (QQQ, 5-min bars) — a real (if simple) z-score mean-reversion signal
  (SMA/std via `RollingWindow`, sized by `strategy/indicators.py::SimpleATR`), included so the
  harness also exercises variable-timing, variable-sized, signal-driven order flow that a fixed
  schedule can't produce. `warmup_bars` is set so the live-loop auto warm-up primes both
  indicators before the live cursor starts.

Both share `utils/market_calendar.py` for the 10:00-15:30 ET action/entry window and the EOD
flatten (`role="reduce"`, which a tripped kill switch or latched loss limit still lets through
once validated against the broker position; see `RISK.md` → Pre-trade RiskGate) — hand-maintained NYSE holidays/early closes, extended
by hand each year. The flatten is a MKT order keyed to the bar starting at close − 25 min (15:35 ET), not MOC: MOC's exchange cutoff
(~15:50-15:59 ET) is easy to miss with ~60s loop slop.

Both are also the subject of the EOD invariant checks (`risk/eod_checks.py`, gated in
`run_live.py::trading_loop` by `utils.market_calendar.eod_check_time()`): broker-flat-by-close,
zero working orders, fill-count/ledger-link bookkeeping, and bar coverage, run once daily after
each canary's own EOD flatten. `canary_metronome`'s `decision_state()` phase tag (`"cycle"` vs.
`"flatten"`/`"probe"`) is read back by this check to verify the day's action count against
`market_calendar.action_points()`/`flatten_time()` — the one place today a strategy's
`decision_state()` output is consumed live, not just staged for the nightly parity job. See
`RISK.md` → EOD invariant checks for the full check list.

## Naming and File Conventions

- Each strategy lives in its own file under `strategy/parked/`, `strategy/canary/` (harness
  strategies, see above), or `strategy/` (for utilities like benchmarks). The private working repo also has `strategy/in_progress/` for strategies not yet killed or shipped; it is left out of this mirror.
- File name matches strategy class name in snake_case
- Strategy `name` must be unique across all strategies — it is the registry key and tags
  orders/executions in the database. The `@register_*` decorator sets `cls.name` for you.

---

## State and Warm-Up

Mid-frequency strategies typically require a lookback period before generating valid signals
(e.g. a 20-period moving average needs 20 bars of history).

Use `strategy/indicators.py::RollingWindow` for bounded rolling state — it is a `deque` with
fixed `maxlen`, so memory stays constant in a long-running live loop (a plain list grows
without bound). `RollingWindow.ready` is `True` once the window is full; gate signals on it:

```python
self.prices.append(bar["close"])
if not self.prices.ready:
    return None        # warm-up
```

For a faster start, pre-load the lookback in `on_start()` (preferred: from the `bars` table;
otherwise `reqHistoricalData`). Never generate signals from an under-populated window — a common
source of spurious trades at system start.

**Live-loop auto warm-up (intraday instances only).**
Set the `warmup_bars` class attribute and `run_live.py::warm_up_strategy` handles the above for
you after `on_start()`: it replays that many trailing bars through `on_bars` (discarding every
output), preferring the `market_data_bars` cache and topping up from IBKR only if the cache is
short, then positions the live loop's `BarFeed` cursor after the last warm-up bar so the first
bar actually acted on is the next one to complete. `warmup_bars` defaults to `0` (no-op) and this
path only exists for an intraday `bar_size`; a daily-bar instance's `on_start()` remains the only
warm-up hook. **Design constraint this imposes:** a warmed-up strategy's indicators must be
finite-memory (a pure function of the last N bars — rolling SMA/std, simple-mean ATR), not
exponentially/Wilder-smoothed, or a mid-day restart will not reproduce pre-restart state exactly.

The `BarFeed` cursor is process-local and starts unset on every process start, so
`warm_up_strategy` always seeds it before the live loop begins — including when `warmup_bars` is
0, where it does one live `get_new_bars()` poll and discards the result. Without that, the first
poll would treat the feed's whole multi-day trailing window as newly completed bars and act on
each one, placing real orders for historical action points.

---

## Live-Loop Execution (intraday instances)

An intraday `bar_size` (any of `market_data/bar_feed.py::BAR_SECONDS`'s keys — `"1 min"`
through `"1 hour"`) drives `run_live.py` through `market_data/bar_feed.py::BarFeed` instead of
the daily-bar polling path; a `"1 day"` instance is unaffected. Both paths converge on
the same per-bar processing (`run_live.py::process_bar`), so a strategy's `on_bars`/`on_bar`
contract does not change either way — only how often and on what cadence it's called.

- **Each completed bar is delivered exactly once.** `BarFeed` fetches a trailing window every
  poll, drops any bar not yet complete (`bar_end > now - grace`), and advances a cursor so a
  bar already emitted is never re-delivered even across several polls before the next one closes.
- **Dedup is per-signal, not per-bar-action.** A repeated same-action signal is not suppressed
  for being repeated — `OrderRequest.blocking` (default `True`) instead suppresses a new signal only while a
  *working* order of that kind (same symbol/strategy/client, non-terminal status) still exists,
  checked against both the DB and this connection's in-memory view of IBKR's own open orders. A
  non-blocking signal (`blocking=False`) neither blocks nor is blocked by anything — use it for an
  order meant to coexist with others (e.g. a daily DAY-expiry probe). A `role="reduce"` signal
  is never suppressed by the guard.
- **Every signal is ledgered**, including a no-op bar (`strategy_signals`) — see
  `DATA_MODEL.md` → `strategy_signals`. This is the comparison surface the nightly
  parity job (`backtesting/parity.py`) diffs against a backtest replay of the same bars, via
  `decision_state()`.

---

## What This Is Not

- **Not a signal research environment**: use `research/` notebooks for that
- **Not a backtester**: strategies should be backtested in `backtesting/` before being wired
  into the live system (see `BACKTESTING.md`)
- **Not responsible for order routing**: strategies emit `OrderRequest`s and do not call
  `placeOrder` directly

---

## Strategy Ideas / Research Status

_(Update this section as research progresses.)_

| Strategy | Status | Notes |
|---|---|---|
| `spy_short_reversal` | **Parked at §7 OOS** | RSI(2)<10 + SMA(200) filter, exit close>SMA(5), single-entry long-only. OOS Sharpe 0.52 failed to beat timing_sma (0.63) or buy_and_hold (0.70). Code reusable; candidate parked. See `research/killed/research_notes/short_reversal_strategy_notes.md`. |
| `buy_and_hold`, `timing_sma` | Benchmarks | Evaluation baselines in `strategy/benchmarks.py` (not trading candidates) — run through the same engine for apples-to-apples comparison. `timing_sma` (long while close>SMA(n)) is the *binding* benchmark for long-only timing-overlay strategies. |
| `canary_metronome`, `canary_zrevert` | Harness (infra, not alpha) | `strategy/canary/`, exempt from the research process — see "Canary Strategies" above. Running on the paper account Mon-Fri (`config/strategies/canary_*.toml`). |
| _regime candidate (none active)_ | Family note | Optional branch — see "Regime-Switching and Adaptive Strategies". Single-symbol discrete state-switching is in scope; validate with the methods toolbox in `BACKTESTING.md`, benchmark against the *unconditional* strategy. |

Signals under consideration:
- Momentum / trend following on daily bars
- Mean reversion on intraday bars (1-min, 5-min)
- Volatility-based position sizing
- Gap fade (overnight gap continuation or reversal)

Signals not being pursued:
- Tick-level microstructure (outside mid-frequency scope)
- Options strategies (infrastructure not built out)
