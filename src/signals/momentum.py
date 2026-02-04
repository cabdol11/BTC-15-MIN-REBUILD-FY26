"""
Momentum Indicators for Trading Signals
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Tuple
import math
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import STRATEGY_PARAMS
from src.data.polygon_client import Candle


@dataclass
class MomentumSignal:
    """Momentum analysis result"""
    timestamp: datetime
    price_change_pct: float  # 60-minute return
    rsi: float  # 14-period RSI on 5-min candles
    volume_ratio: float  # Current volume vs 24h average
    trend_direction: str  # "bullish", "bearish", "neutral"
    signal_strength: int  # 1-10
    is_breakout: bool


class MomentumAnalyzer:
    """Calculates momentum indicators for breakout detection"""

    def __init__(self):
        self.params = STRATEGY_PARAMS
        self.rsi_period = 14
        self.rsi_timeframe_minutes = 5  # Use 5-min candles for RSI

    def calculate_returns(
        self,
        candles: List[Candle],
        periods: List[int] = [15, 30, 60]
    ) -> dict:
        """
        Calculate returns over multiple periods

        Args:
            candles: Minute candles (most recent last)
            periods: List of lookback periods in minutes

        Returns:
            Dict of period -> return percentage
        """
        if not candles:
            return {}

        current_price = candles[-1].close
        returns = {}

        for period in periods:
            if len(candles) >= period:
                past_price = candles[-period].close
                returns[period] = (current_price - past_price) / past_price * 100
            else:
                returns[period] = 0.0

        return returns

    def calculate_rsi(
        self,
        candles: List[Candle],
        period: int = 14
    ) -> float:
        """
        Calculate RSI (Relative Strength Index)

        Args:
            candles: Price candles
            period: RSI period

        Returns:
            RSI value (0-100)
        """
        if len(candles) < period + 1:
            return 50.0  # Neutral if insufficient data

        # Calculate price changes
        changes = []
        for i in range(1, len(candles)):
            changes.append(candles[i].close - candles[i-1].close)

        # Take the most recent changes
        recent_changes = changes[-(period + 1):]

        gains = [c if c > 0 else 0 for c in recent_changes]
        losses = [-c if c < 0 else 0 for c in recent_changes]

        # Calculate average gain and loss
        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period

        # Smooth with subsequent values
        for i in range(period, len(recent_changes)):
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period

        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))

        return rsi

    def resample_candles(
        self,
        minute_candles: List[Candle],
        target_minutes: int
    ) -> List[Candle]:
        """Resample minute candles to larger timeframe"""
        if not minute_candles or target_minutes <= 1:
            return minute_candles

        resampled = []
        current_group = []

        for candle in minute_candles:
            current_group.append(candle)

            if len(current_group) >= target_minutes:
                resampled.append(Candle(
                    timestamp=current_group[0].timestamp,
                    open=current_group[0].open,
                    high=max(c.high for c in current_group),
                    low=min(c.low for c in current_group),
                    close=current_group[-1].close,
                    volume=sum(c.volume for c in current_group)
                ))
                current_group = []

        return resampled

    def calculate_volume_ratio(
        self,
        candles: List[Candle],
        current_window_minutes: int = 60,
        baseline_hours: int = 24
    ) -> float:
        """
        Calculate volume ratio compared to historical average

        Args:
            candles: Minute candles
            current_window_minutes: Recent window to measure
            baseline_hours: Historical period for average

        Returns:
            Volume ratio (1.0 = average, 2.0 = 2x average)
        """
        if len(candles) < current_window_minutes:
            return 1.0

        baseline_candles = baseline_hours * 60
        if len(candles) < baseline_candles:
            baseline_candles = len(candles)

        # Current volume
        current_volume = sum(c.volume for c in candles[-current_window_minutes:])

        # Historical average volume per window
        historical_windows = (baseline_candles - current_window_minutes) // current_window_minutes
        if historical_windows <= 0:
            return 1.0

        historical_volume = sum(c.volume for c in candles[-baseline_candles:-current_window_minutes])
        avg_historical_volume = historical_volume / historical_windows

        if avg_historical_volume == 0:
            return 1.0

        return current_volume / avg_historical_volume

    def detect_trend(
        self,
        candles: List[Candle],
        short_period: int = 10,
        long_period: int = 30
    ) -> str:
        """
        Detect trend direction using moving average crossover

        Args:
            candles: Price candles
            short_period: Short MA period
            long_period: Long MA period

        Returns:
            "bullish", "bearish", or "neutral"
        """
        if len(candles) < long_period:
            return "neutral"

        # Calculate SMAs
        short_ma = sum(c.close for c in candles[-short_period:]) / short_period
        long_ma = sum(c.close for c in candles[-long_period:]) / long_period

        # Compare current price to MAs
        current_price = candles[-1].close

        if current_price > short_ma > long_ma:
            return "bullish"
        elif current_price < short_ma < long_ma:
            return "bearish"
        else:
            return "neutral"

    def calculate_atr(
        self,
        candles: List[Candle],
        period: int = 14
    ) -> float:
        """Calculate Average True Range"""
        if len(candles) < period + 1:
            return 0.0

        true_ranges = []
        for i in range(1, len(candles)):
            high_low = candles[i].high - candles[i].low
            high_close = abs(candles[i].high - candles[i-1].close)
            low_close = abs(candles[i].low - candles[i-1].close)
            true_ranges.append(max(high_low, high_close, low_close))

        return sum(true_ranges[-period:]) / period

    def analyze_momentum(
        self,
        candles: List[Candle]
    ) -> Optional[MomentumSignal]:
        """
        Comprehensive momentum analysis

        Args:
            candles: Minute candles (at least 60+ candles recommended)

        Returns:
            MomentumSignal with analysis results
        """
        if len(candles) < 60:
            return None

        current_price = candles[-1].close
        timestamp = candles[-1].timestamp

        # Calculate 60-minute return
        returns = self.calculate_returns(candles, [15, 30, 60])
        price_change_60 = returns.get(60, 0)

        # Calculate RSI on 5-minute candles
        candles_5min = self.resample_candles(candles, 5)
        rsi = self.calculate_rsi(candles_5min, self.rsi_period)

        # Calculate volume ratio
        volume_ratio = self.calculate_volume_ratio(candles)

        # Detect trend
        trend = self.detect_trend(candles)

        # Determine if this is a breakout signal
        is_bullish_breakout = (
            price_change_60 >= self.params.momentum_threshold * 100 and
            rsi >= self.params.rsi_overbought and
            volume_ratio >= self.params.volume_surge_multiplier
        )

        is_bearish_breakout = (
            price_change_60 <= -self.params.momentum_threshold * 100 and
            rsi <= self.params.rsi_oversold and
            volume_ratio >= self.params.volume_surge_multiplier
        )

        is_breakout = is_bullish_breakout or is_bearish_breakout

        # Calculate signal strength (1-10)
        signal_strength = self._calculate_signal_strength(
            price_change_60, rsi, volume_ratio, trend
        )

        return MomentumSignal(
            timestamp=timestamp,
            price_change_pct=price_change_60,
            rsi=rsi,
            volume_ratio=volume_ratio,
            trend_direction=trend,
            signal_strength=signal_strength,
            is_breakout=is_breakout
        )

    def _calculate_signal_strength(
        self,
        price_change: float,
        rsi: float,
        volume_ratio: float,
        trend: str
    ) -> int:
        """Calculate overall signal strength from 1-10"""
        strength = 5  # Start neutral

        # Price change contribution (±2)
        if abs(price_change) >= 2.0:
            strength += 2 if price_change > 0 else -2
        elif abs(price_change) >= 1.0:
            strength += 1 if price_change > 0 else -1

        # RSI contribution (±2)
        if rsi >= 70:
            strength += 2
        elif rsi >= 60:
            strength += 1
        elif rsi <= 30:
            strength -= 2
        elif rsi <= 40:
            strength -= 1

        # Volume contribution (±1)
        if volume_ratio >= 2.0:
            strength += 1
        elif volume_ratio < 0.5:
            strength -= 1

        # Trend alignment (±1)
        if trend == "bullish" and price_change > 0:
            strength += 1
        elif trend == "bearish" and price_change < 0:
            strength -= 1

        # Clamp to 1-10
        return max(1, min(10, strength))

    def get_breakout_signal(
        self,
        candles: List[Candle]
    ) -> Tuple[Optional[str], int]:
        """
        Get breakout trading signal

        Args:
            candles: Minute candles

        Returns:
            Tuple of (direction, confidence) where direction is "long", "short", or None
        """
        analysis = self.analyze_momentum(candles)
        if not analysis:
            return None, 0

        if not analysis.is_breakout:
            return None, 0

        if analysis.price_change_pct > 0:
            return "long", analysis.signal_strength
        else:
            return "short", analysis.signal_strength


def main():
    """Test momentum analysis with sample data"""
    from src.data.polygon_client import PolygonClient
    from datetime import datetime, timedelta

    print("Momentum Analysis Test")
    print("=" * 50)

    # Fetch real data
    client = PolygonClient()
    to_date = datetime.now()
    from_date = to_date - timedelta(hours=2)

    print(f"Fetching 2h of BTC data...")
    candles = client.get_btc_minute_candles(from_date, to_date)

    if not candles:
        print("No candle data available.")
        return

    print(f"Received {len(candles)} candles")
    print(f"Current price: ${candles[-1].close:,.2f}")

    analyzer = MomentumAnalyzer()
    signal = analyzer.analyze_momentum(candles)

    if signal:
        print(f"\nMomentum Analysis:")
        print("-" * 40)
        print(f"60-min Return: {signal.price_change_pct:+.2f}%")
        print(f"RSI (14): {signal.rsi:.1f}")
        print(f"Volume Ratio: {signal.volume_ratio:.2f}x")
        print(f"Trend: {signal.trend_direction}")
        print(f"Signal Strength: {signal.signal_strength}/10")
        print(f"Is Breakout: {signal.is_breakout}")

        direction, confidence = analyzer.get_breakout_signal(candles)
        if direction:
            print(f"\n*** BREAKOUT SIGNAL: {direction.upper()} (confidence: {confidence}/10) ***")
        else:
            print(f"\nNo breakout signal detected")


if __name__ == "__main__":
    main()
