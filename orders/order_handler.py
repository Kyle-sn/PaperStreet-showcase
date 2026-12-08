import datetime
import threading
import time
from typing import NamedTuple, Optional

from ibapi.execution import ExecutionFilter
from ibapi.order_cancel import OrderCancel

from alerts import send_alert
from database import trading as _tdb
from database.db import now_iso
from ib_app import IBApp
from utils.connection_constants import (
    BROKER_CONNECTION_IP,
    BROKER_CONNECTION_PORT,
    EXECUTIONS_REQUEST_ID,
    ORDERS_CLIENT_ID,
)
from utils.log_config import setup_logger

logger = setup_logger(__name__)


class PlacedOrder(NamedTuple):
    """Result of place_order().

    A plain tuple, so existing `status, db_id, ib_order_id, client_id,
    placed_at = place_order(...)` unpacking works, with named-field access
    (`result.db_id`) available too.

    status : 'submitted' | 'rejected' | 'db_failed'
    db_id : the local orders.id, or None if never persisted.
    ib_order_id : the IB-assigned order id, or None if never submitted.
    client_id : the placing connection's client id (set even on db_failed,
        since the id was minted before the failing save).
    placed_at : ISO timestamp of the app.placeOrder() call, or None if never
        submitted.
    """
    status: str
    db_id: Optional[int]
    ib_order_id: Optional[int]
    client_id: Optional[int]
    placed_at: Optional[str]


def connect_orders_handler(client_id: int = ORDERS_CLIENT_ID):
    """Connect a dedicated IBApp for order placement on `client_id`.

    Engine processes pass their config's `orders_client_id`; the default
    (ORDERS_CLIENT_ID, the Master Client ID) is for ad-hoc callers.
    """
    logger.info("Starting order handler connection...")
    app = IBApp()
    app.connect(BROKER_CONNECTION_IP, BROKER_CONNECTION_PORT, client_id)

    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()

    logger.info("Order handler connected. Entering event loop...")

    start = time.time()
    while (time.time() - start) < 5:
        if app.nextOrderId is not None:
            logger.info("Order handler connection established!")
            return app
        time.sleep(0.1)

    raise RuntimeError(
        "Order handler timed out waiting for TWS connection. "
        "Check that no other process is using client ID 0 — see TWS "
        "Edit → Global Configuration → API → Active API Clients."
    )


def request_executions(app):
    """
    When this function is called, the execution reports that meet the
    filter criteria are downloaded to the client via the execDetails()
    function.
    """
    app.reqExecutions(EXECUTIONS_REQUEST_ID, ExecutionFilter())


def request_open_orders(app):
    """
    Call this function to request the open orders that were
    placed from this client. Each open order will be fed back through the
    openOrder() and orderStatus() functions on the EWrapper.
    """
    app.reqOpenOrders()


def reconcile_open_orders(app, symbol: str, timeout: float = 10) -> dict | None:
    """Ask IBKR for this client's working orders and return the one for `symbol`, if any.

    Call once at engine startup, before evaluating the first signal. Fixes the
    duplicate-order risk from a process restart while an order is still
    working (PreSubmitted/Submitted, not yet filled): position-based dedup
    alone can't see it, since an unfilled order doesn't change `get_position()`
    (DEPLOYMENT.md §6.1; ROADMAP.md "Order-state reconciliation on restart").
    Blocks up to `timeout` seconds for IBKR's openOrderEnd(); returns None on
    timeout (treated as "no working orders", the same as a clean start).
    """
    # IBKR's reply is the source of truth: drop whatever this process
    # accumulated so an entry that missed its terminal update can't linger.
    app.open_orders.clear()
    app._open_order_end_event.clear()
    request_open_orders(app)
    if not app._open_order_end_event.wait(timeout):
        logger.warning("Timed out waiting for openOrderEnd during startup reconciliation")
    matches = [o for o in app.open_orders.values() if o["symbol"] == symbol]
    if not matches:
        return None
    if len(matches) > 1:
        logger.warning(f"Multiple working orders found for {symbol} at startup: {matches}")
    return matches[0]


_UNSET = 1.7976931348623157e+308

def _price(v):
    """Return None if v is the IB unset sentinel or zero (not a meaningful price)."""
    return None if (v is None or v == 0.0 or v >= _UNSET) else v


def place_order(app, contract, order, strategy_name: str = None,
                risk_gate=None, account_state=None, role: str = "open",
                blocking: bool = True, cancel_after_s: float | None = None,
                signal_id: int | None = None) -> PlacedOrder:
    """
    Place an order and save it to the database.

    Returns a `PlacedOrder` so callers
    get the local db id, the IB order id (needed for a later cancel_order()
    call), the placing client id, and the placement timestamp -- not just a
    bare db id.

    Risk gating: when `risk_gate` is provided, the order is vetted by
    `risk_gate.check(order, contract, account_state)` BEFORE any order id is
    consumed, any trade group is assigned, or `app.placeOrder` is called. A
    rejected order is neither persisted nor submitted, and this returns a
    `PlacedOrder(status="rejected", ...)`. The gate logs the rejection reason.
    See `risk/gate.py` and `docs/RISK.md`.

    Fails closed on a DB save failure: if `save_order` raises, the order is
    NOT submitted to IBKR and this returns `PlacedOrder(status="db_failed",
    ...)` (once cancels/EOD checks/parity all depend on the orders table being
    authoritative, a "submitted but unrecorded" order is worse than a
    rejected signal the strategy will just re-evaluate next bar).

    `role`/`blocking`/`cancel_after_s`/`signal_id` mirror the originating
    OrderRequest (strategy/signal.py) -- `cancel_after_s` is resolved here to
    an absolute `cancel_at` deadline so the DB-driven cancel scheduler
    (`get_orders_due_for_cancel`) is restart-safe.
    """
    if risk_gate is not None:
        decision = risk_gate.check(order, contract, account_state, role=role)
        if not decision.approved:
            return PlacedOrder("rejected", None, None, None, None)

    order_id = app.get_next_order_id()

    is_trail = order.orderType in ("TRAIL", "TRAIL LIMIT")
    is_stop  = order.orderType in ("STP", "STP LMT")

    # Stamp the logical-trade group: a new id when this order opens a trade for
    # (strategy, symbol), the existing open id when it joins one (the matching
    # exit). The open->closed transition happens later via fill reconciliation.
    try:
        trade_group_id = _tdb.assign_trade_group(
            strategy_name, contract.symbol, order.action, float(order.totalQuantity)
        )
    except Exception as e:
        logger.error(f"DB error assigning trade group for {contract.symbol}: {e}")
        trade_group_id = None

    placed_at = now_iso()
    cancel_at = None
    if cancel_after_s is not None:
        cancel_at = _iso_plus_seconds(placed_at, cancel_after_s)

    try:
        db_id = _tdb.save_order(
            symbol=contract.symbol,
            action=order.action,
            order_type=order.orderType,
            quantity=float(order.totalQuantity),
            sec_type=contract.secType,
            tif=order.tif or "DAY",
            limit_price=_price(order.lmtPrice),
            stop_price=_price(order.auxPrice) if is_stop else _price(getattr(order, "trailStopPrice", 0)),
            trail_percent=_price(getattr(order, "trailingPercent", 0)),
            trail_amount=_price(order.auxPrice) if is_trail else None,
            outside_rth=bool(getattr(order, "outsideRth", False)),
            ib_order_id=order_id,
            strategy_name=strategy_name,
            trade_group_id=trade_group_id,
            client_id=app.clientId,
            role=role,
            blocking=blocking,
            cancel_at=cancel_at,
            signal_id=signal_id,
        )
    except Exception as e:
        logger.error(f"DB error saving order for {contract.symbol}: {e}")
        send_alert(
            "order_db_save_failed",
            f"{order.action} {order.totalQuantity} {contract.symbol} NOT submitted "
            f"(order row failed to save): {e}",
        )
        return PlacedOrder("db_failed", None, None, app.clientId, None)

    app.placeOrder(order_id, contract, order)
    send_alert(
        "order_submitted",
        f"{order.action} {order.totalQuantity} {contract.symbol} submitted (order id {order_id})",
        min_interval_s=0,
    )
    return PlacedOrder("submitted", db_id, order_id, app.clientId, placed_at)


def _iso_plus_seconds(iso_ts: str, seconds: float) -> str:
    """Add `seconds` to an ISO timestamp in database.db.now_iso()'s format."""
    dt = datetime.datetime.strptime(iso_ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=datetime.timezone.utc
    )
    dt += datetime.timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def cancel_order(app, ib_order_id: int) -> None:
    """Cancel a working order by its IB-assigned order id.

    Thin wrapper over EClient.cancelOrder, which as of ibapi 10.x requires an
    OrderCancel() parameter object.
    """
    logger.info(f"Cancelling order ib_order_id={ib_order_id}")
    app.cancelOrder(ib_order_id, OrderCancel())


def cancel_due_orders(app) -> int:
    """Cancel every working order of this connection's client past its
    cancel_at deadline. Called once per live-loop iteration --
    restart-safe since cancel_at is persisted in the orders table, not held in
    memory. Returns the number of cancel requests sent.
    """
    due = _tdb.get_orders_due_for_cancel(app.clientId, now_iso())
    for row in due:
        cancel_order(app, row["ib_order_id"])
    return len(due)
