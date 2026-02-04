"""
Volatility Calculations and Implied Vol Extraction
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Dict
import math
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import STRATEGY_PARAMS
from src.data.polygon_client import Candle


@dataclass
class VolatilityMetrics:
    """Volatility analysis results"""
    timestamp: datetime
    realized_vol_1h: float  # 1-hour realized vol (annualized)
    realized_vol_4h: float  # 4-hour realized vol (annualized)
    realized_vol_24h: float  # 24-hour realized vol (annualized)
    vol_regime: str  # "low", "normal", "high", "extreme"
    vol_percentile: float  # Percentile vs recent history


@dataclass
class ImpliedVolEstimate:
    """Implied volatility extracted from binary prices"""
    strike_price: float
    time_to_expiry_hours: float
    binary_price: float
    implied_vol: float
    is_overpriced: bool  # vs realized vol


class VolatilityAnalyzer:
    """Calculates realized and implied volatility"""

    def __init__(self):
        self.params = STRATEGY_PARAMS
        self.annualization_factor = math.sqrt(365 * 24)  # Hourly to annual

    def calculate_returns(self, prices: List[float]) -> List[float]:
        """Calculate log returns from price series"""
        if len(prices) < 2:
            return []
        return [math.log(prices[i] / prices[i-1]) for i in range(1, len(prices))]

    def calculate_realized_volatility(
        self,
        candles: List[Candle],
        window_minutes: int = 60
    ) -> float:
        """
        Calculate realized volatility from minute data

        Args:
            candles: Minute candles
            window_minutes: Lookback window

        Returns:
            Annualized volatility (e.g., 0.80 = 80%)
        """
        if len(candles) < window_minutes:
            return 0.0

        # Use close prices from the window
        prices = [c.close for c in candles[-window_minutes:]]
        returns = self.calculate_returns(prices)

        if not returns:
            return 0.0

        # Calculate standard deviation of returns
        mean_return = sum(returns) / len(returns)
        variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
        std_dev = math.sqrt(variance)

        # Annualize: multiply by sqrt(periods per year)
        # For minute data: sqrt(365 * 24 * 60)
        periods_per_year = 365 * 24 * 60
        annualized_vol = std_dev * math.sqrt(periods_per_year)

        return annualized_vol

    def calculate_parkinson_volatility(
        self,
        candles: List[Candle]
    ) -> float:
        """
        Calculate Parkinson volatility estimator using high-low range
        More efficient than close-to-close for same number of observations
        """
        if not candles:
            return 0.0

        sum_sq = 0
        for candle in candles:
            if candle.low > 0:
                log_hl = math.log(candle.high / candle.low)
                sum_sq += log_hl ** 2

        # Parkinson constant
        factor = 1 / (4 * math.log(2))
        variance = factor * sum_sq / len(candles)

        # Annualize based on candle timeframe (assuming minute candles)
        periods_per_year = 365 * 24 * 60
        annualized_vol = math.sqrt(variance * periods_per_year)

        return annualized_vol

    def analyze_volatility(
        self,
        candles: List[Candle]
    ) -> Optional[VolatilityMetrics]:
        """
        Comprehensive volatility analysis

        Args:
            candles: Minute candles (at least 24 hours recommended)

        Returns:
            VolatilityMetrics with analysis results
        """
        if len(candles) < 60:
            return None

        timestamp = candles[-1].timestamp

        # Calculate realized vol for different windows
        rv_1h = self.calculate_realized_volatility(candles, 60)
        rv_4h = self.calculate_realized_volatility(candles, 240) if len(candles) >= 240 else rv_1h
        rv_24h = self.calculate_realized_volatility(candles, 1440) if len(candles) >= 1440 else rv_4h

        # Determine volatility regime
        vol_regime = self._classify_vol_regime(rv_24h)

        # Calculate percentile vs rolling history
        vol_percentile = self._calculate_vol_percentile(candles, rv_1h)

        return VolatilityMetrics(
            timestamp=timestamp,
            realized_vol_1h=rv_1h,
            realized_vol_4h=rv_4h,
            realized_vol_24h=rv_24h,
            vol_regime=vol_regime,
            vol_percentile=vol_percentile
        )

    def _classify_vol_regime(self, annualized_vol: float) -> str:
        """Classify volatility regime for BTC"""
        # Typical BTC vol ranges (annualized)
        if annualized_vol < 0.40:  # < 40%
            return "low"
        elif annualized_vol < 0.70:  # 40-70%
            return "normal"
        elif annualized_vol < 1.00:  # 70-100%
            return "high"
        else:
            return "extreme"

    def _calculate_vol_percentile(
        self,
        candles: List[Candle],
        current_vol: float,
        rolling_windows: int = 24
    ) -> float:
        """Calculate percentile of current vol vs recent history"""
        if len(candles) < 120:  # Need at least 2 hours
            return 50.0

        # Calculate hourly realized vols
        hourly_vols = []
        for i in range(rolling_windows):
            start_idx = max(0, len(candles) - 60 * (i + 1))
            end_idx = len(candles) - 60 * i
            if end_idx - start_idx >= 60:
                window_candles = candles[start_idx:end_idx]
                vol = self.calculate_realized_volatility(window_candles, 60)
                hourly_vols.append(vol)

        if not hourly_vols:
            return 50.0

        # Calculate percentile
        below_count = sum(1 for v in hourly_vols if v <= current_vol)
        percentile = (below_count / len(hourly_vols)) * 100

        return percentile

    def extract_implied_volatility(
        self,
        current_price: float,
        strike_price: float,
        binary_price: float,
        time_to_expiry_hours: float
    ) -> float:
        """
        Extract implied volatility from binary option price

        Uses simplified Black-Scholes-like approach for binary options.
        Binary price ≈ N(d2) where d2 = (log(S/K) + (r - σ²/2)T) / (σ√T)

        For short expiries, we assume r ≈ 0, so:
        Binary price ≈ N((log(S/K) - σ²T/2) / (σ√T))

        This inverts to find σ iteratively.

        Args:
            current_price: Current BTC price
            strike_price: Strike price of binary
            binary_price: Market price of binary (0-1)
            time_to_expiry_hours: Hours until expiry

        Returns:
            Annualized implied volatility
        """
        if binary_price <= 0.01 or binary_price >= 0.99:
            return 0.0  # Can't extract vol from extreme prices

        if time_to_expiry_hours <= 0:
            return 0.0

        # Convert to years
        T = time_to_expiry_hours / (365 * 24)

        # Log moneyness
        if strike_price <= 0 or current_price <= 0:
            return 0.0
        log_moneyness = math.log(current_price / strike_price)

        # Newton-Raphson to find implied vol
        # Start with initial guess
        sigma = 0.60  # 60% annualized initial guess

        for _ in range(50):  # Max iterations
            sqrt_T = math.sqrt(T)
            d2 = (log_moneyness - 0.5 * sigma * sigma * T) / (sigma * sqrt_T)

            # Calculate N(d2) - cumulative normal
            model_price = self._norm_cdf(d2)

            # Check convergence
            if abs(model_price - binary_price) < 0.0001:
                break

            # Calculate vega (derivative of price w.r.t. sigma)
            # d(N(d2))/d(sigma) = n(d2) * d(d2)/d(sigma)
            n_d2 = self._norm_pdf(d2)
            dd2_dsigma = -(log_moneyness / (sigma * sigma * sqrt_T)) - sqrt_T / 2
            vega = n_d2 * dd2_dsigma

            if abs(vega) < 1e-10:
                break

            # Newton step
            sigma = sigma - (model_price - binary_price) / vega

            # Keep sigma reasonable
            sigma = max(0.10, min(sigma, 5.0))

        return sigma

    def _norm_cdf(self, x: float) -> float:
        """Cumulative normal distribution (approximation)"""
        return 0.5 * (1 + math.erf(x / math.sqrt(2)))

    def _norm_pdf(self, x: float) -> float:
        """Normal probability density function"""
        return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)

    def compare_rv_iv(
        self,
        realized_vol: float,
        implied_vol: float
    ) -> Dict[str, any]:
        """
        Compare realized volatility to implied volatility

        Args:
            realized_vol: Recent realized volatility
            implied_vol: Market implied volatility

        Returns:
            Analysis dict with mispricing indicators
        """
        if implied_vol <= 0:
            return {"mispricing": None, "edge": 0}

        vol_diff = realized_vol - implied_vol
        vol_ratio = realized_vol / implied_vol

        threshold = self.params.vol_mispricing_threshold

        if vol_ratio > 1 + threshold:
            # RV > IV: volatility is underpriced, buy wings
            return {
                "mispricing": "underpriced",
                "edge": vol_diff,
                "action": "buy_otm_strikes",
                "confidence": min(10, int((vol_ratio - 1) / threshold * 5) + 5)
            }
        elif vol_ratio < 1 - threshold:
            # RV < IV: volatility is overpriced, sell wings
            return {
                "mispricing": "overpriced",
                "edge": -vol_diff,
                "action": "sell_otm_strikes",
                "confidence": min(10, int((1 - vol_ratio) / threshold * 5) + 5)
            }
        else:
            return {
                "mispricing": None,
                "edge": 0,
                "action": None,
                "confidence": 0
            }


def main():
    """Test volatility analysis"""
    from src.data.polygon_client import PolygonClient
    from datetime import datetime, timedelta

    print("Volatility Analysis Test")
    print("=" * 50)

    # Fetch real data
    client = PolygonClient()
    to_date = datetime.now()
    from_date = to_date - timedelta(hours=24)

    print(f"Fetching 24h of BTC data...")
    candles = client.get_btc_minute_candles(from_date, to_date)

    if not candles:
        print("No candle data available.")
        return

    print(f"Received {len(candles)} candles")

    analyzer = VolatilityAnalyzer()
    metrics = analyzer.analyze_volatility(candles)

    if metrics:
        print(f"\nVolatility Analysis:")
        print("-" * 40)
        print(f"1-Hour RV: {metrics.realized_vol_1h * 100:.1f}%")
        print(f"4-Hour RV: {metrics.realized_vol_4h * 100:.1f}%")
        print(f"24-Hour RV: {metrics.realized_vol_24h * 100:.1f}%")
        print(f"Vol Regime: {metrics.vol_regime}")
        print(f"Vol Percentile: {metrics.vol_percentile:.0f}%")

        # Test implied vol extraction
        current_price = candles[-1].close
        strike_price = round(current_price / 500) * 500  # Nearest $500
        binary_price = 0.55  # Example price

        print(f"\nImplied Vol Extraction Test:")
        print(f"Current Price: ${current_price:,.2f}")
        print(f"Strike: ${strike_price:,.2f}")
        print(f"Binary Price: {binary_price:.2f}")

        iv = analyzer.extract_implied_volatility(
            current_price=current_price,
            strike_price=strike_price,
            binary_price=binary_price,
            time_to_expiry_hours=1.0
        )
        print(f"Implied Vol: {iv * 100:.1f}%")

        # Compare RV to IV
        comparison = analyzer.compare_rv_iv(metrics.realized_vol_1h, iv)
        print(f"\nRV vs IV Analysis:")
        print(f"Mispricing: {comparison['mispricing']}")
        if comparison['action']:
            print(f"Suggested Action: {comparison['action']}")
            print(f"Confidence: {comparison['confidence']}/10")


if __name__ == "__main__":
    main()
