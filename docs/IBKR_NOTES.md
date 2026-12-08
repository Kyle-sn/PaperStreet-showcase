# IBKR API Notes

Operational notes, gotchas, and decisions specific to the Interactive Brokers Python API.
This document supplements `ARCHITECTURE.md` (which covers the EWrapper/EClient architecture) with
practical knowledge accumulated from building and running PaperStreet.

---

## Connection

### TWS vs. IB Gateway

We run **IB Gateway** (paper, port `4002`) for all API connections, managed by IBC for unattended
login/logoff (see `DEPLOYMENT.md` §3.1-3.2). TWS is not used; Gateway is headless and lighter-weight,
with an identical API surface.

- TWS paper trading port: `7497`
- TWS live trading port: `7496`
- IB Gateway paper trading port: `4002`
- IB Gateway live trading port: `4001`

Gateway must be running and configured to allow API connections (localhost-only, auto-accept).
Gateway has a daily auto-logout the same as TWS; current configuration is to not run through it at
all — IBC starts Gateway before market open and shuts it down at 4:30pm ET after the close
(`AutoLogoffTime` in `config.ini`), so the daily reset happens while nothing is connected. See
`DEPLOYMENT.md` §3.2/§9 for the reasoning.

### Client ID

Each connection to Gateway requires a unique `clientId` (integer). If two connections attempt to
use the same `clientId`, the second will be rejected. Use a consistent, documented `clientId` per
use case (e.g. `clientId=1` for the main app, `clientId=2` for a separate data-pull script).
PaperStreet's assignments:

| Client ID | Used by |
|---|---|
| 0 | `ORDERS_CLIENT_ID`, Gateway's Master Client ID (reserved; never assigned to a config) |
| 101 / 5001 | `canary_metronome` orders / session |
| 102 / 5002 | `canary_zrevert` orders / session |
| 6001 | `RESEARCH_CLIENT_ID`, notebooks and scripts (reserved) |

Each live-engine process's pair of IDs comes from its `config/strategies/<instance>.toml`, validated for cross-config uniqueness at startup (`utils/engine_config.py`).

**Master API Client ID.** The connection holding Gateway's Master API Client ID can receive
order callbacks for *every* API client, not just its own. Which ID that is on the VM is unknown:
it's a GUI-only Gateway setting, not stored in `jts.ini`, and IBC's `OverrideTwsMasterClientID=`
is left unset, so Gateway's own default applies. `IBApp._is_foreign_callback` makes this safe
either way: an order callback whose client ID doesn't match the connection's own is logged and
skipped, never written.

### Connection Readiness

Do **not** assume the connection is ready to use immediately after `connect()` returns. The system
is ready when `nextValidId` fires on the EWrapper. Use a `threading.Event` to block the main thread
until that callback is received:

```python
connected_event = threading.Event()

def nextValidId(self, order_id):
    self.nextOrderId = order_id
    connected_event.set()

app.connect("127.0.0.1", 4002, clientId=1)
thread = threading.Thread(target=app.run, daemon=True)
thread.start()
connected_event.wait(timeout=10)
```

Gateway's API socket opens only after its Java startup and login finish (~20-30s after the
process starts), and systemd's `After=gateway-ibc.service` only orders against the *process*. A
client started alongside Gateway therefore times out and exits. `scripts/start_engines.sh` waits
for the socket (`scripts/wait_for_port.sh`) before starting the engines; `Restart=always` on the
engine unit remains the backstop for an intra-day Gateway restart.

### Reconnect Behavior

The IBKR API does not auto-reconnect. If Gateway restarts (e.g. daily auto-restart) the socket
connection drops, `error()` fires with error code `1100` (connectivity lost) or `1102` (restored),
and `nextValidId` fires again when connectivity is restored. PaperStreet rebuilds the connection
itself rather than relying on any of this; see `ARCHITECTURE.md` → `ib_app.py`, Connection-loss
recovery.

---

## Order IDs

### nextValidId and get_next_order_id()

IBKR requires that every `placeOrder` call use an order ID that is strictly greater than any
previously used ID. The `nextValidId` callback provides the starting point on connection.

`IBApp.get_next_order_id()` is the only correct way to obtain an order ID. It is thread-safe
(locked by `_id_lock`) and auto-increments. Never read or write `self.nextOrderId` directly.

### permId vs orderId

IBKR assigns two IDs to every order:
- `orderId` — the client-assigned ID passed to `placeOrder`. Used to match `orderStatus` callbacks.
- `permId` — a permanent, globally unique ID assigned by IBKR. Persisted to the DB via
  `update_order_status_by_ib_id()`. Use `permId` for any long-term record keeping.

---

## Market Data

### Subscription Types

| Method | Use Case | Notes |
|---|---|---|
| `reqMktData` | Live streaming quotes (bid/ask/last) | Requires market data subscription |
| `reqRealTimeBars` | 5-second OHLCV bars, live | Limited to 5-sec resolution |
| `reqHistoricalData` | OHLCV bars, historical or live "keep up to date" | Primary data source for mid-freq strategies |

For mid-frequency strategies, `reqHistoricalData` with `keepUpToDate=True` is the recommended
pattern — it backfills history on connect, then delivers new bars as they complete.

### Historical Data Rate Limits

IBKR enforces hard rate limits on `reqHistoricalData`:
- **Maximum 60 historical data requests per 10 minutes** (6 per minute)
- **Maximum 2 identical (same contract + bar size + duration) requests within 15 seconds**
- Exceeding limits results in error code `162` ("Historical Market Data Service error")

Mitigation: serialize historical data requests, add a brief delay between calls, and cache
results to the database rather than re-fetching data you already have.

### Historical Bar Delay

Without a real-time market data subscription for the API, IBKR answers `reqHistoricalData` with
error `2188` ("Up-to-the-second historical data requires additional subscription for the API")
**and still returns bars, but delayed**: each 5-minute bar appears in the response about 11
minutes after it closes (measured from `market_data_bars.created_at` against bar end, constant
across days). The `2188` line is logged at ERROR level but the request succeeds.

Consequences to design around:
- Every bar-driven signal acts ~11 minutes after the bar's end. A bar's wall-clock arrival is
  `bar_end + ~11 min`, not `bar_end`.
- The day's last bar (15:55-16:00 ET) lands in the cache around 16:11 ET, which is why the EOD
  invariant check runs at close + 20 min (`utils/market_calendar.py`).
- Schedules keyed to bar time-of-day fire late by the same amount: a bar starting after ~15:39 ET
  is acted on after the 16:00 close. The canary EOD flatten is therefore keyed to the 15:35 bar
  (`FLATTEN_MINUTES_BEFORE_CLOSE = 25`), acted on at ~15:51 ET.

### Bar Sizes (reqHistoricalData)

Valid `barSizeSetting` strings for mid-frequency use:
```
"1 min", "2 mins", "3 mins", "5 mins", "10 mins", "15 mins", "20 mins", "30 mins",
"1 hour", "2 hours", "3 hours", "4 hours", "8 hours", "1 day"
```
Note the plural-vs-singular inconsistency in IBKR's API — "1 min" but "2 mins".

### `whatToShow` Parameter

Common values for `reqHistoricalData`:
- `"TRADES"` — actual trade prices, **split-adjusted only** (price return). The default.
- `"ADJUSTED_LAST"` — **total-return**: split *and* dividend adjusted (dividends reinvested).
  For SPY the TRADES/ADJUSTED_LAST ratio runs ~1.45→1.00 over 1996→2026 — i.e. price-return
  drops the entire dividend stream. Use this for equity strategies whose **equity curve** (or a
  total-return benchmark) must include dividends, even though return-based *signals* (RSI, SMA)
  are nearly indifferent to the choice.
- `"MIDPOINT"` — midpoint of bid/ask. Useful for instruments that trade wide.
- `"BID"` / `"ASK"` — one side of the spread.

**Configurable end-to-end (the parity pattern).** `whatToShow` is a first-class parameter, not a
hardcoded constant. It threads from the caller through the IBKR request *and* the cache upsert
(`market_data/ibkr_client.py`), `MarketDataService.get_*`, `BacktestConfig.what_to_show` + the
backtest loader, and the live engine's per-instance `config/strategies/<name>.toml`
(`what_to_show`, default `"TRADES"` — see `utils/engine_config.py`). See `BACKTESTING.md` → Data basis for the TRADES-vs-ADJUSTED_LAST convention this
implements. (parity test: `tests/test_market_data_what_to_show.py`.)

### `formatDate` Parameter

`reqHistoricalData`'s `formatDate` controls how `BarData.date` is encoded in the response:
- `1` (used for all daily/weekly/monthly requests) — `"YYYYMMDD"`, no time component.
- `1` for an **intraday** request means `"YYYYMMDD HH:MM:SS"`, optionally followed by a
  timezone name (one or two spaces as the date/time separator). Whether that name is present
  depends on the Gateway/TWS version, so don't assume it: Gateway 10.50 labels it
  (`"20260929 09:30:00 US/Eastern"`); a label-less string would be in TWS's display timezone.
- `2` (used for all **intraday** requests, `market_data/ibkr_client.py`) — Unix epoch seconds
  (UTC), tz-unambiguous by construction and independent of Gateway version or TWS's configured
  display timezone. It agrees with the `formatDate=1` label for the same bar. Daily requests stay on `formatDate=1` — a date has no time component to disambiguate,
  so there's nothing for `formatDate=2` to fix there.

### Equity and VIX Daily Depth

Probed with `research/killed/stress_residual_reversal/ibkr_depth_probe.py` (daily, `useRTH=1`):

| Instrument | Earliest bar | Notes |
|---|---|---|
| SPY | 1996-10-21 | Capped by the `30 Y` request; deeper history exists. |
| QQQ, XLK/XLF/XLE | 1999-03-10, 1998-12-22 | Inception-limited. |
| AAPL, MSFT | 1996-10-21 on `30 Y`; AAPL reaches 1991-10-23 on `35 Y` | Request-capped, not data-limited. |
| NVDA, TSLA | 1999-01-22, 2010-06-29 | Inception-limited. |
| VIX (`secType=IND`, `exchange=CBOE`, `TRADES`) | **2005-10-03** | Same start for `20 Y`, `30 Y` and `35 Y`, so this is IBKR's limit, not the request. VIX is 5,273 bars, volume 0 is normal. |
| Closed names (SIVB, FRC) | none | Nothing served, confirming IBKR equity history is survivor-only. |

- `TRADES` and `ADJUSTED_LAST` return identical bar counts and date ranges.
- **Holiday placeholder bar:** QQQ, AAPL, MSFT and NVDA each carry one zero-volume
  `open==high==low==close` bar on 2005-02-21 (Presidents' Day, market closed). SPY, the sector ETFs and TSLA do not. Mask `volume==0` flat bars before computing returns. This is
  not the futures degeneracy described below: it is a single holiday row, not a run.
- **Error 322 "Duplicate ticker ID"** follows a request that timed out without
  `historicalDataEnd`: reusing the `reqId` collides with the still-live request. Use a fresh
  `reqId` per request and `cancelHistoricalData` the previous one.
- On `HISTORICAL_DATA_REQUEST_ID`, `IBApp.error()` ends a rejected request (see Error Codes). The
  research probes that call `reqHistoricalData` with their own request ids do not get this and
  still only end at the caller's timeout; use a short timeout (20 s) for existence probes.

### Equity daily volume

`reqHistoricalData` daily `volume` for US stocks is in shares (not lots) and is **split-adjusted**
(the ratio of Databento consolidated dollar volume to IBKR `close x volume` has no step at split
dates: AVGO 2.14 before and 1.83 after its 10:1, SMCI 1.64 and 1.24). So `close x volume` from
`TRADES` is a dollar volume without un-splitting; only a raw-price test (e.g. a price floor)
needs the splits undone. It undercounts consolidated volume by a name- and time-varying factor
(cache dollar volume is 1.3x to 2.4x IBKR `close x volume`; MSFT 2.4 in 2024H2 and 1.7 in
2026H2), so a liquidity rank built on it is a noisy proxy for the consolidated rank.

### Contract Details and `stockType`

`reqContractDetails` returns `ContractDetails.stockType`, which classifies US listings:
`COMMON`, `ETF`, `ADR`, `REIT`, `NY REG SHRS`, `CLOSED-END FUND`, `ETN`, `MLP`. Over the 600
most liquid names in the equity cache, 596 resolved with exactly one match each. Notes:
- It is the **current** classification, not point-in-time, and names that have been renamed,
  acquired or taken private (no longer listed) come back with no details (error `200`).
- Class shares use a space, not a dot: `BRK.B` is `BRK B`.
- `IBApp` implements no `contractDetails` / `contractDetailsEnd` callbacks. The research probe
  (`research/killed/stress_residual_reversal/ibkr_reference_probe.py`) attaches them to its own
  `Session`'s app instance and treats `error()` for the request id as end-of-request, because
  a rejected request never sets an end event.

### Cache vs IBKR close agreement

For 14 names with splits and dividends over 2024-07 to 2026-07 (518 sessions), IBKR `TRADES`
daily closes equal the equity cache's `close_split`, and `ADJUSTED_LAST` equals `close_adj`, to
a worst single-day gap of 0.028%. `ADJUSTED_LAST` is adjusted through the request date, so
compare it by constancy of the ratio, not by level, against a cache that ends earlier.

### cancelOrder Requires an OrderCancel Parameter (ibapi 10.x)

`EClient.cancelOrder(orderId, orderCancel)` takes an `ibapi.order_cancel.OrderCancel()` instance
as of ibapi 10.x — calling it with just an order id (the pre-10.x signature) raises a
`TypeError`. `orders/order_handler.py::cancel_order` is the one wrapper; call it rather than
`app.cancelOrder()` directly.

### WAP (Weighted Average Price)

Historical bars include `bar.average` which is the volume-weighted average price (WAP/VWAP) for
that bar. This is distinct from `(open + close) / 2` and is often more useful for signal work.

---

## Account and Position Updates

### reqAccountUpdates vs. reqPositions

There are two ways to get position data from IBKR:

1. `reqAccountUpdates(True, account)` — subscribes to `updateAccountValue` and `updatePortfolio`
   callbacks. This is what PaperStreet uses. It provides a richer data set (PnL, margins, etc.)
   and fires an initial full snapshot followed by incremental updates on every change.
2. `reqPositions()` — fires `position()` callbacks with a one-time snapshot of all positions.
   PaperStreet never sends it, and IBApp does not override `position()`/`positionEnd()`.

Use `reqAccountUpdates` for live operation. `reqPositions` is useful for a one-off check or
debugging; override `position()` on IBApp first if you need the data.

### Update Frequency

`updateAccountValue` and `updatePortfolio` fire:
- Once on initial subscription (full snapshot of all values)
- Subsequently only when a value changes, at most every 3 minutes. **A quiet account can go
  completely silent** after the initial snapshot (observed on the paper account: no callbacks for
  hours with no position changes), so the absence of updates is not evidence of a dead connection
  and the arrival of updates cannot be relied on as a liveness signal.

`Session.poll_liveness()` compensates with `reqCurrentTime` (connection probe, `currentTime`
callback) and a periodic one-shot `reqAccountSummary` (cancelled in `accountSummaryEnd`; IBKR caps
concurrent summary subscriptions). Between polls `self.account` and `self.positions` can still be
slightly stale. For a mid-frequency system this is acceptable, but do not treat them as
tick-accurate.

### Closed Positions

When `updatePortfolio` fires with `position == 0`, IBApp removes that symbol from `self.positions`.
After a full exit, `get_position(symbol)` will return `0.0` as expected.

---

## Orders and Execution

### Order Status Lifecycle

IBKR order statuses (received via `orderStatus`):
```
PreSubmitted → Submitted → Filled
                         → Cancelled
                         → Inactive  (e.g. outside trading hours)
```

Not all statuses fire on every order. The key ones to handle are:
- `Submitted` — order is live at the exchange
- `Filled` — completely filled (also confirmed by `execDetails`)
- `Cancelled` — user or system cancellation

Partial fills arrive as `orderStatus` with `filled > 0` and `remaining > 0`, followed by
`execDetails` for each partial execution.

### execDetails vs. orderStatus

Both callbacks fire on fills, but they contain different information:
- `orderStatus` — broker-level fill summary (filled qty, avg price, remaining)
- `execDetails` — individual execution record (exchange, execution ID, timestamp, side)
- `commissionAndFeesReport` — commission/fees and realized PnL, fires after `execDetails`

All three are persisted to the database. Use `execDetails` as the authoritative fill record;
`commissionAndFeesReport` is linked to it via `execId`.

### Error Codes to Know

| Code | Meaning | Action |
|---|---|---|
| `2104` | Market data farm connection OK | Informational, log and ignore |
| `2106` | HMDS data farm connection OK | Informational, log and ignore |
| `2158` | Sec-def data farm connection OK | Informational, log and ignore |
| `162` | Generic HMDS (historical data) error; the text says which. Pacing violations, and "Trading TWS session is connected from a different IP address" (the account is logged in elsewhere, e.g. the IBKR phone app; clears once that session ends) | Transient: the client retries once; read the message |
| `200` | No security definition found | Bad contract definition |
| `201` | Order rejected | Check order parameters |
| `354` | Requested market data not subscribed | Missing market data subscription |
| `2188` | Up-to-the-second historical data requires additional subscription | Bars are delayed ~11 min (see Historical Bar Delay); logged at ERROR but not a failure |
| `1100` | Connectivity lost | Begin reconnect procedure |
| `1102` | Connectivity restored | Re-subscribe to account updates |
| `10147` | OrderId not found (cancel) | Order may already be done |

Codes `2104`, `2106`, `2158` are handled in `IBApp.error()` as INFO-level, not errors. All others
log at ERROR level.

`IBApp.error()` uses the ibapi 10.x signature `(reqId, errorTime, errorCode, errorString,
advancedOrderRejectJson)`. The pre-10.x shape lacks `errorTime` and shifts every field by one, so
code-keyed handling silently never matches.

An error on `HISTORICAL_DATA_REQUEST_ID` outside the 2100-2199 warning range (2188 still delivers
bars) is stored in `IBApp.historical_data_error` and sets `_historical_data_event`, so
`IBKRMarketDataClient` fails immediately with the IBKR code in the message instead of waiting out
the timeout, then retries once (except `200`). It raises `HistoricalDataError`, distinguishing
rejection, timeout and zero bars.

---

## Known Limitations and Gotchas

- **No auto-reconnect**: If Gateway restarts, the connection drops silently. Manual restart or
  custom reconnect logic is required.
- **Historical data threading**: `reqHistoricalData` is asynchronous. Use `_historical_data_event`
  to block until `historicalDataEnd` fires. Do not assume data is available immediately after
  the request call.
- **Contract qualification**: Some contracts require `reqContractDetails` to obtain the full
  `conId` before use. Unqualified contracts can result in error `200`.
- **Fractional shares**: IBKR supports fractional shares for some securities, but order quantity
  must be specified carefully. The `Decimal` type is used for position sizes in IBKR callbacks
  for this reason.
- **Paper vs. Live**: Paper trading accounts have slightly different behavior (fill simulation,
  not real market fills). Strategies validated in paper may behave differently live, especially
  around limit order fills and partial fills.
- **reqMktData snapshot mode**: Passing `snapshot=True` to `reqMktData` returns a one-time quote
  rather than a live stream. This counts against request limits differently.
- **Degenerate historical futures bars beyond real entitlement depth**: `reqHistoricalData` on a
  CONTFUT/FUT contract can return `historicalDataEnd` successfully (no error, no empty result) for
  dates beyond what this account's market data subscription actually covers, but the bars for that
  stretch are **not real** — `open == high == low == close` with `volume == 0`, silently repeated
  for every bar. Discovered on CL (NYMEX front-month continuous): a `durationStr="50 Y"` request
  returned bars back to 2018-01-24 with no error, but 1,550 of 2,116 bars (73%, everything before
  2024-09-17) were flat/zero-volume — including 2020-04-20, the day front-month WTI famously
  settled negative, reading a flat **positive** $38.83. Root cause not confirmed, but the shape
  (a plausible-looking price repeated with no range or volume, cutting off at a specific date
  rather than erroring) is consistent with a missing NYMEX energy historical-data entitlement on
  this account/subscription, with IBKR backfilling a stale-snapshot placeholder instead of
  rejecting the request. **Do not trust a wide date range on its own as evidence of usable
  coverage for futures** — check for `open==high==low==close and volume==0` runs before treating
  any part of a futures pull as real (`research/killed/petroleum_status_drift/ibkr_depth_probe.py::_flat_bar_mask`
  has a reusable check). This has not been observed on the equity/STK bar path.
- **CONTFUT rejects `endDateTime`**: `reqHistoricalData` on a `secType="CONTFUT"` contract errors
  with code `10339` ("Setting end date/time for continuous future security type is not allowed")
  if `endDateTime` is non-empty. A CONTFUT pull can only ask "how far back from now", not "as of
  this past date" — there is no way to page a CONTFUT request backward the way an STK/individual
  FUT request can. Walking further back requires individual dated FUT contracts instead (see next
  point).
- **Individual expired FUT contracts need `endDateTime` anchored at their own expiration, not
  omitted**: for an expired `secType="FUT"` contract, an empty `endDateTime` does **not** default
  to that contract's last trading day — it defaults to *now*, so a contract that stopped trading
  years ago naturally returns "no data" for a window ending today. Anchor `endDateTime` near the
  contract's approximate expiration explicitly. Separately, on this account individual dated CL
  FUT contracts only resolved via symbol+`lastTradeDateOrContractMonth` lookup for roughly the
  trailing 12–13 months — older contract-months (tested down to 2001, spaced through 2024)
  returned error `200` ("No security definition has been found for the request") even with the
  endDateTime fix and `includeExpired=True`. Reaching further back would need
  `reqContractDetails`-based conId resolution rather than a bare symbol+month contract.
