"""
latches.py

CLI for administering shared, persisted risk latches (`risk_latches` /
`risk_latch_events` -- see `database/risk.py`, `risk/latch_store.py`).
Operates directly on the database rather than through a live `RiskGate` --
an operator resetting a stuck kill switch from a terminal has no running
engine process to hand a gate object to, and shouldn't need one just to
unstick it.

Usage:
    python -m risk.latches status
    python -m risk.latches reset kill_switch --actor kyle
    python -m risk.latches reset daily_loss_limit --date 2026-09-29 --actor kyle
"""

from __future__ import annotations

import argparse
import sys

from database import initialize_db
from database.risk import list_latches, set_latch
from risk.latch_store import current_trading_date
from utils.connection_constants import ACCOUNT_NUMBER

_LATCH_NAMES = ("kill_switch", "daily_loss_limit")


def _cmd_status() -> int:
    latches = list_latches()
    if not latches:
        print("No latches recorded.")
        return 0
    for row in latches:
        state = "TRIPPED" if row["tripped"] else "clear"
        scope = row["trading_date"] or "-"
        print(f"{row['name']:20} account={row['account'] or '-':12} date={scope:12} "
              f"{state:8} reason={row['reason'] or ''}")
    return 0


def _cmd_reset(args: argparse.Namespace) -> int:
    # Only the daily loss limit is date-scoped; the kill switch's key is
    # always trading_date='' regardless of --date (see schema.sql).
    if args.name == "daily_loss_limit":
        trading_date = args.date or current_trading_date()
    else:
        trading_date = ""
    set_latch(
        args.name, False, f"manual reset by {args.actor}",
        account=args.account, trading_date=trading_date, actor=args.actor,
    )
    print(f"Reset {args.name} (account={args.account or '-'}, date={trading_date or '-'})")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m risk.latches")
    parser.add_argument("--account", default=ACCOUNT_NUMBER,
                        help="Account scope (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show every latch's current state")

    reset = sub.add_parser("reset", help="Clear a tripped latch")
    reset.add_argument("name", choices=_LATCH_NAMES)
    reset.add_argument("--date", default=None,
                       help="Trading date (YYYY-MM-DD) for daily_loss_limit; "
                            "defaults to today's ET date. Ignored for kill_switch.")
    reset.add_argument("--actor", required=True,
                       help="Who is performing the reset (recorded in the audit trail)")

    args = parser.parse_args(argv)
    initialize_db()

    if args.command == "status":
        return _cmd_status()
    return _cmd_reset(args)


if __name__ == "__main__":
    sys.exit(main())
