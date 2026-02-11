"""
Generalized 15-Minute Crypto Up/Down Strategy

Supports BTC (KXBTC15M), ETH (KXETH15M), and SOL (KXSOL15M) markets on Kalshi.
All three share identical market structure — binary bet on whether price goes up/down
in the next 15 minutes, settled on CF Benchmarks RTI.

This module generalizes btc_15m.py by parameterizing asset-specific values
(series ticker, volatility thresholds) into AssetConfig.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Dict, Any
from enum import Enum
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import RISK_PARAMS


class SignalDirection(Enum):
    UP = "yes"
    DOWN = "no"
    NEUTRAL = None


@dataclass
class AssetConfig:
    """Per-asset configuration for 15-minute strategy"""
    symbol: str                     # BTC, ETH, SOL
    series_ticker: str              # KXBTC15M, KXETH15M, KXSOL15M
    settlement_index: str           # CF Benchmarks index name

    # Momentum threshold — TBD for ETH/SOL, will be calibrated from data
    momentum_threshold: float = 0.0020  # 0.20% default (BTC-calibrated)

    # Volatility classification thresholds
    vol_low: float = 0.001          # Below this = "low" volatility
    vol_high: float = 0.003         # Above this = "high" volatility

    # Exchange pairs for price feeds
    coinbase_pair: str = ""         # e.g. "BTC-USD"
    kraken_pair: str = ""           # e.g. "XBTUSD"
    bitstamp_pair: str = ""         # e.g. "btcusd" (empty = not supported)
    gemini_pair: str = ""           # e.g. "btcusd"


# Pre-defined asset configs
# BTC thresholds are validated from paper trading (0.20% momentum)
# ETH/SOL thresholds are placeholders — will be calibrated from collected data
BTC_CONFIG = AssetConfig(
    symbol="BTC",
    series_ticker="KXBTC15M",
    settlement_index="BTCUSD_RTI",
    momentum_threshold=0.0020,      # 0.20% validated live + 100% WR in training (83/181 markets)
    vol_low=0.001,
    vol_high=0.003,
    coinbase_pair="BTC-USD",
    kraken_pair="XBTUSD",
    bitstamp_pair="btcusd",
    gemini_pair="btcusd",
)

ETH_CONFIG = AssetConfig(
    symbol="ETH",
    series_ticker="KXETH15M",
    settlement_index="ETHUSD_RTI",
    momentum_threshold=0.0020,      # 0.20% — 100% WR in training (97/182 markets), matches BTC validated
    vol_low=0.0015,
    vol_high=0.004,
    coinbase_pair="ETH-USD",
    kraken_pair="ETHUSD",
    bitstamp_pair="ethusd",
    gemini_pair="ethusd",
)

SOL_CONFIG = AssetConfig(
    symbol="SOL",
    series_ticker="KXSOL15M",
    settlement_index="SOLUSD_RTI",
    momentum_threshold=0.0020,      # 0.20% — 100% WR in training (102/180 markets), matches BTC validated
    vol_low=0.002,
    vol_high=0.005,
    coinbase_pair="SOL-USD",
    kraken_pair="SOLUSD",
    bitstamp_pair="",               # Bitstamp doesn't support SOL
    gemini_pair="solusd",
)

ALL_CONFIGS = {"BTC": BTC_CONFIG, "ETH": ETH_CONFIG, "SOL": SOL_CONFIG}


@dataclass
class Crypto15MSignal:
    """Trading signal for 15-minute crypto market"""
    timestamp: datetime
    asset: str  # BTC, ETH, SOL
    direction: SignalDirection
    confidence: int
    entry_price: float
    market_ticker: str
    event_ticker: str

    momentum_score: float
    volatility_regime: str
    market_implied_prob: float
    our_estimated_prob: float
    edge: float
    reasoning: str

    @property
    def side(self) -> str:
        return self.direction.value if self.direction != SignalDirection.NEUTRAL else None


@dataclass
class Crypto15MMarket:
    """Parsed 15-minute crypto market data"""
    asset: str  # BTC, ETH, SOL
    ticker: str
    event_ticker: str
    title: str
    status: str

    open_time: datetime
    close_time: datetime
    settlement_time: datetime
    reference_price: float

    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    last_price: float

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
        return self.yes_mid


class Crypto15MStrategy:
    """
    Generalized strategy for 15-minute crypto up/down markets.

    Same logic as BTC15MStrategy V4, but parameterized by AssetConfig
    for per-asset volatility thresholds.
    """

    def __init__(self, config: AssetConfig):
        self.config = config
        self.risk = RISK_PARAMS

        self.momentum_lookback_minutes = 15
        self.min_edge_to_trade = 0.05
        self.min_confidence = 6

        self.strong_above_ref = 0.0010
        self.strong_below_ref = -0.0010

        self.late_market_minutes = 5
        self.late_market_skew = 0.65

    def analyze(
        self,
        market: Crypto15MMarket,
        price_history: List[Dict[str, Any]],
        minutes_until_close: int
    ) -> Optional[Crypto15MSignal]:
        if market.status != "active":
            return None
        if len(price_history) < 1:
            return None
        if minutes_until_close < 1:
            return None

        momentum = self._calculate_momentum(price_history)
        volatility = self._calculate_volatility(price_history)
        vol_regime = self._classify_volatility(volatility)

        market_prob = market.implied_up_prob

        our_prob, reasoning = self._estimate_probability(
            momentum=momentum,
            volatility=volatility,
            vol_regime=vol_regime,
            market_prob=market_prob,
            price_history=price_history,
            reference_price=market.reference_price
        )

        edge_for_up = our_prob - market_prob
        edge_for_down = (1 - our_prob) - (1 - market_prob)

        current_price = price_history[-1]["price"] if price_history else market.reference_price
        price_vs_ref = (current_price - market.reference_price) / market.reference_price

        direction = SignalDirection.NEUTRAL
        edge = 0
        entry_price = 0
        is_late_market_trade = False

        high_prob_threshold = 0.0010
        min_edge_high_prob = 0.005
        late_market_min_edge = 0.0

        # TYPE 1: Late-market momentum
        if minutes_until_close <= self.late_market_minutes:
            if market_prob >= self.late_market_skew and price_vs_ref >= 0:
                direction = SignalDirection.UP
                edge = max(edge_for_up, 0.01)
                entry_price = market.yes_ask
                is_late_market_trade = True
                reasoning = f"LATE MOMENTUM: Market {market_prob:.0%} UP, price confirms (+{price_vs_ref*100:.2f}%)"
            elif market_prob <= (1 - self.late_market_skew) and price_vs_ref <= 0:
                direction = SignalDirection.DOWN
                edge = max(edge_for_down, 0.01)
                entry_price = market.no_ask
                is_late_market_trade = True
                reasoning = f"LATE MOMENTUM: Market {1-market_prob:.0%} DOWN, price confirms ({price_vs_ref*100:.2f}%)"

        # TYPE 2: Very high probability (85%+) — late only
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

        # TYPE 3: High-probability trades
        if direction == SignalDirection.NEUTRAL:
            if price_vs_ref >= high_prob_threshold:
                if edge_for_up >= min_edge_high_prob or market_prob >= 0.55:
                    direction = SignalDirection.UP
                    edge = max(edge_for_up, 0.01)
                    entry_price = market.yes_ask
            elif price_vs_ref <= -high_prob_threshold:
                if edge_for_down >= min_edge_high_prob or market_prob <= 0.45:
                    direction = SignalDirection.DOWN
                    edge = max(edge_for_down, 0.01)
                    entry_price = market.no_ask

        # TYPE 4: Standard edge trades
        if direction == SignalDirection.NEUTRAL:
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

        confidence = self._calculate_confidence(
            edge=edge,
            vol_regime=vol_regime,
            momentum=momentum,
            spread=market.spread,
            liquidity=market.liquidity,
            minutes_left=minutes_until_close,
            is_late_market_trade=is_late_market_trade
        )

        return Crypto15MSignal(
            timestamp=datetime.now(),
            asset=self.config.symbol,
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
        if len(price_history) < 2:
            return 0
        recent_prices = [p["price"] for p in price_history[-15:]]
        if len(recent_prices) < 2:
            return 0
        start_price = recent_prices[0]
        end_price = recent_prices[-1]
        pct_change = (end_price - start_price) / start_price
        momentum = pct_change / 0.01
        return max(-1, min(1, momentum))

    def _calculate_volatility(self, price_history: List[Dict]) -> float:
        if len(price_history) < 3:
            return 0
        prices = [p["price"] for p in price_history[-30:]]
        if len(prices) < 3:
            return 0
        returns = [(prices[i] - prices[i-1]) / prices[i-1] for i in range(1, len(prices))]
        mean_return = sum(returns) / len(returns)
        variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
        return variance ** 0.5

    def _classify_volatility(self, volatility: float) -> str:
        """Classify volatility using per-asset thresholds from config"""
        if volatility < self.config.vol_low:
            return "low"
        elif volatility < self.config.vol_high:
            return "normal"
        else:
            return "high"

    def _estimate_probability(
        self,
        momentum: float,
        volatility: float,
        vol_regime: str,
        market_prob: float,
        price_history: List[Dict],
        reference_price: float
    ) -> tuple[float, str]:
        base_prob = 0.50
        reasoning_parts = []

        current_price = price_history[-1]["price"] if price_history else reference_price
        price_vs_ref = (current_price - reference_price) / reference_price

        # Position adjustment
        position_adj = 0
        if price_vs_ref >= 0.008:
            position_adj = 0.45
            reasoning_parts.append(f"Price {price_vs_ref*100:.2f}% ABOVE ref - HIGH PROB YES")
        elif price_vs_ref >= 0.005:
            position_adj = 0.40
            reasoning_parts.append(f"Price {price_vs_ref*100:.2f}% ABOVE ref - very strong YES")
        elif price_vs_ref >= 0.003:
            position_adj = 0.30
            reasoning_parts.append(f"Price {price_vs_ref*100:.2f}% above ref - strong YES")
        elif price_vs_ref >= 0.001:
            position_adj = 0.15
            reasoning_parts.append(f"Price slightly above ref ({price_vs_ref*100:.2f}%)")
        elif price_vs_ref <= -0.008:
            position_adj = -0.45
            reasoning_parts.append(f"Price {abs(price_vs_ref)*100:.2f}% BELOW ref - HIGH PROB NO")
        elif price_vs_ref <= -0.005:
            position_adj = -0.40
            reasoning_parts.append(f"Price {abs(price_vs_ref)*100:.2f}% BELOW ref - very strong NO")
        elif price_vs_ref <= -0.003:
            position_adj = -0.30
            reasoning_parts.append(f"Price {abs(price_vs_ref)*100:.2f}% below ref - strong NO")
        elif price_vs_ref <= -0.001:
            position_adj = -0.15
            reasoning_parts.append(f"Price slightly below ref ({abs(price_vs_ref)*100:.2f}%)")

        # Mean reversion
        mean_reversion_adj = 0
        if abs(momentum) > 0.4:
            if momentum > 0:
                mean_reversion_adj = -0.08
                reasoning_parts.append(f"Strong rally ({momentum:.2f}) - expect pullback")
            else:
                mean_reversion_adj = 0.08
                reasoning_parts.append(f"Sharp drop ({momentum:.2f}) - expect bounce")
        elif abs(momentum) > 0.25:
            if momentum > 0:
                mean_reversion_adj = -0.04
                reasoning_parts.append("Moderate rally - slight fade")
            else:
                mean_reversion_adj = 0.04
                reasoning_parts.append("Moderate dip - slight fade")

        # Volatility
        vol_adj = 0
        if vol_regime == "high":
            current_estimate = base_prob + position_adj + mean_reversion_adj
            vol_adj = (0.50 - current_estimate) * 0.15
            reasoning_parts.append("High vol - slightly reduced confidence")

        our_prob = base_prob + position_adj + mean_reversion_adj + vol_adj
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
        confidence = 6
        if edge >= 0.10:
            confidence += 2
        elif edge >= 0.05:
            confidence += 1

        if is_late_market_trade:
            if minutes_left <= 3:
                confidence += 2
            elif minutes_left <= 5:
                confidence += 1
        else:
            if 5 <= minutes_left <= 10:
                confidence += 1

        if spread > 0.10:
            confidence -= 1
        if liquidity > 50000:
            confidence += 1
        if vol_regime == "low":
            confidence += 1

        return max(1, min(10, confidence))

    def calculate_position_size(
        self,
        signal: Crypto15MSignal,
        available_capital: float
    ) -> int:
        if not signal or signal.direction == SignalDirection.NEUTRAL:
            return 0
        entry_price = signal.entry_price
        if entry_price <= 0 or entry_price >= 1:
            return 0
        confidence_pct = 0.03 + (signal.confidence - 6) * 0.01
        confidence_pct = max(0.02, min(0.10, confidence_pct))
        position_dollars = available_capital * confidence_pct
        position_dollars = min(position_dollars, self.risk.max_position_per_strike)
        num_contracts = int(position_dollars / entry_price)
        return max(1, num_contracts)


def parse_crypto15m_market(market_data: Dict, asset: str) -> Crypto15MMarket:
    """Parse API response into Crypto15MMarket object"""
    reference_price = market_data.get("floor_strike", 0)

    def parse_time(time_str):
        if time_str:
            return datetime.fromisoformat(time_str.replace("Z", "+00:00"))
        return datetime.now(timezone.utc)

    return Crypto15MMarket(
        asset=asset,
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


class Crypto15MClient:
    """Client for fetching 15-minute crypto market data for any asset"""

    def __init__(self, config: AssetConfig):
        import requests
        self.config = config
        self.session = requests.Session()
        self.base_url = "https://api.elections.kalshi.com/trade-api/v2"

    def get_active_market(self) -> Optional[Crypto15MMarket]:
        """Get the currently active 15-minute market for this asset"""
        try:
            response = self.session.get(
                f"{self.base_url}/events",
                params={
                    "series_ticker": self.config.series_ticker,
                    "status": "open",
                    "limit": 5
                }
            )
            response.raise_for_status()
            events = response.json().get("events", [])

            if not events:
                return None

            event_ticker = events[0]["event_ticker"]
            response = self.session.get(
                f"{self.base_url}/markets",
                params={"event_ticker": event_ticker, "limit": 5}
            )
            response.raise_for_status()
            markets = response.json().get("markets", [])

            if not markets:
                return None

            for m in markets:
                if m.get("status") == "active" and m.get("floor_strike", 0) > 0:
                    return parse_crypto15m_market(m, self.config.symbol)

            for m in markets:
                if m.get("floor_strike", 0) > 0:
                    return parse_crypto15m_market(m, self.config.symbol)

            return None

        except Exception as e:
            print(f"Error fetching {self.config.symbol} 15M market: {e}")
            return None

    def get_events(self, status: str = "open", limit: int = 5) -> List[Dict]:
        """Get events for this series with given status"""
        try:
            params = {"series_ticker": self.config.series_ticker, "limit": limit}
            if status:
                params["status"] = status
            response = self.session.get(f"{self.base_url}/events", params=params)
            response.raise_for_status()
            return response.json().get("events", [])
        except Exception as e:
            print(f"Error fetching {self.config.symbol} events: {e}")
            return []

    def get_markets_for_event(self, event_ticker: str) -> List[Crypto15MMarket]:
        """Get all markets for a given event"""
        try:
            response = self.session.get(
                f"{self.base_url}/markets",
                params={"event_ticker": event_ticker, "limit": 10}
            )
            response.raise_for_status()
            markets = response.json().get("markets", [])
            return [parse_crypto15m_market(m, self.config.symbol) for m in markets]
        except Exception as e:
            print(f"Error fetching markets for {event_ticker}: {e}")
            return []

    def get_market_raw(self, event_ticker: str) -> List[Dict]:
        """Get raw market data dicts for an event (for data collection)"""
        try:
            response = self.session.get(
                f"{self.base_url}/markets",
                params={"event_ticker": event_ticker, "limit": 10}
            )
            response.raise_for_status()
            return response.json().get("markets", [])
        except Exception as e:
            print(f"Error fetching raw markets for {event_ticker}: {e}")
            return []


def main():
    """Test all asset clients"""
    print("=" * 60)
    print("CRYPTO 15M MULTI-ASSET TEST")
    print("=" * 60)

    for symbol, config in ALL_CONFIGS.items():
        print(f"\n--- {symbol} ({config.series_ticker}) ---")
        client = Crypto15MClient(config)
        market = client.get_active_market()

        if market:
            print(f"  Ticker: {market.ticker}")
            print(f"  Reference: ${market.reference_price:,.2f}")
            print(f"  YES: bid=${market.yes_bid:.2f} ask=${market.yes_ask:.2f}")
            print(f"  Spread: ${market.spread:.2f}")
            print(f"  Volume: {market.volume}")
        else:
            print("  No active market (between 15-min windows)")
            # Check if events exist at all
            events = client.get_events(status="", limit=2)
            if events:
                print(f"  Recent events: {[e['event_ticker'] for e in events]}")
            else:
                print("  WARNING: No events found at all")


if __name__ == "__main__":
    main()
