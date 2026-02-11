#!/usr/bin/env python3
"""
Simulate Scalping Strategy on Today's Markets

New rules:
- Cut losses at 5% drawdown from entry
- Take profits at 10% gain from entry
- High probability trades (85%+) only in final 5 minutes (not at market open)
"""
import sys
import os
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.btc_15m import BTC15MClient, BTC15MMarket


class ScalpingSimulator:
    """Simulate scalping strategy on historical/live market data"""

    def __init__(self, initial_capital: float = 1000):
        self.capital = initial_capital
        self.initial_capital = initial_capital
        self.client = BTC15MClient()
        self.trades: List[Dict] = []

        # Scalping parameters
        self.stop_loss_pct = 0.05      # Cut loss at 5% down from entry
        self.take_profit_pct = 0.10    # Take profit at 10% up from entry
        self.late_entry_minutes = 5    # High prob trades only in last 5 minutes
        self.min_high_prob = 0.85      # 85%+ for high probability trades

    def run_simulation(self):
        """Run simulation on today's markets"""
        print("\n" + "=" * 70)
        print("SCALPING STRATEGY SIMULATION")
        print("=" * 70)
        print(f"Rules:")
        print(f"  - Stop loss: {self.stop_loss_pct:.0%} below entry")
        print(f"  - Take profit: {self.take_profit_pct:.0%} above entry")
        print(f"  - High prob (85%+) trades: Only in last {self.late_entry_minutes} minutes")
        print(f"  - Starting capital: ${self.initial_capital:,.2f}")
        print("=" * 70)
        print("\nFetching today's markets...\n")

        # Get all markets from today
        markets = self._get_todays_markets()

        if not markets:
            print("No markets found for today")
            return

        print(f"Found {len(markets)} markets to simulate\n")

        for market_ticker in markets:
            self._simulate_market(market_ticker)

        self._print_summary()

    def _get_todays_markets(self) -> List[str]:
        """Get list of today's market tickers"""
        try:
            # Get markets from Kalshi API
            import requests

            base_url = "https://api.elections.kalshi.com/trade-api/v2"

            # Get today's date in the format used by Kalshi
            today = datetime.now()
            date_str = today.strftime("%y%b%d").upper()  # e.g., "26FEB04"

            # Fetch markets
            response = requests.get(
                f"{base_url}/markets",
                params={
                    "series_ticker": "KXBTC15M",
                    "status": "settled",
                    "limit": 100
                }
            )

            if response.status_code == 200:
                data = response.json()
                markets = data.get("markets", [])

                # Filter for today's markets
                today_markets = []
                for m in markets:
                    ticker = m.get("ticker", "")
                    if date_str in ticker:
                        today_markets.append(ticker)

                return sorted(today_markets)
            else:
                print(f"API error: {response.status_code}")
                return []

        except Exception as e:
            print(f"Error fetching markets: {e}")
            return []

    def _simulate_market(self, ticker: str):
        """Simulate trading on a single market using historical data"""
        print(f"\n{'='*60}")
        print(f"Market: {ticker}")
        print("="*60)

        try:
            # Fetch market history
            history = self._get_market_history(ticker)

            if not history or len(history) < 2:
                print("  Insufficient history data")
                return

            # Get market details
            market_info = self._get_market_info(ticker)
            if not market_info:
                print("  Could not get market info")
                return

            reference_price = market_info.get("floor_strike", 0)
            result = market_info.get("result", "")
            yes_won = result == "yes"

            print(f"  Reference: ${reference_price:,.2f}")
            print(f"  Result: {'YES (UP)' if yes_won else 'NO (DOWN)'}")

            # Simulate trades through the market
            position = None

            for i, snapshot in enumerate(history):
                ts = snapshot["ts"]
                yes_bid = snapshot.get("yes_bid", 0)
                yes_ask = snapshot.get("yes_ask", 0)
                no_bid = 1 - yes_ask if yes_ask else 0
                no_ask = 1 - yes_bid if yes_bid else 0

                if yes_bid <= 0 or yes_ask <= 0:
                    continue

                implied_up = (yes_bid + yes_ask) / 2
                implied_down = 1 - implied_up

                # Calculate minutes to close
                close_time = market_info.get("close_time")
                if close_time:
                    close_dt = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
                    ts_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    minutes_left = max(0, (close_dt - ts_dt).total_seconds() / 60)
                else:
                    minutes_left = 15 - i  # Estimate

                # If we have a position, check stop loss / take profit
                if position:
                    if position["side"] == "yes":
                        current_price = yes_bid
                    else:
                        current_price = no_bid

                    entry = position["entry_price"]
                    pct_change = (current_price - entry) / entry

                    # Check stop loss
                    if pct_change <= -self.stop_loss_pct:
                        pnl = (current_price - entry) * position["contracts"]
                        fee = max(0, pnl * 0.007)
                        net_pnl = pnl - fee

                        self.capital += position["contracts"] * entry + net_pnl

                        print(f"  [{minutes_left:.0f}m] STOP LOSS: {position['contracts']} {position['side'].upper()} @ ${entry:.2f} -> ${current_price:.2f} = ${net_pnl:+.2f}")

                        self.trades.append({
                            "ticker": ticker,
                            "side": position["side"],
                            "entry": entry,
                            "exit": current_price,
                            "pnl": net_pnl,
                            "reason": "stop_loss",
                            "contracts": position["contracts"]
                        })
                        position = None
                        continue

                    # Check take profit
                    if pct_change >= self.take_profit_pct:
                        pnl = (current_price - entry) * position["contracts"]
                        fee = max(0, pnl * 0.007)
                        net_pnl = pnl - fee

                        self.capital += position["contracts"] * entry + net_pnl

                        print(f"  [{minutes_left:.0f}m] TAKE PROFIT: {position['contracts']} {position['side'].upper()} @ ${entry:.2f} -> ${current_price:.2f} = ${net_pnl:+.2f}")

                        self.trades.append({
                            "ticker": ticker,
                            "side": position["side"],
                            "entry": entry,
                            "exit": current_price,
                            "pnl": net_pnl,
                            "reason": "take_profit",
                            "contracts": position["contracts"]
                        })
                        position = None
                        continue

                # Look for entry signals (only if no position)
                if not position and minutes_left >= 1:
                    signal = self._get_signal(implied_up, implied_down, minutes_left)

                    if signal:
                        side = signal["side"]
                        if side == "yes":
                            entry_price = yes_ask
                        else:
                            entry_price = no_ask

                        # Position size: ~$50 risk
                        contracts = int(50 / entry_price)
                        cost = contracts * entry_price

                        if cost <= self.capital:
                            self.capital -= cost
                            position = {
                                "side": side,
                                "entry_price": entry_price,
                                "contracts": contracts,
                                "entry_time": ts
                            }
                            print(f"  [{minutes_left:.0f}m] ENTRY: {contracts} {side.upper()} @ ${entry_price:.2f} ({signal['reason']})")

            # Settle any remaining position
            if position:
                if position["side"] == "yes":
                    won = yes_won
                else:
                    won = not yes_won

                entry = position["entry_price"]
                contracts = position["contracts"]

                if won:
                    pnl = contracts * (1.0 - entry) - (contracts * 1.0 * 0.007)
                else:
                    pnl = -contracts * entry

                self.capital += contracts * entry + pnl

                result_str = "WIN" if won else "LOSS"
                print(f"  [SETTLE] {contracts} {position['side'].upper()} @ ${entry:.2f} -> {result_str} ${pnl:+.2f}")

                self.trades.append({
                    "ticker": ticker,
                    "side": position["side"],
                    "entry": entry,
                    "exit": 1.0 if won else 0.0,
                    "pnl": pnl,
                    "reason": "settlement",
                    "contracts": contracts
                })

        except Exception as e:
            print(f"  Error: {e}")
            import traceback
            traceback.print_exc()

    def _get_signal(self, implied_up: float, implied_down: float, minutes_left: float) -> Optional[Dict]:
        """
        Generate trading signal based on new scalping rules.

        High probability trades (85%+) only in last 5 minutes.
        """
        # High probability trades - only in final 5 minutes
        if minutes_left <= self.late_entry_minutes:
            if implied_up >= self.min_high_prob:
                return {"side": "yes", "reason": f"HIGH PROB UP {implied_up:.0%}"}
            if implied_down >= self.min_high_prob:
                return {"side": "no", "reason": f"HIGH PROB DOWN {implied_down:.0%}"}

        # Early in market (>5 min) - only take very extreme signals (90%+)
        elif minutes_left > self.late_entry_minutes:
            if implied_up >= 0.90:
                return {"side": "yes", "reason": f"EXTREME UP {implied_up:.0%}"}
            if implied_down >= 0.90:
                return {"side": "no", "reason": f"EXTREME DOWN {implied_down:.0%}"}

        return None

    def _get_market_history(self, ticker: str) -> List[Dict]:
        """Fetch market price history"""
        try:
            import requests

            base_url = "https://api.elections.kalshi.com/trade-api/v2"

            response = requests.get(
                f"{base_url}/markets/{ticker}/history",
                params={"limit": 1000}
            )

            if response.status_code == 200:
                data = response.json()
                return data.get("history", [])
            return []

        except Exception as e:
            print(f"Error fetching history: {e}")
            return []

    def _get_market_info(self, ticker: str) -> Optional[Dict]:
        """Get market details"""
        try:
            import requests

            base_url = "https://api.elections.kalshi.com/trade-api/v2"

            response = requests.get(f"{base_url}/markets/{ticker}")

            if response.status_code == 200:
                data = response.json()
                return data.get("market", {})
            return None

        except Exception as e:
            print(f"Error fetching market info: {e}")
            return None

    def _print_summary(self):
        """Print simulation summary"""
        print("\n" + "=" * 70)
        print("SIMULATION SUMMARY")
        print("=" * 70)

        print(f"Initial Capital: ${self.initial_capital:,.2f}")
        print(f"Final Capital: ${self.capital:,.2f}")

        total_pnl = self.capital - self.initial_capital
        pnl_pct = (total_pnl / self.initial_capital) * 100
        print(f"Total P&L: ${total_pnl:+,.2f} ({pnl_pct:+.1f}%)")

        if self.trades:
            wins = [t for t in self.trades if t["pnl"] > 0]
            losses = [t for t in self.trades if t["pnl"] <= 0]

            print(f"\nTotal Trades: {len(self.trades)}")
            print(f"Wins: {len(wins)} ({len(wins)/len(self.trades)*100:.0f}%)")
            print(f"Losses: {len(losses)}")

            # By exit reason
            stop_losses = [t for t in self.trades if t["reason"] == "stop_loss"]
            take_profits = [t for t in self.trades if t["reason"] == "take_profit"]
            settlements = [t for t in self.trades if t["reason"] == "settlement"]

            print(f"\nBy Exit Type:")
            print(f"  Stop Loss: {len(stop_losses)} trades, ${sum(t['pnl'] for t in stop_losses):+.2f}")
            print(f"  Take Profit: {len(take_profits)} trades, ${sum(t['pnl'] for t in take_profits):+.2f}")
            print(f"  Settlement: {len(settlements)} trades, ${sum(t['pnl'] for t in settlements):+.2f}")

            if wins:
                avg_win = sum(t["pnl"] for t in wins) / len(wins)
                print(f"\nAvg Win: ${avg_win:.2f}")
            if losses:
                avg_loss = sum(t["pnl"] for t in losses) / len(losses)
                print(f"Avg Loss: ${avg_loss:.2f}")

            print("\nAll Trades:")
            for t in self.trades:
                print(f"  {t['ticker'][-8:]}: {t['side'].upper()} @ ${t['entry']:.2f} -> ${t['exit']:.2f} ({t['reason']}) = ${t['pnl']:+.2f}")

        print("=" * 70)


if __name__ == "__main__":
    sim = ScalpingSimulator(initial_capital=1000)
    sim.run_simulation()
