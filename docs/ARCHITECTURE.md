# PaperStreet — System Architecture

## Overview

PaperStreet is a Python-based automated trading system built on the Interactive Brokers TWS API.
It is designed for mid-frequency strategies (signal horizons of minutes to days) trading equities
and potentially futures via a personal IBKR account. The system prioritizes clean separation
between infrastructure (connectivity, data persistence, order management) and strategy logic so
that strategies can be developed, tested, and swapped without touching core plumbing.

The system is **not** a low-latency/HFT system. Network round-trips to TWS/Gateway, Python's GIL,
and IBKR's own rate limits are all acceptable constraints at mid-frequency hold times.

---

## Repository Layout

```
PaperStreet/
├── ib_app.py              # Core IBApp class (EWrapper + EClient combined)
├── database/
│   ├── db.py              # Connection setup, initialize_db()
│   ├── schema.sql          # All CREATE TABLE DDL
│   ├── account.py         # Account/position snapshot persistence
│   ├── trading.py         # Order, execution, and trade-group persistence
│   ├── market_data.py     # Bar cache read/write, validation
│   └── validate_cache.py  # CLI for validating cached bars against a live pull
├── market_data/           # Market data requests, bar handling, storage
├── contracts/             # Contract definitions and helpers
├── orders/                # Order construction and submission logic
├── risk/                  # Pre-trade RiskGate — system-wide hard limits (see RISK.md)
├── strategy/              # Strategy implementations
├── backtesting/           # Offline backtesting harness
├── research/              # Notebooks, signal research, exploratory work
├── utils/
│   └── log_config.py      # Centralized logging setup
└── tests/                 # Unit and integration tests
```

---

## Component Responsibilities

### `ib_app.py` — IBApp

The central object of the live system. It is both the EClient (sends requests to TWS) and the
EWrapper (receives callbacks from TWS). All stateful information that comes from IBKR lives here
or is written to the database from here.

Responsibilities:
- Maintain in-memory account state (`self.account` dict)
- Maintain in-memory position state (`self.positions` dict, keyed by symbol)
- Persist account snapshots, position snapshots, order status updates, and execution records to the database
- Manage the `nextOrderId` counter in a thread-safe way
- Receive and buffer historical data, signaling completion via a threading.Event

IBApp is **not** responsible for strategy logic. It is infrastructure only.

**Connection-loss recovery.** IBKR's API never reconnects on its own, so recovery replaces the
`IBApp` rather than reviving it: `research/session.py::Session.reconnect()` tears the connection
down and rebuilds it from scratch (fresh `IBApp`, fresh `nextValidId` handshake, fresh account
subscription). `run_live.py::reconnect_with_backoff()` checks both the session and the orders
connection at the top of every loop iteration, suppresses signal generation while either is down,
and retries on `RECONNECT_BACKOFF_SECONDS`. It deliberately does not wait for a fresh account
snapshot before resuming: a rebuilt `IBApp` has no heartbeat until real callbacks arrive, and the
RiskGate's connection-liveness rule already rejects orders until it does. This covers a socket drop
inside a running process; a full process restart relies on startup order reconciliation instead.

### `database/`

Thin persistence functions, organized by domain (see `database/README.md` for the full module map):

- `db.py` — `get_connection()`, `initialize_db()`, `get_db_path()`
- `schema.sql` — all `CREATE TABLE IF NOT EXISTS` DDL
- `account.py` — `save_account_snapshot()`, `save_position_snapshot()`
- `trading.py` — `save_execution()`, `update_execution_commission()`, `update_order_status_by_ib_id()`, `get_order_db_id()`, `assign_trade_group()`
- `market_data.py` — `upsert_bars()`, `get_bars()`, `delete_bars_window()`, `validate_bars()`

The database backend is SQLite (or Postgres — see `DATA_MODEL.md`). All DB writes from IBApp
callbacks are wrapped in try/except so that a DB error never crashes the callback thread.

### `market_data/`

Handles all market data interactions with IBKR:
- Constructing and issuing `reqHistoricalData` calls
- Constructing and issuing `reqMktData` / `reqRealTimeBars` calls for live data
- Storing bars to the database for offline use and backtesting

This module is the primary data source for strategy signal generation during live trading.
`market_data/bar_feed.py::BarFeed` sits on top of it
for an intraday-`bar_size` live instance: it turns repeated `get_intraday_bars` polls into a
"each completed bar exactly once" cursor, which is what lets `run_live.py` drive an intraday
strategy the same way as a daily one. A `"1 day"` instance is unaffected and never
touches `BarFeed`.

### `contracts/`

Contract object construction and lookup helpers. Since IBKR requires fully specified `Contract`
objects for every request, this module centralizes them to avoid duplication across the codebase.

### `orders/`

Order construction and submission logic:
- Building IBKR `Order` objects (market, limit, bracket, etc.)
- Calling `ib_app.placeOrder()` with a fresh order ID from `get_next_order_id()`
- Potentially maintaining a local order registry for tracking in-flight orders
- `order_handler.py::cancel_order`/`cancel_due_orders`:
  the only place that calls `app.cancelOrder()`. `cancel_due_orders` is a DB-driven scheduler —
  checked once per live-loop iteration against `orders.cancel_at` — not an in-memory timer, so a
  process restart re-evaluates the same deadline rather than losing it.

Orders should only be submitted from this layer — strategies should never call `placeOrder` directly.

Account/position subscription (`reqAccountUpdates`) lives inline in
`research/session.py::Session._connect()` — there is no separate `positions/` package. Query helpers over
`ib_app.positions` (e.g. "are we flat?", "what is our current exposure?") are still on the
`ROADMAP.md` backlog.

### `risk/`

The pre-trade `RiskGate` — system-wide hard limits no strategy can bypass. `risk/gate.py::RiskGate`
composes isolated rules from `risk/rules.py` (kill switch, connection-liveness/stale-data guard,
latching daily loss limit, per-order share/notional cap) and is invoked by
`orders/order_handler.py::place_order` before `app.placeOrder` is ever called. `risk/account_state.py`
builds the `AccountState` snapshot the gate reads from. See `RISK.md` for the full rule set and
current parameters.

`risk/reconciliation.py::reconcile_position()` is the daily state-correctness check
(`DEPLOYMENT.md` §6.3), run once per calendar day from `run_live.py::trading_loop()` via
`run_daily_reconciliation()`. It compares IBKR's broker-reported position against the net signed
sum of our own recorded `executions` rows (`database/trading.py::get_recorded_net_position()`) —
an independent cross-check, not a re-read of the same broker data — and trips the `RiskGate` kill
switch on any divergence. Position-only for now; cash reconciliation would need a local cash
ledger that doesn't exist yet (`ROADMAP.md`).

`risk/eod_checks.py::run_eod_checks()` is a second, narrower daily audit, gated once per ET trading date by `run_live.py::trading_loop()` after
`utils.market_calendar.eod_check_time()` for an intraday instance (both canaries today): broker-flat
check, open-order/fill-bookkeeping/signal-link checks, and (strategy-specific) an action-count and
bar-coverage check. Pure DB reads — `run_live.py::run_eod_invariant_checks()` is the only piece that
talks to IBKR (resyncing open orders/executions, refetching the day's bars) before calling it. Alerts
only (kind `eod_invariants`); never trips the kill switch itself. See `RISK.md` for the full check list.

### `strategy/`

Strategy implementations. See `STRATEGY.md` for the expected interface and design constraints.
Strategies receive market data events or bar callbacks, compute signals, and emit order requests
to the `orders/` layer.

Each strategy instance is its own OS process
(`run_live.py --instance <name>`, systemd template unit `paperstreet-engine@<instance>`), with
its own pair of IBKR client IDs (one `Session`, one orders connection — see
`utils/connection_constants.py` and `config/strategies/<instance>.toml`). Account-level state
(`self.account`, `self.positions`) is therefore **per-process**, not shared in memory; what *is*
shared is the SQLite database and the persisted risk latches (`risk/latch_store.py::DbLatchStore`) — a kill-switch trip in one process is visible to every other process pointed at the
same account. Concurrent strategies must still trade disjoint symbol universes (enforced at
startup by `utils/engine_config.py::validate_configs`) — see `STRATEGY.md` → Multi-Strategy
Operation.

### `backtesting/`

Offline backtesting harness. Uses historical bar data (from the database or flat files) to simulate
strategy execution without connecting to TWS. See `BACKTESTING.md`.

### `research/`

Jupyter notebooks and exploratory scripts for signal research, data analysis, and strategy
prototyping. Code here is not held to production standards and is not imported by the live system.

### `utils/`

Shared utilities. Currently: `log_config.py` provides `setup_logger(__name__)` which all modules
call to get a consistently configured logger.

---

## Data Flow — Live Trading

```
  TWS / IB Gateway
       │
       │  EWrapper callbacks (on reader thread)
       ▼
  ib_app.py  ──────────────────────────────────────────────────►  database/
  (IBApp)                                                          (persists account,
       │                                                            positions,
       │  market data (bars, ticks)                                 orders,
       ▼                                                            executions)
  market_data/
       │
       │  bar / signal data
       ▼
  strategy/
       │
       │  OrderRequest (symbol, action, qty, type, price)
       ▼
  orders/  ──── place_order() checks risk/::RiskGate before submission ────►  risk/
       │                                                                      (kill switch,
       │  EClient calls (placeOrder, cancelOrder)                            stale-data guard,
       ▼                                                                      loss limit,
  TWS / IB Gateway                                                           order size cap)
```

---

## Threading Model

The IBKR Python API runs its socket reader on a **background thread** managed by `EClient.run()`.
All EWrapper callbacks fire on that thread.

Rules:
1. EWrapper callbacks (anything that overrides a method on EWrapper) run on the reader thread.
   Do not perform slow I/O or blocking operations in callbacks beyond the DB writes already present.
2. EClient request methods (`reqHistoricalData`, `placeOrder`, etc.) can be called from any thread.
   The underlying socket write is not externally synchronized by IBKR — avoid concurrent calls
   from multiple threads without coordination.
3. `self.account` and `self.positions` are guarded by `self._account_lock`. Always acquire this
   lock before reading or writing these dicts from outside the callback thread.
4. `self.nextOrderId` is guarded by `self._id_lock` via `get_next_order_id()`. Always use that
   method — never increment `nextOrderId` directly.
5. `self._historical_data_event` (a `threading.Event`) is the approved pattern for blocking a
   calling thread until a historical data request completes. Check `historicalDataEnd` for usage.

---

## Connection Setup

The system currently connects via **TWS** (Trader Workstation). IB Gateway is the preferred
long-term target for unattended operation, but TWS is what is running now. The typical startup
sequence is:

1. Instantiate `IBApp()`
2. Call `app.connect(host, port, clientId)`
3. Start the reader thread: `threading.Thread(target=app.run, daemon=True).start()`
4. Wait for `nextValidId` to fire (signals the connection is ready) — use a `threading.Event`
5. Subscribe to account updates: `app.reqAccountUpdates(True, account_str)`
6. Begin market data subscriptions or historical data pulls

---

## Environment and Configuration

Secrets and configuration (TWS host/port, account number, client ID) are stored in the `env` file
(not committed). Load with `python-dotenv` or equivalent before instantiating `IBApp`. Never
hardcode credentials or account numbers in source files.
