"""
signal.py

The typed contract a strategy returns from `on_bars` (or the single-symbol
convenience `on_bar`).

A strategy never builds IBKR `Order` objects directly. It returns `OrderRequest`
objects, and the execution layer (orders/ in live, Portfolio in backtest)
translates them into fills or real IBKR calls. Keeping this a plain dataclass
means the same object flows unchanged through backtest and live, so a strategy
behaves identically in both.

`symbol` and `strategy` are populated automatically by BaseStrategy.buy()/sell()
from the strategy instance — concrete strategies should not set them by hand.
"""

from __future__ import annotations

from dataclasses import dataclass

# Allowed values, exposed so callers/tests can validate without re-typing them.
ACTIONS = ("BUY", "SELL")
ORDER_TYPES = ("MKT", "LMT")
# 'open' = may increase exposure; 'reduce' = only ever flattens/reduces it.
# Drives the working-order guard (only 'open'-role signals are deduped against
# a working order; an exit should never be suppressed by one) and the risk
# gate's exit bypass: a 'reduce' validated against the broker position passes
# the kill switch, the loss-limit latch and a stale heartbeat. A 'reduce' that
# would open exposure is rejected outright -- see risk/rules.py and docs/RISK.md.
ROLES = ("open", "reduce")


@dataclass
class OrderRequest:
    """
    A single intended order produced by a strategy.

    Fields
    ------
    action : str
        'BUY' or 'SELL'. Matches the vocabulary used by orders/order_types.py
        and Portfolio, so it threads through to IBKR without remapping.
    quantity : float
        Number of shares/contracts. Always positive; direction is in `action`.
    order_type : str
        'MKT' or 'LMT'. Defaults to market.
    limit_price : float | None
        Required when order_type == 'LMT', ignored otherwise.
    tif : str
        Time in force. Defaults to 'DAY'.
    role : str
        'open' (may increase exposure, the default) or 'reduce' (only ever
        flattens/reduces exposure — e.g. an EOD flatten or a stop-style exit).
        See `ROLES` above for what this gates.
    cancel_after_s : float | None
        LMT orders only: seconds after placement at which the live loop's
        DB-driven cancel scheduler should cancel this order if still working.
        None (default) means never
        auto-cancel. Must be None for MKT orders.
    blocking : bool
        Whether a working (non-terminal), unfilled order of this kind should
        suppress a new same-symbol 'open'-role signal on the next bar (Phase
        6c's working-order guard). True by default; a strategy sets this False
        for an order that's expected to coexist with others, e.g. a
        fire-and-forget daily probe order.
    symbol : str
        Populated automatically from the strategy's symbol.
    strategy : str
        Populated automatically from the strategy's `name`, used to tag the
        order/execution rows in the database.
    """

    action: str
    quantity: float
    order_type: str = "MKT"
    limit_price: float | None = None
    tif: str = "DAY"
    role: str = "open"
    cancel_after_s: float | None = None
    blocking: bool = True
    symbol: str = ""
    strategy: str = ""

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"action must be one of {ACTIONS}, got {self.action!r}")
        if self.order_type not in ORDER_TYPES:
            raise ValueError(f"order_type must be one of {ORDER_TYPES}, got {self.order_type!r}")
        if self.order_type == "LMT" and self.limit_price is None:
            raise ValueError("limit_price is required for LMT orders")
        if self.quantity <= 0:
            raise ValueError(f"quantity must be positive, got {self.quantity}")
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}, got {self.role!r}")
        if self.cancel_after_s is not None and self.order_type != "LMT":
            raise ValueError("cancel_after_s only applies to LMT orders")
