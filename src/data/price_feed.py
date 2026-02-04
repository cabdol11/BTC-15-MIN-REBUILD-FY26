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
