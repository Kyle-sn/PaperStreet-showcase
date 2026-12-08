"""
test_database.py

Hermetic unit tests for the database layer. No TWS connection and no real orders
— every test runs against a throwaway SQLite file.

This replaces the old db_integration_test.py, a script-style end-to-end test that
ran on import (so pytest executed it just by collecting it), required a live paper
account, and placed a real 1-share order every run. The valuable part of that
script was exercising the DB read/write paths; that is covered here without the
broker dependency or the side effect of trading.
"""

import pandas as pd

from database import db as db_module
from database import account as adb
from database import market_data as mdb
from database import trading as tdb

# temp_db fixture lives in tests/conftest.py (shared with test_ib_app.py).


def _bar(dt, close=100.0):
    return {"datetime": dt, "open": close, "high": close + 1,
            "low": close - 1, "close": close, "volume": 1000,
            "wap": close, "bar_count": 5}


# ---------------------------------------------------------------------------
# market_data_bars — the datetime normalization fix
# ---------------------------------------------------------------------------

def test_raw_and_iso_dates_dedup_to_one_row(temp_db):
    """The same bar supplied as raw "YYYYMMDD" and ISO must not duplicate."""
    mdb.upsert_bars("SPY", [_bar("20260312")], bar_size="1 day")
    mdb.upsert_bars("SPY", [_bar("2026-03-12")], bar_size="1 day")

    df = mdb.get_bars("SPY")
    assert len(df) == 1
    assert df.index[0] == pd.Timestamp("2026-03-12")


def test_upsert_stores_canonical_iso(temp_db):
    mdb.upsert_bars("SPY", [_bar("20260312")], bar_size="1 day")
    with db_module.get_connection() as conn:
        stored = conn.execute("SELECT bar_datetime FROM market_data_bars").fetchone()[0]
    assert stored == "2026-03-12"


def test_get_bars_parses_mixed_legacy_rows(temp_db):
    """get_bars must not crash when raw and ISO rows coexist (pre-migration state)."""
    # Insert two different bars in two different raw/ISO formats directly, bypassing
    # normalization, to simulate a legacy database.
    with db_module.get_connection() as conn:
        conn.executemany(
            "INSERT INTO market_data_bars (symbol, sec_type, bar_size, bar_datetime,"
            " open, high, low, close, volume, what_to_show)"
            " VALUES (?, 'STK', '1 day', ?, 1, 1, 1, ?, 1, 'TRADES')",
            [("SPY", "20260312", 100.0), ("SPY", "2026-03-13", 101.0)],
        )
    df = mdb.get_bars("SPY")
    assert len(df) == 2
    assert df.index.is_monotonic_increasing
    assert list(df["close"]) == [100.0, 101.0]


def test_intraday_datetime_round_trip(temp_db):
    """Intraday bars keep their time component through the canonical form."""
    mdb.upsert_bars("SPY", [_bar("20260609  08:30:00")], bar_size="5 mins")
    df = mdb.get_bars("SPY", bar_size="5 mins")
    assert len(df) == 1
    assert df.index[0] == pd.Timestamp("2026-06-09 08:30:00")


def test_migrate_bar_datetimes_collapses_duplicates(temp_db):
    """A legacy DB holding the same bar twice heals to a single canonical row."""
    with db_module.get_connection() as conn:
        conn.executemany(
            "INSERT INTO market_data_bars (symbol, sec_type, bar_size, bar_datetime,"
            " open, high, low, close, volume, what_to_show)"
            " VALUES (?, 'STK', '1 day', ?, 1, 1, 1, 1, 1, 'TRADES')",
            [("SPY", "20260312"), ("SPY", "2026-03-12")],
        )
    # The collision is resolved by deleting the duplicate (not an update), so the
    # collapse is asserted via the end state rather than the updated count.
    mdb.migrate_bar_datetimes()

    with db_module.get_connection() as conn:
        rows = conn.execute(
            "SELECT bar_datetime FROM market_data_bars WHERE symbol = 'SPY'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "2026-03-12"

    # Idempotent: a second pass changes nothing.
    assert mdb.migrate_bar_datetimes() == 0


def test_migrate_bar_datetimes_rewrites_lone_legacy_row(temp_db):
    """A legacy row with no canonical twin is rewritten in place and counted."""
    with db_module.get_connection() as conn:
        conn.execute(
            "INSERT INTO market_data_bars (symbol, sec_type, bar_size, bar_datetime,"
            " open, high, low, close, volume, what_to_show)"
            " VALUES ('SPY', 'STK', '1 day', '20260311', 1, 1, 1, 1, 1, 'TRADES')"
        )
    assert mdb.migrate_bar_datetimes() == 1
    with db_module.get_connection() as conn:
        rows = conn.execute("SELECT bar_datetime FROM market_data_bars").fetchall()
    assert [r[0] for r in rows] == ["2026-03-11"]


def test_upsert_bars_overwrites_on_repull(temp_db):
    """A re-pull of the same bar must overwrite stale OHLCV, not silently retain it."""
    mdb.upsert_bars("SPY", [_bar("20260312", close=100.0)], bar_size="1 day")
    mdb.upsert_bars("SPY", [_bar("20260312", close=105.0)], bar_size="1 day")

    df = mdb.get_bars("SPY")
    assert len(df) == 1
    assert df.iloc[0]["close"] == 105.0


def test_delete_bars_window(temp_db):
    mdb.upsert_bars("SPY", [_bar("20260310"), _bar("20260311"),
                            _bar("20260312"), _bar("20260313")], bar_size="1 day")
    deleted = mdb.delete_bars_window("SPY", "2026-03-11", "2026-03-12")
    assert deleted == 2
    df = mdb.get_bars("SPY")
    assert len(df) == 2
    dates = [d.strftime("%Y-%m-%d") for d in df.index]
    assert dates == ["2026-03-10", "2026-03-13"]


def test_delete_bars_window_respects_what_to_show(temp_db):
    mdb.upsert_bars("SPY", [_bar("20260312")], bar_size="1 day", what_to_show="TRADES")
    mdb.upsert_bars("SPY", [_bar("20260312")], bar_size="1 day", what_to_show="ADJUSTED_LAST")
    deleted = mdb.delete_bars_window("SPY", "2026-03-12", "2026-03-12",
                                     what_to_show="TRADES")
    assert deleted == 1
    assert mdb.get_bars("SPY", what_to_show="ADJUSTED_LAST") is not None
    assert mdb.get_bars("SPY", what_to_show="TRADES") is None


def test_validate_bars_clean(temp_db):
    bars = [_bar("20260312", close=100.0)]
    mdb.upsert_bars("SPY", bars, bar_size="1 day")
    diffs = mdb.validate_bars("SPY", bars, bar_size="1 day")
    assert diffs == []


def test_validate_bars_detects_discrepancy(temp_db):
    mdb.upsert_bars("SPY", [_bar("20260312", close=100.0)], bar_size="1 day")
    fresh = [_bar("20260312", close=105.0)]
    diffs = mdb.validate_bars("SPY", fresh, bar_size="1 day")
    assert len(diffs) > 0
    close_diffs = [d for d in diffs if d["field"] == "close"]
    assert len(close_diffs) == 1
    assert close_diffs[0]["cached"] == 100.0
    assert close_diffs[0]["fresh"] == 105.0


# ---------------------------------------------------------------------------
# orders / executions / signals
# ---------------------------------------------------------------------------

def test_order_save_and_status_update(temp_db):
    order_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT",
                              quantity=10, ib_order_id=42, strategy_name="mean_reversion")
    assert order_id > 0
    assert tdb.get_order_db_id(42, client_id=None) == order_id

    tdb.update_order_status_by_ib_id(42, client_id=None, status="Filled", filled_quantity=10,
                                     remaining_quantity=0, avg_fill_price=500.0)
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT status, filled_quantity FROM orders WHERE id = ?",
                           (order_id,)).fetchone()
    assert row["status"] == "Filled"
    assert row["filled_quantity"] == 10


def test_get_order_db_id_ib_order_id_fallback_uses_newest_row(temp_db):
    # ib_order_id resets to 1 on every Gateway restart, so an old row and a
    # new row can legitimately share it. The newest row is always the one
    # currently in flight (a row is inserted immediately before placeOrder()).
    old_id = tdb.save_order(symbol="SPY", action="SELL", order_type="MKT", quantity=25, ib_order_id=1)
    new_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1)
    assert tdb.get_order_db_id(1, client_id=None) == new_id
    assert tdb.get_order_db_id(1, client_id=None) != old_id


def test_update_order_status_by_ib_id_does_not_corrupt_stale_rows_sharing_id(temp_db):
    # Reproduces a real incident: a fill's orderStatus callback must land on
    # the order actually being filled, not on every historical row that
    # happens to share ib_order_id=1.
    old_id = tdb.save_order(symbol="SPY", action="SELL", order_type="MKT", quantity=25, ib_order_id=1)
    new_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1)

    tdb.update_order_status_by_ib_id(1, client_id=None, status="Filled", filled_quantity=65,
                                     remaining_quantity=0, avg_fill_price=764.07,
                                     ib_perm_id=1717289105)

    with db_module.get_connection() as conn:
        old_row = conn.execute("SELECT status, filled_quantity FROM orders WHERE id = ?",
                               (old_id,)).fetchone()
        new_row = conn.execute("SELECT status, filled_quantity, ib_perm_id FROM orders WHERE id = ?",
                               (new_id,)).fetchone()
    assert old_row["status"] == "PENDING"
    assert old_row["filled_quantity"] == 0
    assert new_row["status"] == "Filled"
    assert new_row["filled_quantity"] == 65
    assert new_row["ib_perm_id"] == 1717289105


def test_get_order_db_id_scopes_ib_order_id_by_client_id(temp_db):
    # Two engine processes each mint their own ib_order_id sequence starting
    # from 1 -- the same ib_order_id can
    # legitimately belong to two different orders, one per client.
    order_a = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                             ib_order_id=1, client_id=101)
    order_b = tdb.save_order(symbol="QQQ", action="SELL", order_type="MKT", quantity=5,
                             ib_order_id=1, client_id=102)
    assert tdb.get_order_db_id(1, client_id=101) == order_a
    assert tdb.get_order_db_id(1, client_id=102) == order_b
    assert tdb.get_order_db_id(1, client_id=999) is None


def test_update_order_status_by_ib_id_scoped_by_client_id_does_not_cross_processes(temp_db):
    order_a = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                             ib_order_id=1, client_id=101)
    order_b = tdb.save_order(symbol="QQQ", action="SELL", order_type="MKT", quantity=5,
                             ib_order_id=1, client_id=102)

    tdb.update_order_status_by_ib_id(1, client_id=101, status="Filled",
                                     filled_quantity=10, remaining_quantity=0)

    with db_module.get_connection() as conn:
        row_a = conn.execute("SELECT status FROM orders WHERE id = ?", (order_a,)).fetchone()
        row_b = conn.execute("SELECT status FROM orders WHERE id = ?", (order_b,)).fetchone()
    assert row_a["status"] == "Filled"
    assert row_b["status"] == "PENDING"


def test_migrate_orders_client_id_backfills_legacy_rows(temp_db):
    # Simulate a pre-Phase-2 database: drop back to no client_id column, insert
    # rows the old way, then confirm the migration backfills 0 (accurate: all
    # pre-Phase-2 history went through the single ORDERS_CLIENT_ID=0 connection).
    with db_module.get_connection() as conn:
        # The composite index references client_id, so SQLite can't drop the
        # column out from under it -- drop the index first (test-only; real
        # migrations never remove a column).
        conn.execute("DROP INDEX IF EXISTS idx_orders_client_ib_order_id")
        conn.execute("ALTER TABLE orders DROP COLUMN client_id")
        conn.execute("ALTER TABLE executions DROP COLUMN client_id")
        conn.execute(
            "INSERT INTO orders (symbol, action, order_type, quantity, ib_order_id) "
            "VALUES ('SPY', 'BUY', 'MKT', 10, 7)"
        )
        conn.execute(
            "INSERT INTO executions (ib_exec_id, symbol, side, shares, price, executed_at) "
            "VALUES ('e1', 'SPY', 'BOT', 10, 500.0, '2026-03-12 09:30:00')"
        )

    assert tdb.migrate_orders_client_id() is True

    with db_module.get_connection() as conn:
        order_row = conn.execute("SELECT client_id FROM orders WHERE ib_order_id = 7").fetchone()
        exec_row = conn.execute("SELECT client_id FROM executions WHERE ib_exec_id = 'e1'").fetchone()
    assert order_row["client_id"] == 0
    assert exec_row["client_id"] == 0

    # Idempotent: a second pass is a no-op.
    assert tdb.migrate_orders_client_id() is False


def test_migrate_orders_role_cancel_signal_backfills_legacy_rows(temp_db):
    with db_module.get_connection() as conn:
        conn.execute("DROP INDEX IF EXISTS idx_orders_cancel_at")
        conn.execute("ALTER TABLE orders DROP COLUMN role")
        conn.execute("ALTER TABLE orders DROP COLUMN blocking")
        conn.execute("ALTER TABLE orders DROP COLUMN cancel_at")
        conn.execute("ALTER TABLE orders DROP COLUMN signal_id")
        conn.execute(
            "INSERT INTO orders (symbol, action, order_type, quantity, ib_order_id) "
            "VALUES ('SPY', 'BUY', 'MKT', 10, 7)"
        )

    assert tdb.migrate_orders_role_cancel_signal() is True
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT role, blocking, cancel_at, signal_id FROM orders WHERE ib_order_id = 7"
        ).fetchone()
    assert row["role"] == "open"
    assert row["blocking"] == 1
    assert row["cancel_at"] is None
    assert row["signal_id"] is None

    assert tdb.migrate_orders_role_cancel_signal() is False


def test_migrate_strategy_signals_ledger_columns_is_idempotent(temp_db):
    with db_module.get_connection() as conn:
        conn.execute("DROP INDEX IF EXISTS idx_strategy_signals_instance")
        for col in ("instance", "client_id", "bar_end", "decision_state", "suppressed_reason"):
            conn.execute(f"ALTER TABLE strategy_signals DROP COLUMN {col}")

    assert tdb.migrate_strategy_signals_ledger_columns() is True
    sig_id = tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action=None,
                             quantity=None, instance="canary_metronome", client_id=101)
    assert sig_id > 0
    assert tdb.migrate_strategy_signals_ledger_columns() is False


def test_migrate_executions_note_is_idempotent(temp_db):
    with db_module.get_connection() as conn:
        conn.execute("ALTER TABLE executions DROP COLUMN note")

    assert tdb.migrate_executions_note() is True
    exec_id = tdb.save_execution(symbol="QQQ", side="BOT", shares=999, price=0.0,
                                 executed_at="2026-09-23T20:39:00.000Z",
                                 ib_exec_id="manual-adj-qqq-999",
                                 note="pre-existing IBKR demo seed position")
    assert exec_id > 0
    assert tdb.migrate_executions_note() is False


def test_save_execution_note_defaults_to_null_for_real_fills(temp_db):
    tdb.save_execution(symbol="SPY", side="BOT", shares=10, price=500.0,
                       executed_at="2026-09-30T15:00:00.000Z", ib_exec_id="e-real")
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT note FROM executions WHERE ib_exec_id = 'e-real'"
        ).fetchone()
    assert row["note"] is None


def test_get_order_db_id_prefers_ib_perm_id_once_known(temp_db):
    # Once ib_perm_id has been recorded, a later ib_order_id collision (e.g.
    # another restart reusing 1) must not redirect updates to the wrong row.
    filled_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1)
    tdb.update_order_status_by_ib_id(1, client_id=None, status="Filled", filled_quantity=65,
                                     remaining_quantity=0, ib_perm_id=1717289105)

    unrelated_id = tdb.save_order(symbol="QQQ", action="BUY", order_type="MKT", quantity=10, ib_order_id=1)

    assert tdb.get_order_db_id(1, client_id=None, ib_perm_id=1717289105) == filled_id
    assert tdb.get_order_db_id(1, client_id=None, ib_perm_id=1717289105) != unrelated_id


def test_update_order_status_only_leaves_fill_fields_untouched(temp_db):
    order_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=65, ib_order_id=1)
    tdb.update_order_status(order_id, status="Filled", filled_quantity=40,
                            remaining_quantity=25, avg_fill_price=500.0)

    tdb.update_order_status_only(order_id, status="PreSubmitted", ib_perm_id=999)

    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT status, filled_quantity, remaining_quantity, avg_fill_price, ib_perm_id "
            "FROM orders WHERE id = ?", (order_id,),
        ).fetchone()
    # Status is deliberately overwritten even though it looks like a
    # regression (Filled -> PreSubmitted) -- this mirrors openOrder()'s
    # self-heal call, whose only guarantee is not to touch fill bookkeeping.
    assert row["status"] == "PreSubmitted"
    assert row["filled_quantity"] == 40
    assert row["remaining_quantity"] == 25
    assert row["avg_fill_price"] == 500.0
    assert row["ib_perm_id"] == 999


def test_signal_save_and_mark_executed(temp_db):
    order_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=1)
    sig_id = tdb.save_signal(strategy_name="mean_reversion", symbol="SPY",
                             action="BUY", quantity=1, bar_datetime="2026-03-12",
                             bar_close=500.0)
    assert sig_id > 0
    tdb.mark_signal_executed(sig_id, order_id)
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT executed, order_id FROM strategy_signals WHERE id = ?",
                           (sig_id,)).fetchone()
    assert row["executed"] == 1
    assert row["order_id"] == order_id


# ---------------------------------------------------------------------------
# role/blocking/cancel_at, the signal ledger's columns, the working-order
# guard, and the cancel scheduler.
# ---------------------------------------------------------------------------

def test_save_order_defaults_role_open_and_blocking_true(temp_db):
    order_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=1)
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT role, blocking, cancel_at, signal_id FROM orders WHERE id = ?",
                           (order_id,)).fetchone()
    assert row["role"] == "open"
    assert row["blocking"] == 1
    assert row["cancel_at"] is None
    assert row["signal_id"] is None


def test_save_order_persists_role_blocking_cancel_at_signal_id(temp_db):
    sig_id = tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action="BUY", quantity=10)
    order_id = tdb.save_order(symbol="SPY", action="SELL", order_type="LMT", quantity=10,
                              role="reduce", blocking=False, cancel_at="2026-01-01T00:10:00.000Z",
                              signal_id=sig_id)
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT role, blocking, cancel_at, signal_id FROM orders WHERE id = ?",
                           (order_id,)).fetchone()
    assert row["role"] == "reduce"
    assert row["blocking"] == 0
    assert row["cancel_at"] == "2026-01-01T00:10:00.000Z"
    assert row["signal_id"] == sig_id


def test_has_open_blocking_order_true_for_non_terminal_blocking_order(temp_db):
    tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                   strategy_name="canary_metronome", client_id=101)
    assert tdb.has_open_blocking_order("SPY", "canary_metronome", 101) is True


def test_has_open_blocking_order_false_when_no_orders(temp_db):
    assert tdb.has_open_blocking_order("SPY", "canary_metronome", 101) is False


def test_has_open_blocking_order_ignores_non_blocking_orders(temp_db):
    tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=1,
                   strategy_name="canary_metronome", client_id=101, blocking=False)
    assert tdb.has_open_blocking_order("SPY", "canary_metronome", 101) is False


def test_has_open_blocking_order_ignores_terminal_orders(temp_db):
    order_id = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                              strategy_name="canary_metronome", client_id=101)
    tdb.update_order_status(order_id, status="Filled", filled_quantity=10, remaining_quantity=0)
    assert tdb.has_open_blocking_order("SPY", "canary_metronome", 101) is False


def test_has_open_blocking_order_scoped_by_client_id(temp_db):
    tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                   strategy_name="canary_metronome", client_id=101)
    assert tdb.has_open_blocking_order("SPY", "canary_metronome", 102) is False


def test_get_orders_due_for_cancel_returns_only_past_deadline_non_terminal(temp_db):
    due_id = tdb.save_order(symbol="SPY", action="BUY", order_type="LMT", quantity=1,
                            ib_order_id=1, client_id=101, cancel_at="2026-01-01T00:00:00.000Z")
    tdb.save_order(symbol="SPY", action="BUY", order_type="LMT", quantity=1,
                  ib_order_id=2, client_id=101, cancel_at="2026-01-01T00:20:00.000Z")  # not due yet
    filled_id = tdb.save_order(symbol="SPY", action="BUY", order_type="LMT", quantity=1,
                               ib_order_id=3, client_id=101, cancel_at="2026-01-01T00:00:00.000Z")
    tdb.update_order_status(filled_id, status="Filled", filled_quantity=1, remaining_quantity=0)

    due = tdb.get_orders_due_for_cancel(101, "2026-01-01T00:10:00.000Z")
    assert [r["id"] for r in due] == [due_id]


def test_get_orders_due_for_cancel_scoped_by_client_id(temp_db):
    tdb.save_order(symbol="SPY", action="BUY", order_type="LMT", quantity=1,
                   ib_order_id=1, client_id=101, cancel_at="2026-01-01T00:00:00.000Z")
    due = tdb.get_orders_due_for_cancel(102, "2026-01-01T00:10:00.000Z")
    assert due == []


def test_mark_signal_suppressed(temp_db):
    sig_id = tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action="BUY", quantity=10)
    tdb.mark_signal_suppressed(sig_id, "blocking_order_open")
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT suppressed_reason, executed FROM strategy_signals WHERE id = ?",
                           (sig_id,)).fetchone()
    assert row["suppressed_reason"] == "blocking_order_open"
    assert row["executed"] == 0


def test_save_signal_persists_ledger_columns(temp_db):
    sig_id = tdb.save_signal(
        strategy_name="canary_metronome", symbol="SPY", action="BUY", quantity=10,
        instance="canary_metronome", client_id=101, bar_end="2026-01-01T09:35:00+00:00",
        decision_state='{"z": 1.5}',
    )
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT instance, client_id, bar_end, decision_state, suppressed_reason "
            "FROM strategy_signals WHERE id = ?", (sig_id,)
        ).fetchone()
    assert row["instance"] == "canary_metronome"
    assert row["client_id"] == 101
    assert row["bar_end"] == "2026-01-01T09:35:00+00:00"
    assert row["decision_state"] == '{"z": 1.5}'
    assert row["suppressed_reason"] is None


def test_save_signal_no_op_row_allows_null_action(temp_db):
    sig_id = tdb.save_signal(strategy_name="canary_metronome", symbol="SPY", action=None, quantity=None)
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT action FROM strategy_signals WHERE id = ?", (sig_id,)).fetchone()
    assert row["action"] is None


def _trade_status(group_id):
    with db_module.get_connection() as conn:
        row = conn.execute(
            "SELECT status, closed_at FROM trades WHERE trade_group_id = ?", (group_id,)
        ).fetchone()
    return row


def test_trade_group_round_trip(temp_db):
    """A single-symbol entry+exit shares one trade_group_id; the trades row goes open->closed."""
    strat = "spy_short_reversal"

    # Entry: short SPY. No open group exists yet, so a new one is minted.
    g_entry = tdb.assign_trade_group(strat, "SPY", "SELL", quantity=10)
    o1 = tdb.save_order(symbol="SPY", action="SELL", order_type="MKT", quantity=10,
                        ib_order_id=1, strategy_name=strat, trade_group_id=g_entry)

    # Exit: buy to cover. The open group is reused, not a new one.
    g_exit = tdb.assign_trade_group(strat, "SPY", "BUY", quantity=10)
    assert g_exit == g_entry
    o2 = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                        ib_order_id=2, strategy_name=strat, trade_group_id=g_exit)

    # Both order rows share the one group id.
    with db_module.get_connection() as conn:
        groups = [r[0] for r in conn.execute(
            "SELECT trade_group_id FROM orders WHERE id IN (?, ?)", (o1, o2)
        ).fetchall()]
    assert groups == [g_entry, g_entry]

    # Submission alone does not close the trade — it stays open until fills reconcile.
    assert _trade_status(g_entry)["status"] == "open"

    # Entry fill: net = -10, still open.
    tdb.save_execution(symbol="SPY", side="SLD", shares=10, price=500.0,
                       executed_at="2026-03-12 09:30:00", ib_exec_id="e1",
                       ib_order_id=1, order_id=o1)
    assert _trade_status(g_entry)["status"] == "open"

    # Exit fill: net returns to 0 -> trade closes.
    tdb.save_execution(symbol="SPY", side="BOT", shares=10, price=495.0,
                       executed_at="2026-03-13 09:30:00", ib_exec_id="e2",
                       ib_order_id=2, order_id=o2)
    closed = _trade_status(g_entry)
    assert closed["status"] == "closed"
    assert closed["closed_at"] is not None


def test_trade_group_new_after_close(temp_db):
    """Once a trade closes, the next order for the same (strategy, symbol) mints a fresh group."""
    strat = "spy_short_reversal"
    g1 = tdb.assign_trade_group(strat, "SPY", "SELL", quantity=5)
    o1 = tdb.save_order(symbol="SPY", action="SELL", order_type="MKT", quantity=5,
                        ib_order_id=10, strategy_name=strat, trade_group_id=g1)
    o2 = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=5,
                        ib_order_id=11, strategy_name=strat,
                        trade_group_id=tdb.assign_trade_group(strat, "SPY", "BUY", quantity=5))
    tdb.save_execution(symbol="SPY", side="SLD", shares=5, price=500.0,
                       executed_at="2026-03-12 09:30:00", ib_exec_id="e10",
                       ib_order_id=10, order_id=o1)
    tdb.save_execution(symbol="SPY", side="BOT", shares=5, price=498.0,
                       executed_at="2026-03-13 09:30:00", ib_exec_id="e11",
                       ib_order_id=11, order_id=o2)
    assert _trade_status(g1)["status"] == "closed"

    # New entry after the round trip is a distinct logical trade.
    g2 = tdb.assign_trade_group(strat, "SPY", "SELL", quantity=5)
    assert g2 != g1
    assert _trade_status(g2)["status"] == "open"


def test_partial_exit_keeps_trade_open(temp_db):
    """A partial exit fill leaves net shares non-zero, so the trade stays open."""
    strat = "spy_short_reversal"
    g = tdb.assign_trade_group(strat, "SPY", "SELL", quantity=10)
    o1 = tdb.save_order(symbol="SPY", action="SELL", order_type="MKT", quantity=10,
                        ib_order_id=20, strategy_name=strat, trade_group_id=g)
    o2 = tdb.save_order(symbol="SPY", action="BUY", order_type="MKT", quantity=10,
                        ib_order_id=21, strategy_name=strat,
                        trade_group_id=tdb.assign_trade_group(strat, "SPY", "BUY", quantity=10))
    tdb.save_execution(symbol="SPY", side="SLD", shares=10, price=500.0,
                       executed_at="2026-03-12 09:30:00", ib_exec_id="e20",
                       ib_order_id=20, order_id=o1)
    # Only half the exit fills: net = -5, still open.
    tdb.save_execution(symbol="SPY", side="BOT", shares=5, price=498.0,
                       executed_at="2026-03-13 09:30:00", ib_exec_id="e21",
                       ib_order_id=21, order_id=o2)
    assert _trade_status(g)["status"] == "open"


def test_execution_idempotent_on_exec_id(temp_db):
    tdb.save_execution(symbol="SPY", side="BOT", shares=1, price=500.0,
                       executed_at="2026-03-12 09:30:00", ib_exec_id="exec-1")
    tdb.save_execution(symbol="SPY", side="BOT", shares=1, price=500.0,
                       executed_at="2026-03-12 09:30:00", ib_exec_id="exec-1")
    with db_module.get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0]
    assert count == 1


# ---------------------------------------------------------------------------
# account / position snapshots
# ---------------------------------------------------------------------------

def test_account_snapshot_round_trip(temp_db):
    snap_id = adb.save_account_snapshot(account="DU123", cash_balance=10000.0,
                                        unrealized_pnl=250.0)
    assert snap_id > 0
    with db_module.get_connection() as conn:
        row = conn.execute("SELECT * FROM account_snapshots WHERE id = ?", (snap_id,)).fetchone()
    assert row["account"] == "DU123"
    assert row["cash_balance"] == 10000.0
    assert row["unrealized_pnl"] == 250.0


def test_position_snapshot_round_trip(temp_db):
    adb.save_position_snapshot(account="DU123", symbol="SPY", position=10.0)
    adb.save_position_snapshot(account="DU123", symbol="QQQ", position=5.0)
    with db_module.get_connection() as conn:
        rows = conn.execute(
            "SELECT symbol, position FROM position_snapshots WHERE account = 'DU123'"
        ).fetchall()
    assert {r["symbol"]: r["position"] for r in rows} == {"SPY": 10.0, "QQQ": 5.0}
