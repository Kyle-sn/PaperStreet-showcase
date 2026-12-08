# Data Model

Data structures, database schema, and storage conventions for PaperStreet.

---

## Storage Backend

PaperStreet uses **SQLite** for local persistence. The database file lives at a path defined in
the `env` configuration. SQLite is sufficient for a single-machine, single-user system at
mid-frequency scale — query volume is low and the dataset fits comfortably in a single file.

All database access is centralized in the `database/` module:
- `database/account.py` — account and position snapshots
- `database/trading.py` — orders, executions, and trade groups
- `database/risk.py` — shared, persisted risk-latch state (kill switch, daily loss limit)

No other module should issue raw SQL. If new persistence is needed, add a function to the
appropriate submodule.

### SQLite → Postgres migration trigger (pre-committed)

The trigger to migrate off SQLite is **more than one process writing concurrently**, not query
volume or dataset size. This is already anticipated: e.g. a separate data-pull script writing
`market_data_bars` while the live app writes `executions`/`orders` — two processes, two writers,
one file. SQLite serializes writers with a database-level lock, so the failure mode is
**single-writer lock contention** surfacing as `database is locked` (`SQLITE_BUSY`) errors under
concurrent writes, not corruption. WAL mode (already enabled) allows concurrent *readers* alongside
one writer but does **not** grant concurrent *writers*.

This is **not a migration to do now** — it is a pre-committed trigger so the decision is already
made when it fires. Multi-process operation is expected (the live app, data-pull scripts, and
research sessions all open the same DB). When sustained concurrent writing becomes routine — or
`database is locked` errors start appearing in logs — migrate to Postgres. Until then, SQLite is
sufficient for the single-writer-at-a-time reality.

**Multi-writer operation.** Two or more engine processes (one per strategy instance) write
concurrently by design — this is the named trigger, and the decision is to stay on SQLite with
mitigations rather than migrate:

- An explicit 5s `busy_timeout` PRAGMA on every connection (`database/db.py::get_connection`) —
  belt-and-suspenders alongside `sqlite3`'s own 5s default.
- DB writes inside IBKR callbacks (`ib_app.py::_persist`) never drop silently on failure: a
  failure is logged, queued, and surfaced as a consolidated Discord alert on the next live-loop
  iteration (`run_live.py::alert_persist_failures`) — `sqlite_busy` for lock contention
  (`database/db.py::is_lock_error`), `db_write_failed` otherwise. Order/execution write failures
  additionally flag a resync (`run_live.py::handle_resync_flags`) so the DB self-heals via
  `reqOpenOrders`/`reqExecutions` instead of staying wrong.
- `initialize_db()` does not swallow migration exceptions unconditionally — only the two
  known-benign races (fresh DB has no `orders` table yet; two processes/threads both adding the
  same column concurrently) are tolerated; anything else propagates.
- Short transactions and a single migration runner (`scripts/start_engines.sh` runs
  `initialize_db()` once before either engine process starts) keep write windows small.

**Concrete escalation threshold:** if `sqlite_busy` alerts fire on **2 or more distinct trading
days** not explained by a known one-off (a backup job, a manual migration run) — start the
Postgres migration. Until then, this SQLite hardening is considered sufficient.

---

## In-Memory State (IBApp)

These dicts live on the `IBApp` instance and represent the current broker-confirmed state.
They are the source of truth during a live session. They are **not** persisted as-is — snapshots
are written to the DB on every update callback.

### `self.account`

```python
{
    "cash_balance":        float | None,   # TotalCashBalance (USD)
    "net_liquidation":     float | None,   # NetLiquidation (USD)
    "gross_position_value": float | None,  # GrossPositionValue (USD)
    "buying_power":        float | None,   # BuyingPower (USD)
    "excess_liquidity":    float | None,   # ExcessLiquidity (USD)
    "maintenance_margin":  float | None,   # MaintMarginReq (USD)
    "initial_margin":      float | None,   # InitMarginReq (USD)
    "realized_pnl":        float | None,   # RealizedPnL (USD)
    "unrealized_pnl":      float | None,   # UnrealizedPnL (USD)
}
```

Updated by `updateAccountValue` callbacks. Protected by `_account_lock`.
Access via `get_current_cash_balance()`, `get_realized_pnl()`, etc.

### `self.positions`

```python
{
    "AAPL": {
        "position":      float,   # Net shares held. Negative = short.
        "market_price":  float,   # Last known market price from IBKR
        "market_value":  float,   # position * market_price
        "average_cost":  float,   # Cost basis per share (includes commissions)
        "unrealized_pnl": float,
        "realized_pnl":  float,
    },
    # ... one entry per symbol with non-zero position
}
```

Updated by `updatePortfolio` callbacks. Symbols with `position == 0` are removed.
Protected by `_account_lock`. `get_position(symbol)` is the access path for position state; it is
also what feeds the `position` argument injected into strategies — see `STRATEGY.md` → Position
Awareness for that rule.

Note: keyed by `contract.symbol` (e.g. `"AAPL"`), not by `conId`. For most equity strategies
this is unambiguous. If the system ever trades instruments where the same symbol appears on
multiple exchanges or in multiple currencies, this key scheme will need revision.

---

## Database Tables

### `account_snapshots`

Point-in-time snapshots of the account summary, written on every `accountDownloadEnd` callback.

```sql
CREATE TABLE account_snapshots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account             TEXT    NOT NULL,
    cash_balance        REAL,
    net_liquidation     REAL,
    gross_position_value REAL,
    buying_power        REAL,
    excess_liquidity    REAL,
    maintenance_margin  REAL,
    initial_margin      REAL,
    realized_pnl        REAL,
    unrealized_pnl      REAL,
    snapshot_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

### `position_snapshots`

Point-in-time snapshots of individual positions, written on every `updatePortfolio` callback.
This creates a time series of position state — useful for PnL attribution and debugging.

```sql
CREATE TABLE position_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account         TEXT    NOT NULL,
    con_id          INTEGER,
    symbol          TEXT    NOT NULL,
    sec_type        TEXT    NOT NULL DEFAULT 'STK',
    currency        TEXT    NOT NULL DEFAULT 'USD',
    position        REAL    NOT NULL,
    market_price    REAL,
    market_value    REAL,
    average_cost    REAL,
    unrealized_pnl  REAL,
    realized_pnl    REAL,
    snapshot_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

### `orders`

One row per order submitted to IBKR. Written at order submission time; updated as `orderStatus`
callbacks arrive, or as `status='REJECTED'` from `ib_app.py::error()` if IBKR rejects the order at
submission-time validation (e.g. error 321, Read-Only API) — those never reach `orderStatus` at all.

`ib_order_id` resets to 1 on every Gateway restart, so distinct orders from different sessions
can share the same value. With several engine processes, each on its own API client connection,
this collision is routine rather than rare: each process mints its own `ib_order_id` sequence starting from 1, so **the same `ib_order_id` can
simultaneously belong to two different orders, one per process.** `client_id` (the placing API
client's connection id) disambiguates them; `(client_id, ib_order_id)` — not `ib_order_id` alone
— is the correlation key while a perm id is still unknown.
`get_order_db_id()` and `update_order_status_by_ib_id()` check `ib_perm_id` (globally
unique) first, falling back to `ib_order_id` scoped by a **required** `client_id` keyword only
to resolve the *initial* correlation before a perm id is known — and even then matching the most
recently created row with that pair, since a row is always inserted immediately before
`placeOrder()`, never any older row that happens to share it. `client_id` is required (not
defaulted) precisely so a forgotten call site fails loudly instead of silently doing an unscoped
lookup that could land on another process's order. `update_order_status_only()` (used by
`openOrder()`'s startup self-heal) patches just `status`/`ib_perm_id` without touching fill
bookkeeping fields it doesn't have data for.

`ib_app.py`'s `orderStatus`/`openOrder`/`execDetails` callbacks additionally filter on a
**foreign-callback check** (`IBApp._is_foreign_callback`): if the callback's own reported client
id doesn't match this connection's `self.clientId`, the write (and, for `openOrder`, the
in-memory `open_orders` registry update) is skipped and logged at debug. This defends against
Gateway's Master API Client ID potentially receiving callbacks for *every* connected client's
orders once a second engine process is running (which client holds the Master Client ID is a
GUI-only Gateway setting; see `IBKR_NOTES.md` → Client ID) — without it, the
non-owning process could overwrite the owning process's order row.

```sql
CREATE TABLE orders (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    ib_order_id         INTEGER,                    -- client-assigned orderId; nullable, not unique (IB assigns per-connection); resets to 1 on every Gateway restart
    ib_perm_id          INTEGER,                    -- IBKR permanent ID (set after submission) -- globally unique; the correlation key once known, see note above
    ib_parent_id        INTEGER,
    client_id           INTEGER,                    -- API client id that placed the order; nullable; scopes ib_order_id (see note above); rows predating the column backfilled to 0
    symbol              TEXT    NOT NULL,
    sec_type            TEXT    NOT NULL DEFAULT 'STK',
    action              TEXT    NOT NULL,           -- 'BUY' or 'SELL'
    order_type          TEXT    NOT NULL,           -- 'MKT', 'LMT', etc.
    tif                 TEXT    NOT NULL DEFAULT 'DAY',
    quantity            REAL    NOT NULL,
    limit_price         REAL,
    stop_price          REAL,
    trail_percent       REAL,
    trail_amount        REAL,
    outside_rth         INTEGER NOT NULL DEFAULT 0,
    status              TEXT    NOT NULL DEFAULT 'PENDING',
    filled_quantity     REAL    NOT NULL DEFAULT 0,
    remaining_quantity  REAL,
    avg_fill_price      REAL,
    last_fill_price     REAL,
    why_held            TEXT,
    strategy_name       TEXT,                       -- strategy name that originated the order
    trade_group_id      TEXT,                       -- logical trade this order belongs to (trades.trade_group_id); nullable
    role                TEXT    NOT NULL DEFAULT 'open' CHECK(role IN ('open', 'reduce')),  -- mirrors OrderRequest.role
    blocking            INTEGER NOT NULL DEFAULT 1,  -- mirrors OrderRequest.blocking (working-order guard)
    cancel_at           TEXT,                        -- absolute deadline for the cancel scheduler; NULL = never
    signal_id           INTEGER REFERENCES strategy_signals(id),  -- originating strategy_signals row; nullable, going-forward only
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

`trade_group_id` groups the N order rows of one logical trade. A single-symbol round
trip has two orders (entry + exit) sharing one id; a basket later shares one id across
all legs. It is **nullable** and applied **going forward only** — historical orders are
not backfilled, since reconstructing historical groups by matching buys/sells is lossy. The
write path stamps
it at submission (see `trades` below).

Rows that predate `role`/`blocking`/`cancel_at`/`signal_id`
(`database/trading.py::migrate_orders_role_cancel_signal`) are backfilled `role='open'`,
`blocking=1` — accurate, since no flatten-role or non-blocking order existed before them. `role`
exists for the intended "kill switch still lets flatten orders through" policy; it is recorded on
every order, but the `RiskGate`/`KillSwitchRule` bypass is **not yet wired** (see `RISK.md` →
Known Gaps). `role` does drive the working-order guard, which never suppresses a `'reduce'`
signal. `blocking` feeds the working-order guard
(`database/trading.py::has_open_blocking_order`, `run_live.py::_has_working_order`): a new
`blocking=True` signal for a symbol is suppressed while a non-terminal `blocking=True` order
for that (symbol, strategy_name, client_id) already exists; a non-blocking order (e.g. the
metronome's daily DAY-expiry probe) never blocks or is blocked. `cancel_at` is an
absolute ISO deadline (resolved from `OrderRequest.cancel_after_s` at placement time, not a
relative offset) so `orders/order_handler.py::cancel_due_orders` — checked once per live-loop
iteration — is restart-safe.

### `executions`

One row per execution (partial or full fill). Linked to `orders` via `order_id`. Written by
`execDetails` callback; commission fields updated by `commissionAndFeesReport`.

```sql
CREATE TABLE executions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER REFERENCES orders(id),
    ib_exec_id          TEXT    UNIQUE,             -- IBKR execution ID
    ib_order_id         INTEGER,
    client_id           INTEGER,                    -- API client id that owns the filled order; nullable; same scoping note as orders.client_id
    account             TEXT,
    symbol              TEXT    NOT NULL,
    sec_type            TEXT    NOT NULL DEFAULT 'STK',
    side                TEXT    NOT NULL,           -- 'BOT' or 'SLD' (IBKR convention)
    shares              REAL    NOT NULL,
    price               REAL    NOT NULL,
    cum_qty             REAL,
    avg_price           REAL,
    commission          REAL,
    commission_currency TEXT,
    realized_pnl        REAL,
    liquidation         INTEGER NOT NULL DEFAULT 0,
    exchange            TEXT,
    executed_at         TEXT    NOT NULL,
    note                TEXT,                         -- set only on a synthetic, non-fill row; NULL for every real fill
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

`note` (`database/trading.py::migrate_executions_note`) is going-forward only, with no backfill:
nothing before it needs labeling. Its one use is the synthetic `+999` BOT row (`executed_at`
2026-09-23T20:39Z) for IBKR's pre-existing 999-share QQQ paper demo-seed position, which had no
`orders` rows. That position was liquidated through the API; because
`get_recorded_net_position()` sums all-time executions with no baseline, the synthetic row keeps
recorded position equal to the broker's — `order_id=NULL` (no real order backs it) and
`ib_exec_id='manual-adj-qqq-999'` are the other two tells that distinguish it from a real fill in an
audit; `note` is the human-readable one.

### `trades`

One row per **logical trade** — the grouping concept that ties together the N order rows
(`orders.trade_group_id`) belonging to one position. A single-symbol round trip is one
`trades` row (its entry and exit orders share the `trade_group_id`); a basket later shares
one row across all legs. Written by `database/trading.py::assign_trade_group` at order
submission.

```sql
CREATE TABLE trades (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_group_id TEXT NOT NULL UNIQUE,        -- UUID shared by every order in the trade
    strategy_name  TEXT,
    symbols        TEXT NOT NULL,               -- single symbol now; comma-separated basket later
    side           TEXT,                        -- entry action: 'BUY' (long) or 'SELL' (short)
    quantity       REAL,                        -- entry quantity
    status         TEXT NOT NULL DEFAULT 'open' -- 'open' | 'closed' | 'partial' | 'broken'
                   CHECK(status IN ('open', 'closed', 'partial', 'broken')),
    opened_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    closed_at      TEXT
);
CREATE INDEX idx_trades_open ON trades(strategy_name, symbols, status);
```

**The table is the open-group registry.** On each order submission the write path
(`assign_trade_group`) looks up the open row for `(strategy_name, symbols)`:
- **no open row** → the order opens a new logical trade: a fresh UUID is minted and an
  `open` row is inserted (recording the entry `side`).
- **an open row exists** → the order joins it (the matching exit, or a same-direction
  scale-in) and reuses its `trade_group_id`.

**Close is fill-driven, not submission-driven.** A trade stays `open` until executions
confirm the group is flat: `save_execution` reconciles the group's net signed filled
shares (BOT positive, SLD negative) and transitions `open → closed` when they return to 0.
A partial exit leaves a non-zero net and keeps the trade `open`.

`partial` and `broken` are reserved for future multi-leg atomicity handling (a basket entry
with a rejected leg; the policy is undecided, see `ROADMAP.md` Backlog); nothing emits them yet.

### `market_data_bars`

Historical and live bar data stored by `market_data/`. Enables backtesting without re-fetching
from IBKR and provides a local history for signal computation on reconnect. `what_to_show` is
part of the unique key (TRADES vs ADJUSTED_LAST series coexist) — see `BACKTESTING.md` → Data
basis for the convention.

IBKR equity history is survivor-only — see `STRATEGY.md` → Instrument Universe Constraint for
why individual company shares are out of scope regardless of `what_to_show`.

```sql
CREATE TABLE market_data_bars (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol       TEXT NOT NULL,
    sec_type     TEXT NOT NULL DEFAULT 'STK',
    bar_size     TEXT NOT NULL,
    bar_datetime TEXT NOT NULL,
    open         REAL NOT NULL,
    high         REAL NOT NULL,
    low          REAL NOT NULL,
    close        REAL NOT NULL,
    volume       REAL,
    wap          REAL,
    bar_count    INTEGER,
    what_to_show TEXT NOT NULL DEFAULT 'TRADES',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(symbol, sec_type, bar_size, bar_datetime, what_to_show)
);
```

#### Write-path semantics

`database/market_data.py::upsert_bars` is the **single write boundary** for bar data. It
uses `INSERT ... ON CONFLICT DO UPDATE`, so a re-pull of the same window **overwrites** all
OHLCV/wap/bar_count fields on existing rows rather than silently retaining stale data. This
means any bar corruption (bad price, wrong volume) is self-healing on the next fetch of the
affected window — no manual intervention required.

For targeted force-refresh of a known-bad date range, `delete_bars_window(symbol, start, end,
...)` deletes all cached rows in `[start, end]` inclusive, scoped by symbol/bar_size/what_to_show.
After deletion, re-fetch from IBKR to repopulate.

`validate_bars(symbol, fresh_bars, ...)` compares cached bars against a reference pull and
returns per-field discrepancies (bar_datetime, field name, cached value, fresh value). Use
`python -m database.validate_cache SYMBOL WHAT_TO_SHOW [--fix]` to run validation against a
live IBKR pull.

All incoming `bar_datetime` values are normalized to canonical ISO 8601 at write time
(`_normalize_bar_datetime`) so the UNIQUE key dedups correctly regardless of caller format.

### `strategy_signals`

Every signal a strategy emits, including no-ops (`action IS NULL`). Linked to the resulting
order (if any) via `order_id` once that order is placed. Written by `run_live.py::process_bar`:
one row per emitted `OrderRequest`, or one no-op row per processed
bar when the strategy emits nothing, so the table is a complete per-bar record rather than
just a log of trades.

```sql
CREATE TABLE strategy_signals (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_name     TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    action            TEXT,                        -- 'BUY', 'SELL', or NULL for a no-op
    quantity          INTEGER,
    bar_datetime      TEXT,                         -- the bar's start (matches market_data_bars.bar_datetime)
    bar_close         REAL,
    executed          INTEGER NOT NULL DEFAULT 0,
    order_id          INTEGER REFERENCES orders(id),
    instance          TEXT,                         -- StrategyConfig.instance
    client_id         INTEGER,                      -- orders-connection client id that would place this signal's order
    bar_end           TEXT,                         -- bar start + bar_size (BarFeed's cursor unit); NULL for daily-bar instances
    decision_state    TEXT,                         -- JSON from BaseStrategy.decision_state() as of this bar
    suppressed_reason TEXT,                         -- set when a signal was produced but not submitted; NULL = no signal or a submitted one
    signal_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

`instance`/`client_id`/`bar_end`/`decision_state`/`suppressed_reason`
(`database/trading.py::migrate_strategy_signals_ledger_columns`) are going-forward only, with no
backfill. `decision_state` is this table's parity-job comparison surface — the live side's indicator snapshot to diff against a
backtest replay of the same bars. `suppressed_reason` is set by
`run_live.py::execute_trade`/`mark_signal_suppressed` for a signal that was produced but never
reached IBKR: `"blocking_order_open"` (the working-order guard), `"risk_gate_rejected"`,
or `"order_db_save_failed"`.

### `risk_latches` / `risk_latch_events`

Shared, persisted state for the sticky pre-trade risk rules (`risk/rules.py::KillSwitchRule`,
`DailyLossLimitRule`), so a trip survives a
process restart and is visible across every engine process sharing an account (two engine
processes writing concurrently is the SQLite migration-trigger condition documented above).
`risk_latches` holds current state, keyed by `(name, account, trading_date)`; `risk_latch_events`
is an append-only audit trail of every trip/reset, independent of whatever the current-state row
says now.

```sql
CREATE TABLE risk_latches (
    name         TEXT NOT NULL,
    account      TEXT NOT NULL DEFAULT '',
    trading_date TEXT NOT NULL DEFAULT '',   -- '' for non-date-scoped latches (kill switch)
    tripped      INTEGER NOT NULL DEFAULT 0,
    reason       TEXT,
    actor        TEXT,
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (name, account, trading_date)
);

CREATE TABLE risk_latch_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    account      TEXT NOT NULL DEFAULT '',
    trading_date TEXT NOT NULL DEFAULT '',
    event        TEXT NOT NULL,              -- 'trip' or 'reset'
    reason       TEXT,
    actor        TEXT NOT NULL DEFAULT 'system',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

The kill switch is scoped to `(name='kill_switch', account, trading_date='')` — never
date-scoped, so it stays tripped indefinitely until a manual reset. The daily loss limit is
scoped to `(name='daily_loss_limit', account, trading_date=<current ET date>)` — a new ET
trading date is simply a different, unwritten key, which is how the latch auto-expires with no
explicit expiry code (see `risk/latch_store.py::current_trading_date`, a calendar-only ET-date
computation, not `utils/market_calendar.py`'s exchange-holiday-aware calendar).

Both tables are new (not an `ALTER TABLE` on an existing table), so `initialize_db()` picks them
up via `schema.sql`'s `CREATE TABLE IF NOT EXISTS` with no migration function needed.

---

## Key Data Structures (Python)

### Bar (in-memory, from historicalData callback)

Currently stored as a plain dict in `self.historical_data`. The shape is:

```python
{
    "datetime":  str,    # IBKR date string — format varies by bar size and formatDate
                         # e.g. "1705318200" (epoch seconds) for intraday
                         #      "20240115 09:30:00 US/Eastern" for intraday under the
                         #        legacy formatDate=1 path (still supported for reads)
                         #      "20240115" for daily (always formatDate=1)
    "open":      float,
    "high":      float,
    "low":       float,
    "close":     float,
    "volume":    Decimal,
    "wap":       float,   # bar.average — volume-weighted avg price
    "bar_count": int,     # number of trades in the bar
}
```

When consuming bar data for strategy work, convert `datetime` to a proper `datetime` object.
`market_data/ibkr_client.py` requests intraday bars with `formatDate=2` (epoch seconds), so stored
timestamps are timezone-unambiguous regardless of Gateway version, unlike `formatDate=1`'s
label-dependent string. `DEFAULT_INTRADAY_TZ` is only a fallback for a label-less `formatDate=1`
intraday string, which the current Gateway does not send. Daily bars are unaffected (`formatDate=1`,
`"YYYYMMDD"`, no time component to disambiguate).

A completed **intraday** bar also has an implicit *end* time (`start + bar_size`), which is
the unit `market_data/bar_feed.py::BarFeed` tracks its cursor in and what
`strategy_signals.bar_end` records — distinct from `bar_datetime`/the dict's `"datetime"` key,
which is always the bar's *start*. See `STRATEGY.md` → State and Warm-Up for how a strategy
consumes this via the live loop.

### Contract (IBKR)

Use IBKR's `Contract` object from `ibapi.contract`. Minimum fields for a US equity:

```python
from ibapi.contract import Contract

contract = Contract()
contract.symbol   = "AAPL"
contract.secType  = "STK"
contract.currency = "USD"
contract.exchange = "SMART"   # IBKR smart routing
```

For futures or other instruments, additional fields (`lastTradeDateOrContractMonth`, `multiplier`,
`exchange`) must be set correctly. Define all contracts in `contracts/` — never inline them.

### Order (IBKR)

Use IBKR's `Order` object from `ibapi.order`. Minimum fields for a market order:

```python
from ibapi.order import Order

order = Order()
order.action        = "BUY"    # or "SELL"
order.orderType     = "MKT"
order.totalQuantity = 100
order.tif           = "DAY"    # time-in-force: DAY, GTC, IOC, etc.
```

Order construction should live in `orders/` only.

---

## Conventions

- All monetary values are stored as `REAL` (float) in USD unless otherwise noted.
- `bar_datetime` in `market_data_bars` is always stored as a canonical **ISO 8601** string —
  date-only (`"YYYY-MM-DD"`) for daily/weekly/monthly bars, full ISO (UTC-offset, e.g.
  `"2026-09-29T09:30:00+00:00"`) for intraday. `database/market_data.py::_normalize_bar_datetime`
  coerces every write (raw IBKR `"YYYYMMDD"` / `"YYYYMMDD  HH:MM:SS"[ TZ]` / a bare epoch-seconds
  digit string from `formatDate=2` / already-ISO) into this form so the UNIQUE key
  dedups correctly regardless of which `formatDate` fetched the row. `migrate_bar_datetimes()`
  (run by `initialize_db`) rewrites any legacy non-ISO rows and drops the duplicates they created.
- `executed_at` in `executions` uses the timestamp string from IBKR's `Execution.time` field,
  which is in the format `"YYYYMMDD  HH:MM:SS"` (note double space). Parse before storing if
  you want proper DATETIME indexing.
- IBKR uses `1e308` as a sentinel for "not available" on float fields in `CommissionAndFeesReport`.
  This is already handled in `commissionAndFeesReport()` — store `None` when the value is `>= 1e308`.
- `side` in `executions` follows IBKR convention: `"BOT"` (bought) and `"SLD"` (sold).
  In `orders`, use `"BUY"` and `"SELL"` to match IBKR's `Order.action` field.

  ---

  ## Continuous-contract construction (diversified-trend futures)

Two series per instrument; NOT interchangeable.

1. Signal series — ratio (proportional) back-adjusted. At each roll, scale prior
   history by (new_price / old_price) on the roll date so % returns are continuous
   across the splice. Signals (sign of trailing 6–12m return) use this series only.
   Ratio-adjusted returns are anchor-invariant — pct_change is unchanged by which
   contract anchors the series, so the series can be built on IS-only now and
   extended to OOS later without revising any IS signal value. Never additive/Panama
   adjust (distorts back-history % returns; can go negative — cf. WTI 2020).

2. PnL series — actual contracts, explicit rolls. Hold the designated contract at
   real prices. On a roll, close the expiring leg and open the next at their real
   settles, booking the actual calendar spread (roll yield = real PnL) plus two legs
   of commission + slippage. Roll yield appears here once, via the actual roll — do
   NOT also apply adjusted-series returns to PnL (double-count).

Roll trigger (Stage 0): deterministic calendar.
- Financials (ES, 6E, 6J, 6A): roll ~5 business days before last-trade-date.
- Deliverable commodities (CL, ZN, GC, HG): roll a few days before first-notice-date so
  delivery is never risked.
Deterministic ⇒ point-in-time, reproducible, no OI/volume dependence. OI-crossover
is a Stage-1 refinement, not built now.

Execution: trades fill next-session open (Fri signal → Mon open); rolls book at
roll-date settle (mismatch immaterial at multi-week horizon). Apply identically
across sources; parity-check if IBKR + a vendor are mixed.

## Other (unsure the best section for this to live in)
Evaluation is regime-segmented, NOT pooled. Do not report a single full-sample
Sharpe as the headline.
- Base case (conservative): 2011–2019 trend drought. If the strategy can't survive
  this, it's not viable regardless of full-sample numbers.
- Stress checks: 2020 (COVID) and 2022 (inflation/rates) — confirm crisis-convexity
  behavior shows up in-sample.
- Anchor expected Sharpe / DD priors on the drought decade, not the pooled average.
- Inspect WHERE PnL originates (e.g. is rates PnL a non-repeatable secular-bull
  artifact?), not just how much.

Databento pulls persisted as raw .dbn.zst (immutable source-of-truth, re-derivable
without re-billing) → parsed via the official client (.to_df(), correct fixed-point
price + ns-timestamp handling) → SQLite market_data cache (research layer). CSV/JSON
only as derived artifacts, never the primary store.

## Treasury Auction and ZN Raw Stores (research layer)

Both are git-ignored and written by `research/killed/treasury_auction_cycle/`.

- `data/raw/treasury/`: Treasury Fiscal Data `auctions_query` JSON for Notes and Bonds
  (`auctions_pull.py pull`), sha256 in `MANIFEST.json`. `auctions_pull.load()` returns one row
  per auction with `announce_date`, `offering_amt`, and a `cluster` (`mid` for 3/10/30-year,
  `end` for 2/5/7-year; the 20-year is `other`). `term` is the auction's own tenor
  (`nominal_tenor`: remaining maturity rounded to the nearest standard tenor), not
  `original_security_term`, which is the tenor the reopened security was first issued at.
  Dropped at load: offerings under $1B (test auctions), TIPS (`inflation_index_security`) and
  2-year FRNs (`floating_rate`), all of which share the Note/Bond types. `pit_check.anchors()`
  groups auctions into clusters by contiguity (gap over 4 calendar days starts a new one).
- `data/raw/databento/zn/`: GLBX.MDP3 `ZN.FUT` `ohlcv-1d`, `statistics` and `definition`
  as `.dbn.zst`, one file per year for the last two (`databento_pull.py`), sha256 in
  `MANIFEST.json`, verified by `zn_check.py`. Load rules: the daily bars are UTC days, not CME
  trade dates, so price series come from settlements (`stat_type` 3, keyed by `ts_ref`);
  the parent query also returns user-defined spreads, filter to `^ZN[HMUZ]\d$`; a contract is
  `(raw_symbol, expiration)` because one-digit years repeat each decade; definitions hold
  one-day-apart expiry revisions; some settle records are `0.0` placeholders.

- `data/raw/fomc/`, `data/raw/macro/`: Fed FOMC pages as fetched, and FRED release dates for CPI
  (10) and Employment Situation (50), loaded by `research/killed/treasury_auction_cycle/macro_calendar.py`
  (`load_fomc`, `headline`). FRED lists non-headline revision events under the same releases;
  `headline` keeps the real print. Unscheduled FOMC events are flagged and are not point-in-time.

## Cboe Raw Store (research layer)

Under `data/raw/cboe/` (git-ignored), written by `research/killed/vix_roll_carry/cboe_pull.py pull`,
which never re-downloads or overwrites a file already on disk:

- `vx_archive/CFE_<month code><yy>_VX.csv`: monthly VX contracts expiring 2004-05 to 2013-06.
- `vx_current/VX_<expiry>.csv`: monthly VX contracts expiring 2013-01 onward, named by
  `vx_product_list.json` (the one file refreshed on each pull). Weeklies are not stored.
- `indices/VIX_History_<pull date>.csv`: the VIX index history, one snapshot per pull day.
- `MANIFEST.json`: sha256 and size per file; a pull aborts if a stored contract file changed.

Known defects, handled at load time rather than edited in the raw files: the current-format
files have zero settles for every contract from 2013-01-02 to 2013-05-17 (the archive has them;
the archive takes precedence on overlap). Archive prices before 2007-03-26 are on the old ×10
scale. See `research/killed/research_notes/RESEARCH_WORKFLOW_vix_roll_carry.md` §2.3.

## Equity Caches (research layer)

Under `data/cached_equity_data/` (git-ignored, reconstructible, copied between machines by hand;
there is no code in this repo that downloads them):

- `daily_closes/`: Databento EQUS.SUMMARY ohlcv-1d reduced to `bars.parquet`
  (`symbol, date, close_adj, close_split, raw_close, dollar_volume`; close-only),
  `definitions.parquet` (`symbol, first_date, last_date`) and `manifest.json`. 2024-07-01 to
  2026-07-24, ~15.9k symbols **including delisted and renamed ones**. Days with no trade are
  stored as all-zero rows (`dollar_volume` 0) and must be masked, not read as prices.
  `close_split` is split-adjusted (comparable to IBKR `TRADES`); `close_adj` is also
  dividend-adjusted (comparable to `ADJUSTED_LAST`).
- `corp_actions/`: per-ticker `<SYM>.splits.parquet` and `<SYM>.dividends.parquet` with
  `historical_adjustment_factor`, plus `manifest.json`.

- `ibkr_daily/` (written by `research/killed/stress_residual_reversal/ibkr_daily_pull.py`):
  `candidates.csv` (cache symbols ranked by peak 252-day median dollar volume), `types.csv`
  (IBKR `stockType`, `conId`, per symbol, scanned in rank order until 1,000 COMMON), and
  `bars/<SYM>.parquet` (longest-available `TRADES` daily bars with raw IBKR volume; an empty file
  marks a name IBKR did not serve; it is written only after a later fetch succeeds, since a
  timeout and a rejected request look identical, and 3 consecutive misses abort the pull
  unmarked as an assumed outage). `universe_eligible.parquet` / `universe_diag.csv` are the
  month-start membership table and per-rule survivor counts from `universe_build.py`.

Only two years deep, so these supplement IBKR daily history rather than replace it.

## Futures Research Database

Separate SQLite at `data/futures_research.db` (research layer only, not
production). Built by `python -m research.killed.diversified_trend.build_continuous`
from raw Databento .dbn.zst files. Schema:

**Rebuild:** fully reconstructible, no re-billing required — this file is a derived
cache, not a source. To rebuild from scratch:
1. Confirm the raw files under `data/raw/databento/` are intact against
   `data/raw/MANIFEST` (per-file SHA-256, vendor-verified at pull time).
2. Delete the existing `data/futures_research.db` (or point elsewhere).
3. Re-run `python -m research.killed.diversified_trend.build_continuous` (needs
   `requirements-research.txt` installed).
See `DEPLOYMENT.md` §6.4 for how this fits the broader authoritative /
reconstructible / irreplaceable data classification.

### `futures_contracts`
Contract metadata: raw_symbol, root, expiration, delivery_month, multiplier,
tick_size. One row per unique (raw_symbol, expiration) — same raw_symbol can
appear in different decades (CME single-digit year codes cycle every 10 years).

### `futures_settlements`
Daily settlement prices: (raw_symbol, trade_date, settlement). Source:
Databento statistics schema, stat_type=3 (SETTLEMENT_PRICE), last record per
symbol per date (most final/official value).

### `futures_roll_calendar`
Roll events: (root, roll_date, from_symbol, to_symbol). Deterministic calendar
rolls: cash-settled/FX (ES, 6E, 6J, 6A) roll 5 bdays before expiry;
deliverables (ZN, GC, HG) roll 3 bdays before first-notice; CL rolls 5 bdays
before expiry (expiry is already well before delivery month).

### `futures_continuous`
Two continuous series per instrument per date: signal_price (ratio-adjusted,
for computing trend signals) and pnl_daily_usd (actual settle-to-settle dollar
PnL per contract, for portfolio accounting). Columns: root, trade_date,
active_symbol, raw_settle, signal_price, pnl_daily_usd, is_roll, sample
(WARMUP / IS / OOS).
