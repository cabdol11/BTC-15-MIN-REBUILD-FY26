"""
Support and Resistance Level Detection
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Tuple
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import BTC_ROUND_LEVELS, STRATEGY_PARAMS
from src.data.polygon_client import Candle


@dataclass
class PriceLevel:
    """A support or resistance price level"""
    price: float
    level_type: str  # "support", "resistance", "round", "vwap", "ema"
    strength: int  # 1-10 based on touches and recency
    last_touch: Optional[datetime] = None
    touch_count: int = 0

    @property
    def is_support(self) -> bool:
        return self.level_type == "support" or (
            self.level_type == "round" and self.strength > 5
        )

    @property
    def is_resistance(self) -> bool:
        return self.level_type == "resistance" or (
            self.level_type == "round" and self.strength > 5
        )


class LevelDetector:
    """Detects support and resistance levels from price data"""

    def __init__(self):
        self.round_levels = BTC_ROUND_LEVELS
        self.proximity_threshold = STRATEGY_PARAMS.sr_proximity_threshold

    def find_swing_points(
        self,
        candles: List[Candle],
        lookback: int = 5
    ) -> Tuple[List[float], List[float]]:
        """
        Find swing highs and lows

        Args:
            candles: List of candle data
            lookback: Number of candles on each side to confirm swing

        Returns:
            Tuple of (swing_highs, swing_lows)
        """
        swing_highs = []
        swing_lows = []

        for i in range(lookback, len(candles) - lookback):
            # Check for swing high
            is_swing_high = True
            for j in range(1, lookback + 1):
                if candles[i].high <= candles[i - j].high or candles[i].high <= candles[i + j].high:
                    is_swing_high = False
                    break
            if is_swing_high:
                swing_highs.append(candles[i].high)

            # Check for swing low
            is_swing_low = True
            for j in range(1, lookback + 1):
                if candles[i].low >= candles[i - j].low or candles[i].low >= candles[i + j].low:
                    is_swing_low = False
                    break
            if is_swing_low:
                swing_lows.append(candles[i].low)

        return swing_highs, swing_lows

    def cluster_levels(
        self,
        prices: List[float],
        tolerance_pct: float = 0.005
    ) -> List[Tuple[float, int]]:
        """
        Cluster nearby price levels together

        Args:
            prices: List of price levels
            tolerance_pct: Percentage tolerance for clustering

        Returns:
            List of (clustered_price, count) tuples
        """
        if not prices:
            return []

        sorted_prices = sorted(prices)
        clusters = []
        current_cluster = [sorted_prices[0]]

        for price in sorted_prices[1:]:
            cluster_avg = sum(current_cluster) / len(current_cluster)
            if abs(price - cluster_avg) / cluster_avg <= tolerance_pct:
                current_cluster.append(price)
            else:
                clusters.append((sum(current_cluster) / len(current_cluster), len(current_cluster)))
                current_cluster = [price]

        if current_cluster:
            clusters.append((sum(current_cluster) / len(current_cluster), len(current_cluster)))

        return clusters

    def calculate_ema(self, candles: List[Candle], period: int) -> List[float]:
        """Calculate Exponential Moving Average"""
        if len(candles) < period:
            return []

        ema_values = []
        multiplier = 2 / (period + 1)

        # Start with SMA
        sma = sum(c.close for c in candles[:period]) / period
        ema_values.append(sma)

        for candle in candles[period:]:
            ema = (candle.close - ema_values[-1]) * multiplier + ema_values[-1]
            ema_values.append(ema)

        return ema_values

    def calculate_vwap(self, candles: List[Candle]) -> float:
        """Calculate Volume Weighted Average Price"""
        if not candles:
            return 0

        total_vp = sum((c.high + c.low + c.close) / 3 * c.volume for c in candles)
        total_volume = sum(c.volume for c in candles)

        return total_vp / total_volume if total_volume > 0 else 0

    def get_24h_range(self, candles: List[Candle]) -> Tuple[float, float]:
        """Get 24-hour high and low"""
        if not candles:
            return 0, 0

        # Filter to last 24 hours
        cutoff = datetime.now() - timedelta(hours=24)
        recent = [c for c in candles if c.timestamp >= cutoff]

        if not recent:
            recent = candles[-1440:] if len(candles) > 1440 else candles  # ~24h of minute data

        high_24h = max(c.high for c in recent)
        low_24h = min(c.low for c in recent)

        return high_24h, low_24h

    def find_round_number_levels(
        self,
        current_price: float,
        range_pct: float = 0.05
    ) -> List[PriceLevel]:
        """
        Find psychological round number levels near current price

        Args:
            current_price: Current BTC price
            range_pct: Percentage range to look for levels

        Returns:
            List of round number PriceLevels
        """
        levels = []
        min_price = current_price * (1 - range_pct)
        max_price = current_price * (1 + range_pct)

        for level in self.round_levels:
            if min_price <= level <= max_price:
                # Strength based on "roundness"
                if level % 10000 == 0:
                    strength = 10  # $100K, $90K, etc.
                elif level % 5000 == 0:
                    strength = 8   # $95K, $85K, etc.
                else:
                    strength = 6   # $500 increments

                levels.append(PriceLevel(
                    price=level,
                    level_type="round",
                    strength=strength
                ))

        return levels

    def detect_all_levels(
        self,
        candles: List[Candle],
        current_price: Optional[float] = None
    ) -> List[PriceLevel]:
        """
        Detect all support and resistance levels

        Args:
            candles: Historical candle data (ideally 24+ hours of minute data)
            current_price: Current price (uses last candle close if not provided)

        Returns:
            List of PriceLevels sorted by proximity to current price
        """
        if not candles:
            return []

        current_price = current_price or candles[-1].close
        all_levels = []

        # 1. Round number levels
        round_levels = self.find_round_number_levels(current_price)
        all_levels.extend(round_levels)

        # 2. 24-hour high and low
        high_24h, low_24h = self.get_24h_range(candles)
        if high_24h > current_price:
            all_levels.append(PriceLevel(
                price=high_24h,
                level_type="resistance",
                strength=7,
                last_touch=datetime.now()
            ))
        if low_24h < current_price:
            all_levels.append(PriceLevel(
                price=low_24h,
                level_type="support",
                strength=7,
                last_touch=datetime.now()
            ))

        # 3. Swing highs and lows (from hourly data or sampled minute data)
        # Sample every 5th candle for efficiency
        sampled = candles[::5] if len(candles) > 100 else candles
        swing_highs, swing_lows = self.find_swing_points(sampled, lookback=3)

        # Cluster swing levels
        high_clusters = self.cluster_levels(swing_highs)
        for price, count in high_clusters:
            if price > current_price:
                all_levels.append(PriceLevel(
                    price=price,
                    level_type="resistance",
                    strength=min(5 + count, 9),
                    touch_count=count
                ))

        low_clusters = self.cluster_levels(swing_lows)
        for price, count in low_clusters:
            if price < current_price:
                all_levels.append(PriceLevel(
                    price=price,
                    level_type="support",
                    strength=min(5 + count, 9),
                    touch_count=count
                ))

        # 4. VWAP
        vwap = self.calculate_vwap(candles)
        if vwap > 0:
            vwap_type = "support" if current_price > vwap else "resistance"
            all_levels.append(PriceLevel(
                price=vwap,
                level_type="vwap",
                strength=6
            ))

        # 5. EMAs (20 and 50 period on hourly equivalent)
        hourly_candles = self._resample_to_hourly(candles)
        if len(hourly_candles) >= 20:
            ema20 = self.calculate_ema(hourly_candles, 20)
            if ema20:
                ema20_value = ema20[-1]
                all_levels.append(PriceLevel(
                    price=ema20_value,
                    level_type="ema",
                    strength=5
                ))

        if len(hourly_candles) >= 50:
            ema50 = self.calculate_ema(hourly_candles, 50)
            if ema50:
                ema50_value = ema50[-1]
                all_levels.append(PriceLevel(
                    price=ema50_value,
                    level_type="ema",
                    strength=5
                ))

        # Sort by proximity to current price
        all_levels.sort(key=lambda l: abs(l.price - current_price))

        # Remove duplicates (within 0.1%)
        unique_levels = []
        for level in all_levels:
            is_duplicate = False
            for existing in unique_levels:
                if abs(level.price - existing.price) / existing.price < 0.001:
                    is_duplicate = True
                    # Keep the one with higher strength
                    if level.strength > existing.strength:
                        unique_levels.remove(existing)
                        unique_levels.append(level)
                    break
            if not is_duplicate:
                unique_levels.append(level)

        return sorted(unique_levels, key=lambda l: abs(l.price - current_price))

    def _resample_to_hourly(self, minute_candles: List[Candle]) -> List[Candle]:
        """Resample minute candles to hourly"""
        if not minute_candles:
            return []

        hourly = {}
        for candle in minute_candles:
            hour_key = candle.timestamp.replace(minute=0, second=0, microsecond=0)

            if hour_key not in hourly:
                hourly[hour_key] = {
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume
                }
            else:
                hourly[hour_key]["high"] = max(hourly[hour_key]["high"], candle.high)
                hourly[hour_key]["low"] = min(hourly[hour_key]["low"], candle.low)
                hourly[hour_key]["close"] = candle.close
                hourly[hour_key]["volume"] += candle.volume

        return [
            Candle(
                timestamp=ts,
                open=data["open"],
                high=data["high"],
                low=data["low"],
                close=data["close"],
                volume=data["volume"]
            )
            for ts, data in sorted(hourly.items())
        ]

    def get_nearest_levels(
        self,
        current_price: float,
        levels: List[PriceLevel],
        count: int = 3
    ) -> Tuple[List[PriceLevel], List[PriceLevel]]:
        """
        Get nearest support and resistance levels

        Args:
            current_price: Current price
            levels: All detected levels
            count: Number of levels on each side

        Returns:
            Tuple of (supports below price, resistances above price)
        """
        supports = [l for l in levels if l.price < current_price]
        resistances = [l for l in levels if l.price > current_price]

        # Sort by proximity
        supports.sort(key=lambda l: current_price - l.price)
        resistances.sort(key=lambda l: l.price - current_price)

        return supports[:count], resistances[:count]

    def check_level_proximity(
        self,
        current_price: float,
        level: PriceLevel
    ) -> Tuple[bool, float]:
        """
        Check if current price is near a level

        Args:
            current_price: Current price
            level: PriceLevel to check

        Returns:
            Tuple of (is_near, distance_percentage)
        """
        distance_pct = abs(current_price - level.price) / level.price
        is_near = distance_pct <= self.proximity_threshold

        return is_near, distance_pct


def main():
    """Test level detection with sample data"""
    from src.data.polygon_client import PolygonClient
    from datetime import datetime, timedelta

    print("Level Detection Test")
    print("=" * 50)

    # Fetch some real data
    client = PolygonClient()
    to_date = datetime.now()
    from_date = to_date - timedelta(hours=24)

    print(f"Fetching 24h of BTC data...")
    candles = client.get_btc_minute_candles(from_date, to_date)

    if not candles:
        print("No candle data available. Using sample data.")
        # Create sample candles for testing
        current_price = 95000.0
        candles = [
            Candle(timestamp=datetime.now() - timedelta(minutes=i),
                   open=current_price + (i * 10),
                   high=current_price + (i * 10) + 50,
                   low=current_price + (i * 10) - 50,
                   close=current_price + ((i-1) * 10) if i > 0 else current_price,
                   volume=1000000)
            for i in range(1440, 0, -1)
        ]
    else:
        current_price = candles[-1].close

    print(f"Current price: ${current_price:,.2f}")
    print(f"Candles: {len(candles)}")

    detector = LevelDetector()
    levels = detector.detect_all_levels(candles, current_price)

    print(f"\nDetected {len(levels)} levels:")
    print("-" * 50)

    supports, resistances = detector.get_nearest_levels(current_price, levels)

    print("\nNearest Resistances (above):")
    for level in resistances[:5]:
        dist_pct = (level.price - current_price) / current_price * 100
        print(f"  ${level.price:,.2f} ({level.level_type}, strength: {level.strength}, +{dist_pct:.2f}%)")

    print("\nNearest Supports (below):")
    for level in supports[:5]:
        dist_pct = (current_price - level.price) / current_price * 100
        print(f"  ${level.price:,.2f} ({level.level_type}, strength: {level.strength}, -{dist_pct:.2f}%)")


if __name__ == "__main__":
    main()
