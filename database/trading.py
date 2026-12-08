import uuid
from typing import Optional
from .db import get_connection

# Order statuses that mean "this order can no longer receive fills or be
# cancelled" — an order in any other status (including our own default
# 'PENDING' before the first orderStatus callback) is still "working" for the
# cancel scheduler and the working-order guard.
TERMINAL_ORDER_STATUSES = ("Filled", "Cancelled", "ApiCancelled", "Inactive", "REJECTED")


def save_order(
    symbol: str,
    action: str,
    order_type: str,
    quantity: float,
    sec_type: str = "STK",
    tif: str = "DAY",
    limit_price: Optional[float] = None,
    stop_price: Optional[float] = None,
    trail_percent: Optional[float] = None,
    trail_amount: Optional[float] = None,
    outside_rth: bool = False,
    ib_order_id: Optional[int] = None,
    ib_parent_id: Optional[int] = None,
    strategy_name: Optional[str] = None,
    trade_group_id: Optional[str] = None,
    client_id: Optional[int] = None,
    role: str = "open",
    blocking: bool = True,
    cancel_at: Optional[str] = None,
    signal_id: Optional[int] = None,
) -> int:
    """Insert a new order row and return its local primary key."""
    sql = """
        INSERT INTO orders
            (symbol, sec_type, action, order_type, tif, quantity,
             limit_price, stop_price, trail_percent, trail_amount,
             outside_rth, ib_order_id, ib_parent_id, remaining_quantity, strategy_name,
             trade_group_id, client_id, role, blocking, cancel_at, signal_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    with get_connection() as conn:
        cur = conn.execute(sql, (
            symbol, sec_type, action, order_type, tif, quantity,
            limit_price, stop_price, trail_percent, trail_amount,
            1 if outside_rth else 0,
            ib_order_id, ib_parent_id, quantity, strategy_name,
            trade_group_id, client_id, role, 1 if blocking else 0, cancel_at, signal_id,
        ))
        return cur.lastrowid


def assign_trade_group(
    strategy_name: Optional[str],
    symbol: str,
    action: str,
    quantity: Optional[float] = None,
) -> str:
    """Return the trade_group_id an order for (strategy, symbol) belongs to, minting one if needed.

    The `trades` table is the open-group registry. If there is no open trade for
    (strategy_name, symbol), this order opens a new logical trade: a fresh UUID is
    minted and an `open` trades row is inserted (recording the entry side). If an
    open trade already exists, the order joins it (an exit, or a same-direction
    scale-in) and its existing id is returned — the open->closed transition is
    *not* made here; it is driven by fill reconciliation in `save_execution` once
    the group's net filled shares return to 0.

    `strategy_name` is matched with `IS` so None-keyed (strategy-less) orders group
    correctly too.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT trade_group_id FROM trades "
            "WHERE strategy_name IS ? AND symbols = ? AND status = 'open' "
            "ORDER BY id DESC LIMIT 1",
            (strategy_name, symbol),
        ).fetchone()
        if row is not None:
            return row["trade_group_id"]

        group_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO trades (trade_group_id, strategy_name, symbols, side, quantity) "
            "VALUES (?, ?, ?, ?, ?)",
            (group_id, strategy_name, symbol, action, quantity),
        )
        return group_id


def update_order_status(
    order_id: int,
    status: str,
    filled_quantity: float = 0,
    remaining_quantity: Optional[float] = None,
    avg_fill_price: Optional[float] = None,
    last_fill_price: Optional[float] = None,
    ib_perm_id: Optional[int] = None,
    why_held: Optional[str] = None,
) -> None:
    """Update an order's status from an orderStatus() callback."""
    sql = """
        UPDATE orders SET
            status             = ?,
            filled_quantity    = ?,
            remaining_quantity = ?,
            avg_fill_price     = ?,
            last_fill_price    = ?,
            ib_perm_id         = COALESCE(?, ib_perm_id),
            why_held           = ?,
            updated_at         = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
    """
    with get_connection() as conn:
        conn.execute(sql, (
            status, filled_quantity, remaining_quantity,
            avg_fill_price, last_fill_price, ib_perm_id, why_held, order_id,
        ))


def save_execution(
    symbol: str,
    side: str,
    shares: float,
    price: float,
    executed_at: str,
    ib_exec_id: Optional[str] = None,
    ib_order_id: Optional[int] = None,
    order_id: Optional[int] = None,
    account: Optional[str] = None,
    sec_type: str = "STK",
    cum_qty: Optional[float] = None,
    avg_price: Optional[float] = None,
    commission: Optional[float] = None,
    commission_currency: Optional[str] = None,
    realized_pnl: Optional[float] = None,
    liquidation: bool = False,
    exchange: Optional[str] = None,
    client_id: Optional[int] = None,
    note: Optional[str] = None,
) -> int:
    """Record a fill from an execDetails() + commissionAndFeesReport() callback. Idempotent on ib_exec_id.

    `note` is for a synthetic, non-fill execution row only (e.g. the QQQ
    demo-seed baseline-correction row; see docs/DATA_MODEL.md) -- real
    fills from the IBKR callback path never set it.
    """
    sql = """
        INSERT OR IGNORE INTO executions
            (order_id, ib_exec_id, ib_order_id, account, symbol, sec_type,
             side, shares, price, cum_qty, avg_price,
             commission, commission_currency, realized_pnl, liquidation, exchange, executed_at,
             client_id, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    with get_connection() as conn:
        cur = conn.execute(sql, (
            order_id, ib_exec_id, ib_order_id, account, symbol, sec_type,
            side, shares, price, cum_qty, avg_price,
            commission, commission_currency, realized_pnl,
            1 if liquidation else 0, exchange, executed_at, client_id, note,
        ))
        # Only reconcile on a genuinely new fill (INSERT OR IGNORE makes this
        # idempotent: a duplicate ib_exec_id changes nothing and rowcount is 0).
        if cur.rowcount:
            _reconcile_trade_on_fill(conn, order_id, ib_order_id, client_id)
        return cur.lastrowid


def _reconcile_trade_on_fill(conn, order_id, ib_order_id, client_id=None) -> None:
    """Close the fill's trade group once its net filled shares return to flat.

    A logical trade is `open` from entry submission. Each fill moves the group's
    net signed filled shares (BOT positive, SLD negative); when they sum back to 0
    the round trip is complete and the trades row transitions open->closed. Partial
    exits leave a non-zero net and keep it open. Runs inside the execution insert's
    transaction so the fill and the close are atomic.

    `client_id` scopes the `ib_order_id`-only fallback lookup (see
    get_order_db_id's docstring on why ib_order_id alone isn't unique across
    Gateway restarts/processes); it's unused when `order_id` already resolves
    the group via the orders table's own primary key.
    """
    group_id = None
    if order_id is not None:
        r = conn.execute("SELECT trade_group_id FROM orders WHERE id = ?", (order_id,)).fetchone()
        group_id = r["trade_group_id"] if r else None
    if group_id is None and ib_order_id is not None:
        r = conn.execute(
            "SELECT trade_group_id FROM orders WHERE ib_order_id = ? AND client_id IS ? "
            "ORDER BY id DESC LIMIT 1",
            (ib_order_id, client_id),
        ).fetchone()
        group_id = r["trade_group_id"] if r else None
    if group_id is None:
        return

    net = conn.execute(
        "SELECT COALESCE(SUM(CASE e.side WHEN 'BOT' THEN e.shares ELSE -e.shares END), 0) "
        "FROM executions e JOIN orders o ON o.id = e.order_id "
        "WHERE o.trade_group_id = ?",
        (group_id,),
    ).fetchone()[0]
    if net == 0:
        conn.execute(
            "UPDATE trades SET status = 'closed', "
            "closed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE trade_group_id = ? AND status = 'open'",
            (group_id,),
        )


def migrate_orders_trade_group() -> bool:
    """Add orders.trade_group_id to a pre-Phase-2 database. Idempotent; returns True if it ran.

    CREATE TABLE IF NOT EXISTS in schema.sql does not alter an existing `orders`
    table, so an established database needs the column added explicitly. Fresh
    databases already have it from the schema and this is a no-op.
    """
    with get_connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
        if "trade_group_id" in cols:
            return False
        conn.execute("ALTER TABLE orders ADD COLUMN trade_group_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orders_trade_group ON orders(trade_group_id)"
        )
        return True


def migrate_orders_client_id() -> bool:
    """Add client_id to orders/executions on a pre-Phase-2 database. Idempotent; returns True if it ran.

    Backfills existing rows to 0 -- accurate, since every order placed
    before this column existed went through the single ORDERS_CLIENT_ID=0
    connection. Fresh databases already have the
    column from schema.sql and this is a no-op.
    """
    with get_connection() as conn:
        orders_cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
        executions_cols = [r[1] for r in conn.execute("PRAGMA table_info(executions)").fetchall()]
        ran = False
        if "client_id" not in orders_cols:
            conn.execute("ALTER TABLE orders ADD COLUMN client_id INTEGER")
            conn.execute("UPDATE orders SET client_id = 0 WHERE client_id IS NULL")
            ran = True
        if "client_id" not in executions_cols:
            conn.execute("ALTER TABLE executions ADD COLUMN client_id INTEGER")
            conn.execute("UPDATE executions SET client_id = 0 WHERE client_id IS NULL")
            ran = True
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orders_client_ib_order_id "
            "ON orders(client_id, ib_order_id)"
        )
        return ran


def migrate_orders_role_cancel_signal() -> bool:
    """Add role/blocking/cancel_at/signal_id to orders on a pre-Phase-6 database.

    Idempotent; returns True if it ran. Backfills role='open', blocking=1 for
    all existing rows -- accurate, since no flatten-role or non-blocking-order
    concept existed before these columns. Fresh
    databases already have these columns from schema.sql and this is a no-op.
    """
    with get_connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
        ran = False
        if "role" not in cols:
            conn.execute("ALTER TABLE orders ADD COLUMN role TEXT NOT NULL DEFAULT 'open'")
            ran = True
        if "blocking" not in cols:
            conn.execute("ALTER TABLE orders ADD COLUMN blocking INTEGER NOT NULL DEFAULT 1")
            ran = True
        if "cancel_at" not in cols:
            conn.execute("ALTER TABLE orders ADD COLUMN cancel_at TEXT")
            ran = True
        if "signal_id" not in cols:
            conn.execute("ALTER TABLE orders ADD COLUMN signal_id INTEGER REFERENCES strategy_signals(id)")
            ran = True
        if ran:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_orders_cancel_at ON orders(cancel_at) "
                "WHERE cancel_at IS NOT NULL"
            )
        return ran


def migrate_strategy_signals_ledger_columns() -> bool:
    """Add instance/client_id/bar_end/decision_state/suppressed_reason to
    strategy_signals on a pre-Phase-6 database. Idempotent; returns True if it
    ran. No backfill -- these columns are going-forward only (pre-Phase-6 rows
    simply read as NULL, same convention as orders.trade_group_id).
    """
    with get_connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(strategy_signals)").fetchall()]
        ran = False
        for name, ddl in (
            ("instance", "TEXT"),
            ("client_id", "INTEGER"),
            ("bar_end", "TEXT"),
            ("decision_state", "TEXT"),
            ("suppressed_reason", "TEXT"),
        ):
            if name not in cols:
                conn.execute(f"ALTER TABLE strategy_signals ADD COLUMN {name} {ddl}")
                ran = True
        if ran:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_strategy_signals_instance "
                "ON strategy_signals(instance, bar_end)"
            )
        return ran


def migrate_executions_note() -> bool:
    """Add executions.note to a database that predates it. Idempotent; returns
    True if it ran. No backfill -- going-forward only, same convention as
    the other nullable additive columns above. Exists so a synthetic,
    non-fill execution row (e.g. the QQQ 999-share demo-seed
    baseline correction) is clearly labeled
    rather than looking like a real fill in a future audit.
    """
    with get_connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(executions)").fetchall()]
        if "note" in cols:
            return False
        conn.execute("ALTER TABLE executions ADD COLUMN note TEXT")
        return True


def get_orders_due_for_cancel(client_id: int, now_iso: str) -> list[dict]:
    """Non-terminal orders for `client_id` whose cancel_at deadline has passed.

    Checked once per live-loop iteration -- restart-safe because cancel_at is persisted, so a process restart
    just re-evaluates the same deadline on its next iteration rather than
    losing it. `now_iso` is injected (database.db.now_iso()) so this is
    deterministic in tests.
    """
    placeholders = ",".join("?" for _ in TERMINAL_ORDER_STATUSES)
    sql = f"""
        SELECT id, ib_order_id, symbol, status, cancel_at
        FROM orders
        WHERE client_id IS ? AND cancel_at IS NOT NULL AND cancel_at <= ?
              AND status NOT IN ({placeholders})
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (client_id, now_iso, *TERMINAL_ORDER_STATUSES)).fetchall()
    return [dict(r) for r in rows]


def has_open_blocking_order(symbol: str, strategy_name: Optional[str], client_id: int) -> bool:
    """True if a non-terminal, blocking order already exists for (symbol,
    strategy_name, client_id) -- the working-order guard. A non-blocking order (e.g. the metronome's DAY
    probe) never counts here, by design.

    DB-only: the caller (run_live.py) additionally consults the connection's
    own in-memory `open_orders` (populated by reqOpenOrders() at startup) so a
    dropped DB write never leaves a duplicate-order gap.
    """
    placeholders = ",".join("?" for _ in TERMINAL_ORDER_STATUSES)
    sql = f"""
        SELECT 1 FROM orders
        WHERE symbol = ? AND strategy_name IS ? AND client_id IS ?
              AND blocking = 1 AND status NOT IN ({placeholders})
        LIMIT 1
    """
    with get_connection() as conn:
        row = conn.execute(sql, (symbol, strategy_name, client_id, *TERMINAL_ORDER_STATUSES)).fetchone()
    return row is not None


def get_working_reduce_quantity(symbol: str, action: str) -> float:
    """Unfilled quantity of every non-terminal `role='reduce'` order on `symbol`
    with the same `action` -- the share of the position already claimed by
    exits in flight (`risk/rules.py::ReduceValidationRule`).

    Across all clients and strategies, because the broker position is
    account-wide. Same-side only: an opposite-side reduce cannot be closing the
    current position, and counting it would only block a legitimate exit.
    A NULL `remaining_quantity` falls back to quantity minus filled.
    """
    placeholders = ",".join("?" for _ in TERMINAL_ORDER_STATUSES)
    sql = f"""
        SELECT COALESCE(SUM(COALESCE(remaining_quantity,
                                     quantity - COALESCE(filled_quantity, 0))), 0)
        FROM orders
        WHERE symbol = ? AND action = ? AND role = 'reduce'
              AND status NOT IN ({placeholders})
    """
    with get_connection() as conn:
        row = conn.execute(sql, (symbol, action, *TERMINAL_ORDER_STATUSES)).fetchone()
    return float(row[0])


def save_signal(
    strategy_name: str,
    symbol: str,
    action: Optional[str],
    quantity: Optional[int],
    bar_datetime: Optional[str] = None,
    bar_close: Optional[float] = None,
    instance: Optional[str] = None,
    client_id: Optional[int] = None,
    bar_end: Optional[str] = None,
    decision_state: Optional[str] = None,
    suppressed_reason: Optional[str] = None,
) -> int:
    """Persist a signal emitted by a strategy (None action = no-op bar).

    One row per emitted OrderRequest, or one no-op row per bar when nothing
    was emitted — this is the nightly
    parity job's comparison surface, so a bar with no signal still needs a
    row to diff against. `decision_state` is a caller-serialized JSON string
    (from BaseStrategy.decision_state()); `suppressed_reason` is set later via
    `mark_signal_suppressed` once the execution attempt's outcome is known.
    """
    sql = """
        INSERT INTO strategy_signals
            (strategy_name, symbol, action, quantity, bar_datetime, bar_close,
             instance, client_id, bar_end, decision_state, suppressed_reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    with get_connection() as conn:
        cur = conn.execute(sql, (
            strategy_name, symbol, action, quantity, bar_datetime, bar_close,
            instance, client_id, bar_end, decision_state, suppressed_reason,
        ))
        return cur.lastrowid


def mark_signal_executed(signal_id: int, order_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE strategy_signals SET executed = 1, order_id = ? WHERE id = ?",
            (order_id, signal_id),
        )


def mark_signal_suppressed(signal_id: int, reason: str) -> None:
    """Record why a signal's order was never submitted (working-order guard,
    risk-gate rejection, ...). Leaves `executed` at its default 0."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE strategy_signals SET suppressed_reason = ? WHERE id = ?",
            (reason, signal_id),
        )


def get_order_db_id(
    ib_order_id: Optional[int] = None,
    *,
    client_id: int,
    ib_perm_id: Optional[int] = None,
) -> Optional[int]:
    """Resolve a local orders.id from IBKR identifiers.

    ib_perm_id is globally unique and checked first when present (no
    client_id scoping needed -- it's already unambiguous). ib_order_id is
    only unique *within a single API client* -- IBKR resets its order-id
    counter to 1 on every Gateway restart, and two engine processes each mint
    their own independent sequence starting from 1, so distinct clients'
    orders can share the same ib_order_id. `client_id` is therefore a
    **required** keyword: a forgotten call site should fail loudly (TypeError)
    rather than silently do an unscoped lookup that could land on another
    process's order. The ib_order_id+client_id fallback matches the most
    recently created row with that pair: a row is always inserted immediately
    before placeOrder() is called, so the newest one is the order currently in
    flight, not a stale row from an earlier session (see DATA_MODEL.md ->
    orders, the ib_perm_id correlation-gap note).
    """
    with get_connection() as conn:
        if ib_perm_id:
            row = conn.execute(
                "SELECT id FROM orders WHERE ib_perm_id = ?", (ib_perm_id,)
            ).fetchone()
            if row:
                return row[0]
        if ib_order_id is None:
            return None
        row = conn.execute(
            "SELECT id FROM orders WHERE ib_order_id = ? AND client_id IS ? "
            "ORDER BY id DESC LIMIT 1",
            (ib_order_id, client_id),
        ).fetchone()
    return row[0] if row else None


def update_order_status_by_ib_id(
    ib_order_id: int,
    status: str,
    *,
    client_id: int,
    filled_quantity: float = 0,
    remaining_quantity: Optional[float] = None,
    avg_fill_price: Optional[float] = None,
    last_fill_price: Optional[float] = None,
    ib_perm_id: Optional[int] = None,
    why_held: Optional[str] = None,
) -> None:
    """Update order status from an orderStatus()/error() callback.

    Resolves the target row via get_order_db_id() (ib_perm_id-preferred, see
    its docstring) and updates exactly that one row by primary key -- fixes a
    real production incident where writing `WHERE ib_order_id = ?` directly
    landed a single fill's status on 6 unrelated historical rows that
    happened to share a post-restart ib_order_id. `client_id` is required for
    the same reason it's required on get_order_db_id -- see its docstring. A
    no-op if no matching row exists.
    """
    order_id = get_order_db_id(ib_order_id, client_id=client_id, ib_perm_id=ib_perm_id)
    if order_id is None:
        return
    update_order_status(
        order_id, status, filled_quantity, remaining_quantity,
        avg_fill_price, last_fill_price, ib_perm_id, why_held,
    )


def update_order_status_only(order_id: int, status: str, ib_perm_id: Optional[int] = None) -> None:
    """Patch just status/ib_perm_id, leaving fill bookkeeping fields untouched.

    Used by the openOrder() startup/reconnect reconciliation, which reports a
    status but no filled/remaining/avg_fill_price -- those only ever arrive
    via orderStatus()/execDetails(), and writing through update_order_status's
    defaults here would zero out a partially-filled order's progress.
    """
    sql = """
        UPDATE orders SET
            status     = ?,
            ib_perm_id = COALESCE(?, ib_perm_id),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
    """
    with get_connection() as conn:
        conn.execute(sql, (status, ib_perm_id, order_id))


def get_recorded_net_position(symbol: str) -> float:
    """Net signed shares currently implied by our own recorded fills for `symbol`.

    Sums every recorded execution (BOT positive, SLD negative) -- an
    independent, locally-derived view of what we believe we hold, separate
    from IBKR's own broker-reported position. Used by the daily reconciliation
    check (DEPLOYMENT.md §6.3, `risk/reconciliation.py`) to catch a missed
    fill, a bust, a corporate action, or manual TWS intervention.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE side WHEN 'BOT' THEN shares ELSE -shares END), 0) "
            "FROM executions WHERE symbol = ?",
            (symbol,),
        ).fetchone()
    return row[0]


def get_open_orders(client_id: int) -> list[dict]:
    """Every non-terminal order for `client_id`, regardless of symbol,
    strategy, role, or blocking -- the EOD invariant check's "zero
    orders remain open" check. Unlike
    has_open_blocking_order (the working-order guard), this is not
    scoped to one (symbol, strategy_name) pair and does not exempt
    non-blocking orders: a DAY-expiry probe that never resolved to a terminal
    status by end of day is itself exactly what this invariant should catch.
    """
    placeholders = ",".join("?" for _ in TERMINAL_ORDER_STATUSES)
    sql = f"""
        SELECT id, symbol, action, order_type, quantity, status, strategy_name, role, blocking
        FROM orders
        WHERE client_id IS ? AND status NOT IN ({placeholders})
        ORDER BY id
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (client_id, *TERMINAL_ORDER_STATUSES)).fetchall()
    return [dict(r) for r in rows]


def get_order_fill_mismatches(client_id: int, trading_date: str) -> list[dict]:
    """Orders placed by `client_id` on `trading_date` ('YYYY-MM-DD', matched
    against the UTC date of orders.created_at -- RTH trading hours never
    straddle UTC midnight, so the UTC date always equals the ET trading date)
    whose filled_quantity disagrees with the sum of their own linked
    executions' shares. A mismatch means a fill arrived without its order's
    filled_quantity being updated (or vice versa) -- the EOD invariant
    check's fill-bookkeeping check.
    """
    sql = """
        SELECT o.id, o.symbol, o.filled_quantity,
               COALESCE(SUM(e.shares), 0) AS summed_shares
        FROM orders o
        LEFT JOIN executions e ON e.order_id = o.id
        WHERE o.client_id IS ? AND date(o.created_at) = ?
        GROUP BY o.id
        HAVING o.filled_quantity != COALESCE(SUM(e.shares), 0)
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (client_id, trading_date)).fetchall()
    return [dict(r) for r in rows]


def get_orphaned_signal_links(instance: str, trading_date: str) -> list[dict]:
    """strategy_signals rows for (instance, trading_date) whose order_id
    points at a since-deleted/missing orders row. `foreign_keys=ON`
    (database/db.py) should make this unreachable in practice; checked anyway
    as a defensive EOD audit, the same
    belt-and-suspenders spirit as the holidays/early-closes disjointness test
    in utils/market_calendar.py.
    """
    sql = """
        SELECT s.id, s.order_id
        FROM strategy_signals s
        LEFT JOIN orders o ON o.id = s.order_id
        WHERE s.instance IS ? AND date(s.signal_at) = ?
              AND s.order_id IS NOT NULL AND o.id IS NULL
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (instance, trading_date)).fetchall()
    return [dict(r) for r in rows]


def get_signals_for_date(instance: str, symbol: str, trading_date: str) -> list[dict]:
    """Every strategy_signals row for (instance, symbol, trading_date).

    Used by EOD checks that need to inspect a row's decision_state
    (e.g. canary_metronome's action-count check) -- kept as a plain fetch
    rather than a JSON-filtering SQL query so the JSON parsing lives with its
    one caller in risk/eod_checks.py, not duplicated across queries.
    """
    sql = """
        SELECT id, action, quantity, executed, suppressed_reason, decision_state, bar_end
        FROM strategy_signals
        WHERE instance IS ? AND symbol = ? AND date(signal_at) = ?
        ORDER BY id
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (instance, symbol, trading_date)).fetchall()
    return [dict(r) for r in rows]


def update_execution_commission(
    ib_exec_id: str,
    commission: Optional[float] = None,
    commission_currency: Optional[str] = None,
    realized_pnl: Optional[float] = None,
) -> None:
    """Patch commission data onto an existing execution row from a commissionAndFeesReport callback."""
    sql = """
        UPDATE executions SET
            commission          = COALESCE(?, commission),
            commission_currency = COALESCE(?, commission_currency),
            realized_pnl        = COALESCE(?, realized_pnl)
        WHERE ib_exec_id = ?
    """
    with get_connection() as conn:
        conn.execute(sql, (commission, commission_currency, realized_pnl, ib_exec_id))
