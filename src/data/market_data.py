"""
Enhanced Market Data Collection

Captures all data Jim Simons would require:
1. Multi-exchange BTC prices (to approximate BRTI settlement)
2. Funding rates (market positioning signal)
3. ETH price (correlation/leading indicator)
4. Time-of-day context
5. Volume profile

CF Benchmarks BRTI (Kalshi's settlement source) uses:
- Coinbase, Kraken, Bitstamp, Gemini, itBit, LMAX
- Volume-weighted median price
"""
import requests
from datetime import datetime, timezone
from typing import Optional, Dict, List
from dataclasses import dataclass


@dataclass
class MultiExchangePrice:
    """BTC prices from multiple exchanges for BRTI approximation"""
    timestamp: datetime
    coinbase: Optional[float]
    kraken: Optional[float]
    bitstamp: Optional[float]
    gemini: Optional[float]

    @property
    def median_price(self) -> Optional[float]:
        """Median of available prices (simple BRTI approximation)"""
        prices = [p for p in [self.coinbase, self.kraken, self.bitstamp, self.gemini] if p]
        if not prices:
            return None
        prices.sort()
        n = len(prices)
        if n % 2 == 0:
            return (prices[n//2 - 1] + prices[n//2]) / 2
        return prices[n//2]

    @property
    def spread(self) -> Optional[float]:
        """Max spread between exchanges (data quality indicator)"""
        prices = [p for p in [self.coinbase, self.kraken, self.bitstamp, self.gemini] if p]
        if len(prices) < 2:
            return None
        return (max(prices) - min(prices)) / min(prices)

    @property
    def best_estimate(self) -> Optional[float]:
        """Best estimate of BRTI-like price"""
        return self.median_price


@dataclass
class FundingData:
    """Perpetual futures funding rates"""
    timestamp: datetime
    rate: float  # Current funding rate (8h)
    predicted_rate: Optional[float]  # Next funding rate
    source: str

    @property
    def annualized_rate(self) -> float:
        """Annualized funding rate (3 fundings/day * 365)"""
        return self.rate * 3 * 365

    @property
    def sentiment(self) -> str:
        """Market sentiment from funding"""
        if self.rate > 0.0005:  # >0.05% = very bullish positioning
            return "CROWDED_LONG"
        elif self.rate > 0.0001:
            return "BULLISH"
        elif self.rate < -0.0005:
            return "CROWDED_SHORT"
        elif self.rate < -0.0001:
            return "BEARISH"
        return "NEUTRAL"


@dataclass
class MarketContext:
    """Complete market context for a single point in time"""
    timestamp: datetime

    # Multi-exchange BTC prices
    btc_prices: MultiExchangePrice

    # ETH for correlation
    eth_price: Optional[float]
    eth_btc_ratio: Optional[float]

    # Funding rates
    funding: Optional[FundingData]

    # Time context
    hour_utc: int
    session: str  # ASIA, EUROPE, US
    is_weekend: bool

    # Derived
    @property
    def btc_price(self) -> Optional[float]:
        return self.btc_prices.best_estimate


class EnhancedMarketData:
    """
    Comprehensive market data collector.

    Collects everything needed for rigorous quantitative analysis:
    - Multi-exchange prices for accurate settlement prediction
    - Funding rates for sentiment/positioning
    - Cross-asset data for correlation
    - Time-of-day context for regime detection
    """

    # Tight timeouts — a slow exchange must not block the cycle
    _TIMEOUT = 1.5

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': 'Mozilla/5.0'})
        # Per-exchange sessions for thread safety
        self._exchange_sessions = {
            'coinbase': requests.Session(),
            'kraken': requests.Session(),
            'bitstamp': requests.Session(),
            'gemini': requests.Session(),
        }
        for s in self._exchange_sessions.values():
            s.headers.update({'User-Agent': 'Mozilla/5.0'})
        # Gemini rate limit: 2/sec. Cache price and poll every other call.
        self._gemini_cache: Optional[float] = None
        self._gemini_cycle = 0

    def get_multi_exchange_btc_parallel(self) -> MultiExchangePrice:
        """Get BTC prices from all BRTI constituent exchanges in parallel.
        Gemini is polled every other cycle (rate limit: 2/sec)."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        self._gemini_cycle += 1
        poll_gemini = (self._gemini_cycle % 2 == 0)

        futures = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures['coinbase'] = pool.submit(self._get_coinbase_btc)
            futures['kraken'] = pool.submit(self._get_kraken_btc)
            futures['bitstamp'] = pool.submit(self._get_bitstamp_btc)
            if poll_gemini:
                futures['gemini'] = pool.submit(self._get_gemini_btc)

        results = {}
        for name, future in futures.items():
            try:
                results[name] = future.result(timeout=2.0)
            except Exception:
                results[name] = None

        # Update Gemini cache or use cached value
        if poll_gemini:
            self._gemini_cache = results.get('gemini')
        gemini_price = self._gemini_cache if not poll_gemini else results.get('gemini')

        return MultiExchangePrice(
            timestamp=datetime.now(timezone.utc),
            coinbase=results.get('coinbase'),
            kraken=results.get('kraken'),
            bitstamp=results.get('bitstamp'),
            gemini=gemini_price
        )

    def get_multi_exchange_btc(self) -> MultiExchangePrice:
        """Get BTC prices from all BRTI constituent exchanges (sequential fallback)"""
        return MultiExchangePrice(
            timestamp=datetime.now(timezone.utc),
            coinbase=self._get_coinbase_btc(),
            kraken=self._get_kraken_btc(),
            bitstamp=self._get_bitstamp_btc(),
            gemini=self._get_gemini_btc()
        )

    def _get_coinbase_btc(self) -> Optional[float]:
        try:
            r = self._exchange_sessions['coinbase'].get(
                "https://api.coinbase.com/v2/prices/BTC-USD/spot",
                timeout=self._TIMEOUT
            )
            r.raise_for_status()
            return float(r.json()["data"]["amount"])
        except:
            return None

    def get_fast_btc(self) -> Optional[float]:
        """Get BTC price from Coinbase only - for fast polling"""
        return self._get_coinbase_btc()

    def _get_kraken_btc(self) -> Optional[float]:
        try:
            r = self._exchange_sessions['kraken'].get(
                "https://api.kraken.com/0/public/Ticker",
                params={"pair": "XBTUSD"},
                timeout=self._TIMEOUT
            )
            r.raise_for_status()
            data = r.json()
            if not data.get("error"):
                return float(data["result"]["XXBTZUSD"]["c"][0])
        except:
            pass
        return None

    def _get_bitstamp_btc(self) -> Optional[float]:
        try:
            r = self._exchange_sessions['bitstamp'].get(
                "https://www.bitstamp.net/api/v2/ticker/btcusd/",
                timeout=self._TIMEOUT
            )
            r.raise_for_status()
            return float(r.json()["last"])
        except:
            return None

    def _get_gemini_btc(self) -> Optional[float]:
        try:
            r = self._exchange_sessions['gemini'].get(
                "https://api.gemini.com/v1/pubticker/btcusd",
                timeout=self._TIMEOUT
            )
            r.raise_for_status()
            return float(r.json()["last"])
        except:
            return None

    def get_eth_price(self) -> Optional[float]:
        """Get ETH price for correlation analysis"""
        try:
            r = self.session.get(
                "https://api.coinbase.com/v2/prices/ETH-USD/spot",
                timeout=5
            )
            r.raise_for_status()
            return float(r.json()["data"]["amount"])
        except:
            return None

    def get_funding_rate(self) -> Optional[FundingData]:
        """
        Get BTC perpetual funding rate.

        Positive funding = longs pay shorts = bullish positioning
        Negative funding = shorts pay longs = bearish positioning

        Uses Bybit (US-accessible) as primary source.
        """
        # Try Bybit first (US-friendly)
        funding = self._get_bybit_funding()
        if funding:
            return funding

        # Try OKX as backup
        funding = self._get_okx_funding()
        if funding:
            return funding

        return None

    def _get_bybit_funding(self) -> Optional[FundingData]:
        try:
            r = self.session.get(
                "https://api.bybit.com/v5/market/tickers",
                params={"category": "linear", "symbol": "BTCUSDT"},
                timeout=5
            )
            r.raise_for_status()
            data = r.json()
            if data.get("retCode") == 0:
                ticker = data["result"]["list"][0]
                return FundingData(
                    timestamp=datetime.now(timezone.utc),
                    rate=float(ticker.get("fundingRate", 0)),
                    predicted_rate=float(ticker.get("predictedFundingRate", 0)) if ticker.get("predictedFundingRate") else None,
                    source="bybit"
                )
        except:
            pass
        return None

    def _get_okx_funding(self) -> Optional[FundingData]:
        try:
            r = self.session.get(
                "https://www.okx.com/api/v5/public/funding-rate",
                params={"instId": "BTC-USDT-SWAP"},
                timeout=5
            )
            r.raise_for_status()
            data = r.json()
            if data.get("code") == "0" and data.get("data"):
                item = data["data"][0]
                return FundingData(
                    timestamp=datetime.now(timezone.utc),
                    rate=float(item.get("fundingRate", 0)),
                    predicted_rate=float(item.get("nextFundingRate", 0)) if item.get("nextFundingRate") else None,
                    source="okx"
                )
        except:
            pass
        return None

    def get_trading_session(self, utc_hour: int) -> str:
        """
        Determine which major trading session is active.

        - ASIA: 00:00-08:00 UTC (Tokyo/Hong Kong)
        - EUROPE: 08:00-16:00 UTC (London/Frankfurt)
        - US: 16:00-24:00 UTC (New York)
        """
        if 0 <= utc_hour < 8:
            return "ASIA"
        elif 8 <= utc_hour < 16:
            return "EUROPE"
        else:
            return "US"

    def get_full_context(self) -> MarketContext:
        """Get complete market context snapshot"""
        now = datetime.now(timezone.utc)

        btc_prices = self.get_multi_exchange_btc()
        eth_price = self.get_eth_price()

        btc_best = btc_prices.best_estimate
        eth_btc = eth_price / btc_best if (eth_price and btc_best) else None

        return MarketContext(
            timestamp=now,
            btc_prices=btc_prices,
            eth_price=eth_price,
            eth_btc_ratio=eth_btc,
            funding=self.get_funding_rate(),
            hour_utc=now.hour,
            session=self.get_trading_session(now.hour),
            is_weekend=now.weekday() >= 5
        )


def main():
    """Test enhanced market data"""
    print("=" * 60)
    print("ENHANCED MARKET DATA TEST")
    print("=" * 60)

    data = EnhancedMarketData()
    ctx = data.get_full_context()

    print(f"\nTimestamp: {ctx.timestamp}")
    print(f"Session: {ctx.session} (hour {ctx.hour_utc} UTC)")
    print(f"Weekend: {ctx.is_weekend}")

    print(f"\n--- BTC Prices (BRTI Approximation) ---")
    print(f"Coinbase: ${ctx.btc_prices.coinbase:,.2f}" if ctx.btc_prices.coinbase else "Coinbase: N/A")
    print(f"Kraken:   ${ctx.btc_prices.kraken:,.2f}" if ctx.btc_prices.kraken else "Kraken: N/A")
    print(f"Bitstamp: ${ctx.btc_prices.bitstamp:,.2f}" if ctx.btc_prices.bitstamp else "Bitstamp: N/A")
    print(f"Gemini:   ${ctx.btc_prices.gemini:,.2f}" if ctx.btc_prices.gemini else "Gemini: N/A")
    print(f"Median:   ${ctx.btc_prices.median_price:,.2f}" if ctx.btc_prices.median_price else "Median: N/A")
    if ctx.btc_prices.spread:
        print(f"Spread:   {ctx.btc_prices.spread*100:.3f}%")

    print(f"\n--- ETH (Correlation) ---")
    print(f"ETH Price: ${ctx.eth_price:,.2f}" if ctx.eth_price else "ETH: N/A")
    print(f"ETH/BTC:   {ctx.eth_btc_ratio:.5f}" if ctx.eth_btc_ratio else "ETH/BTC: N/A")

    print(f"\n--- Funding Rate (Sentiment) ---")
    if ctx.funding:
        print(f"Rate: {ctx.funding.rate*100:.4f}%")
        print(f"Annualized: {ctx.funding.annualized_rate*100:.1f}%")
        print(f"Sentiment: {ctx.funding.sentiment}")
        print(f"Source: {ctx.funding.source}")
    else:
        print("Funding: N/A")

    print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
