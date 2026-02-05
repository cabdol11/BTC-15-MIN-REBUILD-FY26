"""
Real-time cryptocurrency price feeds

Uses free APIs for real-time BTC price data:
- Coinbase (primary)
- CoinGecko (backup)
- Binance (backup)
"""
import requests
from typing import Optional, Dict, List
from datetime import datetime, timedelta
from dataclasses import dataclass


@dataclass
class PricePoint:
    """A single price observation"""
    timestamp: datetime
    price: float
    source: str


@dataclass
class VolumeCandle:
    """1-minute candle with volume data"""
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float  # BTC volume
    quote_volume: float  # USD volume


class PriceFeed:
    """
    Real-time crypto price aggregator

    Fetches prices from multiple free APIs and maintains
    a short history for momentum calculations.
    """

    def __init__(self):
        self.session = requests.Session()
        self.price_history: List[PricePoint] = []
        self.max_history = 100  # Keep last 100 price points

    def get_btc_price(self) -> Optional[float]:
        """
        Get current BTC price from best available source

        Tries sources in order:
        1. Coinbase (most reliable)
        2. CoinGecko
        3. Binance
        """
        price = None
        source = None

        # Try Coinbase first
        price = self._get_coinbase_price()
        if price:
            source = "coinbase"
        else:
            # Try CoinGecko
            price = self._get_coingecko_price()
            if price:
                source = "coingecko"
            else:
                # Try Binance
                price = self._get_binance_price()
                if price:
                    source = "binance"

        if price and source:
            self._record_price(price, source)

        return price

    def _get_coinbase_price(self) -> Optional[float]:
        """Get BTC price from Coinbase"""
        try:
            response = self.session.get(
                "https://api.coinbase.com/v2/prices/BTC-USD/spot",
                timeout=5
            )
            response.raise_for_status()
            data = response.json()
            return float(data["data"]["amount"])
        except Exception as e:
            return None

    def _get_coingecko_price(self) -> Optional[float]:
        """Get BTC price from CoinGecko"""
        try:
            response = self.session.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "bitcoin", "vs_currencies": "usd"},
                timeout=5
            )
            response.raise_for_status()
            data = response.json()
            return float(data["bitcoin"]["usd"])
        except Exception as e:
            return None

    def _get_binance_price(self) -> Optional[float]:
        """Get BTC price from Binance"""
        try:
            response = self.session.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbol": "BTCUSDT"},
                timeout=5
            )
            response.raise_for_status()
            data = response.json()
            return float(data["price"])
        except Exception as e:
            return None

    def _record_price(self, price: float, source: str):
        """Record price to history"""
        self.price_history.append(PricePoint(
            timestamp=datetime.now(),
            price=price,
            source=source
        ))

        # Trim history
        if len(self.price_history) > self.max_history:
            self.price_history = self.price_history[-self.max_history:]

    def get_price_history(self, minutes: int = 15) -> List[Dict]:
        """
        Get price history for the last N minutes

        Returns list of {timestamp, price} dicts
        """
        cutoff = datetime.now() - timedelta(minutes=minutes)
        return [
            {"timestamp": p.timestamp, "price": p.price}
            for p in self.price_history
            if p.timestamp >= cutoff
        ]

    def get_price_change(self, minutes: int = 15) -> Optional[float]:
        """Get price change over last N minutes as percentage"""
        history = self.get_price_history(minutes)

        if len(history) < 2:
            return None

        start_price = history[0]["price"]
        end_price = history[-1]["price"]

        return (end_price - start_price) / start_price

    def get_all_prices(self) -> Dict[str, Optional[float]]:
        """Get prices from all sources for comparison"""
        return {
            "coinbase": self._get_coinbase_price(),
            "coingecko": self._get_coingecko_price(),
            "binance": self._get_binance_price()
        }

    def get_recent_candles(self, minutes: int = 60) -> List[VolumeCandle]:
        """
        Fetch recent 1-minute candles with volume.

        Tries multiple sources in order:
        1. Coinbase Pro (US-friendly, free)
        2. Kraken (US-friendly, free)

        Args:
            minutes: Number of minutes of history to fetch (max 300 for Coinbase)

        Returns:
            List of VolumeCandle objects with OHLCV data
        """
        # Try Coinbase Pro first (US-friendly)
        candles = self._get_coinbase_candles(minutes)
        if candles:
            return candles

        # Try Kraken as backup
        candles = self._get_kraken_candles(minutes)
        if candles:
            return candles

        return []

    def _get_coinbase_candles(self, minutes: int) -> List[VolumeCandle]:
        """Fetch candles from Coinbase Pro API"""
        try:
            # Coinbase uses granularity in seconds (60 = 1 min candles)
            # Max 300 candles per request
            response = self.session.get(
                "https://api.exchange.coinbase.com/products/BTC-USD/candles",
                params={
                    "granularity": 60,  # 1-minute candles
                },
                headers={"Accept": "application/json"},
                timeout=10
            )
            response.raise_for_status()
            data = response.json()

            candles = []
            # Coinbase format: [timestamp, low, high, open, close, volume]
            # Returns most recent first, so reverse
            for k in reversed(data[:minutes]):
                candles.append(VolumeCandle(
                    timestamp=datetime.fromtimestamp(k[0]),
                    open=float(k[3]),
                    high=float(k[2]),
                    low=float(k[1]),
                    close=float(k[4]),
                    volume=float(k[5]),  # BTC volume
                    quote_volume=float(k[5]) * float(k[4])  # Approx USD volume
                ))
            return candles

        except Exception as e:
            # Silent fail, will try next source
            return []

    def _get_kraken_candles(self, minutes: int) -> List[VolumeCandle]:
        """Fetch candles from Kraken API (backup)"""
        try:
            response = self.session.get(
                "https://api.kraken.com/0/public/OHLC",
                params={
                    "pair": "XBTUSD",
                    "interval": 1,  # 1-minute candles
                },
                timeout=10
            )
            response.raise_for_status()
            data = response.json()

            if data.get("error"):
                return []

            result = data.get("result", {})
            # Kraken returns data under the pair key
            ohlc_data = result.get("XXBTZUSD", result.get("XBTUSD", []))

            candles = []
            # Kraken format: [time, open, high, low, close, vwap, volume, count]
            for k in ohlc_data[-minutes:]:
                candles.append(VolumeCandle(
                    timestamp=datetime.fromtimestamp(k[0]),
                    open=float(k[1]),
                    high=float(k[2]),
                    low=float(k[3]),
                    close=float(k[4]),
                    volume=float(k[6]),  # BTC volume
                    quote_volume=float(k[6]) * float(k[4])  # Approx USD volume
                ))
            return candles

        except Exception as e:
            return []

    def calculate_volume_surge(self, lookback_minutes: int = 30) -> Dict[str, any]:
        """
        Calculate volume surge metrics.

        Compares the most recent candle's volume to the average of
        the previous N candles to detect unusual activity.

        Returns:
            Dict with:
            - current_volume: float - Most recent minute's volume
            - avg_volume: float - Average volume over lookback period
            - surge_ratio: float - current / average (>1 = above average)
            - is_surge: bool - True if volume is 2x+ average
            - is_low: bool - True if volume is <0.5x average
        """
        candles = self.get_recent_candles(minutes=lookback_minutes + 5)

        result = {
            "current_volume": 0.0,
            "avg_volume": 0.0,
            "surge_ratio": 1.0,
            "is_surge": False,
            "is_low": False,
            "details": ""
        }

        if len(candles) < 10:
            result["details"] = "Insufficient candle data"
            return result

        # Current volume = last complete candle (not the current forming one)
        current_candle = candles[-2]  # Second to last is last complete
        result["current_volume"] = current_candle.quote_volume  # Use USD volume

        # Average of previous candles (excluding current and the one before)
        prev_candles = candles[:-2]
        if len(prev_candles) < 5:
            result["details"] = "Insufficient history"
            return result

        volumes = [c.quote_volume for c in prev_candles]
        result["avg_volume"] = sum(volumes) / len(volumes)

        if result["avg_volume"] > 0:
            result["surge_ratio"] = result["current_volume"] / result["avg_volume"]
        else:
            result["surge_ratio"] = 1.0

        # Classify
        if result["surge_ratio"] >= 2.0:
            result["is_surge"] = True
            result["details"] = f"VOLUME SURGE: {result['surge_ratio']:.1f}x average"
        elif result["surge_ratio"] >= 1.5:
            result["details"] = f"Above avg volume: {result['surge_ratio']:.1f}x"
        elif result["surge_ratio"] <= 0.5:
            result["is_low"] = True
            result["details"] = f"LOW VOLUME: {result['surge_ratio']:.1f}x average"
        else:
            result["details"] = f"Normal volume: {result['surge_ratio']:.1f}x avg"

        return result

    def calculate_htf_momentum(self) -> Dict:
        """
        Calculate Higher Timeframe (HTF) momentum to understand broader BTC trend.

        Uses 1-minute candles to calculate:
        - 1-hour momentum (price change over last 60 min)
        - 4-hour momentum (price change over last 240 min, or available data)
        - Trend bias (UP, DOWN, NEUTRAL)
        - Strength (STRONG, MODERATE, WEAK)

        This helps the trader lean toward trades that align with the broader trend.

        Returns:
            Dict with:
            - bias: str - "UP", "DOWN", or "NEUTRAL"
            - strength: str - "STRONG", "MODERATE", or "WEAK"
            - h1_change: float - 1-hour price change %
            - h4_change: float - 4-hour price change % (or available)
            - current_price: float - Current BTC price
            - h1_price: float - Price 1 hour ago
            - multiplier: float - Position size multiplier for aligned/opposed trades
            - details: str - Human-readable explanation
        """
        result = {
            "bias": "NEUTRAL",
            "strength": "WEAK",
            "h1_change": 0.0,
            "h4_change": 0.0,
            "current_price": 0.0,
            "h1_price": 0.0,
            "multiplier": 1.0,
            "details": ""
        }

        # Fetch up to 300 minutes of candles (5 hours - Coinbase limit)
        candles = self.get_recent_candles(minutes=300)

        if len(candles) < 60:
            result["details"] = "Insufficient data for HTF momentum"
            return result

        # Current price (most recent complete candle)
        result["current_price"] = candles[-2].close

        # 1-hour momentum (60 candles ago)
        if len(candles) >= 62:
            result["h1_price"] = candles[-62].close
            result["h1_change"] = (result["current_price"] - result["h1_price"]) / result["h1_price"]

        # 4-hour momentum (240 candles ago, or as far back as we have)
        lookback_4h = min(len(candles) - 2, 242)
        if lookback_4h >= 60:
            h4_price = candles[-lookback_4h].close
            result["h4_change"] = (result["current_price"] - h4_price) / h4_price

        # Determine bias based on both timeframes
        h1_up = result["h1_change"] > 0.001  # > 0.1%
        h1_down = result["h1_change"] < -0.001
        h4_up = result["h4_change"] > 0.002  # > 0.2%
        h4_down = result["h4_change"] < -0.002

        # Strong trend: both timeframes agree
        if h1_up and h4_up:
            result["bias"] = "UP"
            if result["h1_change"] >= 0.005 or result["h4_change"] >= 0.01:
                result["strength"] = "STRONG"
                result["multiplier"] = 1.20  # +20% for aligned trades
            else:
                result["strength"] = "MODERATE"
                result["multiplier"] = 1.10
        elif h1_down and h4_down:
            result["bias"] = "DOWN"
            if result["h1_change"] <= -0.005 or result["h4_change"] <= -0.01:
                result["strength"] = "STRONG"
                result["multiplier"] = 1.20
            else:
                result["strength"] = "MODERATE"
                result["multiplier"] = 1.10
        elif h1_up and not h4_down:
            result["bias"] = "UP"
            result["strength"] = "WEAK"
            result["multiplier"] = 1.05
        elif h1_down and not h4_up:
            result["bias"] = "DOWN"
            result["strength"] = "WEAK"
            result["multiplier"] = 1.05
        else:
            result["bias"] = "NEUTRAL"
            result["strength"] = "WEAK"
            result["multiplier"] = 1.0

        # Format details
        h1_dir = "+" if result["h1_change"] >= 0 else ""
        h4_dir = "+" if result["h4_change"] >= 0 else ""
        result["details"] = (
            f"HTF {result['bias']} ({result['strength']}): "
            f"1h {h1_dir}{result['h1_change']*100:.2f}%, "
            f"4h {h4_dir}{result['h4_change']*100:.2f}%"
        )

        return result


def main():
    """Test price feeds"""
    print("=" * 60)
    print("REAL-TIME BTC PRICE FEED TEST")
    print("=" * 60)

    feed = PriceFeed()

    # Get prices from all sources
    print("\nFetching from all sources...")
    prices = feed.get_all_prices()

    for source, price in prices.items():
        if price:
            print(f"  {source}: ${price:,.2f}")
        else:
            print(f"  {source}: FAILED")

    # Get best price
    print(f"\nBest price: ${feed.get_btc_price():,.2f}")

    # Build some history
    print("\nBuilding price history...")
    import time
    for i in range(5):
        price = feed.get_btc_price()
        print(f"  [{i+1}] ${price:,.2f}")
        time.sleep(2)

    history = feed.get_price_history(minutes=1)
    print(f"\nHistory: {len(history)} points")

    if len(history) >= 2:
        change = feed.get_price_change(minutes=1)
        if change:
            print(f"Price change: {change*100:+.4f}%")


if __name__ == "__main__":
    main()
