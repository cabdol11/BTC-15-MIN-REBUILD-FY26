"""
Bitcoin 15-Minute Up/Down Strategy

Trades KXBTC15M markets on Kalshi - simple binary bet on whether
BTC price will be higher or lower after 15 minutes.

Market Structure:
- YES wins if: BTC price at end >= BTC price at start
- NO wins if: BTC price at end < BTC price at start
- Settlement: CF Benchmarks BRTI 1-minute average comparison
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Dict, Any
from enum import Enum
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import RISK_PARAMS


class SignalDirection(Enum):
    UP = "yes"      # Bet on price going UP
    DOWN = "no"     # Bet on price going DOWN
    NEUTRAL = None  # No trade


@dataclass
class BTC15MSignal:
    """Trading signal for 15-minute BTC market"""
    timestamp: datetime
    direction: SignalDirection
    confidence: int  # 1-10
    entry_price: float  # Price to pay for the bet
    market_ticker: str
    event_ticker: str

    # Analysis details
    momentum_score: float  # Recent momentum (-1 to +1)
    volatility_regime: str  # "low", "normal", "high"
    market_implied_prob: float  # What market thinks (from yes_bid/ask)
    our_estimated_prob: float  # Our estimate
    edge: float  # Our prob - market prob

    reasoning: str

    @property
    def side(self) -> str:
        return self.direction.value if self.direction != SignalDirection.NEUTRAL else None


@dataclass
class BTC15MMarket:
    """Parsed 15-minute BTC market data"""
    ticker: str
    event_ticker: str
    title: str
    status: str

    # Times
    open_time: datetime
    close_time: datetime
    settlement_time: datetime

    # Reference price (price to beat)
    reference_price: float

    # Market prices
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    last_price: float

    # Liquidity
    volume: int
    open_interest: int
    liquidity: float

    @property
    def yes_mid(self) -> float:
        if self.yes_bid > 0 and self.yes_ask > 0:
            return (self.yes_bid + self.yes_ask) / 2
        return 0.50

    @property
    def spread(self) -> float:
        if self.yes_bid > 0 and self.yes_ask > 0:
            return self.yes_ask - self.yes_bid
        return 1.0

    @property
    def implied_up_prob(self) -> float:
        """Market's implied probability of UP"""
        return self.yes_mid


class BTC15MStrategy:
    """
    Strategy for trading Bitcoin 15-minute Up/Down markets

    V4: Momentum Following with Profit-Taking

    Key Insights:
    - Follow the market trend, don't fight it (no contrarian fading)
    - High-probability trades (even 90%+ entry for 10% gain) are valid
    - Accept losses as part of the system - focus on long-term profitability
    - Late-market momentum trades work well - scalp small profits repeatedly

    Core Strategy:
    1. Late-Market Momentum - Join heavily skewed markets (65%+) near settlement
    2. High-Probability - Trade when price confirms direction
    3. Trust the market - if market says 85%+ one direction, join it

    Changes from V3:
    - Removed contrarian fading (don't fight the market)
    - More aggressive late-market: 65% skew (was 70%), 7 minutes (was 5)
    - Accept high entry prices ($0.90) for high-probability trades
    """

    def __init__(self):
        self.risk = RISK_PARAMS

        # Strategy parameters - V4 (momentum following, accept losses)
        self.momentum_lookback_minutes = 15
        self.min_edge_to_trade = 0.05  # Lowered: 5% edge for standard trades
        self.min_confidence = 6  # Capture more trades

        # Price position thresholds for confirmation
        self.strong_above_ref = 0.0010  # 0.10% above = YES signal (lowered)
        self.strong_below_ref = -0.0010  # 0.10% below = NO signal (lowered)

        # V5 SCALPING: Late-market trades only in final 5 minutes
        self.late_market_minutes = 5  # Only last 5 minutes for high prob
        self.late_market_skew = 0.65  # Market 65%+ = join it

    def analyze(
        self,
        market: BTC15MMarket,
        price_history: List[Dict[str, Any]],  # Recent price data
        minutes_until_close: int
    ) -> Optional[BTC15MSignal]:
        """
        Analyze market conditions and generate trading signal

        Args:
            market: The 15-minute market data
            price_history: Recent BTC prices [{timestamp, price}, ...]
            minutes_until_close: Minutes until market closes

        Returns:
            BTC15MSignal if opportunity found, None otherwise
        """
        if market.status != "active":
            return None

        # Need at least some price history
        if len(price_history) < 1:
            return None

        # Don't trade in last minute (need time to execute)
        # But we CAN trade with 1-2 minutes left for high-probability setups
        if minutes_until_close < 1:
            return None

        # Calculate indicators
        momentum = self._calculate_momentum(price_history)
        volatility = self._calculate_volatility(price_history)
        vol_regime = self._classify_volatility(volatility)

        # Get market's view
        market_prob = market.implied_up_prob

        # Determine our probability estimate
        our_prob, reasoning = self._estimate_probability(
            momentum=momentum,
            volatility=volatility,
            vol_regime=vol_regime,
            market_prob=market_prob,
            price_history=price_history,
            reference_price=market.reference_price
        )

        # Calculate edge
        edge_for_up = our_prob - market_prob
        edge_for_down = (1 - our_prob) - (1 - market_prob)

        # Get current price vs reference for sanity checks
        current_price = price_history[-1]["price"] if price_history else market.reference_price
        price_vs_ref = (current_price - market.reference_price) / market.reference_price

        # Determine direction based on edge
        direction = SignalDirection.NEUTRAL
        edge = 0
        entry_price = 0
        is_late_market_trade = False  # Track for confidence calculation

        # =================================================================
        # TRADE SELECTION: V4 - Follow the market, don't fight it
        # =================================================================
        # Type 1: Late-market momentum (join the trend near settlement)
        # Type 2: Very high probability (85%+) - trust the market
        # Type 3: High-probability trades (price confirms direction)
        # Type 4: Edge trades - need higher edge

        # V4 THRESHOLDS - More aggressive, trust high probability
        high_prob_threshold = 0.0010  # 0.10% above/below reference
        min_edge_high_prob = 0.005    # Only need 0.5% edge for high-prob
        late_market_min_edge = 0.0    # Zero edge OK for late momentum

        # =================================================================
        # TYPE 1: LATE-MARKET MOMENTUM TRADES
        # =================================================================
        # When market is skewed (65%+) near settlement AND price confirms,
        # JOIN THE TREND. Even small gains (10%) are worth capturing.
        if minutes_until_close <= self.late_market_minutes:
            if market_prob >= self.late_market_skew and price_vs_ref >= 0:
                # Market says 65%+ UP and price is at/above reference - JOIN IT
                direction = SignalDirection.UP
                edge = max(edge_for_up, 0.01)
                entry_price = market.yes_ask
                is_late_market_trade = True
                reasoning = f"LATE MOMENTUM: Market {market_prob:.0%} UP, price confirms (+{price_vs_ref*100:.2f}%)"
            elif market_prob <= (1 - self.late_market_skew) and price_vs_ref <= 0:
                # Market says 65%+ DOWN and price is at/below reference - JOIN IT
                direction = SignalDirection.DOWN
                edge = max(edge_for_down, 0.01)
                entry_price = market.no_ask
                is_late_market_trade = True
                reasoning = f"LATE MOMENTUM: Market {1-market_prob:.0%} DOWN, price confirms ({price_vs_ref*100:.2f}%)"

        # =================================================================
        # TYPE 2: VERY HIGH PROBABILITY TRADES (85%+) - LATE ONLY
        # =================================================================
        # V5: High probability trades ONLY in last 5 minutes
        # Too risky to enter early - market can reverse
        if direction == SignalDirection.NEUTRAL and minutes_until_close <= 5:
            if market_prob >= 0.85 and price_vs_ref > 0:
                direction = SignalDirection.UP
                edge = max(edge_for_up, 0.01)
                entry_price = market.yes_ask
                is_late_market_trade = True
                reasoning = f"LATE HIGH PROB: Market {market_prob:.0%} UP, price +{price_vs_ref*100:.2f}%"
            elif market_prob <= 0.15 and price_vs_ref < 0:
                direction = SignalDirection.DOWN
                edge = max(edge_for_down, 0.01)
                entry_price = market.no_ask
                is_late_market_trade = True
                reasoning = f"LATE HIGH PROB: Market {1-market_prob:.0%} DOWN, price {price_vs_ref*100:.2f}%"

        # =================================================================
        # TYPE 3: HIGH-PROBABILITY TRADES
        # =================================================================
        # Price away from reference = higher win probability
        if direction == SignalDirection.NEUTRAL:
            if price_vs_ref >= high_prob_threshold:
                # Price is ABOVE reference - YES more likely to win
                if edge_for_up >= min_edge_high_prob or market_prob >= 0.55:
                    direction = SignalDirection.UP
                    edge = max(edge_for_up, 0.01)
                    entry_price = market.yes_ask

            elif price_vs_ref <= -high_prob_threshold:
                # Price is BELOW reference - NO more likely to win
                if edge_for_down >= min_edge_high_prob or market_prob <= 0.45:
                    direction = SignalDirection.DOWN
                    edge = max(edge_for_down, 0.01)
                    entry_price = market.no_ask

        # =================================================================
        # TYPE 3: STANDARD EDGE TRADES
        # =================================================================
        if direction == SignalDirection.NEUTRAL:
            # Price is NEAR reference - need higher edge
            if edge_for_up >= self.min_edge_to_trade and price_vs_ref >= 0:
                direction = SignalDirection.UP
                edge = edge_for_up
                entry_price = market.yes_ask
            elif edge_for_down >= self.min_edge_to_trade and price_vs_ref <= 0:
                direction = SignalDirection.DOWN
                edge = edge_for_down
                entry_price = market.no_ask

        if direction == SignalDirection.NEUTRAL:
            return None

        # Calculate confidence (1-10) - but don't reject based on it
        # V3: If we selected a direction, we're confident enough to trade
        confidence = self._calculate_confidence(
            edge=edge,
            vol_regime=vol_regime,
            momentum=momentum,
            spread=market.spread,
            liquidity=market.liquidity,
            minutes_left=minutes_until_close,
            is_late_market_trade=is_late_market_trade
        )

        # V3: Removed confidence rejection - trust the selection logic

        return BTC15MSignal(
            timestamp=datetime.now(),
            direction=direction,
            confidence=confidence,
            entry_price=entry_price,
            market_ticker=market.ticker,
            event_ticker=market.event_ticker,
            momentum_score=momentum,
            volatility_regime=vol_regime,
            market_implied_prob=market_prob,
            our_estimated_prob=our_prob,
            edge=edge,
            reasoning=reasoning
        )

    def _calculate_momentum(self, price_history: List[Dict]) -> float:
        """
        Calculate momentum score from -1 (strong down) to +1 (strong up)
        """
        if len(price_history) < 2:
            return 0

        # Get recent price change
        recent_prices = [p["price"] for p in price_history[-15:]]  # Last 15 data points

        if len(recent_prices) < 2:
            return 0

        start_price = recent_prices[0]
        end_price = recent_prices[-1]

        pct_change = (end_price - start_price) / start_price

        # Normalize to -1 to +1 range
        # 1% move = 1.0 momentum
        momentum = pct_change / 0.01
        momentum = max(-1, min(1, momentum))

        return momentum

    def _calculate_volatility(self, price_history: List[Dict]) -> float:
        """Calculate recent volatility (standard deviation of returns)"""
        if len(price_history) < 3:
            return 0

        prices = [p["price"] for p in price_history[-30:]]

        if len(prices) < 3:
            return 0

        # Calculate returns
        returns = [(prices[i] - prices[i-1]) / prices[i-1]
                   for i in range(1, len(prices))]

        # Standard deviation
        mean_return = sum(returns) / len(returns)
        variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
        std_dev = variance ** 0.5

        return std_dev

    def _classify_volatility(self, volatility: float) -> str:
        """Classify volatility regime"""
        # Typical BTC 15-min volatility ranges
        if volatility < 0.001:  # < 0.1%
            return "low"
        elif volatility < 0.003:  # 0.1% - 0.3%
            return "normal"
        else:
            return "high"

    def calculate_choppiness(
        self,
        price_history: List[Dict],
        reference_price: float,
        lookback_count: int = 30
    ) -> Dict[str, Any]:
        """
        Calculate choppiness metrics to detect ranging/oscillating markets.

        Returns dict with:
        - is_choppy: bool - True if market appears to be oscillating
        - reference_crosses: int - How many times price crossed reference
        - direction_changes: int - How many times direction changed
        - range_vs_movement: float - Range / net movement (high = choppy)
        - details: str - Human-readable explanation

        Key insight: The 2100-00 nightmare market had price oscillating ±0.2%
        around reference, causing stop losses on both YES and NO positions.
        Detecting this pattern early prevents multiple losing trades.
        """
        result = {
            "is_choppy": False,
            "reference_crosses": 0,
            "direction_changes": 0,
            "range_vs_movement": 0.0,
            "avg_distance_from_ref": 0.0,
            "details": ""
        }

        if len(price_history) < 5 or reference_price <= 0:
            result["details"] = "Insufficient data"
            return result

        # Get recent prices
        prices = [p["price"] for p in price_history[-lookback_count:]]
        if len(prices) < 5:
            result["details"] = "Insufficient price points"
            return result

        # METRIC 1: Reference crossings
        # Count how many times price crosses the reference price
        crosses = 0
        for i in range(1, len(prices)):
            prev_above = prices[i-1] >= reference_price
            curr_above = prices[i] >= reference_price
            if prev_above != curr_above:
                crosses += 1
        result["reference_crosses"] = crosses

        # METRIC 2: Direction changes
        # Count how many times price direction changed
        direction_changes = 0
        for i in range(2, len(prices)):
            prev_direction = prices[i-1] - prices[i-2]
            curr_direction = prices[i] - prices[i-1]
            if (prev_direction > 0 and curr_direction < 0) or \
               (prev_direction < 0 and curr_direction > 0):
                direction_changes += 1
        result["direction_changes"] = direction_changes

        # METRIC 3: Range vs net movement
        # High range but low net movement = choppy
        price_range = max(prices) - min(prices)
        net_movement = abs(prices[-1] - prices[0])

        if net_movement > 0:
            result["range_vs_movement"] = price_range / net_movement
        else:
            result["range_vs_movement"] = 999.0  # Very choppy if no net movement

        # METRIC 4: Average distance from reference
        distances = [abs(p - reference_price) / reference_price for p in prices]
        result["avg_distance_from_ref"] = sum(distances) / len(distances)

        # DETERMINE IF CHOPPY
        # Thresholds based on the 2100-00 nightmare market analysis:
        # - 3+ reference crosses in 30 samples = oscillating
        # - 10+ direction changes = whipsawing
        # - Range/movement ratio > 3 = lots of movement, little progress
        # - Avg distance < 0.2% = hovering around reference

        choppy_reasons = []

        if crosses >= 3:
            choppy_reasons.append(f"{crosses} ref crosses")

        if direction_changes >= 10:
            choppy_reasons.append(f"{direction_changes} dir changes")

        if result["range_vs_movement"] > 3.0:
            choppy_reasons.append(f"range/move={result['range_vs_movement']:.1f}")

        if result["avg_distance_from_ref"] < 0.002:  # < 0.2% from reference
            choppy_reasons.append(f"near ref ({result['avg_distance_from_ref']*100:.2f}%)")

        # Market is choppy if multiple indicators agree
        if len(choppy_reasons) >= 2:
            result["is_choppy"] = True
            result["details"] = f"CHOPPY: {', '.join(choppy_reasons)}"
        elif len(choppy_reasons) == 1:
            result["details"] = f"Warning: {choppy_reasons[0]}"
        else:
            result["details"] = "Market trending"

        return result

    def _estimate_probability(
        self,
        momentum: float,
        volatility: float,
        vol_regime: str,
        market_prob: float,
        price_history: List[Dict],
        reference_price: float
    ) -> tuple[float, str]:
        """
        V2: Mean-Reversion Focused Probability Estimation

        Key changes from V1:
        - Price position is primary driver (not momentum)
        - Momentum is used as FADE signal, not follow signal
        - Stronger contrarian adjustments
        - More conservative overall probability estimates

        Returns: (probability, reasoning)
        """
        # Start with neutral base (removed bullish bias)
        base_prob = 0.50
        reasoning_parts = []

        # Get current price vs reference
        current_price = price_history[-1]["price"] if price_history else reference_price
        price_vs_ref = (current_price - reference_price) / reference_price

        # =================================================================
        # ADJUSTMENT 1: Current Price Position (PRIMARY FACTOR)
        # =================================================================
        # This is BY FAR the most important factor.
        # When price is significantly above/below reference, the probability
        # of staying there is HIGH. We need aggressive adjustments to match
        # or exceed market pricing so we can capture value.
        position_adj = 0
        if price_vs_ref >= 0.008:  # >0.8% above - extremely strong YES (~95%)
            position_adj = 0.45
            reasoning_parts.append(f"Price {price_vs_ref*100:.2f}% ABOVE ref - HIGH PROB YES")
        elif price_vs_ref >= 0.005:  # 0.5-0.8% above - very strong YES (~90%)
            position_adj = 0.40
            reasoning_parts.append(f"Price {price_vs_ref*100:.2f}% ABOVE ref - very strong YES")
        elif price_vs_ref >= 0.003:  # 0.3-0.5% above - strong YES (~80%)
            position_adj = 0.30
            reasoning_parts.append(f"Price {price_vs_ref*100:.2f}% above ref - strong YES")
        elif price_vs_ref >= 0.001:  # 0.1-0.3% above - lean YES (~65%)
            position_adj = 0.15
            reasoning_parts.append(f"Price slightly above ref ({price_vs_ref*100:.2f}%)")
        elif price_vs_ref <= -0.008:  # >0.8% below - extremely strong NO (~95%)
            position_adj = -0.45
            reasoning_parts.append(f"Price {abs(price_vs_ref)*100:.2f}% BELOW ref - HIGH PROB NO")
        elif price_vs_ref <= -0.005:  # 0.5-0.8% below - very strong NO (~90%)
            position_adj = -0.40
            reasoning_parts.append(f"Price {abs(price_vs_ref)*100:.2f}% BELOW ref - very strong NO")
        elif price_vs_ref <= -0.003:  # 0.3-0.5% below - strong NO (~80%)
            position_adj = -0.30
            reasoning_parts.append(f"Price {abs(price_vs_ref)*100:.2f}% below ref - strong NO")
        elif price_vs_ref <= -0.001:  # 0.1-0.3% below - lean NO (~65%)
            position_adj = -0.15
            reasoning_parts.append(f"Price slightly below ref ({abs(price_vs_ref)*100:.2f}%)")

        # =================================================================
        # ADJUSTMENT 2: MEAN REVERSION (FADE Momentum)
        # =================================================================
        # Key insight: In 15-min windows, strong recent moves tend to REVERSE
        # This is the opposite of momentum following!
        mean_reversion_adj = 0
        if abs(momentum) > 0.4:  # Very strong momentum - expect reversal
            if momentum > 0:
                # Price rallied hard - expect pullback (lean NO)
                mean_reversion_adj = -0.08
                reasoning_parts.append(f"Strong rally ({momentum:.2f}) - expect pullback")
            else:
                # Price dumped hard - expect bounce (lean YES)
                mean_reversion_adj = 0.08
                reasoning_parts.append(f"Sharp drop ({momentum:.2f}) - expect bounce")
        elif abs(momentum) > 0.25:  # Moderate momentum - slight fade
            if momentum > 0:
                mean_reversion_adj = -0.04
                reasoning_parts.append(f"Moderate rally - slight fade")
            else:
                mean_reversion_adj = 0.04
                reasoning_parts.append(f"Moderate dip - slight fade")
        # Small momentum (<0.25) - no mean reversion signal

        # =================================================================
        # ADJUSTMENT 3: REMOVED - No Contrarian Fading
        # =================================================================
        # V4: Trust the market. If market says 80%+ one direction, JOIN it.
        # Don't fight the trend - follow momentum instead.
        # Contrarian fading caused losses by fighting clear market sentiment.

        # =================================================================
        # ADJUSTMENT 4: Volatility (reduced impact)
        # =================================================================
        vol_adj = 0
        if vol_regime == "high":
            # High vol - slight pull toward 50% but still trust direction
            current_estimate = base_prob + position_adj + mean_reversion_adj
            vol_adj = (0.50 - current_estimate) * 0.15  # Reduced from 0.25
            reasoning_parts.append("High vol - slightly reduced confidence")

        # =================================================================
        # COMBINE
        # =================================================================
        our_prob = base_prob + position_adj + mean_reversion_adj + vol_adj

        # Clamp to reasonable range (never go below 15% or above 85%)
        our_prob = max(0.15, min(0.85, our_prob))

        reasoning = "; ".join(reasoning_parts) if reasoning_parts else "No clear signal"

        return our_prob, reasoning

    def _calculate_confidence(
        self,
        edge: float,
        vol_regime: str,
        momentum: float,
        spread: float,
        liquidity: float,
        minutes_left: int,
        is_late_market_trade: bool = False
    ) -> int:
        """
        V3: Calculate confidence score 1-10

        More aggressive - rewards high-probability setups
        """
        confidence = 6  # Start at 6 (to pass min_confidence by default)

        # Edge contribution (+1 to +2)
        if edge >= 0.10:
            confidence += 2
        elif edge >= 0.05:
            confidence += 1

        # Time in window - V3: Don't penalize time as much
        if is_late_market_trade:
            # Late-market momentum trades get a BONUS near settlement
            if minutes_left <= 3:
                confidence += 2  # Price is locked in, high confidence
            elif minutes_left <= 5:
                confidence += 1
        else:
            # Mild time preference
            if 5 <= minutes_left <= 10:
                confidence += 1  # Sweet spot
            # NO penalty for other times - we want to trade!

        # Spread penalty (-1 only for very wide)
        if spread > 0.10:
            confidence -= 1

        # Liquidity bonus (+1)
        if liquidity > 50000:
            confidence += 1

        # Vol regime - minimal adjustment
        if vol_regime == "low":
            confidence += 1  # Bonus for stable market

        return max(1, min(10, confidence))

    def calculate_position_size(
        self,
        signal: BTC15MSignal,
        available_capital: float
    ) -> int:
        """
        Calculate position size - V3: Trust the strategy

        When the strategy generates a signal, we trust it and take a position.
        Use fixed position sizing for simplicity and consistency.
        """
        if not signal or signal.direction == SignalDirection.NEUTRAL:
            return 0

        entry_price = signal.entry_price

        if entry_price <= 0 or entry_price >= 1:
            return 0

        # V3: Fixed position sizing based on confidence
        # Trust the strategy - if it generates a signal, take a reasonable position
        # Scale from 3% to 10% of capital based on confidence
        confidence_pct = 0.03 + (signal.confidence - 6) * 0.01  # 6/10 conf = 3%, 10/10 = 7%
        confidence_pct = max(0.02, min(0.10, confidence_pct))

        position_dollars = available_capital * confidence_pct
        position_dollars = min(position_dollars, self.risk.max_position_per_strike)

        num_contracts = int(position_dollars / entry_price)
        return max(1, num_contracts)  # Always take at least 1 contract if signal generated


def parse_btc15m_market(market_data: Dict) -> BTC15MMarket:
    """Parse API response into BTC15MMarket object"""

    # Extract reference price from subtitle
    reference_price = market_data.get("floor_strike", 0)

    # Parse times
    def parse_time(time_str):
        if time_str:
            return datetime.fromisoformat(time_str.replace("Z", "+00:00"))
        return datetime.now(timezone.utc)

    return BTC15MMarket(
        ticker=market_data.get("ticker", ""),
        event_ticker=market_data.get("event_ticker", ""),
        title=market_data.get("title", ""),
        status=market_data.get("status", ""),
        open_time=parse_time(market_data.get("open_time")),
        close_time=parse_time(market_data.get("close_time")),
        settlement_time=parse_time(market_data.get("expected_expiration_time")),
        reference_price=reference_price,
        yes_bid=market_data.get("yes_bid", 0) / 100,
        yes_ask=market_data.get("yes_ask", 0) / 100,
        no_bid=market_data.get("no_bid", 0) / 100,
        no_ask=market_data.get("no_ask", 0) / 100,
        last_price=market_data.get("last_price", 0) / 100,
        volume=market_data.get("volume", 0),
        open_interest=market_data.get("open_interest", 0),
        liquidity=market_data.get("liquidity", 0) / 100
    )


class BTC15MClient:
    """Client for fetching BTC 15-minute market data"""

    SERIES_TICKER = "KXBTC15M"

    def __init__(self, kalshi_client=None):
        # Use provided KalshiClient for authenticated requests
        self.kalshi_client = kalshi_client
        # Fallback for unauthenticated access (may fail)
        if kalshi_client is None:
            import requests
            self.session = requests.Session()
            self.base_url = "https://api.elections.kalshi.com/trade-api/v2"

    def get_active_market(self) -> Optional[BTC15MMarket]:
        """Get the currently active 15-minute BTC market"""
        try:
            # Query markets directly by series_ticker - more reliable than events API
            # Note: status filter not supported on this endpoint, filter locally
            # Need high limit because API returns markets sorted by ticker (future first)
            if self.kalshi_client:
                # Use authenticated request via KalshiClient
                result = self.kalshi_client._make_auth_request(
                    "GET",
                    "/markets",
                    params={
                        "series_ticker": self.SERIES_TICKER,
                        "limit": 200
                    }
                )
                markets = result.get("markets", [])
            else:
                response = self.session.get(
                    f"{self.base_url}/markets",
                    params={
                        "series_ticker": self.SERIES_TICKER,
                        "limit": 200
                    }
                )
                response.raise_for_status()
                markets = response.json().get("markets", [])

            if not markets:
                return None

            # Find active market with valid reference price (floor_strike)
            # Reference price is populated ~6 minutes after market opens
            valid_markets = []
            for m in markets:
                if m.get("status") == "active" and m.get("floor_strike") and m.get("floor_strike") > 0:
                    valid_markets.append(m)

            if not valid_markets:
                return None

            # Sort by close_time to get the nearest market
            valid_markets.sort(key=lambda x: x.get("close_time", ""))

            return parse_btc15m_market(valid_markets[0])

        except Exception as e:
            print(f"Error fetching BTC 15M market: {e}")
            return None

    def get_upcoming_markets(self, limit: int = 5) -> List[BTC15MMarket]:
        """Get upcoming 15-minute BTC markets"""
        try:
            response = self.session.get(
                f"{self.base_url}/events",
                params={
                    "series_ticker": self.SERIES_TICKER,
                    "status": "open",
                    "limit": limit
                }
            )
            response.raise_for_status()
            events = response.json().get("events", [])

            markets = []
            for event in events:
                event_ticker = event["event_ticker"]
                resp = self.session.get(
                    f"{self.base_url}/markets",
                    params={"event_ticker": event_ticker, "limit": 1}
                )
                resp.raise_for_status()
                market_data = resp.json().get("markets", [])
                if market_data:
                    markets.append(parse_btc15m_market(market_data[0]))

            return markets

        except Exception as e:
            print(f"Error fetching upcoming markets: {e}")
            return []


def main():
    """Test the BTC 15M strategy"""
    print("=" * 60)
    print("BTC 15-MINUTE STRATEGY TEST")
    print("=" * 60)

    # Get current market
    client = BTC15MClient()
    market = client.get_active_market()

    if not market:
        print("No active 15-minute market found")
        return

    print(f"\nActive Market: {market.ticker}")
    print(f"Title: {market.title}")
    print(f"Status: {market.status}")
    print(f"Reference Price: ${market.reference_price:,.2f}")
    print(f"\nMarket Prices:")
    print(f"  YES: bid=${market.yes_bid:.2f} ask=${market.yes_ask:.2f}")
    print(f"  NO:  bid=${market.no_bid:.2f} ask=${market.no_ask:.2f}")
    print(f"  Spread: ${market.spread:.2f}")
    print(f"  Implied UP prob: {market.implied_up_prob:.1%}")
    print(f"\nLiquidity: ${market.liquidity:,.0f}")
    print(f"Volume: {market.volume:,}")
    print(f"Open Interest: {market.open_interest:,}")

    # Create mock price history for testing
    current_price = market.reference_price * 1.002  # Slightly above reference
    mock_history = [
        {"timestamp": datetime.now() - timedelta(minutes=i), "price": current_price - (i * 10)}
        for i in range(20, 0, -1)
    ]

    print(f"\nMock current price: ${current_price:,.2f}")
    print(f"Price vs reference: {(current_price/market.reference_price - 1)*100:+.2f}%")

    # Calculate time until close
    now = datetime.now(timezone.utc)
    close_time = market.close_time
    minutes_left = int((close_time - now).total_seconds() / 60)
    print(f"Minutes until close: {minutes_left}")

    # Run strategy
    strategy = BTC15MStrategy()
    signal = strategy.analyze(market, mock_history, minutes_left)

    if signal:
        print(f"\n*** SIGNAL ***")
        print(f"Direction: {signal.direction.name}")
        print(f"Side to buy: {signal.side.upper()}")
        print(f"Entry price: ${signal.entry_price:.2f}")
        print(f"Confidence: {signal.confidence}/10")
        print(f"\nAnalysis:")
        print(f"  Momentum: {signal.momentum_score:.2f}")
        print(f"  Vol Regime: {signal.volatility_regime}")
        print(f"  Market prob: {signal.market_implied_prob:.1%}")
        print(f"  Our prob: {signal.our_estimated_prob:.1%}")
        print(f"  Edge: {signal.edge:.1%}")
        print(f"\nReasoning: {signal.reasoning}")

        # Position sizing
        position = strategy.calculate_position_size(signal, 1000)
        print(f"\nPosition size (with $1000): {position} contracts")
    else:
        print("\nNo trading signal generated")


if __name__ == "__main__":
    main()
