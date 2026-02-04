"""
Strategy 3: Support/Resistance Level Fade

Identify key technical levels and bet that price will respect these levels
at settlement time.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Tuple
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import STRATEGY_PARAMS, RISK_PARAMS
from src.data.polygon_client import Candle
from src.data.kalshi_client import KalshiMarket, KalshiEvent
from src.signals.levels import LevelDetector, PriceLevel


@dataclass
class SRFadeSignal:
    """Support/Resistance Fade trading signal"""
    timestamp: datetime
    signal_type: str  # "support_bounce" or "resistance_rejection"
    level: PriceLevel
    current_price: float
    target_strike: float
    side: str  # "yes" or "no"
    confidence: int  # 1-10
    entry_price: float  # Suggested entry price for binary
    expected_value: float  # Expected P&L per contract
    reasoning: str


class SRFadeStrategy:
    """
    Support/Resistance Fade Strategy

    Entry conditions:
    1. Price is within 0.5% of a major support/resistance level
    2. Price action shows bounce/rejection (not breaking through)
    3. Time is 30-60 minutes before settlement
    4. Level strength is >= 6/10

    Position sizing:
    - Based on signal confidence and Kelly criterion
    - Max position per strike from risk parameters
    """

    def __init__(self):
        self.level_detector = LevelDetector()
        self.params = STRATEGY_PARAMS
        self.risk = RISK_PARAMS
        self.min_confidence = self.params.min_signal_confidence

    def analyze(
        self,
        candles: List[Candle],
        event: KalshiEvent,
        markets: List[KalshiMarket],
        minutes_to_settlement: int
    ) -> Optional[SRFadeSignal]:
        """
        Analyze current conditions for S/R fade opportunity

        Args:
            candles: Recent minute candles (at least 60 required)
            event: The Kalshi event we're trading
            markets: Available strikes for this event
            minutes_to_settlement: Minutes until settlement

        Returns:
            SRFadeSignal if opportunity found, None otherwise
        """
        if len(candles) < 60:
            return None

        # Only trade 30-60 minutes before settlement
        if not (30 <= minutes_to_settlement <= 60):
            return None

        current_price = candles[-1].close
        timestamp = candles[-1].timestamp

        # Detect all levels
        levels = self.level_detector.detect_all_levels(candles, current_price)

        if not levels:
            return None

        # Find levels we're close to
        for level in levels:
            is_near, distance_pct = self.level_detector.check_level_proximity(
                current_price, level
            )

            if not is_near:
                continue

            if level.strength < 6:
                continue

            # Check for bounce/rejection
            signal = self._check_level_action(candles, level, current_price)

            if signal:
                # Find the appropriate Kalshi strike
                target_market = self._select_strike(
                    markets, current_price, level, signal
                )

                if not target_market:
                    continue

                # Calculate expected value
                confidence = self._calculate_confidence(
                    level, distance_pct, signal, candles
                )

                if confidence < self.min_confidence:
                    continue

                # Determine side and entry price
                side, entry_price = self._determine_trade(
                    target_market, signal, level, current_price
                )

                expected_value = self._calculate_expected_value(
                    entry_price, confidence / 10
                )

                return SRFadeSignal(
                    timestamp=timestamp,
                    signal_type=signal,
                    level=level,
                    current_price=current_price,
                    target_strike=target_market.strike_price,
                    side=side,
                    confidence=confidence,
                    entry_price=entry_price,
                    expected_value=expected_value,
                    reasoning=self._generate_reasoning(
                        signal, level, current_price, distance_pct
                    )
                )

        return None

    def _check_level_action(
        self,
        candles: List[Candle],
        level: PriceLevel,
        current_price: float
    ) -> Optional[str]:
        """
        Check if price is bouncing off support or rejecting resistance

        Returns:
            "support_bounce", "resistance_rejection", or None
        """
        # Need at least 15 candles to detect action
        if len(candles) < 15:
            return None

        recent_candles = candles[-15:]

        # Check if we approached the level
        approached_from_above = any(
            c.low <= level.price * 1.005 for c in recent_candles[:-5]
        )
        approached_from_below = any(
            c.high >= level.price * 0.995 for c in recent_candles[:-5]
        )

        # Check recent price action (last 5 candles)
        last_5 = recent_candles[-5:]
        recent_low = min(c.low for c in last_5)
        recent_high = max(c.high for c in last_5)
        recent_close = last_5[-1].close
        recent_open = last_5[0].open

        # Support bounce: approached from above, bounced up
        if approached_from_above:
            if recent_low <= level.price * 1.003:  # Got very close to level
                if recent_close > recent_open:  # Closed higher than opened
                    if current_price > level.price:  # Currently above level
                        bounce_strength = (current_price - recent_low) / recent_low
                        if bounce_strength >= self.params.sr_bounce_confirmation:
                            return "support_bounce"

        # Resistance rejection: approached from below, rejected down
        if approached_from_below:
            if recent_high >= level.price * 0.997:  # Got very close to level
                if recent_close < recent_open:  # Closed lower than opened
                    if current_price < level.price:  # Currently below level
                        rejection_strength = (recent_high - current_price) / recent_high
                        if rejection_strength >= self.params.sr_bounce_confirmation:
                            return "resistance_rejection"

        return None

    def _select_strike(
        self,
        markets: List[KalshiMarket],
        current_price: float,
        level: PriceLevel,
        signal: str
    ) -> Optional[KalshiMarket]:
        """Select the optimal strike for the trade"""
        if not markets:
            return None

        if signal == "support_bounce":
            # Buy YES on strike just above support level
            # We expect price to stay above the level
            target_strike = level.price + 250  # $250 buffer
            candidates = [
                m for m in markets
                if m.strike_price and m.strike_price <= target_strike
            ]
        else:  # resistance_rejection
            # Buy YES on strike below resistance, or NO on strike above
            # We expect price to stay below the level
            target_strike = level.price - 250  # $250 buffer
            candidates = [
                m for m in markets
                if m.strike_price and m.strike_price >= target_strike
            ]

        if not candidates:
            # Fall back to ATM strike
            candidates = markets

        # Select strike closest to target
        return min(
            candidates,
            key=lambda m: abs((m.strike_price or 0) - target_strike)
        )

    def _determine_trade(
        self,
        market: KalshiMarket,
        signal: str,
        level: PriceLevel,
        current_price: float
    ) -> Tuple[str, float]:
        """Determine trade side and entry price"""
        strike = market.strike_price or 0

        if signal == "support_bounce":
            # We expect price to be ABOVE the support level at settlement
            if strike < level.price:
                # Strike below support -> high probability YES
                side = "yes"
                entry_price = market.yes_ask if market.yes_ask > 0 else 0.95
            else:
                # Strike above support but below current -> buy YES
                side = "yes"
                entry_price = market.yes_ask if market.yes_ask > 0 else market.mid_price

        else:  # resistance_rejection
            # We expect price to be BELOW the resistance level at settlement
            if strike > level.price:
                # Strike above resistance -> high probability NO (low prob YES)
                side = "no"
                entry_price = market.no_ask if market.no_ask > 0 else 0.95
            else:
                # Strike below resistance but above current -> buy NO
                side = "no"
                entry_price = market.no_ask if market.no_ask > 0 else (1 - market.mid_price)

        # Cap entry price at reasonable levels
        entry_price = max(0.05, min(0.95, entry_price))

        return side, entry_price

    def _calculate_confidence(
        self,
        level: PriceLevel,
        distance_pct: float,
        signal: str,
        candles: List[Candle]
    ) -> int:
        """Calculate signal confidence (1-10)"""
        confidence = 5  # Base confidence

        # Level strength contribution (+0 to +3)
        if level.strength >= 9:
            confidence += 3
        elif level.strength >= 7:
            confidence += 2
        elif level.strength >= 6:
            confidence += 1

        # Distance from level contribution (+0 to +2)
        # Closer to level = higher confidence (if bouncing)
        if distance_pct < 0.002:  # Within 0.2%
            confidence += 2
        elif distance_pct < 0.004:  # Within 0.4%
            confidence += 1

        # Round number bonus (+1)
        if level.level_type == "round":
            confidence += 1

        # Recent volatility penalty
        recent_volatility = self._calculate_recent_volatility(candles[-30:])
        if recent_volatility > 0.02:  # High recent vol
            confidence -= 1

        return max(1, min(10, confidence))

    def _calculate_recent_volatility(self, candles: List[Candle]) -> float:
        """Calculate recent volatility as price range / price"""
        if not candles:
            return 0

        high = max(c.high for c in candles)
        low = min(c.low for c in candles)
        mid = (high + low) / 2

        return (high - low) / mid if mid > 0 else 0

    def _calculate_expected_value(
        self,
        entry_price: float,
        win_probability: float
    ) -> float:
        """
        Calculate expected value per contract

        Args:
            entry_price: Cost to enter (e.g., 0.60 for 60 cents)
            win_probability: Estimated probability of winning

        Returns:
            Expected value in dollars per contract
        """
        # If we win, we get $1 minus fees (0.7%)
        win_payout = 1.0 - (1.0 * 0.007)  # Net payout after fee
        profit_if_win = win_payout - entry_price

        # If we lose, we lose our entry cost
        loss_if_lose = -entry_price

        ev = (win_probability * profit_if_win) + ((1 - win_probability) * loss_if_lose)
        return ev

    def _generate_reasoning(
        self,
        signal: str,
        level: PriceLevel,
        current_price: float,
        distance_pct: float
    ) -> str:
        """Generate human-readable reasoning for the signal"""
        level_desc = f"${level.price:,.0f} {level.level_type}"

        if signal == "support_bounce":
            return (
                f"Support bounce at {level_desc}. "
                f"Price ({current_price:,.0f}) is {distance_pct*100:.2f}% above level. "
                f"Level strength: {level.strength}/10. "
                f"Expecting price to hold above support."
            )
        else:
            return (
                f"Resistance rejection at {level_desc}. "
                f"Price ({current_price:,.0f}) is {distance_pct*100:.2f}% below level. "
                f"Level strength: {level.strength}/10. "
                f"Expecting price to stay below resistance."
            )

    def calculate_position_size(
        self,
        signal: SRFadeSignal,
        available_capital: float
    ) -> int:
        """
        Calculate position size based on Kelly criterion

        Args:
            signal: The trading signal
            available_capital: Capital available for this trade

        Returns:
            Number of contracts to trade
        """
        # Estimate win probability from confidence
        win_prob = 0.50 + (signal.confidence - 5) * 0.02  # 50% base + adjustment

        # Calculate Kelly fraction
        # f* = (bp - q) / b
        # where b = odds, p = win prob, q = lose prob
        b = (1.0 - signal.entry_price) / signal.entry_price  # Odds
        q = 1 - win_prob
        kelly = (b * win_prob - q) / b if b > 0 else 0

        # Use fractional Kelly for safety
        kelly_fraction = max(0, kelly * self.risk.kelly_fraction)

        # Calculate position size in dollars
        position_dollars = available_capital * kelly_fraction

        # Cap at max position per strike
        position_dollars = min(position_dollars, self.risk.max_position_per_strike)

        # Convert to contracts (each contract costs entry_price)
        num_contracts = int(position_dollars / signal.entry_price)

        return max(0, num_contracts)


def main():
    """Test the S/R Fade strategy"""
    from src.data.polygon_client import PolygonClient
    from src.data.kalshi_client import KalshiClient
    from datetime import datetime, timedelta

    print("S/R Fade Strategy Test")
    print("=" * 60)

    # Get price data
    polygon = PolygonClient()
    to_date = datetime.now()
    from_date = to_date - timedelta(hours=2)

    print("Fetching BTC price data...")
    candles = polygon.get_btc_minute_candles(from_date, to_date)

    if not candles:
        print("No candle data available")
        return

    current_price = candles[-1].close
    print(f"Current BTC price: ${current_price:,.2f}")

    # Get Kalshi markets
    kalshi = KalshiClient()
    events = kalshi.get_upcoming_btc_events(hours_ahead=2)

    if not events:
        print("No upcoming events found")
        return

    event = events[0]
    markets = kalshi.get_markets_for_event(event.event_ticker)
    print(f"\nAnalyzing for event: {event.event_ticker}")
    print(f"Settlement: {event.subtitle}")
    print(f"Available strikes: {len(markets)}")

    # Run strategy analysis
    strategy = SRFadeStrategy()

    # Calculate approximate minutes to settlement
    now = datetime.now()
    settlement = event.strike_date.replace(tzinfo=None)
    minutes_to_settlement = int((settlement - now).total_seconds() / 60)
    print(f"Minutes to settlement: {minutes_to_settlement}")

    # For testing, override the time check
    signal = strategy.analyze(
        candles=candles,
        event=event,
        markets=markets,
        minutes_to_settlement=45  # Force into valid window for testing
    )

    if signal:
        print(f"\n*** SIGNAL FOUND ***")
        print(f"Type: {signal.signal_type}")
        print(f"Level: ${signal.level.price:,.2f} ({signal.level.level_type})")
        print(f"Target Strike: ${signal.target_strike:,.2f}")
        print(f"Side: {signal.side.upper()}")
        print(f"Entry Price: {signal.entry_price:.2f}")
        print(f"Confidence: {signal.confidence}/10")
        print(f"Expected Value: ${signal.expected_value:.4f}/contract")
        print(f"\nReasoning: {signal.reasoning}")

        # Calculate position size
        position = strategy.calculate_position_size(signal, 1000)
        print(f"\nSuggested position (with $1000): {position} contracts")
    else:
        print("\nNo trading signal found")

        # Show detected levels anyway
        detector = strategy.level_detector
        levels = detector.detect_all_levels(candles, current_price)
        supports, resistances = detector.get_nearest_levels(current_price, levels)

        print("\nNearest levels:")
        print("Supports:")
        for l in supports[:3]:
            print(f"  ${l.price:,.2f} ({l.level_type}, strength: {l.strength})")
        print("Resistances:")
        for l in resistances[:3]:
            print(f"  ${l.price:,.2f} ({l.level_type}, strength: {l.strength})")


if __name__ == "__main__":
    main()
