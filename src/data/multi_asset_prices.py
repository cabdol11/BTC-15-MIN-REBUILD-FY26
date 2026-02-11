"""
Multi-Asset Multi-Exchange Price Feeds

Fetches real-time prices for BTC, ETH, and SOL from multiple exchanges
to approximate CF Benchmarks RTI settlement prices.

Exchange support:
  | Exchange | BTC | ETH | SOL |
  |----------|-----|-----|-----|
  | Coinbase | yes | yes | yes |
  | Kraken   | yes | yes | yes |
  | Bitstamp | yes | yes | no  |
  | Gemini   | yes | yes | yes |
"""
import requests
from datetime import datetime, timezone
from typing import Optional, Dict
from dataclasses import dataclass
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from src.strategy.crypto_15m import AssetConfig, ALL_CONFIGS


@dataclass
class MultiExchangePrice:
    """Prices from multiple exchanges for a single asset"""
    asset: str
    timestamp: datetime
    prices: Dict[str, Optional[float]]  # exchange_name -> price

    @property
    def available_prices(self):
        return [p for p in self.prices.values() if p is not None]

    @property
    def median_price(self) -> Optional[float]:
        prices = self.available_prices
        if not prices:
            return None
        prices.sort()
        n = len(prices)
        if n % 2 == 0:
            return (prices[n//2 - 1] + prices[n//2]) / 2
        return prices[n//2]

    @property
    def spread(self) -> Optional[float]:
        prices = self.available_prices
        if len(prices) < 2:
            return None
        return (max(prices) - min(prices)) / min(prices)

    @property
    def best_estimate(self) -> Optional[float]:
        return self.median_price

    # Convenience accessors
    @property
    def coinbase(self) -> Optional[float]:
        return self.prices.get("coinbase")

    @property
    def kraken(self) -> Optional[float]:
        return self.prices.get("kraken")

    @property
    def bitstamp(self) -> Optional[float]:
        return self.prices.get("bitstamp")

    @property
    def gemini(self) -> Optional[float]:
        return self.prices.get("gemini")


class MultiAssetPriceData:
    """
    Multi-exchange price feeds for BTC, ETH, and SOL.

    CF Benchmarks settles on aggregated exchange data, so we fetch
    from the same constituent exchanges to approximate the settlement price.
    """

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0"})

    def get_prices(self, config: AssetConfig) -> MultiExchangePrice:
        """Get multi-exchange prices for a single asset"""
        prices = {}

        if config.coinbase_pair:
            prices["coinbase"] = self._get_coinbase(config.coinbase_pair)
        if config.kraken_pair:
            prices["kraken"] = self._get_kraken(config.kraken_pair)
        if config.bitstamp_pair:
            prices["bitstamp"] = self._get_bitstamp(config.bitstamp_pair)
        if config.gemini_pair:
            prices["gemini"] = self._get_gemini(config.gemini_pair)

        return MultiExchangePrice(
            asset=config.symbol,
            timestamp=datetime.now(timezone.utc),
            prices=prices
        )

    def get_all_prices(self) -> Dict[str, MultiExchangePrice]:
        """Get prices for all configured assets"""
        result = {}
        for symbol, config in ALL_CONFIGS.items():
            result[symbol] = self.get_prices(config)
        return result

    # --- Exchange-specific fetchers ---

    def _get_coinbase(self, pair: str) -> Optional[float]:
        """Coinbase spot price. Pair format: BTC-USD, ETH-USD, SOL-USD"""
        try:
            r = self.session.get(
                f"https://api.coinbase.com/v2/prices/{pair}/spot",
                timeout=5
            )
            r.raise_for_status()
            return float(r.json()["data"]["amount"])
        except Exception:
            return None

    def _get_kraken(self, pair: str) -> Optional[float]:
        """Kraken ticker. Pair format: XBTUSD, ETHUSD, SOLUSD"""
        try:
            r = self.session.get(
                "https://api.kraken.com/0/public/Ticker",
                params={"pair": pair},
                timeout=5
            )
            r.raise_for_status()
            data = r.json()
            if not data.get("error"):
                # Kraken returns results keyed by internal pair name
                result = data.get("result", {})
                if result:
                    ticker_data = list(result.values())[0]
                    return float(ticker_data["c"][0])  # Last trade price
        except Exception:
            pass
        return None

    def _get_bitstamp(self, pair: str) -> Optional[float]:
        """Bitstamp ticker. Pair format: btcusd, ethusd"""
        try:
            r = self.session.get(
                f"https://www.bitstamp.net/api/v2/ticker/{pair}/",
                timeout=5
            )
            r.raise_for_status()
            return float(r.json()["last"])
        except Exception:
            return None

    def _get_gemini(self, pair: str) -> Optional[float]:
        """Gemini ticker. Pair format: btcusd, ethusd, solusd"""
        try:
            r = self.session.get(
                f"https://api.gemini.com/v1/pubticker/{pair}",
                timeout=5
            )
            r.raise_for_status()
            return float(r.json()["last"])
        except Exception:
            return None


def main():
    """Test multi-asset price feeds"""
    print("=" * 60)
    print("MULTI-ASSET PRICE FEED TEST")
    print("=" * 60)

    data = MultiAssetPriceData()
    all_prices = data.get_all_prices()

    for symbol, prices in all_prices.items():
        print(f"\n--- {symbol} ---")
        for exchange, price in prices.prices.items():
            if price is not None:
                print(f"  {exchange:>10}: ${price:,.2f}")
            else:
                print(f"  {exchange:>10}: N/A")

        if prices.median_price:
            print(f"  {'median':>10}: ${prices.median_price:,.2f}")
        if prices.spread is not None:
            print(f"  {'spread':>10}: {prices.spread*100:.4f}%")
        count = len(prices.available_prices)
        print(f"  sources: {count}/{len(prices.prices)}")


if __name__ == "__main__":
    main()
