import collections
import threading
import time
from decimal import Decimal

from ibapi.client import EClient
from ibapi.commission_and_fees_report import CommissionAndFeesReport
from ibapi.common import OrderId
from ibapi.contract import Contract
from ibapi.execution import Execution
from ibapi.order import Order
from ibapi.order_state import OrderState
from ibapi.utils import floatMaxString  # ibapi 10.x; replaces the removed floatToStr

def decimalMaxString(val):
    return str(val)
from ibapi.wrapper import EWrapper

from alerts import send_alert
from database import account as _adb
from database import trading as _tdb
from database.db import is_lock_error
from utils.connection_constants import ACCOUNT_SUMMARY_REQUEST_ID, HISTORICAL_DATA_REQUEST_ID
from utils.log_config import setup_logger

logger = setup_logger(__name__)

"""
The provided TWS API package use two distinct classes to accommodate the request / response 
functionality of the socket protocol, EClient and EWrapper respectively.

The EWrapper class is used to receive all messages from the host and distribute them amongst 
the affiliated response functions. The EReader class will retrieve the messages from the socket 
connection and decode them for distribution by the EWrapper class.
"""


class IBApp(EWrapper, EClient):
    """
    This implements EWrapper callbacks (things IB calls into this app).
    This inherits EClient methods (things this app uses to call IB).

    EWrapper defines all possible callbacks from IBKR:
    - nextValidId (connection/order IDs)
    - tickPrice / tickSize (market data)
    - orderStatus / openOrder (order events)
    - error (any errors)
    - …and many more.

    The base EWrapper class does nothing by default; it’s essentially a template.
    """

    def __init__(self):
        EClient.__init__(self, self)
        self.nextOrderId = None
        self._account_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self.account = {
            "cash_balance": None,
            "net_liquidation": None,
            "gross_position_value": None,
            "buying_power": None,
            "excess_liquidity": None,
            "maintenance_margin": None,
            "initial_margin": None,
            "realized_pnl": None,
            "unrealized_pnl": None,
        }
        # Epoch seconds of the most recent account/portfolio callback. Read by
        # the RiskGate connection-liveness guard (risk/rules.py) to reject
        # pre-trade when account data has gone stale. None until the first
        # update arrives — treated downstream as "not confirmed live".
        self._last_heartbeat = None
        # Epoch seconds of the most recent `currentTime` reply. Unlike the
        # account heartbeat, IBKR sends nothing unprompted on a quiet account,
        # so this is only fresh if something calls request_current_time().
        self._last_connection_ok = None
        # One-shot account-summary poll state (request_account_summary).
        self._summary_active = False
        self._summary_pnl_tags_seen = set()
        # Keyed by symbol (str). Each value is a dict:
        # {
        #   "position": float,       — net shares held (negative = short)
        #   "market_price": float,
        #   "market_value": float,
        #   "average_cost": float,
        #   "unrealized_pnl": float,
        #   "realized_pnl": float,
        # }
        # Updated by updatePortfolio callbacks (fires on every position change).
        # Positions that are closed (size == 0) are removed from the dict.
        self.positions: dict[str, dict] = {}
        self.historical_data = []
        self._historical_data_event = threading.Event()
        # (error_code, error_string) of the IBKR error that rejected the
        # in-flight historical request, or None. A rejected request never gets
        # historicalDataEnd, so error() sets the event too and the caller reads
        # this to tell a rejection from a timeout or an empty reply.
        self.historical_data_error: tuple[int, str] | None = None
        # Keyed by ib_order_id (this session's client-assigned order id).
        # Populated by openOrder() -- fed on demand by reqOpenOrders(), and
        # also on any unsolicited replay IBKR does after reconnecting. Used
        # for startup reconciliation (DEPLOYMENT.md §6.1): a fresh process
        # can't see a still-working order in its own memory, only IBKR knows.
        self.open_orders: dict[int, dict] = {}
        self._open_order_end_event = threading.Event()
        # DB writes made from IBKR callbacks (see _persist()) never drop
        # silently on failure: they're logged, queued here for run_live.py to
        # alert on each loop iteration, and -- for order/execution writes,
        # which have a cheap re-request -- flag a resync so the DB self-heals
        # instead of staying wrong until the next unrelated callback happens
        # to touch the same row.
        self._persist_failures_lock = threading.Lock()
        self._persist_failures: collections.deque = collections.deque(maxlen=1000)
        self.resync_orders = False
        self.resync_executions = False
        # Populated by managedAccounts() shortly after connect. Read by
        # Session.account_ids for the canary paper-account guard.
        self.account_ids: list[str] = []

    def _is_foreign_callback(self, client_id) -> bool:
        """True if `client_id`, as reported directly by an IBKR order/execution
        callback, does not match this connection's own `self.clientId`.

        Relevant if this connection holds Gateway's Master API Client ID
        (a GUI-only Gateway setting, so which client holds it can't be read
        from config; see docs/IBKR_NOTES.md): the Master Client ID can receive callbacks for
        every API client's orders, not just its own, once a second engine
        process is connected. A mismatch means the event belongs to another
        process and must not be written to this connection's registry/DB
        view. `None` on either side (not yet connected, or an older callback
        shape that doesn't report a client id) means "unknown" rather than
        "foreign" -- only skip on a positive mismatch, never guess.
        """
        if self.clientId is None or client_id is None:
            return False
        return client_id != self.clientId

    def _persist(self, kind: str, fn) -> None:
        """Run a DB write triggered by an IBKR callback without letting a
        failure vanish into a bare `except: log`.

        `fn` is a zero-arg callable (a closure over the callback's locals).
        On failure: logs, queues the failure for run_live.py's per-iteration
        drain+alert (`sqlite_busy` if it's lock contention, `db_write_failed`
        otherwise -- see database/db.py::is_lock_error), and for `kind` in
        {"order", "execution"} sets a resync flag so the next loop iteration
        re-requests IBKR's own state (reqOpenOrders/reqExecutions) rather than
        leaving the DB permanently wrong. "position"/"account"/"commission"
        writes have no cheap re-request; they're logged+queued only.
        """
        try:
            fn()
        except Exception as e:
            locked = is_lock_error(e)
            logger.error(f"DB write failed|kind={kind}|locked={locked}|error={e}")
            with self._persist_failures_lock:
                self._persist_failures.append(
                    {"kind": kind, "error": str(e), "locked": locked, "at": time.time()}
                )
            if kind == "order":
                self.resync_orders = True
            elif kind == "execution":
                self.resync_executions = True

    def drain_persist_failures(self) -> list[dict]:
        """Pop and return every queued _persist() failure since the last drain."""
        with self._persist_failures_lock:
            failures = list(self._persist_failures)
            self._persist_failures.clear()
        return failures

    def nextValidId(self, order_id: int):
        """"
        The nextValidId event provides the next valid identifier needed to place an order. It is necessary to use an
        order ID with new orders which is greater than all previous order IDs used to place an order.
        """
        self.nextOrderId = order_id
        logger.info(f"nextOrderId={order_id}")

    def get_next_order_id(self):
        with self._id_lock:
            if self.nextOrderId is None:
                raise RuntimeError("Not connected to TWS — nextValidId not yet received.")
            oid = self.nextOrderId
            self.nextOrderId += 1
            return oid

    def error(self, req_id, error_time, error_code, error_string,
              advanced_order_reject_json=""):
        # ibapi 10.x inserted errorTime (epoch ms) after reqId; the pre-10.x
        # (reqId, errorCode, errorString) shape shifts every field by one.
        IBKR_INFO_CODES = {
            2104: "Market data farm connection is OK",
            2106: "HMDS data farm connection is OK",
            2158: "Sec-def data farm connection is OK",
        }

        if error_code in IBKR_INFO_CODES:
            # error_string is like "Market data farm connection is OK:cashfarm"
            parts = error_string.split(":")
            farm_name = parts[1] if len(parts) > 1 else None
            if farm_name:
                logger.info(f"{IBKR_INFO_CODES[error_code]} ({farm_name})")
            else:
                logger.info(f"{IBKR_INFO_CODES[error_code]}")
        else:
            logger.error(f"req_id={req_id}|error_code={error_code}|error_string={error_string}|"
                         f"error_time={error_time}|advanced_reject={advanced_order_reject_json}")

            # 2100-2199 are IBKR's non-fatal warnings (e.g. 2188: bars are still
            # delivered, just delayed), so only other codes end the request.
            if req_id == HISTORICAL_DATA_REQUEST_ID and not 2100 <= error_code < 2200:
                self.historical_data_error = (error_code, error_string)
                self._historical_data_event.set()
            # A handful of order-submission errors are terminal rejections that
            # IBKR validates and rejects before the order ever enters the book,
            # so orderStatus never fires and update_order_status_by_ib_id()
            # there never runs -- the row would stay 'PENDING' forever,
            # violating "broker is source of truth" (docs/DEPLOYMENT.md §6.1).
            # Deliberately NOT every non-farm-status code: e.g. 399 is an
            # advisory ("order queued until market open"), not a rejection --
            # the order still proceeds to a real orderStatus, and stomping its
            # row to REJECTED here would race that legitimate update. Only add
            # a code below once its "never reaches orderStatus" behavior has
            # actually been observed, not assumed from IBKR's docs.
            ORDER_REJECTION_CODES = {321}  # "Error validating request" (e.g. Read-Only API)
            if error_code in ORDER_REJECTION_CODES and req_id is not None and req_id > 0:
                # IBKR overloads req_id as the order's orderId for order errors.
                # update_order_status_by_ib_id() is a no-op if no DB row with
                # that ib_order_id exists (e.g. req_id is really an unrelated
                # market-data/historical-data request id).
                self._persist("order", lambda: _tdb.update_order_status_by_ib_id(
                    ib_order_id=req_id,
                    client_id=self.clientId,
                    status="REJECTED",
                    filled_quantity=0,
                    remaining_quantity=0,
                    why_held=error_string,
                ))
                # A hard rejection the engine can't recover from (DEPLOYMENT.md
                # 7.3) -- distinct from a RiskGate rejection, which is the gate
                # working as designed and already handled by the next bar.
                send_alert(
                    "order_rejected",
                    f"order {req_id} rejected (code {error_code}): {error_string}",
                )

    def managedAccounts(self, accounts_list: str):
        """
        Receives the comma-separated list of accounts this connection can manage.
        Fires shortly after connect. Stored for Session.account_ids, used by the
        canary paper-account guard (run_live.py::enforce_paper_guard).
        """
        logger.info(f"managedAccounts={accounts_list}")
        self.account_ids = [a.strip() for a in accounts_list.split(",") if a.strip()]

    # Summary tags that map onto the same `self.account` keys updateAccountValue
    # fills. RealizedPnL/UnrealizedPnL are not plain summary tags; they arrive
    # through the `$LEDGER:USD` group.
    _SUMMARY_TAG_TO_ACCOUNT_KEY = {
        "NetLiquidation": "net_liquidation",
        "GrossPositionValue": "gross_position_value",
        "BuyingPower": "buying_power",
        "ExcessLiquidity": "excess_liquidity",
        "MaintMarginReq": "maintenance_margin",
        "InitMarginReq": "initial_margin",
        "RealizedPnL": "realized_pnl",
        "UnrealizedPnL": "unrealized_pnl",
    }
    ACCOUNT_SUMMARY_TAGS = (
        "NetLiquidation,GrossPositionValue,BuyingPower,ExcessLiquidity,"
        "MaintMarginReq,InitMarginReq,$LEDGER:USD"
    )

    def request_current_time(self):
        """Ask IBKR for its clock; the `currentTime` reply stamps the
        connection-liveness probe. Cheap and not subject to pacing limits."""
        self.reqCurrentTime()

    def currentTime(self, time_: int):
        with self._account_lock:
            self._last_connection_ok = time.time()

    def get_last_connection_ok(self) -> float | None:
        """Epoch seconds of the last `currentTime` reply, or None if none yet.
        Used by the RiskGate connection-liveness guard."""
        with self._account_lock:
            return self._last_connection_ok

    def request_account_summary(self, account: str):
        """Poll a one-shot account summary. IBKR pushes account values only on
        change, so a quiet account never refreshes the `reqAccountUpdates`
        subscription; this forces a fresh snapshot (see accountSummaryEnd).
        Cancels a still-outstanding earlier request first, since IBKR caps
        concurrent summary subscriptions."""
        if self._summary_active:
            self.cancelAccountSummary(ACCOUNT_SUMMARY_REQUEST_ID)
        self._summary_pnl_tags_seen = set()
        self._summary_active = True
        self.reqAccountSummary(ACCOUNT_SUMMARY_REQUEST_ID, "All", self.ACCOUNT_SUMMARY_TAGS)

    def accountSummary(self, req_id: int, account: str, tag: str, value: str, currency: str):
        """
        Receives the account information. This method will receive the account information just as it
        appears in the TWS’ Account Summary Window.
        """
        logger.info(f"req_id={req_id}|account={account}|tag={tag}|value={value}|currency={currency}")

        key = self._SUMMARY_TAG_TO_ACCOUNT_KEY.get(tag)
        if key is None or currency != "USD":
            return
        try:
            number = float(value)
        except ValueError:
            return
        with self._account_lock:
            self.account[key] = number
        if tag in ("RealizedPnL", "UnrealizedPnL"):
            self._summary_pnl_tags_seen.add(tag)

    def accountSummaryEnd(self, req_id: int):
        """
        Notifies when all the accounts’ information has been received. Requires TWS 967+ to receive
        accountSummaryEnd in linked account structures.
        """
        logger.info(f"req_id={req_id}")
        # A completed snapshot is as good as an updateAccountValue push for
        # "account data is fresh". Cancel it: IBKR otherwise keeps streaming
        # the summary and counts it against the concurrent-subscription cap.
        with self._account_lock:
            self._last_heartbeat = time.time()
        self._summary_active = False
        self.cancelAccountSummary(req_id)
        missing = {"RealizedPnL", "UnrealizedPnL"} - self._summary_pnl_tags_seen
        if missing:
            logger.warning(f"Account summary lacked {sorted(missing)}; PnL not refreshed by this poll")

    def updateAccountValue(self, key: str, val: str, currency: str, account_name: str):
        """
        Receives the subscribed account’s information. Only one account can be subscribed at a time.
        After the initial callback to updateAccountValue, callbacks only occur for values which have
        changed. This occurs at the time of a position change, or every 3 minutes at most. This
        frequency cannot be adjusted.
        """
        logger.info(f"key={key}|value={val}|currency={currency}|account_name={account_name}")

        # Any account value arriving is a liveness signal — stamp the heartbeat.
        self._last_heartbeat = time.time()

        if key == "TotalCashBalance" and currency == "USD":
            self.account["cash_balance"] = float(val)
        elif key == "NetLiquidation" and currency == "USD":
            self.account["net_liquidation"] = float(val)
        elif key == "GrossPositionValue" and currency == "USD":
            self.account["gross_position_value"] = float(val)
        elif key == "BuyingPower" and currency == "USD":
            self.account["buying_power"] = float(val)
        elif key == "ExcessLiquidity" and currency == "USD":
            self.account["excess_liquidity"] = float(val)
        elif key == "MaintMarginReq" and currency == "USD":
            self.account["maintenance_margin"] = float(val)
        elif key == "InitMarginReq" and currency == "USD":
            self.account["initial_margin"] = float(val)
        elif key == "RealizedPnL" and currency == "USD":
            self.account["realized_pnl"] = float(val)
        elif key == "UnrealizedPnL" and currency == "USD":
            self.account["unrealized_pnl"] = float(val)

    def _get_account_value(self, key: str) -> float | None:
        with self._account_lock:
            return self.account[key]

    def get_current_cash_balance(self) -> float | None:
        return self._get_account_value("cash_balance")

    def get_current_maintenance_margin(self) -> float | None:
        return self._get_account_value("maintenance_margin")

    def get_realized_pnl(self) -> float | None:
        return self._get_account_value("realized_pnl")

    def get_unrealized_pnl(self) -> float | None:
        return self._get_account_value("unrealized_pnl")

    def get_last_heartbeat(self) -> float | None:
        """Epoch seconds of the last account/portfolio update, or None if none
        received yet. Used by the RiskGate stale-data guard."""
        with self._account_lock:
            return self._last_heartbeat

    def updatePortfolio(self, contract: Contract, position: Decimal, market_price: float, market_value: float,
                        average_cost: float, unrealized_pnl: float, realized_pnl: float, account_name: str):
        """
        Receives the subscribed account's portfolio. This function will receive only the portfolio
        of the subscribed account. After the initial callback to updatePortfolio, callbacks only
        occur for positions which have changed.

        Position state is stored in self.positions keyed by symbol. Closed positions
        (size == 0) are removed so the dict only contains active holdings.
        """
        logger.info(f"symbol={contract.symbol}|sec_type={contract.secType}|exchange=" +
                    f"{contract.exchange}|position={decimalMaxString(position)}|market_price=" +
                    f"{floatMaxString(market_price)}|market_value={floatMaxString(market_value)}|average_cost=" +
                    f"{floatMaxString(average_cost)}|unrealized_PNL={floatMaxString(unrealized_pnl)}" +
                    f"|realized_pnl={floatMaxString(realized_pnl)}|account_name={account_name}")

        symbol = contract.symbol
        pos_float = float(position)

        with self._account_lock:
            self._last_heartbeat = time.time()
            if pos_float == 0:
                self.positions.pop(symbol, None)
            else:
                self.positions[symbol] = {
                    "position": pos_float,
                    "market_price": market_price,
                    "market_value": market_value,
                    "average_cost": average_cost,
                    "unrealized_pnl": unrealized_pnl,
                    "realized_pnl": realized_pnl,
                }

        self._persist("position", lambda: _adb.save_position_snapshot(
            account=account_name,
            symbol=symbol,
            position=pos_float,
            sec_type=contract.secType,
            currency=contract.currency,
            con_id=contract.conId if contract.conId else None,
            market_price=market_price,
            market_value=market_value,
            average_cost=average_cost,
            unrealized_pnl=unrealized_pnl,
            realized_pnl=realized_pnl,
        ))

    def get_position(self, symbol: str) -> float:
        """
        Return the current net position size for the given symbol.

        Returns 0.0 if no position is held (or if updatePortfolio has not yet
        fired for this symbol). Callers should treat this as the broker-confirmed
        position, not an estimate.
        """
        with self._account_lock:
            entry = self.positions.get(symbol)
            return entry["position"] if entry else 0.0

    def accountDownloadEnd(self, account_name: str):
        """
        Notifies when all the account’s information has finished.
        """
        logger.info("accountDownloadEnd")
        self._persist("account", lambda: _adb.save_account_snapshot(account=account_name, **self.account))

    def commissionAndFeesReport(self, commission_and_fees_report: CommissionAndFeesReport):
        """
        When an order is filled either fully or partially, the IBApi.EWrapper.execDetails and
        IBApi.EWrapper.commissionAndFeesReport events will deliver IBApi.Execution and
        IBApi.CommissionAndFeesReport objects. This allows to obtain the full picture of the
        order’s execution and the resulting commissions.

        Note: this callback and its report class were renamed in ibapi 10.x
        (commissionReport/CommissionReport, field `commission`) — the override
        name must match the current EWrapper method or it silently never fires.
        """
        logger.info(commission_and_fees_report)
        r = commission_and_fees_report
        self._persist("commission", lambda: _tdb.update_execution_commission(
            ib_exec_id=r.execId,
            commission=r.commissionAndFees if r.commissionAndFees < 1e308 else None,
            commission_currency=r.currency or None,
            realized_pnl=r.realizedPNL if r.realizedPNL < 1e308 else None,
        ))

    def execDetails(self, req_id: int, contract: Contract, execution: Execution):
        """
        Provides the executions which happened in the last 24 hours.
        """
        logger.info(f"req_id={req_id}|symbol={contract.symbol}|sec_type: {contract.secType}" +
                    f"|currency={contract.currency}|execution={execution}")
        if self._is_foreign_callback(execution.clientId):
            logger.debug(f"Ignoring execDetails for foreign client_id={execution.clientId}")
            return
        def _save():
            order_db_id = _tdb.get_order_db_id(
                execution.orderId, client_id=execution.clientId, ib_perm_id=execution.permId or None
            )
            _tdb.save_execution(
                symbol=contract.symbol,
                side=execution.side,
                shares=float(execution.shares),
                price=execution.price,
                executed_at=execution.time,
                ib_exec_id=execution.execId,
                ib_order_id=execution.orderId,
                order_id=order_db_id,
                account=execution.acctNumber,
                sec_type=contract.secType,
                cum_qty=float(execution.cumQty),
                avg_price=execution.avgPrice,
                liquidation=bool(execution.liquidation),
                exchange=execution.exchange or None,
                client_id=execution.clientId,
            )
        self._persist("execution", _save)
        send_alert(
            "execution_received",
            f"Execution received for order {execution.orderId} ({execution.side} {execution.shares} {contract.symbol} @ {execution.price})",
            min_interval_s=0,
        )

    def execDetailsEnd(self, req_id: int):
        """
        Indicates the end of the Execution reception.
        """
        logger.info(f"req_id={req_id}")

    def openOrder(self, order_id: OrderId, contract: Contract, order: Order, order_state: OrderState):
        """
        Feeds in currently open orders. Fires in response to reqOpenOrders()
        (see orders/order_handler.py::reconcile_open_orders(), used at engine
        startup) and unsolicited on reconnect if this client has working orders.
        """
        logger.info(f"order_id={order_id}|contract={contract}|order={order}|order_state={order_state}")

        if self._is_foreign_callback(order.clientId):
            logger.debug(f"Ignoring openOrder for foreign client_id={order.clientId}")
            return

        perm_id = order.permId or None
        # open_orders holds working orders only: _has_working_order treats any
        # non-terminal entry as blocking, so a terminal one left behind would
        # suppress that symbol's signals for the rest of the process.
        if order_state.status in _tdb.TERMINAL_ORDER_STATUSES:
            self.open_orders.pop(order_id, None)
        else:
            self.open_orders[order_id] = {
                "symbol": contract.symbol,
                "action": order.action,
                "quantity": float(order.totalQuantity),
                "perm_id": perm_id,
                "status": order_state.status,
            }

        # Self-heal the DB row's status against IBKR's (broker is source of
        # truth, DEPLOYMENT.md §6.1) -- covers a row left stale by an unclean
        # shutdown. Deliberately status-only: openOrder() doesn't report
        # filled/remaining/avg_fill_price (only orderStatus()/execDetails()
        # do), so routing this through update_order_status's zero-defaults
        # would wipe a partially-filled order's recorded progress.
        def _save():
            db_id = _tdb.get_order_db_id(order_id, client_id=order.clientId, ib_perm_id=perm_id)
            if db_id is not None:
                _tdb.update_order_status_only(db_id, status=order_state.status, ib_perm_id=perm_id)
        self._persist("order", _save)

    def openOrderEnd(self):
        """
        Notifies the end of the open orders’ reception.
        """
        logger.info("OpenOrderEnd")
        self._open_order_end_event.set()

    def orderStatus(self, order_id: OrderId, status: str, filled: Decimal, remaining: Decimal,
                    avg_fill_price: float, perm_id: int, parent_id: int, last_fill_price: float,
                    client_id: int, why_held: str, mkt_cap_price: float):
        """
        This event is called whenever the status of an order
        changes. It is also fired after reconnecting to TWS if the client has any open orders.
        """
        logger.info(f"order_id={order_id}|status={status}|filled={filled}|remaining={remaining}" +
                    f"|avg_fill_price={avg_fill_price}|perm_id={perm_id}|parent_id={parent_id}" +
                    f"|last_fill_price={last_fill_price}|client_id={client_id}|why_held{why_held}" +
                    f"|mkt_cap_price={mkt_cap_price}")
        if self._is_foreign_callback(client_id):
            logger.debug(f"Ignoring orderStatus for foreign client_id={client_id}")
            return
        # A fill or cancel is reported here, and IBKR does not always follow it
        # with an openOrder, so keep the working-order registry in step.
        if status in _tdb.TERMINAL_ORDER_STATUSES:
            self.open_orders.pop(order_id, None)
        elif order_id in self.open_orders:
            self.open_orders[order_id]["status"] = status
        self._persist("order", lambda: _tdb.update_order_status_by_ib_id(
            ib_order_id=order_id,
            client_id=client_id,
            status=status,
            filled_quantity=float(filled),
            remaining_quantity=float(remaining),
            avg_fill_price=avg_fill_price if avg_fill_price else None,
            last_fill_price=last_fill_price if last_fill_price else None,
            ib_perm_id=perm_id if perm_id else None,
            why_held=why_held if why_held else None,
        ))

    def historicalData(self, reqId, bar):
        self.historical_data.append({
            "datetime": bar.date,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
            "wap": bar.wap,  # ibapi 10.x renamed BarData.average -> BarData.wap
            "bar_count": bar.barCount,
        })

    def historicalDataEnd(self, reqId, start, end):
        logger.info(f"Historical data received: {start} → {end}")
        self._historical_data_event.set()
