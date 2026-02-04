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

        # Profit-taking parameters - V4: More patient, let winners run
        self.profit_target_pct = 0.50      # Take profit at 50% of max potential
        self.profit_protect_threshold = 0.25  # Protect profits once up 25%+
        self.profit_drawdown_exit = 0.40   # Exit if lose 40% of peak profit
        self.peak_unrealized_pnl = 0.0     # Track highest profit reached

        # Session stats
        self.session_start = datetime.now()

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
        print("BTC 15-MINUTE TRADER")
        print("=" * 60)
        print(f"Mode: {'PAPER TRADING' if self.paper_trading else '*** LIVE ***'}")
        print(f"Capital: ${self.capital:,.2f}")
        print(f"Started: {self.session_start.strftime('%Y-%m-%d %H:%M:%S')}")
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

        # Calculate time remaining
        now_utc = datetime.now(timezone.utc)
        minutes_left = int((market.close_time - now_utc).total_seconds() / 60)
        print(f"  Time left: {minutes_left} minutes")

        # Check for settlement or profit-taking on current position
        if self.current_position:
            # First check if we should take profit early
            closed = self._check_profit_taking(market, minutes_left)
            if closed:
                # Position closed - allow re-entry this cycle if conditions met
                pass
            else:
                # Still holding - check for position flip opportunity
                # If market gives opposite signal, close current and flip
                self._check_settlement(market, now_utc)
                if self.current_position:  # Still open after settlement check
                    # Check if we should flip the position
                    self._update_price_history()
                    flip_closed = self._check_position_flip(market, minutes_left)
                    if not flip_closed:
                        return  # Don't open new position while one is open

        # Update price history
        self._update_price_history()

        # Get current BTC price
        current_price = self._get_current_price()
        if current_price:
            price_vs_ref = (current_price - market.reference_price) / market.reference_price
            print(f"  Current BTC: ${current_price:,.2f} ({price_vs_ref:+.2%} vs ref)")
        else:
            print("  Current BTC: N/A (using market data)")

        # V4: Trade closer to settlement - only need 1 minute for execution
        if minutes_left < 1:
            print("  Too close to settlement - waiting")
            return

        # Start trading earlier in the window
        if minutes_left > 13:
            print("  Too early in the window - waiting")
            return

        # Run strategy
        signal = self.strategy.analyze(
            market=market,
            price_history=self.price_history,
            minutes_until_close=minutes_left
        )

        if signal:
            self._execute_signal(signal, market)
        else:
            print("  No signal")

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

    def _execute_signal(self, signal: BTC15MSignal, market: BTC15MMarket):
        """Execute a trading signal"""
        print(f"\n  *** SIGNAL: {signal.direction.name} ***")
        print(f"  Edge: {signal.edge:.1%}")
        print(f"  Confidence: {signal.confidence}/10")
        print(f"  Entry: ${signal.entry_price:.2f}")
        print(f"  Reasoning: {signal.reasoning}")

        # Calculate position size
        position_size = self.strategy.calculate_position_size(signal, self.capital)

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
            self.peak_unrealized_pnl = 0.0  # Reset peak tracking for new position

            print(f"\n  [PAPER] FILLED: {position_size} {signal.side.upper()} @ ${signal.entry_price:.2f}")
            print(f"  Cost: ${cost:.2f}")
            print(f"  Capital remaining: ${self.capital:.2f}")
        else:
            # TODO: Real Kalshi order execution
            print("  [LIVE trading not yet implemented]")

    def _check_profit_taking(self, market: BTC15MMarket, minutes_left: int) -> bool:
        """
        Check if we should take profit on current position early.

        V3 Profit-Taking Logic:
        1. Calculate unrealized P&L based on current market prices
        2. Track peak profit reached
        3. Take profit if:
           - Hit profit target (40% of max potential)
           - OR profit is declining from peak (down 50% from peak)
        4. Also exit if position is turning into a loss

        Returns True if position was closed, False otherwise.
        """
        if not self.current_position:
            return False

        pos = self.current_position

        # Calculate what we could sell for right now
        # For YES position: sell at yes_bid
        # For NO position: sell at no_bid (which is 1 - yes_ask)
        if pos["side"] == "yes":
            current_sell_price = market.yes_bid
        else:
            current_sell_price = market.no_bid

        if current_sell_price <= 0:
            # Can't determine exit price
            return False

        # Calculate unrealized P&L per contract
        entry_price = pos["entry_price"]
        pnl_per_contract = current_sell_price - entry_price
        total_unrealized_pnl = pnl_per_contract * pos["contracts"]

        # Calculate max potential profit (if contract settles at $1)
        max_profit_per_contract = 1.0 - entry_price
        max_profit = max_profit_per_contract * pos["contracts"]

        # Calculate profit as percentage of max
        profit_pct_of_max = pnl_per_contract / max_profit_per_contract if max_profit_per_contract > 0 else 0

        # Update peak profit tracking
        if total_unrealized_pnl > self.peak_unrealized_pnl:
            self.peak_unrealized_pnl = total_unrealized_pnl

        # Calculate profit as percentage of entry (for display)
        profit_pct_of_entry = pnl_per_contract / entry_price if entry_price > 0 else 0

        print(f"  Position: {pos['contracts']} {pos['side'].upper()} @ ${entry_price:.2f}")
        print(f"  Can sell at: ${current_sell_price:.2f} ({profit_pct_of_entry:+.1%})")
        print(f"  Unrealized P&L: ${total_unrealized_pnl:+.2f} ({profit_pct_of_max:.0%} of max)")

        # Decision logic
        should_exit = False
        exit_reason = ""

        # RULE 1: Take profit if we've captured enough of the max potential
        if profit_pct_of_max >= self.profit_target_pct:
            should_exit = True
            exit_reason = f"TARGET HIT: {profit_pct_of_max:.0%} of max profit"

        # RULE 2: Protect profits - if we were up 15%+ and now losing from peak
        elif self.peak_unrealized_pnl > 0 and profit_pct_of_entry >= self.profit_protect_threshold:
            # We're in profit protection mode
            if total_unrealized_pnl < self.peak_unrealized_pnl * (1 - self.profit_drawdown_exit):
                should_exit = True
                exit_reason = f"PROTECT PROFIT: Down {(1 - total_unrealized_pnl/self.peak_unrealized_pnl)*100:.0f}% from peak"

        # RULE 3: If we were in profit and position moved 10%+ against us, take profit
        # This protects gains from evaporating during volatile swings
        elif self.peak_unrealized_pnl > 0 and profit_pct_of_entry <= -0.10:
            # We were in profit but now down 10%+ from entry - take whatever profit remains
            if total_unrealized_pnl > 0:
                should_exit = True
                exit_reason = f"PULLBACK EXIT: Was in profit, now {profit_pct_of_entry:.1%} from entry - locking gain"
            elif total_unrealized_pnl > -self.peak_unrealized_pnl:
                # Even if small loss, better to exit than risk bigger loss
                should_exit = True
                exit_reason = f"PULLBACK EXIT: Was in profit, now {profit_pct_of_entry:.1%} from entry - cutting early"

        # RULE 4: Take ANY profit if very close to settlement (2 min)
        elif minutes_left <= 2 and total_unrealized_pnl > 0:
            should_exit = True
            exit_reason = f"TAKE PROFIT: {minutes_left}min left, locking in gain"

        if should_exit:
            print(f"\n  *** EARLY EXIT: {exit_reason} ***")
            self._close_position_early(market, current_sell_price, exit_reason)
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
        self.peak_unrealized_pnl = 0.0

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
