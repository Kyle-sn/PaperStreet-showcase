# IP to connect to
BROKER_CONNECTION_IP = "127.0.0.1"

# Port to connect to. TWS: 7496 = prod | 7497 = paper. IB Gateway (current): 4001 = prod | 4002 = paper.
BROKER_CONNECTION_PORT = 4002

# Security type
SECURITY_TYPE = "STK"  # or "FUT"

# Exchange routing
EXCHANGE = "SMART"  # or "GLOBEX"

# Currency
CURRENCY = "USD"

# Orders connection ID
# The Master Client ID is set in the Global Configuration and is used to distinguish the
# connecting Client ID used to pull order and orders data even from other API connections.
ORDERS_CLIENT_ID = 0

RESEARCH_CLIENT_ID = 6001

EXECUTIONS_REQUEST_ID = 1001

HISTORICAL_DATA_REQUEST_ID = 3001

ACCOUNT_SUMMARY_REQUEST_ID = 4001
# TODO: look into a request ID manager

# IBKR paper-trading account number — replace before running against a live account
ACCOUNT_NUMBER = "DUxxxxxxx"  # placeholder; real value kept in the private working repo
