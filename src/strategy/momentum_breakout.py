"""
Strategy 1: Momentum Breakout

When BTC makes a strong directional move in the hour leading up to settlement,
bet that the momentum continues through the settlement time.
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
from src.signals.momentum import MomentumAnalyzer, MomentumSignal


@dataclass
class MomentumBreakoutSignal:
    """Momentum breakout trading signal"""
    timestamp: datetime
    direction: str  # "long" or "short"
    momentum: MomentumSignal
    current_price: float
    target_strike: float
    side: str  # "yes" or "no"
    confidence: int  # 1-10
    entry_price: float
    expected_value: float
    reasoning: str


class MomentumBreakoutStrategy:
    """
    Momentum Breakout Strategy

    Entry conditions:
    1. 60-minute return > +1.5% (bullish) or < -1.5% (bearish)
    2. RSI confirms direction (> 65 for bullish, < 35 for bearish)
    3. Volume surge > 2x average
    4. Trade within 30 minutes of settlement for highest accuracy

    Position sizing:
    - Based on signal strength and Kelly criterion
    - Larger positions on stronger momentum
    """

    def __init__(self):
        self.momentum_analyzer = MomentumAnalyzer()
        self.params = STRATEGY_PARAMS
        self.risk = RISK_PARAMS

    def analyze(
        self,
        candles: List[Candle],
        event: KalshiEvent,
        markets: List[KalshiMarket],
        minutes_to_settlement: int
    ) -> Optional[MomentumBreakoutSignal]:
        """
        Analyze current conditions for momentum breakout opportunity

        Args:
            candles: Recent minute candles (at least 60 required)
            event: The Kalshi event we're trading
            markets: Available strikes for this event
            minutes_to_settlement: Minutes until settlement

        Returns:
            MomentumBreakoutSignal if opportunity found, None otherwise
        """
        if len(candles) < 60:
            return None

        # Best to trade closer to settlement for momentum
        if minutes_to_settlement > 30:
            return None

        current_price = candles[-1].close
        timestamp = candles[-1].timestamp

        # Analyze momentum
        momentum = self.momentum_analyzer.analyze_momentum(candles)

        if not momentum or not momentum.is_breakout:
            return None

        # Determine direction
        if momentum.price_change_pct > 0:
            direction = "long"
        else:
            direction = "short"

        # Select optimal strike
        target_market = self._select_strike(
            markets, current_price, direction, momentum
        )

        if not target_market:
            return None

        # Determine trade details
        side, entry_price = self._determine_trade(
            target_market, direction, current_price
        )

        # Calculate confidence
        confidence = self._calculate_confidence(momentum, minutes_to_settlement)

        # Calculate expected value
        expected_value = self._calculate_expected_value(
            entry_price, confidence / 10
        )

        return MomentumBreakoutSignal(
            timestamp=timestamp,
            direction=direction,
            momentum=momentum,
            current_price=current_price,
            target_strike=target_market.strike_price,
            side=side,
            confidence=confidence,
            entry_price=entry_price,
            expected_value=expected_value,
            reasoning=self._generate_reasoning(direction, momentum, current_price)
        )

    def _select_strike(
        self,
        markets: List[KalshiMarket],
        current_price: float,
        direction: str,
        momentum: MomentumSignal
    ) -> Optional[KalshiMarket]:
        """
        Select optimal strike for momentum trade

        For momentum trades, we want strikes slightly in the direction
        of the move - 0.5% to 1% away from current price.
        """
        if not markets:
            return None

        # Target strike offset based on momentum strength
        offset_pct = 0.005 + (abs(momentum.price_change_pct) / 100) * 0.5
        offset_pct = min(offset_pct, 0.015)  # Cap at 1.5%

        if direction == "long":
            # Target strike above current price
            target_strike = current_price * (1 + offset_pct)
            candidates = [
                m for m in markets
                if m.strike_price and m.strike_price <= target_strike
            ]
        else:
            # Target strike below current price
            target_strike = current_price * (1 - offset_pct)
            candidates = [
                m for m in markets
                if m.strike_price and m.strike_price >= target_strike
            ]

        if not candidates:
            candidates = markets

        # Find strike closest to target
        return min(
            candidates,
            key=lambda m: abs((m.strike_price or 0) - target_strike)
        )

    def _determine_trade(
        self,
        market: KalshiMarket,
        direction: str,
        current_price: float
    ) -> Tuple[str, float]:
        """Determine trade side and entry price"""
        strike = market.strike_price or 0

        if direction == "long":
            # Bullish momentum: expect price to be higher at settlement
            if strike <= current_price:
                # Strike at or below current price - buy YES (high probability)
                side = "yes"
                entry_price = market.yes_ask if market.yes_ask > 0 else 0.80
            else:
                # Strike above current - buy YES at lower price
                side = "yes"
                entry_price = market.yes_ask if market.yes_ask > 0 else market.mid_price
        else:
            # Bearish momentum: expect price to be lower at settlement
            if strike >= current_price:
                # Strike at or above current price - buy NO (high probability)
                side = "no"
                entry_price = market.no_ask if market.no_ask > 0 else 0.80
            else:
                # Strike below current - buy NO at lower price
                side = "no"
                entry_price = market.no_ask if market.no_ask > 0 else (1 - market.mid_price)

        entry_price = max(0.05, min(0.95, entry_price))
        return side, entry_price

    def _calculate_confidence(
        self,
        momentum: MomentumSignal,
        minutes_to_settlement: int
    ) -> int:
        """Calculate signal confidence (1-10)"""
        confidence = momentum.signal_strength

        # Time bonus: closer to settlement = higher confidence
        if minutes_to_settlement <= 10:
            confidence += 2
        elif minutes_to_settlement <= 20:
            confidence += 1

        # Strong momentum bonus
        if abs(momentum.price_change_pct) >= 2.0:
            confidence += 1

        # Volume confirmation bonus
        if momentum.volume_ratio >= 3.0:
            confidence += 1

        return max(1, min(10, confidence))

    def _calculate_expected_value(
        self,
        entry_price: float,
        win_probability: float
    ) -> float:
        """Calculate expected value per contract"""
        win_payout = 1.0 - (1.0 * 0.007)  # Net after 0.7% fee
        profit_if_win = win_payout - entry_price
        loss_if_lose = -entry_price

        ev = (win_probability * profit_if_win) + ((1 - win_probability) * loss_if_lose)
        return ev

    def _generate_reasoning(
        self,
        direction: str,
        momentum: MomentumSignal,
        current_price: float
    ) -> str:
        """Generate human-readable reasoning"""
        return (
            f"{'Bullish' if direction == 'long' else 'Bearish'} momentum breakout. "
            f"60-min return: {momentum.price_change_pct:+.2f}%. "
            f"RSI: {momentum.rsi:.0f}. "
            f"Volume: {momentum.volume_ratio:.1f}x average. "
            f"Trend: {momentum.trend_direction}. "
            f"Current price: ${current_price:,.0f}."
        )

    def calculate_position_size(
        self,
        signal: MomentumBreakoutSignal,
        available_capital: float
    ) -> int:
        """Calculate position size based on Kelly criterion"""
        # Momentum trades have slightly higher edge but also higher variance
        win_prob = 0.50 + (signal.confidence - 5) * 0.025

        b = (1.0 - signal.entry_price) / signal.entry_price
        q = 1 - win_prob
        kelly = (b * win_prob - q) / b if b > 0 else 0

        kelly_fraction = max(0, kelly * self.risk.kelly_fraction)
        position_dollars = available_capital * kelly_fraction
        position_dollars = min(position_dollars, self.risk.max_position_per_strike)

        num_contracts = int(position_dollars / signal.entry_price)
        return max(0, num_contracts)


class CombinedStrategy:
    """
    Combines S/R Fade and Momentum Breakout strategies

    Uses momentum to filter S/R signals and vice versa:
    - Momentum INTO a support level = stronger bounce signal
    - Momentum AWAY from resistance = stronger rejection signal
    """

    def __init__(self):
        from src.strategy.sr_fade import SRFadeStrategy
        self.sr_strategy = SRFadeStrategy()
        self.momentum_strategy = MomentumBreakoutStrategy()
        self.momentum_analyzer = MomentumAnalyzer()

    def analyze(
        self,
        candles: List[Candle],
        event: KalshiEvent,
        markets: List[KalshiMarket],
        minutes_to_settlement: int
    ) -> Optional[MomentumBreakoutSignal]:
        """
        Analyze for combined momentum + S/R signals

        Returns stronger signals when both conditions align.
        """
        # Get momentum analysis
        momentum = self.momentum_analyzer.analyze_momentum(candles)

        # Try momentum strategy first (for breakouts)
        momentum_signal = self.momentum_strategy.analyze(
            candles, event, markets, minutes_to_settlement
        )

        # Try S/R strategy
        sr_signal = self.sr_strategy.analyze(
            candles, event, markets, minutes_to_settlement
        )

        # If both signals exist and align, boost confidence
        if momentum_signal and sr_signal:
            # Check if they align
            momentum_bullish = momentum_signal.direction == "long"
            sr_bullish = sr_signal.signal_type == "support_bounce"

            if momentum_bullish == sr_bullish:
                # Signals align - boost momentum signal confidence
                momentum_signal.confidence = min(10, momentum_signal.confidence + 2)
                momentum_signal.reasoning += " [Confirmed by S/R level]"
                return momentum_signal

        # Return whichever signal is stronger
        if momentum_signal and sr_signal:
            if momentum_signal.confidence >= sr_signal.confidence:
                return momentum_signal
            else:
                # Convert SR signal to momentum signal format
                return MomentumBreakoutSignal(
                    timestamp=sr_signal.timestamp,
                    direction="long" if sr_signal.signal_type == "support_bounce" else "short",
                    momentum=momentum,
                    current_price=sr_signal.current_price,
                    target_strike=sr_signal.target_strike,
                    side=sr_signal.side,
                    confidence=sr_signal.confidence,
                    entry_price=sr_signal.entry_price,
                    expected_value=sr_signal.expected_value,
                    reasoning=sr_signal.reasoning
                )

        return momentum_signal or (
            MomentumBreakoutSignal(
                timestamp=sr_signal.timestamp,
                direction="long" if sr_signal.signal_type == "support_bounce" else "short",
                momentum=momentum,
                current_price=sr_signal.current_price,
                target_strike=sr_signal.target_strike,
                side=sr_signal.side,
                confidence=sr_signal.confidence,
                entry_price=sr_signal.entry_price,
                expected_value=sr_signal.expected_value,
                reasoning=sr_signal.reasoning
            ) if sr_signal else None
        )


def main():
    """Test the Momentum Breakout strategy"""
    from src.data.polygon_client import PolygonClient
    from src.data.kalshi_client import KalshiClient
    from datetime import datetime, timedelta

    print("Momentum Breakout Strategy Test")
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

    # Analyze momentum first
    analyzer = MomentumAnalyzer()
    momentum = analyzer.analyze_momentum(candles)

    if momentum:
        print(f"\nMomentum Analysis:")
        print(f"  60-min Return: {momentum.price_change_pct:+.2f}%")
        print(f"  RSI: {momentum.rsi:.1f}")
        print(f"  Volume Ratio: {momentum.volume_ratio:.2f}x")
        print(f"  Is Breakout: {momentum.is_breakout}")

    # Run strategy
    strategy = MomentumBreakoutStrategy()
    signal = strategy.analyze(
        candles=candles,
        event=event,
        markets=markets,
        minutes_to_settlement=15  # Force into valid window
    )

    if signal:
        print(f"\n*** MOMENTUM SIGNAL ***")
        print(f"Direction: {signal.direction.upper()}")
        print(f"Target Strike: ${signal.target_strike:,.2f}")
        print(f"Side: {signal.side.upper()}")
        print(f"Entry Price: {signal.entry_price:.2f}")
        print(f"Confidence: {signal.confidence}/10")
        print(f"Expected Value: ${signal.expected_value:.4f}/contract")
        print(f"\nReasoning: {signal.reasoning}")

        position = strategy.calculate_position_size(signal, 1000)
        print(f"\nSuggested position (with $1000): {position} contracts")
    else:
        print("\nNo momentum breakout signal (thresholds not met)")


if __name__ == "__main__":
    main()
