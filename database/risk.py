"""
risk.py

Read/write access to `risk_latches` / `risk_latch_events` (see schema.sql) --
the persisted state behind the sticky risk-gate rules (`risk/rules.py`
`KillSwitchRule`/`DailyLossLimitRule`), keyed by (name, account, trading_date).
`risk/latch_store.py::DbLatchStore` is the only caller in the live path; the
CLI (`risk/latches.py`) calls this module directly since it has no running
gate to go through.
"""

from typing import Optional

from .db import get_connection


def get_latch(name: str, account: str = "", trading_date: str = "") -> Optional[dict]:
    """Return the persisted row for one latch key, or None if never written."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM risk_latches WHERE name = ? AND account = ? AND trading_date = ?",
            (name, account, trading_date),
        ).fetchone()
    return dict(row) if row else None


def set_latch(
    name: str,
    tripped: bool,
    reason: Optional[str] = None,
    *,
    account: str = "",
    trading_date: str = "",
    actor: str = "system",
) -> None:
    """Upsert a latch's current state and append an audit event.

    Both writes share one transaction -- the audit trail and the
    current-state row must never diverge, or a later `status` read could
    disagree with what the event log says actually happened.
    """
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO risk_latches (name, account, trading_date, tripped, reason, actor, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(name, account, trading_date) DO UPDATE SET
                tripped    = excluded.tripped,
                reason     = excluded.reason,
                actor      = excluded.actor,
                updated_at = excluded.updated_at
            """,
            (name, account, trading_date, 1 if tripped else 0, reason, actor),
        )
        conn.execute(
            "INSERT INTO risk_latch_events (name, account, trading_date, event, reason, actor) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, account, trading_date, "trip" if tripped else "reset", reason, actor),
        )


def list_latches() -> list[dict]:
    """Every latch's current row, for the CLI `status` command."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM risk_latches ORDER BY name, account, trading_date"
        ).fetchall()
    return [dict(r) for r in rows]
