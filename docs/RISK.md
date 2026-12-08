# Risk Controls

Documents the risk controls currently in place, where they live in the code, and known gaps.
Read this before touching `orders/`, `strategy/`, or `run_live.py`.

---

## Current State

PaperStreet is running on a **paper trading account only**. No real money is at risk today.
That said, the risk architecture should be built as if it were live — retrofitting risk controls
after going live is dangerous. The gaps below are known and should be closed before any live
account connection.

---

## Controls In Place

### Strategy-level position gating

Strategies gate entry signals on the injected `position` parameter — they do not track
position internally. This prevents runaway inventory accumulation and keeps strategy
state consistent with broker-confirmed position. Each strategy is responsible for its
own entry/exit gating logic.

Examples in the codebase:
- `spy_short_reversal`: single-entry (`position <= 0` to enter, sell full position to exit)

### Strategy-level order sizing

`order_size` on the strategy controls shares per signal. All order types in `order_types.py`
accept `quantity` as a parameter — there is no automatic sizing at the order layer.

### Working-order guard

`run_live.py` does not suppress consecutive same-direction signals: that rule breaks for any
strategy whose target cycles through a repeating action sequence (e.g. `+Q, 0, −Q, +Q` emits
`BUY, SELL, SELL, BUY`, and it would silently drop the second `SELL`). Instead, a new
*blocking* signal (`OrderRequest.blocking`, default `True`) is suppressed only while a working
(non-terminal), blocking order already exists for the same symbol/strategy/client
(`database/trading.py::has_open_blocking_order`, `run_live.py::_has_working_order` — checked
against both the DB and this connection's in-memory view of IBKR's own open orders). A
non-blocking signal (`blocking=False`) never blocks and is never blocked — for an order meant to
coexist with others (e.g. a daily DAY-expiry probe). Every suppressed signal is recorded on its
`strategy_signals` ledger row (`suppressed_reason`), not silently dropped — see `DATA_MODEL.md`.

The in-memory view (`IBApp.open_orders`) holds working orders only: an entry is removed when
`openOrder` or `orderStatus` reports a terminal status, and `reconcile_open_orders` clears it
before asking IBKR. A cancel or fill is sometimes reported by `orderStatus` alone, so an entry
that only listened to `openOrder` would stay "Submitted" and block that symbol's signals until
restart.

The guard applies only to `role="open"` signals. A `role="reduce"` signal (an EOD flatten, a
stop-style exit) always goes through regardless of its own `blocking` value or any working order:
`BaseStrategy.buy()`/`sell()` default to `blocking=True`, so a role-blind guard would let a
still-open passive order suppress the very flatten meant to exit it.

### Long and short, DAY orders only

Strategies may hold long or short positions: direction is in `OrderRequest.action`, and the
position a strategy sees is signed (negative = short). Both canaries trade both directions on
paper. Trade groups, reconciliation and the reduce validation below are sign-agnostic. Equities
only today; futures contracts are not yet supported in the IBKR layer.
All orders constructed in `order_types.py` use `tif = "DAY"` — no GTC orders that could
persist across sessions and execute unexpectedly.

### Broker-authoritative position

Strategies receive position via `IBApp.get_position(symbol)`, which is populated by the
`updatePortfolio` EWrapper callback — not self-tracked. This means position used for signal
gating always reflects broker-confirmed state, not an internal counter that could drift.

### Pre-trade RiskGate (orders layer)

System-wide, pre-trade hard limits that no strategy can bypass. Implemented in the `risk/`
module (`risk/gate.py::RiskGate`, rules in `risk/rules.py`) and invoked by
`orders/order_handler.py::place_order` — `risk_gate.check(order, contract, account_state)`
runs **before** any order id is consumed, any trade group is assigned, or `app.placeOrder` is
called. A rejected order is neither submitted nor persisted; `place_order` returns a
`PlacedOrder(status="rejected", db_id=None, ...)` and the gate logs the rejecting rule and reason. Every rule is a self-contained object
unit-tested in isolation against a fabricated `AccountState` (`tests/test_risk_gate.py`); none of
the logic is inlined into `place_order`. The gate runs rules in order and the first rejection
wins: kill switch → connection liveness → daily loss limit → order size. A `role="reduce"`
order is validated first (below).

**Halts block new exposure, not exits.** Every order carries `OrderRequest.role`, threaded from
`place_order` through `RiskGate.check` into every rule. A `role="reduce"` order is first checked
by `ReduceValidationRule`, which the gate runs before any rule: it must be opposite in sign to the
broker position, and its quantity plus the unfilled quantity of reduces already working on the
same position (same side, any client; `database/trading.py::get_working_reduce_quantity`) must not
exceed |position|. A reduce that fails (no position, wrong direction, a cover that would flip, or
two exits that together overshoot) is rejected whether or not anything is halted. Only a
validated reduce gets the bypasses described per rule below. The position lookup is injected
(`build_risk_gate(position_fn=...)`), keyed by symbol today, so it can move to conId without
touching the rule. A gate built without a validator treats every reduce as an open.

Rules enforced (parameters in `risk/gate.py::RiskConfig`, sized to the $100k/$25k track):

- **Per-order size cap** — a share cap (always enforced) and a notional cap (enforced when a
  price is resolvable: the order's limit price, else the held position's last market price). A
  market order opening a fresh position has no mark, so the notional cap is skipped-with-warning
  rather than fail-closed; the share cap is the always-on guard.
- **Kill switch** — a sticky flag; when armed, rejects every opening order until a manual reset,
  while a validated reduce still goes through (so a trip never traps a position). Applies
  across all running strategies (it gates `place_order`, which every order flows through).
  The trip is also persisted (`risk_latches` table, `risk/latch_store.py::DbLatchStore`, wired in
  by `run_live.py`), scoped by account — so it survives a process restart (an in-memory flag would
  be silently cleared by `Restart=always`) and is shared across every engine process pointed at the same account, not just this one's
  in-memory flag. Reset via `python -m risk.latches reset kill_switch --actor NAME`.
  An unreadable latch store fails closed for opens and open for a validated reduce (the same
  applies to the daily loss limit).
- **Connection-liveness / stale-data guard** — rejects when the connection is not confirmed
  live, or either of two timestamps is missing or older than `max_staleness_seconds` (default
  420s): the `currentTime` probe reply (`IBApp._last_connection_ok`), or the account heartbeat
  (`IBApp._last_heartbeat`). IBKR pushes account values only on change, so a quiet account goes
  silent and cannot be relied on to keep either timestamp fresh. `Session.poll_liveness()`, called
  once per trading-loop iteration, therefore sends `reqCurrentTime` every call and a one-shot
  `reqAccountSummary` every 120s (`ACCOUNT_SUMMARY_POLL_SECONDS`); the threshold must stay well
  above that interval. `IBApp` stamps `_last_heartbeat` on every
  `updateAccountValue`/`updatePortfolio` callback and on `accountSummaryEnd`; the summary also
  refreshes margin/NLV values and, via the `$LEDGER:USD` group, realized/unrealized PnL. The
  snapshot reaches the gate via
  `AccountState.from_session`. A disconnected or stale/missing probe rejects every order. A
  stale/missing heartbeat with a live probe means only the account view is old: it blocks opens
  but lets a validated reduce through against the last-known position, with a warning log.
  This is a **pre-trade check only** — it does not reconnect or
  re-subscribe; reconnection is handled separately in the live loop (see `ARCHITECTURE.md` →
  `ib_app.py`, Connection-loss recovery).
- **Daily loss limit (latching)** — a session circuit breaker. Trips when session PnL
  (realized + unrealized, read from `self.account`) drops to or below `daily_loss_limit`
  (default `-$10,000`, the 10%-of-$100k drawdown budget). **The breaker latches**: once tripped it
  stays tripped for the session regardless of any later PnL recovery and requires a manual
  `reset()` — same sticky-flag pattern as the kill switch. A breaker that un-tripped on the next
  heartbeat showing a bounce would not be a breaker. Also persisted, scoped per ET
  trading date (`risk_latches`, keyed by `(account, trading_date)`) so it is shared across
  processes the same way the kill switch is, and auto-expires the moment the ET calendar date
  rolls over — a new date is simply a new, untripped row, not something the rule notices and
  clears itself. Reset via `python -m risk.latches reset daily_loss_limit [--date] --actor NAME`.
  **It blocks opens; it does not force exits.** A validated reduce is always allowed, but still
  goes through the evaluation, so a breach first seen on an exit trips and persists the latch and
  blocks the opens that follow. **It is deliberately not the tail bound.** It is evaluated only
  when an order is submitted, at ≤3-minute PnL granularity, and an overnight gap moves straight
  past it. Worst-case loss is bounded by position sizing against a stress scenario (see
  Tail-Control Parameter Selection), not by this breaker.

**Account-state source.** The order handler's own `IBApp` (the instance's `orders_client_id`)
never subscribes to account/portfolio updates, so PnL/positions/heartbeat come from the engine's
`Session` (the instance's `session_client_id`). `run_live.py` builds a fresh `AccountState.from_session(session)` each
bar and passes it into `place_order`. Passing the snapshot in (rather than the gate reading a live
app) is what decouples the gate from any connection and makes the rules testable without TWS.

**Daily-loss-limit granularity (deliberate, documented decision).** PnL is read from IBKR's
account values, which update on position change or **every ≤3 minutes** at most (the cadence
cannot be adjusted). The loss limit is therefore enforced to **±3-minute heartbeat granularity** —
a fast intra-3-minute drawdown can breach the limit before the next heartbeat surfaces it. This is
accepted for now. **Self-marking** (marking live positions × last close between heartbeats for a
tighter, self-computed PnL) is explicitly **parked as a later precision refinement**, not built
here.

### Daily position reconciliation

`DEPLOYMENT.md` §6.3's scheduled check: `run_live.py::trading_loop()` calls
`run_daily_reconciliation()` once per calendar day (not per bar — a state-correctness audit, not a
trading decision), which compares IBKR's broker-reported position (`session.get_position(symbol)`)
against the net signed sum of our own recorded `executions` rows
(`database/trading.py::get_recorded_net_position()`, `risk/reconciliation.py::reconcile_position()`).
This is a genuinely independent check, not a re-read of the same broker data — `get_position()`
already just relays IBKR's own confirmed value (see Broker-authoritative position, above), so the
comparison is against our *own* fill history instead, catching a missed fill, a bust, a corporate
action (split/reverse split/merger), or manual intervention in TWS. Any nonzero divergence trips the
`RiskGate` kill switch (same sticky latch as the daily loss limit) and logs the discrepancy — treated
as a system fault per §6.3, not a warning. **Position-only**: cash reconciliation would need a full
local cash ledger (starting balance + every fill's proceeds − commissions), which doesn't exist yet
(see Known Gaps, below).

### EOD invariant checks

A second, narrower daily audit, distinct from the reconciliation above: `run_live.py::trading_loop()`
gates `run_eod_invariant_checks()` once per ET trading date, after that day's `utils.market_calendar
.eod_check_time()` (session close + 20 min — 16:20 ET on a regular day, after the day's last delayed bar lands; see `IBKR_NOTES.md` → Historical bar delay) and only for an intraday
instance (`bar_feed is not None`, i.e. both canaries today). It resyncs this connection's open orders
and executions from IBKR and refetches the day's bars, then runs `risk/eod_checks.py::run_eod_checks()`
— a pure-DB, hermetically-testable suite: (1) broker position equals the strategy's expected EOD
position (0 for both canaries, via `check_flat_at_eod`), (2) zero non-terminal orders remain open for
this instance's client id, (3) every order's `filled_quantity` matches the sum of its own linked
executions' shares, (4) every `strategy_signals` row with a real `order_id` links to an order that
actually exists (orphans should be unreachable under `foreign_keys=ON`, checked anyway), plus, for
`canary_metronome` specifically, that the day's count of cycle-phase actions matches the schedule
`utils.market_calendar.action_points()`/`flatten_time()` predict, and (5) the day's cached intraday
bar count matches `utils.market_calendar.expected_bar_count()`. Any failure sends one consolidated
Discord alert (kind `eod_invariants`, `min_interval_s=0` — a same-day process restart re-running the
check must not have its alert dropped by the usual 300s per-kind throttle). **EOD check failures alert
only — they do not trip the kill switch themselves**; that stays reserved for the reconciliation
divergence above, a different invariant this check does not duplicate.

## OTHER
- Inverse-vol position sizing must apply a per-instrument vol-estimate floor
  (≈ trailing 1–2yr 10th–20th percentile of realized vol) or an equivalent
  per-instrument leverage cap, so a collapsing vol estimate cannot explode position
  size into a vol spike (the classic vol-targeting blowup).

---

## Known Gaps

These controls do not yet exist. Do not assume they are enforced anywhere.

### No max portfolio exposure check

There is no check against total portfolio value or available cash before placing an order. The
RiskGate caps *per-order* size, not aggregate exposure across orders/positions. The system still
relies on IBKR to reject orders that exceed buying power. Aggregate/per-symbol exposure checks are
tracked in `ROADMAP.md` Backlog (built on the planned `positions/` helper).

### No cash reconciliation

Daily reconciliation (above) covers positions only. Reconciling cash would require a local ledger
of starting balance + every fill's proceeds − commissions, independent of IBKR's own reported
`cash_balance` — that ledger doesn't exist. A cash-side bug (e.g. a commission miscount) would not
be caught today.

### EOD executions resync is best-effort, not a barrier

Before the EOD invariant checks run, `run_live.py::run_eod_invariant_checks` re-requests executions
from IBKR and then waits a fixed grace period (default 3s) rather than for a completion event,
because `IBApp` sets no wait event on `execDetailsEnd` (open orders, by contrast, block on
`openOrderEnd`). A fill that arrives after the grace period is not reflected in that day's EOD
alert; it is caught only by the next day's position reconciliation.

### Market calendar has a hard horizon

`utils/market_calendar.py` hand-codes NYSE holidays and early closes for 2026-2027 only. In an
uncovered year an early-close day is treated as a regular session: the canaries' EOD flatten is
scheduled for 15:35 ET, after a 13:00 close, and the EOD bar-count/action-count checks expect a
full day. Extend the tables by hand before trading into 2028 (tracked in `ROADMAP.md` Backlog).

### IBC password visible in the VM's process table

IBC 3.24.2 passes the paper-account password to Gateway as a literal JVM argument, so any local
user on the VM can read it via `ps`/procfs. The password is fetched from SSM at process start and
never written to disk; the argv exposure is accepted for a single-user paper host.

---

## Deferred (out of scope, tracked elsewhere)

### Self-marking for the loss limit — precision refinement

Parked, as noted above: the daily loss limit reads IBKR-reported PnL at ≤3-minute granularity;
marking positions between heartbeats for tighter PnL is a later refinement, not built here.

---

## Where Risk Checks Belong

Risk is enforced at two layers. This is the authoritative description; `STRATEGY.md` covers the
strategy author's obligations within layer 1 and points here for the rest.

1. **Strategy layer** — strategy-specific rules (max position, entry conditions, flat-at-close).
   Enforced by the strategy not emitting a signal. Already partially in place.

2. **Orders layer (RiskGate, invoked from `orders/order_handler.py`)** — system-wide hard limits
   that no strategy can bypass. Enforced by `RiskGate.check()` (in `risk/`) inside `place_order()`
   before calling `app.placeOrder()`. **Implemented** (see "Pre-trade RiskGate" above). This layer
   rejects:
   - Orders exceeding the per-order share / notional cap
   - Opening orders when the kill switch is active (validated reduces pass)
   - All orders when the connection or `currentTime` probe is not live; opening orders when only
     the account heartbeat is stale
   - Opening orders once the daily loss limit has latched (validated reduces pass)
   - Any `role="reduce"` order that fails reduce validation

Strategies should never call `app.placeOrder()` directly — all orders flow through `place_order()`
so the orders layer can enforce system-wide rules consistently.

---

## Parameters to Set Before Going Live

These are currently configured for paper trading. Review and tighten before connecting a live
account:

| Parameter | Current (paper) | Notes |
|---|---|---|
| `rsi_entry` | — | spy_short_reversal entry threshold |
| `target_notional` | — | spy_short_reversal position size |
| `ACCOUNT_NUMBER` | — | Paper account; must change for live |
| `BROKER_CONNECTION_PORT` | — | Paper IB Gateway port; different port for live Gateway |
| `RiskConfig.max_order_shares` | — | Per-order share cap (fat-finger ceiling); review vs. live sizing |
| `RiskConfig.max_order_notional` | — | Per-order notional cap; sized relative to target_notional |
| `RiskConfig.daily_loss_limit` | — | Latching breaker; sized as a % of the paper track. Tighten for live |
| `RiskConfig.max_staleness_seconds` | — | Stale-data reject threshold; set above IBKR's update cadence |
| `RiskConfig.kill_switch_active` | — | Arm to halt all orders at startup |

_Values redacted in this public mirror — see the private working repo for live parameters._

- **Drawdown budget.** Risk limits are expressed as a percentage of base equity. Define a maximum drawdown threshold (e.g. 10% of the $100k default track = $10k) beyond which the system must halt new order submissions. The pre-live monitor should track current equity against this percentage drawdown budget — **and**, on the $100k default track, against the absolute $25k floor (see Capital Tracks below). At deployable capital the floor is still a line to monitor alongside the percentage, but with $75k of cushion the percentage budget trips first; a breach of the floor would take a roughly 75% drawdown. (On the large-capital research track the percentage budget dominates and the absolute floor is slack.)
  - **Regime-conditional drawdown (regime/adaptive strategies only).** For a candidate that
    switches behavior by state, size the drawdown budget against the **worst-regime**
    drawdown, not the pooled full-sample drawdown — the deepest drawdown is expected to
    concentrate in the adverse state and a pooled figure averages it away. Where a regime
    gate flattens the strategy, account for the turnover the gating itself adds; an off-state
    is exposure-flat but not cost-free at the transitions. This is a candidate decision.
- Account-level limits (kill switch, daily loss limit, total margin usage, drawdown-budget monitor) apply across the sum of all running strategies, not per-strategy. When the kill switch is implemented, it must halt all strategy instances, not just one.
- Per-strategy risk controls (position cap, order sizing) remain the strategy's responsibility but are not a substitute for account-level limits.

## Capital Tracks

PaperStreet researches against two distinct capital parameters. Every
RESEARCH_WORKFLOW_<name>.md must declare which track it's on in its idea card —
conflating them corrupts sizing assumptions.

- **Default / deployable track — $100,000.** `BacktestConfig.starting_cash`
  default. Applies to every strategy candidate unless explicitly overridden.
  Hard floor: $25,000, unchanged by the larger balance. The $25k figure is
  borrowed from the equities PDT day-trade minimum, but what's enforced here
  is the *discipline* — risk limits sized so the worst plausible drawdown
  leaves equity comfortably above the floor — not the regulation itself. PDT
  mechanically only binds margin accounts trading equities/options; it does
  not apply to futures. At $100k the 10% drawdown budget ($10k) is the
  binding limit and the floor is a distant backstop ($75k of cushion) — still
  check drawdown both as % of equity and against the absolute $25k line.
- **Large-capital research track — parameterized per strategy.** Reserved
  for candidates structurally invalid to evaluate at $100k (e.g. a
  diversified futures basket where one contract is a large fraction of the
  account) or deliberately researched ahead of firm capital growth. The
  figure (e.g. $5M) is set and justified in that strategy's own
  RESEARCH_WORKFLOW_<name>.md. It does not override the global
  `BacktestConfig.starting_cash` default and does not get promoted into
  this file. A candidate that passes research on this track still needs a
  live-deployment capital plan reconciled against actual firm capital
  before going live — passing at $5M ≠ authorization to size at $5M.

---

## Tail-Control Parameter Selection: Drawdown Budget, Not Sharpe

Tail-control parameters — stop distance, position caps, exposure limits, vol targets — are
selected against a **drawdown budget**, not against Sharpe. This generalizes the vol-target
note already made in `RESEARCH_WORKFLOW_diversified_trend.md` Step 4 ("vol-target is a
drawdown-budget choice, not a Sharpe choice") to every tail-control parameter, not only vol
target.

**Mechanism.** For a mean-reversion signal, tightening a stop typically *reduces* Sharpe,
because it cuts the trades that were about to revert. A Sharpe-maximizing search over stop
distance will tend toward "no stop," which is a correct answer to the wrong question — the
stop exists to bound the tail, not to raise risk-adjusted return.

**Sanctioned form of the selection.** Choose the loosest setting whose worst IS drawdown
stays inside the floor-implied ceiling — anchored to the $100k/$25k PDT-floor framing under
Capital Tracks, above — subject to Sharpe not degrading beyond a pre-committed tolerance
versus the uncontrolled variant. State both numbers (the drawdown ceiling and the Sharpe
tolerance) before running the sweep.

**Fill assumption for intrabar-triggered exits.** Any exit whose trigger is intrabar (a stop
level, not a scheduled close) but is evaluated on daily bars must use a conservative fill —
next-session open, or worst-of — never the trigger level itself, and the fill assumption
should itself be a sweep axis. A result that survives only under the optimistic (trigger-
level) fill is a fill-model artifact, not an edge. See the gap-through-stop limitation
already documented in `RESEARCH_WORKFLOW_basket_statarb.md` ("most likely ways this backtest
will lie to you", item 3).

Cross-reference: `docs/RESEARCH_PROCESS.md` covers how signal parameters are developed and
counted. This section covers risk parameters, which are selected against drawdown, not Sharpe,
however they are developed.
