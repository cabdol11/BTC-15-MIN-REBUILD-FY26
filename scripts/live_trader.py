#!/usr/bin/env python3
"""
Live Trading Script for Kalshi Crypto Markets

Usage:
    # Paper trading (default)
    python scripts/live_trader.py

    # Live trading (requires API credentials)
    python scripts/live_trader.py --live

    # Specify strategy
    python scripts/live_trader.py --strategy momentum

    # Set capital
    python scripts/live_trader.py --capital 5000
"""
import argparse
import time
from datetime import datetime, timedelta, timezone
import sys
import os

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config.settings import RISK_PARAMS
from src.data.polygon_client import PolygonClient
from src.data.kalshi_client import KalshiClient
from src.strategy.sr_fade import SRFadeStrategy
from src.strategy.momentum_breakout import MomentumBreakoutStrategy, CombinedStrategy
from src.execution.order_manager import ExecutionEngine


class LiveTrader:
    """
    Live trading controller

    Monitors BTC price and Kalshi markets, executes strategies,
    and manages positions through settlements.
    """

    def __init__(
        self,
        strategy_name: str = "combined",
        paper_trading: bool = True,
        initial_capital: float = 10000
    ):
        self.paper_trading = paper_trading
        self.initial_capital = initial_capital
        self.capital = initial_capital

        # Initialize clients
        self.polygon = PolygonClient()
        self.kalshi = KalshiClient()

        # Initialize strategy
        if strategy_name == "sr_fade":
            self.strategy = SRFadeStrategy()
        elif strategy_name == "momentum":
            self.strategy = MomentumBreakoutStrategy()
        else:
            self.strategy = CombinedStrategy()

        self.strategy_name = strategy_name

        # Initialize execution engine
        self.engine = ExecutionEngine(self.kalshi, paper_trading=paper_trading)
        self.engine.initialize(initial_capital)

        # Tracking
        self.last_check_time = None
        self.positions_pending_settlement = []

    def run(self, check_interval_seconds: int = 60):
        """
        Main trading loop

        Continuously monitors markets and executes strategy.
        """
        print("\n" + "=" * 60)
        print("KALSHI CRYPTO LIVE TRADER")
        print("=" * 60)
        print(f"Mode: {'PAPER TRADING' if self.paper_trading else '*** LIVE TRADING ***'}")
        print(f"Strategy: {self.strategy_name}")
        print(f"Capital: ${self.capital:,.2f}")
        print(f"Check Interval: {check_interval_seconds}s")
        print("=" * 60)

        if not self.paper_trading:
            print("\n*** WARNING: LIVE TRADING MODE ***")
            print("Real money will be used. Press Ctrl+C to cancel.")
            input("Press Enter to continue...")

        print("\nStarting trading loop...")
        print("Press Ctrl+C to stop\n")

        try:
            while True:
                self._trading_cycle()
                time.sleep(check_interval_seconds)

        except KeyboardInterrupt:
            print("\n\nShutting down...")
            self._shutdown()

    def _trading_cycle(self):
        """Execute one trading cycle"""
        now = datetime.now()
        print(f"\n[{now.strftime('%H:%M:%S')}] Checking markets...")

        # Check if we should stop trading
        should_stop, reason = self.engine.risk.should_stop_trading()
        if should_stop:
            print(f"Trading halted: {reason}")
            return

        # Get upcoming events
        events = self.kalshi.get_upcoming_btc_events(hours_ahead=2)

        if not events:
            print("No upcoming events")
            return

        # Get current BTC price data
        to_date = datetime.now()
        from_date = to_date - timedelta(hours=2)
        candles = self.polygon.get_btc_minute_candles(from_date, to_date)

        if not candles or len(candles) < 60:
            print(f"Insufficient price data ({len(candles) if candles else 0} candles)")
            return

        current_price = candles[-1].close
        print(f"BTC Price: ${current_price:,.2f}")

        # Check each upcoming event
        for event in events[:3]:  # Look at next 3 events
            # Calculate time to settlement
            settlement = event.strike_date.replace(tzinfo=timezone.utc)
            now_utc = datetime.now(timezone.utc)
            minutes_to_settlement = int((settlement - now_utc).total_seconds() / 60)

            print(f"\n  Event: {event.event_ticker}")
            print(f"  Settlement in: {minutes_to_settlement} minutes")

            # Skip if too far or too close
            if minutes_to_settlement > 60 or minutes_to_settlement < 5:
                continue

            # Get markets for this event
            markets = self.kalshi.get_markets_for_event(event.event_ticker)

            if not markets:
                print("  No markets available")
                continue

            # Run strategy analysis
            signal = self.strategy.analyze(
                candles=candles,
                event=event,
                markets=markets,
                minutes_to_settlement=minutes_to_settlement
            )

            if signal and signal.confidence >= 6:
                print(f"\n  *** SIGNAL ***")
                print(f"  Type: {getattr(signal, 'signal_type', 'unknown')}")
                print(f"  Strike: ${signal.target_strike:,.2f}")
                print(f"  Side: {signal.side.upper()}")
                print(f"  Entry: ${signal.entry_price:.2f}")
                print(f"  Confidence: {signal.confidence}/10")

                # Find the target market
                target_market = next(
                    (m for m in markets if m.strike_price == signal.target_strike),
                    None
                )

                if target_market:
                    # Execute the signal
                    order = self.engine.execute_signal(
                        signal=signal,
                        market=target_market,
                        available_capital=self.capital
                    )

                    if order:
                        print(f"  Order executed: {order.quantity} contracts")

                        # Track for settlement
                        self.positions_pending_settlement.append({
                            "ticker": target_market.ticker,
                            "strike_price": target_market.strike_price,
                            "settlement_time": settlement,
                            "side": signal.side
                        })
            else:
                if signal:
                    print(f"  Signal confidence too low: {signal.confidence}/10")
                else:
                    print("  No signal")

        # Check for settlements
        self._check_settlements(candles)

        # Print status
        daily_pnl = self.engine.risk.get_daily_pnl()
        open_positions = len(self.engine.risk.get_open_positions())
        print(f"\n  Daily P&L: ${daily_pnl:+.2f} | Open Positions: {open_positions}")

    def _check_settlements(self, candles):
        """Check for and process settlements"""
        now = datetime.now(timezone.utc)

        settled = []
        for pos in self.positions_pending_settlement:
            if pos["settlement_time"] <= now:
                # Get settlement price
                settlement_price = candles[-1].close  # Simplified

                # Process settlement
                pnl = self.engine.process_settlement(
                    ticker=pos["ticker"],
                    settlement_price=settlement_price,
                    strike_price=pos["strike_price"]
                )

                self.capital += pnl
                settled.append(pos)

        # Remove settled positions
        for pos in settled:
            self.positions_pending_settlement.remove(pos)

    def _shutdown(self):
        """Clean shutdown"""
        print("\n" + "=" * 60)
        print("SESSION SUMMARY")
        print("=" * 60)
        print(self.engine.get_status())

        final_pnl = self.capital - self.initial_capital
        print(f"\nFinal Capital: ${self.capital:,.2f}")
        print(f"Session P&L: ${final_pnl:+.2f} ({final_pnl/self.initial_capital*100:+.2f}%)")


def main():
    parser = argparse.ArgumentParser(description="Live trading for Kalshi crypto markets")

    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable live trading (default is paper trading)"
    )

    parser.add_argument(
        "--strategy",
        type=str,
        choices=["sr_fade", "momentum", "combined"],
        default="combined",
        help="Strategy to use (default: combined)"
    )

    parser.add_argument(
        "--capital",
        type=float,
        default=10000,
        help="Starting capital (default: $10,000)"
    )

    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        help="Check interval in seconds (default: 60)"
    )

    args = parser.parse_args()

    trader = LiveTrader(
        strategy_name=args.strategy,
        paper_trading=not args.live,
        initial_capital=args.capital
    )

    trader.run(check_interval_seconds=args.interval)


if __name__ == "__main__":
    main()
