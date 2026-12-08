from ibapi.order import Order
from utils.log_config import setup_logger

logger = setup_logger(__name__)


def _base_order() -> Order:
    order = Order()
    order.eTradeOnly = False
    order.firmQuoteOnly = False
    return order


def order_from_request(request):
    """
    Translate a strategy's OrderRequest into an IBKR Order.

    This is the single boundary where the broker-agnostic OrderRequest produced
    by a strategy becomes an ibapi Order. Only the order types a strategy can
    currently emit (MKT, LMT) are handled; extend here as the OrderRequest
    contract grows.
    """
    if request.order_type == "MKT":
        order = market_order(request.action, request.quantity)
    elif request.order_type == "LMT":
        order = limit_order(request.action, request.quantity, request.limit_price)
    else:
        raise ValueError(f"Unsupported order_type: {request.order_type}")
    order.tif = request.tif
    return order


def market_order(action, quantity):
    """
    A Market order is an order to buy or sell at the market bid or offer price. A market order
    may increase the likelihood of a fill and the speed of execution, but unlike the Limit
    order a Market order provides no price protection and may fill at a price far lower/higher
    than the current displayed bid/ask.
    """
    order = _base_order()
    order.action = action
    order.orderType = "MKT"
    order.totalQuantity = quantity
    order.tif = "DAY"
    logger.info(f"Generated {order.orderType} order to {action} {quantity} with TIF of {order.tif}")
    return order


def limit_order(action, quantity, limit_price):
    """
    A Limit order is an order to buy or sell at a specified price or better. The Limit order
    ensures that if the order fills, it will not fill at a price less favorable than your limit
    price, but it does not guarantee a fill.
    """
    order = _base_order()
    order.action = action
    order.orderType = "LMT"
    order.totalQuantity = quantity
    order.lmtPrice = limit_price
    order.tif = "DAY"
    logger.info(f"Generated {order.orderType} order to {action} {quantity} with a limit price of {limit_price}")
    return order
