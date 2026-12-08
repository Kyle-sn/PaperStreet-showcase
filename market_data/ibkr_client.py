"""
ibkr_client.py

Concrete MarketDataProvider implementation backed by the IBKR TWS API.

Responsibilities
----------------
- Translate MarketDataProvider calls into reqHistoricalData requests
- Wait for the asynchronous IBKR response
- Parse and clean the raw response into a well-formed DataFrame:
    - datetime string → parsed DatetimeIndex
    - daily bars   → date-only index (no time component)
    - intraday bars → timezone-aware DatetimeIndex
- Raise clearly on timeout or empty response

Notes
-----
- Requests are synchronous from the caller's perspective (blocks until data arrives)
- The shared _historical_data_event / historical_data state on IBApp means
  concurrent requests on the same connection are not safe — callers must
  serialize requests (MarketDataService handles this for multi-symbol fetches)
- IBKR pacing limit: 60 historical data requests per 10 minutes
"""

import threading
import time

import pandas as pd

from contracts.contract_handler import ContractHandler
from database import market_data as _mdb
from market_data.base import MarketDataProvider
from utils.connection_constants import HISTORICAL_DATA_REQUEST_ID
from utils.log_config import setup_logger

logger = setup_logger(__name__)

# One retry covers transient rejections (e.g. 162 "connected from a different
# IP address" while the account is logged in elsewhere) so a blip doesn't
# surface as a trading_loop_exception alert. 200 (no security definition) is
# deterministic and not retried.
_RETRY_DELAY_SECONDS = 5
_NON_RETRYABLE_ERROR_CODES = {200}

# Daily bar sizes — datetime column is "YYYYMMDD", no time component
_DAILY_BAR_SIZES = {"1 day", "1 week", "1 month"}

# reqHistoricalData's formatDate=1 intraday timestamps may or may not carry a
# timezone label depending on Gateway/TWS version; a label-less one is in TWS's
# display timezone and needs this fallback to localize it. Gateway 10.50 labels
# them (e.g. "20260929 09:30:00 US/Eastern"), and intraday requests use
# formatDate=2 (epoch seconds) anyway, which is tz-unambiguous and needs no
# label -- this constant is kept only for the formatDate=1 code path, which
# _parse_intraday still supports for any caller/cache data in that form.
DEFAULT_INTRADAY_TZ = "America/Chicago"


class HistoricalDataError(ValueError):
    """A historical request produced no bars. `error_code` is the IBKR error
    that rejected it, or None for a timeout / empty reply."""

    def __init__(self, message: str, error_code: int | None = None):
        super().__init__(message)
        self.error_code = error_code


class IBKRMarketDataClient(MarketDataProvider):

    def __init__(self, ib_app):
        self.ib = ib_app
        # Serializes concurrent callers: IBApp holds one shared Event + buffer,
        # so overlapping requests would mix their data. Callers that need
        # parallelism must open separate IBApp connections.
        self._request_lock = threading.Lock()

    def get_historical_data(self, symbol: str, duration: str, bar_size: str,
                            what_to_show: str = "TRADES",
                            end_date_time: str = "",
                            timeout: int = 30) -> pd.DataFrame:
        """
        Fetch historical bar data from IBKR for a single symbol.

        Parameters
        ----------
        symbol : str
            Ticker symbol (e.g. "SPY").

        duration : str
            Lookback period in IBKR format (e.g. "1 M", "1 Y", "6 M").

        bar_size : str
            Bar size in IBKR format (e.g. "1 day", "5 mins", "1 hour").

        what_to_show : str
            IBKR data basis ("TRADES", "ADJUSTED_LAST", "MIDPOINT", ...).
            Defaults to "TRADES" (split-only price-return) to preserve existing
            behavior. "ADJUSTED_LAST" is total-return (dividends reinvested).
            This value is also the cache key the bars are stored under, so a
            TRADES and an ADJUSTED_LAST fetch of the same symbol/bar_size do not
            collide (see database/market_data.upsert_bars).

        end_date_time : str
            IBKR endDateTime — "" for latest available (default), or
            "YYYYMMDD HH:MM:SS" to anchor the lookback window.

        timeout : int
            Seconds to wait for the IBKR callback before raising.

        Returns
        -------
        pd.DataFrame
            OHLCV DataFrame with a DatetimeIndex, sorted oldest-first.

        Raises
        ------
        HistoricalDataError (a ValueError)
            If the request is rejected, times out, or returns no bars.
        """
        logger.info(
            f"Requesting historical data: symbol={symbol} duration={duration} "
            f"bar_size={bar_size} what_to_show={what_to_show}"
        )

        with self._request_lock:
            try:
                return self._fetch(symbol, duration, bar_size, what_to_show,
                                   end_date_time, timeout)
            except HistoricalDataError as e:
                if e.error_code in _NON_RETRYABLE_ERROR_CODES:
                    raise
                logger.warning(f"{e} -- retrying once in {_RETRY_DELAY_SECONDS}s")
                time.sleep(_RETRY_DELAY_SECONDS)
                return self._fetch(symbol, duration, bar_size, what_to_show,
                                   end_date_time, timeout)

    def _fetch(self, symbol: str, duration: str, bar_size: str,
               what_to_show: str = "TRADES", end_date_time: str = "",
               timeout: int = 30) -> pd.DataFrame:
        contract = ContractHandler.get_contract(symbol)

        # Reset shared state before each request
        self.ib.historical_data = []
        self.ib.historical_data_error = None
        self.ib._historical_data_event.clear()

        # formatDate=2 (epoch seconds) for intraday requests is tz-unambiguous
        # by construction, unlike formatDate=1's label-dependent string (see
        # the DEFAULT_INTRADAY_TZ note above). Daily bars
        # stay on formatDate=1 ("YYYYMMDD") -- they have no time component to
        # disambiguate and this keeps that path unchanged.
        format_date = 1 if bar_size in _DAILY_BAR_SIZES else 2

        self.ib.reqHistoricalData(
            reqId=HISTORICAL_DATA_REQUEST_ID,
            contract=contract,
            endDateTime=end_date_time,
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=1,
            formatDate=format_date,
            keepUpToDate=False,
            chartOptions=[]
        )

        completed = self.ib._historical_data_event.wait(timeout=timeout)

        request = f"{symbol} (duration={duration}, bar_size={bar_size})"
        if self.ib.historical_data_error:
            code, message = self.ib.historical_data_error
            raise HistoricalDataError(
                f"IBKR rejected the historical request for {request}: "
                f"error {code}: {message}", error_code=code)
        if not completed:
            raise HistoricalDataError(
                f"Timed out after {timeout}s waiting for historical data for {request}")
        if not self.ib.historical_data:
            raise HistoricalDataError(
                f"IBKR returned zero bars for {request}. Check that the symbol "
                "is valid and the duration/bar_size combination is supported.")

        df = pd.DataFrame(self.ib.historical_data)
        df = self._parse_datetime_index(df, bar_size)

        logger.info(f"Received {len(df)} bars for {symbol}")

        try:
            _mdb.upsert_bars(
                symbol=symbol,
                bars=self.ib.historical_data,
                sec_type=contract.secType,
                bar_size=bar_size,
                what_to_show=what_to_show,
            )
        except Exception as e:
            logger.warning(f"DB upsert_bars failed for {symbol}: {e}")

        return df

    def _parse_datetime_index(self, df: pd.DataFrame, bar_size: str) -> pd.DataFrame:
        """
        Parse the raw datetime string from IBKR into a proper DatetimeIndex.

        Daily bars arrive as "YYYYMMDD" — converted to date-only index.
        Intraday bars arrive as "YYYYMMDD HH:MM:SS America/Chicago" (or similar
        timezone) — converted to a timezone-aware DatetimeIndex.

        Parameters
        ----------
        df : pd.DataFrame
            Raw DataFrame with a string "datetime" column.

        bar_size : str
            Used to determine whether this is a daily or intraday request.

        Returns
        -------
        pd.DataFrame
            Same data with "datetime" parsed and set as the index,
            sorted chronologically.
        """
        if bar_size in _DAILY_BAR_SIZES:
            df["datetime"] = pd.to_datetime(df["datetime"], format="%Y%m%d")
        else:
            # Intraday arrives as either a formatDate=2 epoch-seconds string
            # (the intraday default; tz-unambiguous) or, for any caller
            # still requesting formatDate=1, "YYYYMMDD HH:MM:SS" optionally
            # followed by a timezone name. The date/time separator may be one
            # or two spaces, so split on whitespace generically rather than a
            # fixed count.
            #   digits only     -> formatDate=2 epoch seconds (UTC)
            #   2 tokens        -> "YYYYMMDD", "HH:MM:SS"   (no tz label; localize)
            #   3 tokens        -> ..., plus a timezone name (use it directly)
            def _parse_intraday(s: str) -> pd.Timestamp:
                s = s.strip()
                if s.isdigit():
                    return pd.to_datetime(int(s), unit="s", utc=True)
                parts = s.split()
                dt = pd.to_datetime(f"{parts[0]} {parts[1]}", format="%Y%m%d %H:%M:%S")
                tz = parts[2] if len(parts) >= 3 else DEFAULT_INTRADAY_TZ
                return dt.tz_localize(tz)

            df["datetime"] = df["datetime"].apply(_parse_intraday)

        df = df.set_index("datetime").sort_index()
        return df
