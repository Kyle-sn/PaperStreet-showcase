"""
Tests for database/db.py's SQLite hardening: explicit busy_timeout,
is_lock_error(), and initialize_db() not swallowing every migration exception
unconditionally.
"""

import sqlite3
from unittest.mock import MagicMock

import pytest

from database import db as db_module
from database.db import get_connection, initialize_db, is_lock_error


# ---------------------------------------------------------------------------
# busy_timeout
# ---------------------------------------------------------------------------

def test_get_connection_sets_busy_timeout(temp_db):
    with get_connection() as conn:
        (timeout_ms,) = conn.execute("PRAGMA busy_timeout").fetchone()
    assert timeout_ms == db_module._BUSY_TIMEOUT_MS


# ---------------------------------------------------------------------------
# is_lock_error
# ---------------------------------------------------------------------------

def test_is_lock_error_true_for_locked_message():
    exc = sqlite3.OperationalError("database is locked")
    assert is_lock_error(exc) is True


def test_is_lock_error_true_for_sqlite_busy_errorcode():
    exc = sqlite3.OperationalError("disk i/o error")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    assert is_lock_error(exc) is True


def test_is_lock_error_false_for_unrelated_operational_error():
    exc = sqlite3.OperationalError("no such table: orders")
    assert is_lock_error(exc) is False


def test_is_lock_error_false_for_non_operational_exception():
    assert is_lock_error(ValueError("not a db error")) is False


# ---------------------------------------------------------------------------
# initialize_db -- only tolerates known migration races
# ---------------------------------------------------------------------------

def test_initialize_db_fresh_database_succeeds(temp_db):
    # temp_db fixture already ran initialize_db() once against a brand-new
    # file -- the "no such table: orders" race on migrate_orders_trade_group
    # must be tolerated, not raised.
    with get_connection() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
    assert "trade_group_id" in cols


def test_initialize_db_tolerates_duplicate_column_race(temp_db, monkeypatch):
    from database import trading as tdb_module
    monkeypatch.setattr(
        tdb_module,
        "migrate_orders_trade_group",
        MagicMock(side_effect=sqlite3.OperationalError("duplicate column name: trade_group_id")),
    )
    initialize_db()  # must not raise


def test_initialize_db_reraises_unrelated_operational_error(temp_db, monkeypatch):
    from database import trading as tdb_module
    monkeypatch.setattr(
        tdb_module,
        "migrate_orders_trade_group",
        MagicMock(side_effect=sqlite3.OperationalError("disk I/O error")),
    )
    with pytest.raises(sqlite3.OperationalError):
        initialize_db()
