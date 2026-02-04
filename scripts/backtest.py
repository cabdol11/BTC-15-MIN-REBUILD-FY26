#!/usr/bin/env python3
"""
Backtest Script for Kalshi Crypto Trading Strategies

Usage:
    python scripts/backtest.py --strategy sr_fade --days 30
    python scripts/backtest.py --strategy momentum --days 7
    python scripts/backtest.py --strategy combined --days 30
"""
import argparse
from datetime import datetime, timedelta
import sys
import os

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config.settings import BACKTEST_SETTINGS
from src.data.candle_store import CandleStore
from src.backtest.simulator import Backtester
from src.backtest.analyzer import PerformanceAnalyzer
from src.strategy.sr_fade import SRFadeStrategy
from src.strategy.momentum_breakout import MomentumBreakoutStrategy, CombinedStrategy


def run_backtest(
    strategy_name: str,
    days: int,
    initial_capital: float
):
    """Run backtest with specified strategy"""
    print(f"\n{'='*60}")
    print(f"BACKTEST: {strategy_name.upper()}")
    print(f"{'='*60}")

    # Load historical data
    print(f"\nLoading {days} days of historical data...")
    store = CandleStore()

    end_date = datetime.now()
    start_date = end_date - timedelta(days=days)

    candles = store.get_btc_minute_candles(start_date, end_date)

    if not candles:
        print("No historical data available.")
        print("Run data preload first: python -c 'from src.data.candle_store import CandleStore; CandleStore().preload_historical_data(days=30)'")
        return None

    print(f"Loaded {len(candles)} candles")
    print(f"Date range: {candles[0].timestamp} to {candles[-1].timestamp}")

    # Select strategy
    if strategy_name == "sr_fade":
        strategy = SRFadeStrategy()
    elif strategy_name == "momentum":
        strategy = MomentumBreakoutStrategy()
    elif strategy_name == "combined":
        strategy = CombinedStrategy()
    else:
        print(f"Unknown strategy: {strategy_name}")
        return None

    # Run backtest
    print(f"\nRunning backtest with {strategy_name} strategy...")
    backtester = Backtester(initial_capital=initial_capital)
    result = backtester.run_backtest(
        candles=candles,
        strategy=strategy,
        start_date=start_date,
        end_date=end_date
    )

    # Analyze results
    analyzer = PerformanceAnalyzer()
    report = analyzer.analyze(result)

    # Print report
    analyzer.print_report(report)

    # Print trade list
    if result.trades:
        print("\n--- Recent Trades ---")
        for trade in result.trades[-10:]:
            print(
                f"  {trade.settlement_time.strftime('%Y-%m-%d %H:%M')} | "
                f"${trade.strike_price:,.0f} {trade.side.upper()} | "
                f"{trade.result.upper()} | "
                f"P&L: ${trade.pnl:+.2f} | "
                f"Conf: {trade.confidence}"
            )

    return result, report


def compare_strategies(days: int, initial_capital: float):
    """Compare all strategies"""
    print("\n" + "=" * 60)
    print("STRATEGY COMPARISON")
    print("=" * 60)

    strategies = ["sr_fade", "momentum", "combined"]
    results = {}

    for strategy_name in strategies:
        result, report = run_backtest(strategy_name, days, initial_capital)
        if result:
            results[strategy_name] = {
                "result": result,
                "report": report
            }

    if results:
        print("\n" + "=" * 60)
        print("COMPARISON SUMMARY")
        print("=" * 60)

        headers = ["Strategy", "Trades", "Win Rate", "Total P&L", "Sharpe", "Max DD"]
        print(f"\n{headers[0]:<12} {headers[1]:<8} {headers[2]:<10} {headers[3]:<12} {headers[4]:<8} {headers[5]:<8}")
        print("-" * 60)

        for name, data in results.items():
            r = data["report"]
            print(
                f"{name:<12} "
                f"{data['result'].total_trades:<8} "
                f"{r.win_rate:<10.1f}% "
                f"${data['result'].total_pnl:<11.2f} "
                f"{r.sharpe_ratio:<8.2f} "
                f"{r.max_drawdown_pct:<8.1f}%"
            )


def main():
    parser = argparse.ArgumentParser(description="Backtest Kalshi crypto trading strategies")

    parser.add_argument(
        "--strategy",
        type=str,
        choices=["sr_fade", "momentum", "combined", "all"],
        default="combined",
        help="Strategy to backtest (default: combined)"
    )

    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Number of days to backtest (default: 30)"
    )

    parser.add_argument(
        "--capital",
        type=float,
        default=BACKTEST_SETTINGS.initial_capital,
        help=f"Initial capital (default: ${BACKTEST_SETTINGS.initial_capital:,.0f})"
    )

    args = parser.parse_args()

    print("\nKalshi Crypto Trading Strategy Backtest")
    print("=" * 60)
    print(f"Strategy: {args.strategy}")
    print(f"Period: {args.days} days")
    print(f"Initial Capital: ${args.capital:,.2f}")

    if args.strategy == "all":
        compare_strategies(args.days, args.capital)
    else:
        run_backtest(args.strategy, args.days, args.capital)


if __name__ == "__main__":
    main()
