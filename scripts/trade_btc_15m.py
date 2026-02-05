#!/usr/bin/env python3
"""
Live Trader for Bitcoin 15-Minute Markets (KXBTC15M)

Simple binary bet: Will BTC be up or down after 15 minutes?

Usage:
    python scripts/trade_btc_15m.py              # Paper trading
    python scripts/trade_btc_15m.py --live       # Live trading
    python scripts/trade_btc_15m.py --capital 500  # Set capital
"""
import argparse
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.btc_15m import (
    BTC15MStrategy, BTC15MClient, BTC15MMarket, BTC15MSignal, SignalDirection
)
from src.data.price_feed import PriceFeed
from src.execution.risk_manager import RiskManager


class BTC15MTrader:
    """
    Live trader for Bitcoin 15-minute Up/Down markets
    """

    def __init__(
        self,
        paper_trading: bool = True,
        initial_capital: float = 1000
    ):
        self.paper_trading = paper_trading
        self.capital = initial_capital
        self.initial_capital = initial_capital

        # Initialize components
        self.market_client = BTC15MClient()
        self.price_feed = PriceFeed()  # Real-time BTC prices
        self.strategy = BTC15MStrategy()
        self.risk = RiskManager()
        self.risk.initialize(initial_capital)

        # Track positions and trades
        self.current_position = None  # {ticker, side, contracts, entry_price}
        self.trades: List[Dict] = []
        self.price_history: List[Dict] = []

        # V7 BALANCED SCALPING PARAMETERS
        self.stop_loss_pct = 0.08         # Tighter stop: 8% below entry (was 12%)
        self.take_profit_pct = 0.10       # Fixed take profit: 10% above entry
        self.late_entry_minutes = 5       # High prob trades only in last 5 min
        self.min_price_distance = 0.0015  # Don't trade if price within 0.15% of reference

        # Trailing stop parameters (backup if take profit not hit)
        self.trailing_stop_activation = 0.05  # Activate trailing stop at 5% profit
        self.trailing_stop_distance = 0.03    # Trail 3% behind peak
        self.peak_price_pct = 0.0             # Track peak profit % from entry

        # Position sizing by time remaining
        self.early_size_multiplier = 0.50     # 50% size when >5 min left (higher risk)
        self.late_size_multiplier = 1.00      # 100% size when <=5 min left (lower risk)

        # Cool-down after stop loss
        self.cooldown_seconds = 30            # Wait 30s after stop loss before re-entry
        self.last_stop_loss_time = None       # Track when last stop loss occurred

        # Session stats
        self.session_start = datetime.now()

        # Volume tracking (V8)
        self.volume_surge = None

        # Probability stability tracking (V8)
        self.prob_history: List[Dict] = []  # [{timestamp, prob, ticker}, ...]
        self.max_prob_history = 30  # Keep last 30 observations
        self.prob_stability_threshold = 0.15  # Max 15% swing allowed

        # Prior market momentum tracking (V8)
        self.prior_market: Optional[Dict] = None  # {ticker, settled_up, margin, timestamp}
        self.last_observed_ticker: Optional[str] = None  # Track market transitions
        self.last_observed_reference: Optional[float] = None
        self.last_observed_price: Optional[float] = None

        # Per-market loss limit (V8.1)
        self.market_stop_losses: Dict[str, int] = {}  # {ticker: count}
        self.max_stops_per_market = 2  # Skip market after this many stop losses

        # Minimum profit potential (V8.1)
        self.min_profit_ratio = 1.0  # Max profit must be >= stop loss risk

        # Higher timeframe momentum (V8.1)
        self.htf_momentum: Optional[Dict] = None
        self.htf_last_update: Optional[datetime] = None
        self.htf_update_interval = 120  # Update every 2 minutes

    def run(self, check_interval: int = 10):
        """Main trading loop"""
        self._print_header()

        try:
            while True:
                self._trading_cycle()
                time.sleep(check_interval)

        except KeyboardInterrupt:
            print("\n\nShutting down...")
            self._print_summary()

    def _print_header(self):
        """Print startup header"""
        print("\n" + "=" * 60)
        print("BTC 15-MINUTE TRADER - V8.1 OVERNIGHT")
        print("=" * 60)
        print(f"Mode: {'PAPER TRADING' if self.paper_trading else '*** LIVE ***'}")
        print(f"Capital: ${self.capital:,.2f}")
        print(f"Started: {self.session_start.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"\nV7 CORE RULES:")
        print(f"  Stop Loss: {self.stop_loss_pct:.0%} | Take Profit: {self.take_profit_pct:.0%}")
        print(f"  Trailing Stop: {self.trailing_stop_activation:.0%} activate, {self.trailing_stop_distance:.0%} trail")
        print(f"  Position Sizing: {self.early_size_multiplier:.0%} early / {self.late_size_multiplier:.0%} late")
        print(f"\nV8 FILTERS:")
        print(f"  Choppiness Filter: Skip oscillating markets")
        print(f"  Volume Surge: +25% size on surge, -50% on low")
        print(f"  Prob Stability: Skip if swing >{self.prob_stability_threshold:.0%} or 4+ reversals")
        print(f"  Prior Momentum: +25% aligned, -25% counter-trend")
        print(f"\nV8.1 PROTECTIONS:")
        print(f"  Per-Market Loss Limit: Max {self.max_stops_per_market} stop losses per market")
        print(f"  Min Profit Potential: Max profit must be >= stop loss ({self.stop_loss_pct:.0%})")
        print(f"  HTF Momentum: Boost aligned trades, reduce opposed trades")
        print("=" * 60)
        print("\nPress Ctrl+C to stop\n")

    def _trading_cycle(self):
        """Execute one trading cycle"""
        now = datetime.now()
        print(f"\n[{now.strftime('%H:%M:%S')}] Checking market...")

        # Check for settlement of open position first (before market check)
        # because closed markets disappear from the API
        if self.current_position:
            now_utc = datetime.now(timezone.utc)
            if now_utc >= self.current_position["close_time"]:
                self._settle_position_standalone()
                return

        # Check risk limits
        should_stop, reason = self.risk.should_stop_trading()
        if should_stop:
            print(f"  STOPPED: {reason}")
            return

        # Get active market
        market = self.market_client.get_active_market()

        if not market:
            print("  No active market")
            return

        if market.reference_price <= 0:
            print("  Market not yet initialized (no reference price)")
            return

        print(f"  Market: {market.ticker}")
        print(f"  Reference: ${market.reference_price:,.2f}")
        print(f"  YES: {market.yes_bid:.0%} / {market.yes_ask:.0%} (implied: {market.implied_up_prob:.0%} UP)")

        # V8: Track probability history for stability analysis
        self._update_prob_history(market)

        # V8: Check for market transition and record prior market outcome
        self._check_market_transition(market)

        # Calculate time remaining
        now_utc = datetime.now(timezone.utc)
        minutes_left = int((market.close_time - now_utc).total_seconds() / 60)
        print(f"  Time left: {minutes_left} minutes")

        # V5 SCALPING: Check stop loss / take profit on current position
        if self.current_position:
            # Check if we should exit (stop loss or take profit)
            closed = self._check_profit_taking(market, minutes_left)
            if closed:
                # Position closed - allow re-entry this cycle if conditions met
                pass
            else:
                # Check for settlement
                self._check_settlement(market, now_utc)
                if self.current_position:
                    return  # Still holding - wait for next cycle

        # Update price history
        self._update_price_history()

        # Get current BTC price
        current_price = self._get_current_price()
        if current_price:
            price_vs_ref = (current_price - market.reference_price) / market.reference_price
            print(f"  Current BTC: ${current_price:,.2f} ({price_vs_ref:+.2%} vs ref)")
        else:
            print("  Current BTC: N/A (using market data)")
            price_vs_ref = 0

        # V8.1: Update higher timeframe momentum periodically
        self._update_htf_momentum()
        if self.htf_momentum and self.htf_momentum["bias"] != "NEUTRAL":
            print(f"  {self.htf_momentum['details']}")

        # V6: Time restrictions
        if minutes_left < 1:
            print("  Too close to settlement - waiting")
            return

        if minutes_left > 13:
            print("  Too early in window - waiting")
            return

        # V6: Check cool-down after stop loss
        if self.last_stop_loss_time:
            seconds_since_stop = (datetime.now() - self.last_stop_loss_time).total_seconds()
            if seconds_since_stop < self.cooldown_seconds:
                remaining = int(self.cooldown_seconds - seconds_since_stop)
                print(f"  Cool-down: {remaining}s remaining after stop loss")
                return

        # V8.1: Per-market loss limit - skip market after too many stop losses
        market_stops = self.market_stop_losses.get(market.ticker, 0)
        if market_stops >= self.max_stops_per_market:
            print(f"  Market blocked: {market_stops} stop losses already - skipping rest of market")
            return

        # V8 PROBABILITY STABILITY FILTER: Detect uncertain/flip-flopping markets
        prob_stability = self._calculate_prob_stability()
        if prob_stability["is_unstable"]:
            print(f"  Prob {prob_stability['details']} - skipping")
            return
        elif len(self.prob_history) >= 5:
            print(f"  Prob: {prob_stability['details']}")

        # V6: Don't trade if price is too close to reference (choppy market)
        if abs(price_vs_ref) < self.min_price_distance:
            print(f"  Price too close to reference ({price_vs_ref:+.2%}) - need {self.min_price_distance:.2%}+")
            return

        # V8 CHOPPINESS FILTER: Detect oscillating markets that cause stop loss cascades
        if len(self.price_history) >= 10:
            choppiness = self.strategy.calculate_choppiness(
                self.price_history,
                market.reference_price,
                lookback_count=30
            )
            if choppiness["is_choppy"]:
                print(f"  {choppiness['details']} - skipping")
                return
            elif choppiness["details"].startswith("Warning"):
                print(f"  {choppiness['details']}")

        # V8 VOLUME SURGE DETECTION: Check for unusual volume
        self.volume_surge = self.price_feed.calculate_volume_surge(lookback_minutes=30)
        if self.volume_surge["details"]:
            print(f"  Volume: {self.volume_surge['details']}")

        # Run strategy to get signal
        signal = self.strategy.analyze(
            market=market,
            price_history=self.price_history,
            minutes_until_close=minutes_left
        )

        if not signal:
            print("  No signal")
            return

        # V6: High-prob trades (entry > $0.85) only in last 5 minutes
        if signal.entry_price > 0.85 and minutes_left > self.late_entry_minutes:
            max_gain_pct = (1.0 - signal.entry_price) / signal.entry_price
            print(f"  High-prob trade (max {max_gain_pct:.0%} gain) - waiting for final {self.late_entry_minutes} min")
            return

        # V8.1: Check minimum profit potential vs stop loss risk
        max_profit_pct = (1.0 - signal.entry_price) / signal.entry_price
        if max_profit_pct < self.stop_loss_pct * self.min_profit_ratio:
            print(f"  Bad risk/reward: max profit {max_profit_pct:.0%} < stop loss {self.stop_loss_pct:.0%} - skipping")
            return

        self._execute_signal(signal, market, minutes_left)

    def _update_price_history(self):
        """Update price history from real-time feed"""
        try:
            price = self.price_feed.get_btc_price()
            if price:
                self.price_history.append({
                    "timestamp": datetime.now(),
                    "price": price
                })
                # Keep last 60 data points
                self.price_history = self.price_history[-60:]
        except Exception as e:
            pass  # Silent fail - will use market data

    def _get_current_price(self) -> Optional[float]:
        """Get current BTC price from real-time feed"""
        try:
            return self.price_feed.get_btc_price()
        except:
            if self.price_history:
                return self.price_history[-1]["price"]
            return None

    def _update_htf_momentum(self):
        """
        Update higher timeframe momentum periodically.

        Only fetches new data every htf_update_interval seconds to avoid
        excessive API calls.
        """
        now = datetime.now()

        # Check if we need to update
        if self.htf_last_update:
            elapsed = (now - self.htf_last_update).total_seconds()
            if elapsed < self.htf_update_interval:
                return  # Too soon, use cached value

        # Update HTF momentum
        try:
            self.htf_momentum = self.price_feed.calculate_htf_momentum()
            self.htf_last_update = now
        except Exception as e:
            # Silent fail - keep using previous value
            pass

    def _update_prob_history(self, market: BTC15MMarket):
        """Track market probability history for stability analysis"""
        # Clear history if we're on a new market
        if self.prob_history and self.prob_history[-1]["ticker"] != market.ticker:
            self.prob_history = []

        self.prob_history.append({
            "timestamp": datetime.now(),
            "prob": market.implied_up_prob,
            "ticker": market.ticker
        })

        # Trim to max size
        if len(self.prob_history) > self.max_prob_history:
            self.prob_history = self.prob_history[-self.max_prob_history:]

    def _calculate_prob_stability(self) -> Dict:
        """
        Calculate probability stability metrics.

        Detects when Kalshi market is uncertain/flip-flopping.
        Example of unstable market: 70% -> 45% -> 65% -> 50%

        Returns:
            Dict with:
            - is_unstable: bool - True if probability is swinging wildly
            - max_swing: float - Largest probability swing observed
            - direction_changes: int - How many times prob changed direction
            - details: str - Human-readable explanation
        """
        result = {
            "is_unstable": False,
            "max_swing": 0.0,
            "direction_changes": 0,
            "current_trend": "neutral",
            "details": ""
        }

        if len(self.prob_history) < 5:
            result["details"] = "Building prob history..."
            return result

        probs = [p["prob"] for p in self.prob_history]

        # Calculate max swing (difference between highest and lowest)
        result["max_swing"] = max(probs) - min(probs)

        # Count direction changes
        direction_changes = 0
        for i in range(2, len(probs)):
            prev_dir = probs[i-1] - probs[i-2]
            curr_dir = probs[i] - probs[i-1]
            if (prev_dir > 0.01 and curr_dir < -0.01) or \
               (prev_dir < -0.01 and curr_dir > 0.01):
                direction_changes += 1
        result["direction_changes"] = direction_changes

        # Determine current trend (last 5 observations)
        recent = probs[-5:]
        recent_change = recent[-1] - recent[0]
        if recent_change > 0.05:
            result["current_trend"] = "rising"
        elif recent_change < -0.05:
            result["current_trend"] = "falling"
        else:
            result["current_trend"] = "flat"

        # Determine if unstable
        # Unstable if: large swing (>15%) OR many direction changes (>3)
        unstable_reasons = []

        if result["max_swing"] > self.prob_stability_threshold:
            unstable_reasons.append(f"swing {result['max_swing']:.0%}")

        if direction_changes >= 4:
            unstable_reasons.append(f"{direction_changes} reversals")

        if unstable_reasons:
            result["is_unstable"] = True
            result["details"] = f"UNSTABLE: {', '.join(unstable_reasons)}"
        else:
            result["details"] = f"Stable (swing {result['max_swing']:.0%}, {direction_changes} rev, {result['current_trend']})"

        return result

    def _check_market_transition(self, market: BTC15MMarket):
        """
        Detect when we transition to a new market and record prior market outcome.

        This is called every cycle to track market transitions even when we
        don't have a position, so we know how the prior market settled.
        """
        current_ticker = market.ticker

        # First observation - just record it
        if self.last_observed_ticker is None:
            self.last_observed_ticker = current_ticker
            self.last_observed_reference = market.reference_price
            self.last_observed_price = self._get_current_price()
            return

        # Same market - update last observed price
        if current_ticker == self.last_observed_ticker:
            self.last_observed_price = self._get_current_price() or self.last_observed_price
            return

        # NEW MARKET DETECTED - record how the prior market settled
        if self.last_observed_price and self.last_observed_reference:
            settled_up = self.last_observed_price >= self.last_observed_reference
            margin = (self.last_observed_price - self.last_observed_reference) / self.last_observed_reference

            self.prior_market = {
                "ticker": self.last_observed_ticker,
                "settled_up": settled_up,
                "margin": margin,
                "timestamp": datetime.now()
            }

            direction = "UP" if settled_up else "DOWN"
            print(f"\n  [Prior market settled {direction} by {abs(margin)*100:.2f}%]")

        # Update tracking for new market
        self.last_observed_ticker = current_ticker
        self.last_observed_reference = market.reference_price
        self.last_observed_price = self._get_current_price()

    def _calculate_momentum_alignment(self, signal_direction: str) -> Dict:
        """
        Calculate how well the current signal aligns with prior market momentum.

        Args:
            signal_direction: "yes" (UP) or "no" (DOWN)

        Returns:
            Dict with:
            - has_prior: bool - Whether we have prior market data
            - is_aligned: bool - Signal matches prior momentum
            - is_counter: bool - Signal opposes prior momentum
            - strength: str - "strong", "moderate", or "weak"
            - multiplier: float - Position size multiplier (0.5 to 1.5)
            - details: str - Human-readable explanation
        """
        result = {
            "has_prior": False,
            "is_aligned": False,
            "is_counter": False,
            "strength": "unknown",
            "multiplier": 1.0,
            "details": ""
        }

        if not self.prior_market:
            result["details"] = "No prior market data"
            return result

        result["has_prior"] = True
        prior_up = self.prior_market["settled_up"]
        prior_margin = abs(self.prior_market["margin"])

        # Determine if current signal aligns with prior momentum
        signal_is_up = (signal_direction == "yes")
        result["is_aligned"] = (signal_is_up == prior_up)
        result["is_counter"] = not result["is_aligned"]

        # Classify prior momentum strength
        if prior_margin >= 0.005:  # 0.5%+ move
            result["strength"] = "strong"
        elif prior_margin >= 0.002:  # 0.2-0.5% move
            result["strength"] = "moderate"
        else:
            result["strength"] = "weak"

        # Calculate position size multiplier
        if result["is_aligned"]:
            if result["strength"] == "strong":
                result["multiplier"] = 1.25  # +25% for strong momentum continuation
                result["details"] = f"MOMENTUM CONTINUATION: Prior settled {'UP' if prior_up else 'DOWN'} +{prior_margin*100:.2f}%"
            elif result["strength"] == "moderate":
                result["multiplier"] = 1.10  # +10% for moderate continuation
                result["details"] = f"Momentum aligned: Prior {'UP' if prior_up else 'DOWN'} +{prior_margin*100:.2f}%"
            else:
                result["multiplier"] = 1.0  # No boost for weak momentum
                result["details"] = f"Weak momentum (prior {prior_margin*100:.2f}%)"
        else:  # Counter-trend
            if result["strength"] == "strong":
                result["multiplier"] = 0.75  # -25% for counter-trend against strong momentum
                result["details"] = f"COUNTER-TREND: Prior {'UP' if prior_up else 'DOWN'} +{prior_margin*100:.2f}% - caution"
            elif result["strength"] == "moderate":
                result["multiplier"] = 0.90  # -10% for counter-trend against moderate
                result["details"] = f"Counter-trend: Prior {'UP' if prior_up else 'DOWN'} +{prior_margin*100:.2f}%"
            else:
                result["multiplier"] = 1.0  # No penalty for counter-trend against weak
                result["details"] = f"Prior momentum weak ({prior_margin*100:.2f}%)"

        return result

    def _execute_signal(self, signal: BTC15MSignal, market: BTC15MMarket, minutes_left: int):
        """Execute a trading signal with position sizing based on time remaining"""
        print(f"\n  *** SIGNAL: {signal.direction.name} ***")
        print(f"  Edge: {signal.edge:.1%}")
        print(f"  Confidence: {signal.confidence}/10")
        print(f"  Entry: ${signal.entry_price:.2f}")
        print(f"  Reasoning: {signal.reasoning}")

        # Calculate base position size
        base_position_size = self.strategy.calculate_position_size(signal, self.capital)

        # V7: Scale position size based on time remaining
        # More time = more risk = smaller position
        if minutes_left > self.late_entry_minutes:
            size_multiplier = self.early_size_multiplier
        else:
            size_multiplier = self.late_size_multiplier

        # V8: Adjust for volume surge
        # High volume + directional move = stronger conviction
        # Low volume = less conviction, smaller size
        volume_multiplier = 1.0
        if self.volume_surge:
            if self.volume_surge["is_surge"]:
                volume_multiplier = 1.25  # 25% boost on volume surge
                print(f"  Volume surge boost: +25% size")
            elif self.volume_surge["is_low"]:
                volume_multiplier = 0.50  # 50% reduction on low volume
                print(f"  Low volume caution: -50% size")

        # V8: Adjust for prior market momentum alignment
        momentum_multiplier = 1.0
        momentum = self._calculate_momentum_alignment(signal.side)
        if momentum["has_prior"]:
            momentum_multiplier = momentum["multiplier"]
            if momentum_multiplier != 1.0:
                print(f"  {momentum['details']}")

        # V8.1: Adjust for higher timeframe momentum
        htf_multiplier = 1.0
        if self.htf_momentum and self.htf_momentum["bias"] != "NEUTRAL":
            signal_is_up = (signal.side == "yes")
            htf_is_up = (self.htf_momentum["bias"] == "UP")

            if signal_is_up == htf_is_up:
                # Trade aligns with HTF trend - boost
                htf_multiplier = self.htf_momentum["multiplier"]
                print(f"  HTF ALIGNED ({self.htf_momentum['bias']}): +{(htf_multiplier-1)*100:.0f}% size")
            else:
                # Trade opposes HTF trend - reduce
                htf_multiplier = 2.0 - self.htf_momentum["multiplier"]  # Inverse: 1.20 -> 0.80
                print(f"  HTF OPPOSED ({self.htf_momentum['bias']}): -{(1-htf_multiplier)*100:.0f}% size")

        position_size = int(base_position_size * size_multiplier * volume_multiplier * momentum_multiplier * htf_multiplier)
        if position_size != base_position_size:
            print(f"  Position scaled: {base_position_size} -> {position_size}")

        if position_size <= 0:
            print("  Position size is 0 - skipping")
            return

        # Check with risk manager
        can_trade, reason = self.risk.can_trade(expected_edge=signal.edge)
        if not can_trade:
            print(f"  Risk check failed: {reason}")
            return

        # Execute trade
        cost = position_size * signal.entry_price

        if self.paper_trading:
            # Simulate fill
            self.current_position = {
                "ticker": signal.market_ticker,
                "side": signal.side,
                "contracts": position_size,
                "entry_price": signal.entry_price,
                "entry_time": datetime.now(),
                "reference_price": market.reference_price,
                "close_time": market.close_time
            }
            self.capital -= cost
            self.peak_price_pct = 0.0  # Reset trailing stop tracking for new position

            print(f"\n  [PAPER] FILLED: {position_size} {signal.side.upper()} @ ${signal.entry_price:.2f}")
            print(f"  Cost: ${cost:.2f}")
            print(f"  Capital remaining: ${self.capital:.2f}")
        else:
            # TODO: Real Kalshi order execution
            print("  [LIVE trading not yet implemented]")

    def _check_profit_taking(self, market: BTC15MMarket, minutes_left: int) -> bool:
        """
        V7 BALANCED: Tighter stops, fixed take profit, trailing stop backup.

        - Stop loss: 8% below entry (tighter to cut losses faster)
        - Take profit: 10% above entry (fixed target)
        - Trailing stop: Activates at 5% profit, trails 3% behind peak (if TP not hit)
        - Near settlement: Lock in any profit

        Returns True if position was closed, False otherwise.
        """
        if not self.current_position:
            return False

        pos = self.current_position

        # Calculate what we could sell for right now
        if pos["side"] == "yes":
            current_sell_price = market.yes_bid
        else:
            current_sell_price = market.no_bid

        if current_sell_price <= 0:
            return False

        # Calculate P&L as percentage of entry
        entry_price = pos["entry_price"]
        pnl_per_contract = current_sell_price - entry_price
        total_unrealized_pnl = pnl_per_contract * pos["contracts"]
        profit_pct_of_entry = pnl_per_contract / entry_price if entry_price > 0 else 0

        # For display
        max_profit_per_contract = 1.0 - entry_price
        profit_pct_of_max = pnl_per_contract / max_profit_per_contract if max_profit_per_contract > 0 else 0

        # Update peak tracking for trailing stop
        if profit_pct_of_entry > self.peak_price_pct:
            self.peak_price_pct = profit_pct_of_entry

        # Display with trailing stop info
        print(f"  Position: {pos['contracts']} {pos['side'].upper()} @ ${entry_price:.2f}")
        print(f"  Can sell at: ${current_sell_price:.2f} ({profit_pct_of_entry:+.1%})")
        if self.peak_price_pct >= self.trailing_stop_activation:
            trail_exit = self.peak_price_pct - self.trailing_stop_distance
            print(f"  Trailing stop active: Peak {self.peak_price_pct:.1%}, exit if < {trail_exit:.1%}")
        print(f"  Unrealized P&L: ${total_unrealized_pnl:+.2f} ({profit_pct_of_max:.0%} of max)")

        should_exit = False
        exit_reason = ""
        is_stop_loss = False

        # RULE 1: STOP LOSS - Tighter 8% stop to cut losses faster
        if profit_pct_of_entry <= -self.stop_loss_pct:
            should_exit = True
            is_stop_loss = True
            exit_reason = f"STOP LOSS: Down {profit_pct_of_entry:.1%} from entry"

        # RULE 2: TAKE PROFIT - Fixed 10% target
        elif profit_pct_of_entry >= self.take_profit_pct:
            should_exit = True
            exit_reason = f"TAKE PROFIT: Up {profit_pct_of_entry:.1%} from entry"

        # RULE 3: TRAILING STOP - If we hit 5%+ profit, trail 3% behind peak (backup if TP not hit)
        elif self.peak_price_pct >= self.trailing_stop_activation:
            trailing_exit_level = self.peak_price_pct - self.trailing_stop_distance
            if profit_pct_of_entry <= trailing_exit_level:
                should_exit = True
                exit_reason = f"TRAILING STOP: Peak was {self.peak_price_pct:.1%}, now {profit_pct_of_entry:.1%}"

        # RULE 4: Near settlement - take any profit
        elif minutes_left <= 1 and total_unrealized_pnl > 0:
            should_exit = True
            exit_reason = f"SETTLEMENT NEAR: Locking in ${total_unrealized_pnl:.2f} profit"

        if should_exit:
            print(f"\n  *** EXIT: {exit_reason} ***")
            self._close_position_early(market, current_sell_price, exit_reason)

            # Track stop loss time for cool-down and per-market limit
            if is_stop_loss:
                self.last_stop_loss_time = datetime.now()
                # V8.1: Track stop losses per market
                ticker = market.ticker
                self.market_stop_losses[ticker] = self.market_stop_losses.get(ticker, 0) + 1
                print(f"  [Market stop loss count: {self.market_stop_losses[ticker]}/{self.max_stops_per_market}]")

            return True

        return False

    def _check_position_flip(self, market: BTC15MMarket, minutes_left: int) -> bool:
        """
        Check if we should flip our position based on new signal.

        If we're holding YES but strategy now says DOWN strongly, or
        if we're holding NO but strategy now says UP strongly,
        close current and allow new position to be taken.

        Returns True if position was closed for flip, False otherwise.
        """
        if not self.current_position:
            return False

        pos = self.current_position

        # Generate new signal
        signal = self.strategy.analyze(
            market=market,
            price_history=self.price_history,
            minutes_until_close=minutes_left
        )

        if not signal:
            return False

        # Check if signal is opposite to our current position
        current_side = pos["side"]
        new_side = signal.side

        if current_side == new_side:
            return False  # Same direction, no flip needed

        # We have an opposite signal - should we flip?
        # Only flip if new signal has reasonable confidence
        if signal.confidence < 7:
            return False  # Not confident enough to flip

        # Calculate current position's unrealized P&L
        if current_side == "yes":
            current_sell_price = market.yes_bid
        else:
            current_sell_price = market.no_bid

        unrealized_pnl = (current_sell_price - pos["entry_price"]) * pos["contracts"]

        # Decide whether to flip
        # Flip if: (a) we're at a loss AND (b) new signal looks better
        # OR: new signal is very confident (8+)
        should_flip = False
        flip_reason = ""

        if signal.confidence >= 8:
            should_flip = True
            flip_reason = f"FLIP: Strong {signal.direction.name} signal (conf {signal.confidence}/10)"
        elif unrealized_pnl < 0 and signal.confidence >= 7:
            should_flip = True
            flip_reason = f"FLIP: At loss ${unrealized_pnl:.2f}, better {signal.direction.name} opportunity"

        if should_flip:
            print(f"\n  *** POSITION FLIP DETECTED ***")
            print(f"  Current: {pos['contracts']} {current_side.upper()} @ ${pos['entry_price']:.2f}")
            print(f"  New signal: {signal.direction.name} (conf {signal.confidence}/10)")
            print(f"  Unrealized P&L: ${unrealized_pnl:+.2f}")

            self._close_position_early(market, current_sell_price, flip_reason)
            return True

        return False

    def _close_position_early(self, market: BTC15MMarket, sell_price: float, reason: str):
        """Close position before settlement by selling contracts"""
        if not self.current_position:
            return

        pos = self.current_position

        # Calculate actual P&L
        pnl_per_contract = sell_price - pos["entry_price"]
        gross_pnl = pnl_per_contract * pos["contracts"]

        # Approximate fee (0.7% of proceeds if positive)
        fee = max(0, gross_pnl * 0.007)
        net_pnl = gross_pnl - fee

        # Return capital
        # We get: entry cost + net P&L
        entry_cost = pos["contracts"] * pos["entry_price"]
        self.capital += entry_cost + net_pnl

        print(f"  [PAPER] SOLD: {pos['contracts']} {pos['side'].upper()} @ ${sell_price:.2f}")
        print(f"  Entry was: ${pos['entry_price']:.2f}")
        print(f"  Gross P&L: ${gross_pnl:+.2f}")
        print(f"  Fee: ${fee:.2f}")
        print(f"  Net P&L: ${net_pnl:+.2f}")
        print(f"  Capital: ${self.capital:.2f}")

        # Record trade
        result = "WIN" if net_pnl > 0 else "LOSS"
        self.trades.append({
            "ticker": pos["ticker"],
            "side": pos["side"],
            "contracts": pos["contracts"],
            "entry_price": pos["entry_price"],
            "exit_price": sell_price,
            "exit_reason": reason,
            "result": result,
            "pnl": net_pnl,
            "entry_time": pos["entry_time"],
            "settlement_time": datetime.now()
        })

        # Update risk manager
        self.risk.close_position(pos["ticker"], net_pnl)

        # Clear position and reset peak tracking
        self.current_position = None
        self.peak_price_pct = 0.0

    def _check_settlement(self, market: BTC15MMarket, now_utc: datetime):
        """Check if current position should be settled"""
        if not self.current_position:
            return

        pos = self.current_position

        # Check if market has closed
        if now_utc >= pos["close_time"]:
            print(f"\n  *** SETTLEMENT ***")

            # Get settlement price (in paper trading, use current market result)
            current_price = self._get_current_price()

            if current_price:
                # Determine outcome
                went_up = current_price >= pos["reference_price"]

                if pos["side"] == "yes":
                    won = went_up
                else:
                    won = not went_up

                # Calculate P&L
                if won:
                    gross = pos["contracts"] * 1.0  # $1 per contract
                    fee = gross * 0.007  # 0.7% fee
                    pnl = gross - fee - (pos["contracts"] * pos["entry_price"])
                else:
                    pnl = -(pos["contracts"] * pos["entry_price"])

                self.capital += (pos["contracts"] * pos["entry_price"]) + pnl  # Return collateral + P&L

                result = "WIN" if won else "LOSS"
                print(f"  Result: {result}")
                print(f"  Settlement price: ${current_price:,.2f}")
                print(f"  Reference was: ${pos['reference_price']:,.2f}")
                print(f"  P&L: ${pnl:+.2f}")
                print(f"  Capital: ${self.capital:.2f}")

                # Record trade
                self.trades.append({
                    "ticker": pos["ticker"],
                    "side": pos["side"],
                    "contracts": pos["contracts"],
                    "entry_price": pos["entry_price"],
                    "result": result,
                    "pnl": pnl,
                    "entry_time": pos["entry_time"],
                    "settlement_time": datetime.now()
                })

                # Update risk manager
                self.risk.close_position(pos["ticker"], pnl)

            else:
                print("  Could not determine settlement - position closed")

            # Clear position
            self.current_position = None

    def _settle_position_standalone(self):
        """Settle position when market is no longer available via API"""
        if not self.current_position:
            return

        pos = self.current_position
        print(f"\n  *** SETTLEMENT (market closed) ***")

        # Get settlement price from price feed
        current_price = self._get_current_price()

        if current_price:
            # Determine outcome
            went_up = current_price >= pos["reference_price"]

            if pos["side"] == "yes":
                won = went_up
            else:
                won = not went_up

            # Calculate P&L
            if won:
                gross = pos["contracts"] * 1.0  # $1 per contract
                fee = gross * 0.007  # 0.7% fee
                pnl = gross - fee - (pos["contracts"] * pos["entry_price"])
            else:
                pnl = -(pos["contracts"] * pos["entry_price"])

            self.capital += (pos["contracts"] * pos["entry_price"]) + pnl

            result = "WIN" if won else "LOSS"
            print(f"  Result: {result}")
            print(f"  Settlement price: ${current_price:,.2f}")
            print(f"  Reference was: ${pos['reference_price']:,.2f}")
            print(f"  P&L: ${pnl:+.2f}")
            print(f"  Capital: ${self.capital:.2f}")

            # Record trade
            self.trades.append({
                "ticker": pos["ticker"],
                "side": pos["side"],
                "contracts": pos["contracts"],
                "entry_price": pos["entry_price"],
                "result": result,
                "pnl": pnl,
                "entry_time": pos["entry_time"],
                "settlement_time": datetime.now()
            })

            # Update risk manager
            self.risk.close_position(pos["ticker"], pnl)

        else:
            print("  Could not determine settlement - position closed")

        # Clear position
        self.current_position = None

    def _print_summary(self):
        """Print session summary"""
        print("\n" + "=" * 60)
        print("SESSION SUMMARY")
        print("=" * 60)

        duration = datetime.now() - self.session_start
        print(f"Duration: {duration}")
        print(f"Initial Capital: ${self.initial_capital:,.2f}")
        print(f"Final Capital: ${self.capital:,.2f}")

        total_pnl = self.capital - self.initial_capital
        pnl_pct = (total_pnl / self.initial_capital) * 100
        print(f"Total P&L: ${total_pnl:+,.2f} ({pnl_pct:+.1f}%)")

        if self.trades:
            wins = [t for t in self.trades if t["result"] == "WIN"]
            losses = [t for t in self.trades if t["result"] == "LOSS"]

            print(f"\nTrades: {len(self.trades)}")
            print(f"Wins: {len(wins)} ({len(wins)/len(self.trades)*100:.0f}%)")
            print(f"Losses: {len(losses)}")

            if wins:
                avg_win = sum(t["pnl"] for t in wins) / len(wins)
                print(f"Avg Win: ${avg_win:.2f}")
            if losses:
                avg_loss = sum(t["pnl"] for t in losses) / len(losses)
                print(f"Avg Loss: ${avg_loss:.2f}")

            print("\nRecent Trades:")
            for t in self.trades[-5:]:
                print(f"  {t['ticker']}: {t['side'].upper()} {t['contracts']} @ ${t['entry_price']:.2f} -> {t['result']} ${t['pnl']:+.2f}")

        print("=" * 60)


def main():
    parser = argparse.ArgumentParser(
        description="Trade Bitcoin 15-minute Up/Down markets on Kalshi"
    )

    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable live trading (default is paper)"
    )

    parser.add_argument(
        "--capital",
        type=float,
        default=1000,
        help="Starting capital (default: $1000)"
    )

    parser.add_argument(
        "--interval",
        type=int,
        default=10,
        help="Check interval in seconds (default: 10)"
    )

    args = parser.parse_args()

    if args.live:
        print("\n*** LIVE TRADING MODE ***")
        print("This will use real money!")
        confirm = input("Type 'YES' to confirm: ")
        if confirm != "YES":
            print("Aborted")
            return

    trader = BTC15MTrader(
        paper_trading=not args.live,
        initial_capital=args.capital
    )

    trader.run(check_interval=args.interval)


if __name__ == "__main__":
    main()
