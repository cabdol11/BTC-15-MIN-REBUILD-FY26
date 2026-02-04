"""
Polygon.io API client for fetching cryptocurrency price data
"""
import time
import requests
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from dataclasses import dataclass
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import POLYGON_API_KEY, POLYGON_BASE_URL, POLYGON_RATE_LIMIT


@dataclass
class Candle:
    """OHLCV candle data"""
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    vwap: Optional[float] = None
    trades: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "vwap": self.vwap,
            "trades": self.trades
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Candle":
        return cls(
            timestamp=datetime.fromisoformat(data["timestamp"]),
            open=data["open"],
            high=data["high"],
            low=data["low"],
            close=data["close"],
            volume=data["volume"],
            vwap=data.get("vwap"),
            trades=data.get("trades")
        )


class PolygonClient:
    """Client for Polygon.io cryptocurrency data API"""

    def __init__(self, api_key: str = POLYGON_API_KEY):
        self.api_key = api_key
        self.base_url = POLYGON_BASE_URL
        self.last_request_time = 0
        self.request_interval = 60 / POLYGON_RATE_LIMIT  # seconds between requests

    def _rate_limit(self):
        """Enforce rate limiting"""
        elapsed = time.time() - self.last_request_time
        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)
        self.last_request_time = time.time()

    def _make_request(self, endpoint: str, params: Optional[Dict] = None) -> Dict:
        """Make rate-limited request to Polygon API"""
        self._rate_limit()

        url = f"{self.base_url}{endpoint}"
        params = params or {}
        params["apiKey"] = self.api_key

        response = requests.get(url, params=params)

        if response.status_code == 403:
            print(f"Polygon API Error 403: Check API key or subscription level")
            return {"results": []}

        response.raise_for_status()
        return response.json()

    def get_aggregates(
        self,
        ticker: str,
        multiplier: int,
        timespan: str,
        from_date: datetime,
        to_date: datetime,
        adjusted: bool = True,
        sort: str = "asc",
        limit: int = 50000
    ) -> List[Candle]:
        """
        Fetch aggregate bars for a crypto ticker

        Args:
            ticker: Crypto ticker (e.g., "X:BTCUSD")
            multiplier: Size of the timespan multiplier
            timespan: minute, hour, day, week, month, quarter, year
            from_date: Start date
            to_date: End date
            adjusted: Whether to adjust for splits
            sort: "asc" or "desc"
            limit: Max results per request

        Returns:
            List of Candle objects
        """
        from_ts = int(from_date.timestamp() * 1000)
        to_ts = int(to_date.timestamp() * 1000)

        endpoint = f"/v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from_ts}/{to_ts}"

        params = {
            "adjusted": str(adjusted).lower(),
            "sort": sort,
            "limit": limit
        }

        data = self._make_request(endpoint, params)

        candles = []
        if data.get("results"):
            for bar in data["results"]:
                candle = Candle(
                    timestamp=datetime.fromtimestamp(bar["t"] / 1000),
                    open=bar["o"],
                    high=bar["h"],
                    low=bar["l"],
                    close=bar["c"],
                    volume=bar["v"],
                    vwap=bar.get("vw"),
                    trades=bar.get("n")
                )
                candles.append(candle)

        return candles

    def get_btc_minute_candles(
        self,
        from_date: datetime,
        to_date: datetime
    ) -> List[Candle]:
        """Fetch 1-minute BTC/USD candles"""
        return self.get_aggregates(
            ticker="X:BTCUSD",
            multiplier=1,
            timespan="minute",
            from_date=from_date,
            to_date=to_date
        )

    def get_btc_hourly_candles(
        self,
        from_date: datetime,
        to_date: datetime
    ) -> List[Candle]:
        """Fetch 1-hour BTC/USD candles"""
        return self.get_aggregates(
            ticker="X:BTCUSD",
            multiplier=1,
            timespan="hour",
            from_date=from_date,
            to_date=to_date
        )

    def get_recent_hourly_candles(
        self,
        hours: int = 48
    ) -> List[Candle]:
        """
        Fetch recent hourly candles (works with free Polygon tier)

        Args:
            hours: Number of hours of data to fetch

        Returns:
            List of hourly Candle objects
        """
        to_date = datetime.now()
        from_date = to_date - timedelta(hours=hours)

        return self.get_btc_hourly_candles(from_date, to_date)

    def get_current_price(self, ticker: str = "X:BTCUSD") -> Optional[float]:
        """Get the most recent trade price using previous day endpoint"""
        endpoint = f"/v2/aggs/ticker/{ticker}/prev"
        try:
            data = self._make_request(endpoint)
            results = data.get("results", [])
            if results:
                return results[0].get("c")  # Close price
            return None
        except Exception as e:
            print(f"Error getting current price: {e}")
            return None

    def get_previous_day(self, ticker: str = "X:BTCUSD") -> Optional[Candle]:
        """Get previous day's OHLCV data"""
        endpoint = f"/v2/aggs/ticker/{ticker}/prev"
        try:
            data = self._make_request(endpoint)
            results = data.get("results", [])
            if results:
                bar = results[0]
                return Candle(
                    timestamp=datetime.fromtimestamp(bar["t"] / 1000),
                    open=bar["o"],
                    high=bar["h"],
                    low=bar["l"],
                    close=bar["c"],
                    volume=bar["v"],
                    vwap=bar.get("vw"),
                    trades=bar.get("n")
                )
            return None
        except Exception as e:
            print(f"Error getting previous day: {e}")
            return None

    def fetch_historical_data(
        self,
        ticker: str,
        days: int,
        timespan: str = "minute"
    ) -> List[Candle]:
        """
        Fetch historical data in chunks to handle rate limits

        Args:
            ticker: Crypto ticker
            days: Number of days of history to fetch
            timespan: minute, hour, day

        Returns:
            List of Candle objects
        """
        all_candles = []
        to_date = datetime.now()
        from_date = to_date - timedelta(days=days)

        # For minute data, fetch in daily chunks due to data volume
        if timespan == "minute":
            chunk_days = 1
        elif timespan == "hour":
            chunk_days = 30
        else:
            chunk_days = 365

        current_from = from_date
        while current_from < to_date:
            current_to = min(current_from + timedelta(days=chunk_days), to_date)

            candles = self.get_aggregates(
                ticker=ticker,
                multiplier=1,
                timespan=timespan,
                from_date=current_from,
                to_date=current_to
            )
            all_candles.extend(candles)

            current_from = current_to
            print(f"Fetched {len(candles)} candles up to {current_to.date()}")

        return all_candles


def main():
    """Test the Polygon client"""
    client = PolygonClient()

    # Test fetching recent minute data
    to_date = datetime.now()
    from_date = to_date - timedelta(hours=2)

    print(f"Fetching BTC 1-minute data from {from_date} to {to_date}")
    candles = client.get_btc_minute_candles(from_date, to_date)

    if candles:
        print(f"\nReceived {len(candles)} candles")
        print(f"First candle: {candles[0].timestamp} - Close: ${candles[0].close:,.2f}")
        print(f"Last candle: {candles[-1].timestamp} - Close: ${candles[-1].close:,.2f}")

        # Calculate 1-hour return
        if len(candles) >= 60:
            price_60_min_ago = candles[-60].close
            current_price = candles[-1].close
            return_pct = (current_price - price_60_min_ago) / price_60_min_ago * 100
            print(f"\n60-minute return: {return_pct:+.2f}%")
    else:
        print("No candles received")


if __name__ == "__main__":
    main()
