-- ============================================================
-- PaperStreet Trading Database Schema
-- ============================================================

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- ------------------------------------------------------------
-- Market Data Bars (Historical OHLCV)
-- Keyed by symbol+sec_type+bar_size+datetime+what_to_show.
-- Write path uses ON CONFLICT DO UPDATE so re-fetching the
-- same range overwrites stale data (not INSERT OR IGNORE).
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS market_data_bars (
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

CREATE INDEX IF NOT EXISTS idx_market_data_lookup
    ON market_data_bars(symbol, sec_type, bar_size, bar_datetime);

-- ------------------------------------------------------------
-- Orders (submissions to IBKR)
-- ib_order_id is assigned by IB; id is our local PK.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orders (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    ib_order_id        INTEGER,
    ib_perm_id         INTEGER,
    ib_parent_id       INTEGER,
    -- The API client ID that placed this order. Nullable, not UNIQUE with
    -- ib_order_id: IBKR resets ib_order_id to 1 on every Gateway restart, so
    -- (client_id, ib_order_id) legitimately repeats across days by design.
    -- Pre-Phase-2 history is backfilled to 0 (see migrate_orders_client_id).
    client_id          INTEGER,
    symbol             TEXT NOT NULL,
    sec_type           TEXT NOT NULL DEFAULT 'STK',
    action             TEXT NOT NULL CHECK(action IN ('BUY', 'SELL')),
    order_type         TEXT NOT NULL,
    tif                TEXT NOT NULL DEFAULT 'DAY',
    quantity           REAL NOT NULL,
    limit_price        REAL,
    stop_price         REAL,
    trail_percent      REAL,
    trail_amount       REAL,
    outside_rth        INTEGER NOT NULL DEFAULT 0,
    status             TEXT NOT NULL DEFAULT 'PENDING',
    filled_quantity    REAL NOT NULL DEFAULT 0,
    remaining_quantity REAL,
    avg_fill_price     REAL,
    last_fill_price    REAL,
    why_held           TEXT,
    strategy_name      TEXT,
    -- Nullable link to the logical trade (trades.trade_group_id) this order belongs
    -- to. One logical trade = N order rows sharing a trade_group_id. Going-forward
    -- only: historical orders are not backfilled (reconstructing past groups
    -- by matching buys/sells is lossy), so the column stays nullable.
    trade_group_id     TEXT,
    -- 'open' (may increase exposure) or 'reduce' (only ever flattens) — mirrors
    -- OrderRequest.role (strategy/signal.py). Drives the kill-switch-allows-
    -- flatten exception and the working-order guard. Rows that predate this
    -- column are backfilled to 'open' (accurate: no flatten-role concept
    -- existed before it).
    role               TEXT NOT NULL DEFAULT 'open' CHECK(role IN ('open', 'reduce')),
    -- Whether a working (non-terminal) copy of this order should suppress a new
    -- same-symbol 'open'-role signal (the working-order guard). Mirrors
    -- OrderRequest.blocking. Rows that predate this column are backfilled to 1
    -- (accurate: the earlier same-action dedup treated every order as
    -- blocking).
    blocking           INTEGER NOT NULL DEFAULT 1,
    -- ISO timestamp at which the live loop's DB-driven cancel scheduler should
    -- cancel this order if it is still non-terminal. NULL = never auto-cancel.
    -- Mirrors OrderRequest.cancel_after_s, resolved to an absolute deadline at
    -- placement time so the scheduler is restart-safe.
    cancel_at          TEXT,
    -- Nullable link to the strategy_signals row that produced this
    -- order — the parity job's comparison surface. Going-forward only, like
    -- trade_group_id above.
    signal_id          INTEGER REFERENCES strategy_signals(id),
    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_orders_ib_order_id  ON orders(ib_order_id);
CREATE INDEX IF NOT EXISTS idx_orders_symbol       ON orders(symbol, created_at);
CREATE INDEX IF NOT EXISTS idx_orders_trade_group  ON orders(trade_group_id);
CREATE INDEX IF NOT EXISTS idx_orders_client_ib_order_id ON orders(client_id, ib_order_id);
CREATE INDEX IF NOT EXISTS idx_orders_cancel_at    ON orders(cancel_at) WHERE cancel_at IS NOT NULL;

-- ------------------------------------------------------------
-- Trades (logical trades / trade groups)
-- One row per logical trade. A single-symbol round trip is one trades row
-- (entry order + exit order share its trade_group_id); a basket later shares one
-- row across all legs. The trades table is the open-group registry: the write
-- path looks up the open row for (strategy_name, symbols) to decide whether a new
-- order opens a new group or joins the open one. status transitions open->closed
-- when executions confirm the group is flat (net filled shares return to 0).
-- 'partial'/'broken' are reserved for future multi-leg atomicity handling
-- (policy undecided; see docs/ROADMAP.md Backlog) — nothing emits them yet.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trades (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_group_id TEXT NOT NULL UNIQUE,        -- UUID shared by every order in the trade
    strategy_name  TEXT,
    symbols        TEXT NOT NULL,               -- single symbol now; comma-separated basket later
    side           TEXT CHECK(side IN ('BUY', 'SELL')),  -- entry action (long vs short)
    quantity       REAL,                        -- entry quantity
    status         TEXT NOT NULL DEFAULT 'open'
                   CHECK(status IN ('open', 'closed', 'partial', 'broken')),
    opened_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    closed_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_trades_open
    ON trades(strategy_name, symbols, status);

-- ------------------------------------------------------------
-- Executions (fills returned by execDetails callback)
-- ib_exec_id is globally unique per fill from IB.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS executions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER REFERENCES orders(id),
    ib_exec_id          TEXT UNIQUE,
    ib_order_id         INTEGER,
    -- The API client ID that owns the order this fill belongs to. See the
    -- matching column on orders for the reset/backfill notes.
    client_id           INTEGER,
    account             TEXT,
    symbol              TEXT NOT NULL,
    sec_type            TEXT NOT NULL DEFAULT 'STK',
    side                TEXT NOT NULL CHECK(side IN ('BOT', 'SLD')),
    shares              REAL NOT NULL,
    price               REAL NOT NULL,
    cum_qty             REAL,
    avg_price           REAL,
    commission          REAL,
    commission_currency TEXT,
    realized_pnl        REAL,
    liquidation         INTEGER NOT NULL DEFAULT 0,
    exchange            TEXT,
    executed_at         TEXT NOT NULL,
    -- Set only on a synthetic, non-fill row (e.g. the QQQ 999-share
    -- demo-position baseline correction) -- NULL for every real IBKR fill, so the row is
    -- clearly labeled rather than looking like a real trade in a future audit.
    note                TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_executions_symbol ON executions(symbol, executed_at);

-- ------------------------------------------------------------
-- Position Snapshots
-- Periodic snapshots from updatePortfolio() callbacks.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS position_snapshots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account        TEXT NOT NULL,
    con_id         INTEGER,
    symbol         TEXT NOT NULL,
    sec_type       TEXT NOT NULL DEFAULT 'STK',
    currency       TEXT NOT NULL DEFAULT 'USD',
    position       REAL NOT NULL,
    market_price   REAL,
    market_value   REAL,
    average_cost   REAL,
    unrealized_pnl REAL,
    realized_pnl   REAL,
    snapshot_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_position_snapshots
    ON position_snapshots(account, symbol, snapshot_at);

-- ------------------------------------------------------------
-- Account Snapshots
-- Periodic snapshots from updateAccountValue() callbacks.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS account_snapshots (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    account              TEXT NOT NULL,
    cash_balance         REAL,
    net_liquidation      REAL,
    gross_position_value REAL,
    buying_power         REAL,
    excess_liquidity     REAL,
    maintenance_margin   REAL,
    initial_margin       REAL,
    realized_pnl         REAL,
    unrealized_pnl       REAL,
    snapshot_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_account_snapshots
    ON account_snapshots(account, snapshot_at);

-- ------------------------------------------------------------
-- Strategy Signals
-- Every signal (including None / no-op) emitted by a strategy.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS strategy_signals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_name   TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    action          TEXT CHECK(action IN ('BUY', 'SELL')),
    quantity        INTEGER,
    bar_datetime    TEXT,
    bar_close       REAL,
    executed        INTEGER NOT NULL DEFAULT 0,
    order_id        INTEGER REFERENCES orders(id),
    -- Config instance name (utils/engine_config.py::StrategyConfig.instance)
    -- and the orders-connection client id that (would) place this signal's
    -- order — lets the nightly parity job and any multi-instance query scope
    -- to one running engine process without joining through orders.
    instance        TEXT,
    client_id       INTEGER,
    -- The bar's *end* time (start + bar_size), matching BarFeed's cursor
    -- semantics (market_data/bar_feed.py) — distinct from bar_datetime, which
    -- is the bar's start and predates the intraday bar feed.
    bar_end         TEXT,
    -- JSON snapshot from BaseStrategy.decision_state() as of this bar — the
    -- nightly parity job's live-vs-backtest comparison surface.
    decision_state  TEXT,
    -- Set when a signal was produced but not submitted (working-order guard,
    -- risk-gate rejection, ...); NULL means either no signal (action IS NULL)
    -- or a signal that was submitted.
    suppressed_reason TEXT,
    signal_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_strategy_signals
    ON strategy_signals(strategy_name, symbol, signal_at);
CREATE INDEX IF NOT EXISTS idx_strategy_signals_instance
    ON strategy_signals(instance, bar_end);

-- ------------------------------------------------------------
-- Risk Latches
-- Shared, persisted state for sticky risk-gate rules (kill switch, daily
-- loss limit) so a trip survives a process restart and is visible across
-- every engine process sharing an account (several engine processes are
-- the concurrent-writer trigger documented in DATA_MODEL.md's SQLite
-- migration section).
-- trading_date is '' for latches that are not date-scoped: the kill switch
-- never auto-expires, while the daily loss limit is scoped to one ET
-- trading date and a new date is simply a new, untripped row -- no expiry
-- logic needed.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS risk_latches (
    name         TEXT NOT NULL,
    account      TEXT NOT NULL DEFAULT '',
    trading_date TEXT NOT NULL DEFAULT '',
    tripped      INTEGER NOT NULL DEFAULT 0,
    reason       TEXT,
    actor        TEXT,
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (name, account, trading_date)
);

-- ------------------------------------------------------------
-- Risk Latch Events (append-only audit trail)
-- One row per trip/reset, independent of risk_latches' current-state row --
-- kept even after a later event overwrites that row's state.
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS risk_latch_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    account      TEXT NOT NULL DEFAULT '',
    trading_date TEXT NOT NULL DEFAULT '',
    event        TEXT NOT NULL CHECK(event IN ('trip', 'reset')),
    reason       TEXT,
    actor        TEXT NOT NULL DEFAULT 'system',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_risk_latch_events
    ON risk_latch_events(name, account, trading_date, created_at);

