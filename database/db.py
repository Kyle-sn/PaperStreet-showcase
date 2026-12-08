import datetime
import sqlite3
from pathlib import Path

_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "paperstreet.db"
_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# Belt-and-suspenders: sqlite3.connect() already defaults to a 5s busy timeout,
# but several engine processes writing to the same file make lock contention
# a real, not theoretical,
# event -- set it explicitly so it can't be silently inherited/changed.
_BUSY_TIMEOUT_MS = 5000


def get_db_path() -> Path:
    return _DB_PATH


def get_connection() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    return conn


def now_iso() -> str:
    """UTC timestamp string in the same shape schema.sql's own
    `strftime('%Y-%m-%dT%H:%M:%fZ', 'now')` defaults produce (3-digit
    milliseconds), so a Python-computed timestamp (e.g. an order's cancel_at
    deadline) compares correctly —
    lexicographically and once parsed — against DB-generated ones.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def is_lock_error(exc: BaseException) -> bool:
    """True if `exc` is a SQLite lock-contention error (SQLITE_BUSY/SQLITE_LOCKED).

    Distinguishes "this write timed out waiting on another writer" (worth a
    dedicated `sqlite_busy` alert and a resync, see ib_app.py::_persist) from
    an actually-broken write (bad SQL, constraint violation, disk full).
    """
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return True
    return "database is locked" in str(exc).lower()


def initialize_db() -> None:
    """Create all tables if they don't already exist, then self-heal stored data."""
    # Column migrations run BEFORE the schema because schema.sql creates indexes
    # that reference columns added by these migrations (e.g. orders.trade_group_id).
    # On a fresh DB the tables don't exist yet, so the migration raises -- that's
    # fine, and so is a "duplicate column" race between two processes/threads
    # both adding the same column concurrently; anything else means the
    # migration itself is broken and must not be swallowed silently.
    from .trading import (
        migrate_orders_trade_group,
        migrate_orders_client_id,
        migrate_orders_role_cancel_signal,
        migrate_strategy_signals_ledger_columns,
        migrate_executions_note,
    )
    for migration in (
        migrate_orders_trade_group,
        migrate_orders_client_id,
        migrate_orders_role_cancel_signal,
        migrate_strategy_signals_ledger_columns,
        migrate_executions_note,
    ):
        try:
            migration()
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "no such table" not in msg and "duplicate column" not in msg:
                raise

    schema = _SCHEMA_PATH.read_text()
    with get_connection() as conn:
        conn.executescript(schema)

    from .market_data import migrate_bar_datetimes
    migrate_bar_datetimes()
