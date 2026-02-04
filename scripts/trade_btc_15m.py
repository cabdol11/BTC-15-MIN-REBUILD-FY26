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

        # Check for settlement of current position
        if self.current_position:
            self._check_settlement(market, now_utc)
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

        # Don't trade in last 2 minutes or first 2 minutes
        if minutes_left < 2:
            print("  Too close to settlement - waiting")
            return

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

            print(f"\n  [PAPER] FILLED: {position_size} {signal.side.upper()} @ ${signal.entry_price:.2f}")
            print(f"  Cost: ${cost:.2f}")
            print(f"  Capital remaining: ${self.capital:.2f}")
        else:
            # TODO: Real Kalshi order execution
            print("  [LIVE trading not yet implemented]")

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
