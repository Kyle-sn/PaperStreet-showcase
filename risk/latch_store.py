"""
latch_store.py

`LatchStore` abstracts *where* a sticky rule's tripped/reset state lives, so
`KillSwitchRule`/`DailyLossLimitRule` (rules.py) don't know or care whether
they're running against an in-memory flag (tests, `tests/test_risk_gate.py`)
or the shared `risk_latches` table (`database/risk.py`) that makes a trip
survive a restart and be visible across every process sharing an account.

Latch reads fail closed: `read()` raises on failure rather than returning a
value, so the calling rule treats an unreadable latch as "reject" -- never as
"assume clear" (see rules.py). `write()` also raises on failure; the calling
rule is what decides to log + alert rather than propagate (its local flag was
already set first as a fail-safe, so a failed persist doesn't lose the trip,
only the cross-process visibility of it).
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from database.risk import get_latch, set_latch

_ET = ZoneInfo("America/New_York")


def current_trading_date(now_fn=datetime.now) -> str:
    """Today's ET calendar date as 'YYYY-MM-DD'.

    Deliberately calendar-only (no exchange-holiday awareness) -- for latch
    scoping this only needs to change once per day, not know whether the
    market is actually open. `utils/market_calendar.py` is the
    exchange-calendar-aware version used for strategy schedules.
    """
    return now_fn(_ET).date().isoformat()


class LatchStore:
    """Base class. See module docstring for the fail-closed read contract."""

    def read(self, name: str, *, account: str = "", trading_date: str = "") -> bool:
        raise NotImplementedError

    def write(self, name: str, tripped: bool, reason: str | None, *,
              account: str = "", trading_date: str = "", actor: str = "system") -> None:
        raise NotImplementedError


class InMemoryLatchStore(LatchStore):
    """Process-local store. Not the default on the rules themselves (a rule
    with no `latch_store` keeps its trip in memory only) -- this exists
    so a test can exercise the store-aware code paths in rules.py without a
    real database."""

    def __init__(self):
        self._state: dict[tuple[str, str, str], tuple[bool, str | None]] = {}

    def read(self, name: str, *, account: str = "", trading_date: str = "") -> bool:
        tripped, _ = self._state.get((name, account, trading_date), (False, None))
        return tripped

    def write(self, name: str, tripped: bool, reason: str | None, *,
              account: str = "", trading_date: str = "", actor: str = "system") -> None:
        self._state[(name, account, trading_date)] = (tripped, reason)


class DbLatchStore(LatchStore):
    """SQLite-backed store (`risk_latches` / `risk_latch_events`, see
    `database/risk.py`) -- what makes a trip survive a restart and be shared
    across every engine process pointed at the same DB file/account."""

    def read(self, name: str, *, account: str = "", trading_date: str = "") -> bool:
        row = get_latch(name, account=account, trading_date=trading_date)
        return bool(row and row["tripped"])

    def write(self, name: str, tripped: bool, reason: str | None, *,
              account: str = "", trading_date: str = "", actor: str = "system") -> None:
        set_latch(name, tripped, reason, account=account, trading_date=trading_date, actor=actor)
