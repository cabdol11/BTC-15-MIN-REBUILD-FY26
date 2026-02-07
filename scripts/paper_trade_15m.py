#!/usr/bin/env python3
"""
Paper Trader for 15-Minute Momentum Strategies

Implements the two statistically validated strategies from analysis:
1. momentum_yes: Buy YES when price >0.20% above reference
2. momentum_no: Buy NO when price >0.20% below reference

Threshold raised from 0.15% to 0.20% based on live paper trading:
- Signals <0.18%: 33% win rate, -$12 loss
- Signals >0.18%: 100% win rate, +$10 profit

These strategies were validated on 236 settled markets with statistical significance.

Usage:
    python scripts/paper_trade_15m.py                    # Paper trading
    python scripts/paper_trade_15m.py --capital 500      # Set capital
    python scripts/paper_trade_15m.py --interval 15      # Check every 15s
"""
import argparse
import sqlite3
import time
from datetime import datetime, timezone
from typing import Optional, Dict, List
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.btc_15m import BTC15MClient, BTC15MMarket
from src.data.market_data import EnhancedMarketData


class MomentumPaperTrader:
    """
    Paper trader for validated 15-minute momentum strategies.

    Strategy rules (from statistical analysis):
    - Buy YES when BTC price is >0.15% ABOVE the reference price
    - Buy NO when BTC price is >0.15% BELOW the reference price
    - Wait for settlement (no early exit)

    These simple rules showed:
    - momentum_yes: 82.8% win rate, +$0.011 avg P&L
    - momentum_no: 86.3% win rate, +$0.011 avg P&L
    """

    MOMENTUM_THRESHOLD = 0.0020  # 0.20% price distance required (raised from 0.15% based on live testing)

    def __init__(
        self,
        capital: float = 1000,
        position_size: float = 10,  # Fixed $10 per trade
        db_path: str = "data/paper_trades_15m.db"
    ):
        self.initial_capital = capital
        self.capital = capital
        self.position_size = position_size
        self.db_path = db_path

        # Initialize components
        self.market_client = BTC15MClient()
        self.market_data = EnhancedMarketData()

        # Current position
        self.current_position: Optional[Dict] = None

        # Session tracking
        self.session_start = datetime.now()
        self.trades: List[Dict] = []

        # Initialize database
        self._init_db()

    def _init_db(self):
        """Initialize SQLite database for trade logging"""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                strategy TEXT NOT NULL,
                side TEXT NOT NULL,
                contracts INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                entry_time TEXT NOT NULL,

                -- Entry conditions
                btc_price REAL,
                reference_price REAL,
                price_vs_ref REAL,
                implied_prob REAL,
                minutes_left INTEGER,

                -- Settlement
                settled INTEGER DEFAULT 0,
                settlement_price REAL,
                settlement_time TEXT,
                result TEXT,
                pnl REAL,

                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.commit()
        conn.close()

    def _log_trade_entry(self, trade: Dict) -> int:
        """Log trade entry to database, returns trade ID"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO trades (
                ticker, strategy, side, contracts, entry_price, entry_time,
                btc_price, reference_price, price_vs_ref, implied_prob, minutes_left
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade["ticker"],
            trade["strategy"],
            trade["side"],
            trade["contracts"],
            trade["entry_price"],
            trade["entry_time"].isoformat(),
            trade["btc_price"],
            trade["reference_price"],
            trade["price_vs_ref"],
            trade["implied_prob"],
            trade["minutes_left"]
        ))

        trade_id = cursor.lastrowid
        conn.commit()
        conn.close()

        return trade_id

    def _log_trade_settlement(self, trade_id: int, settlement_price: float, result: str, pnl: float):
        """Log trade settlement to database"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE trades SET
                settled = 1,
                settlement_price = ?,
                settlement_time = ?,
                result = ?,
                pnl = ?
            WHERE id = ?
        """, (
            settlement_price,
            datetime.now(timezone.utc).isoformat(),
            result,
            pnl,
            trade_id
        ))

        conn.commit()
        conn.close()

    def run(self, interval: int = 15):
        """Main paper trading loop"""
        self._print_header()

        try:
            while True:
                self._trading_cycle()
                time.sleep(interval)

        except KeyboardInterrupt:
            print("\n\nShutting down...")
            self._print_summary()

    def _print_header(self):
        """Print startup header"""
        print("\n" + "=" * 70)
        print("15-MINUTE MOMENTUM PAPER TRADER")
        print("=" * 70)
        print(f"Capital: ${self.capital:,.2f}")
        print(f"Position Size: ${self.position_size:.2f} per trade")
        print(f"Started: {self.session_start.strftime('%Y-%m-%d %H:%M:%S')}")
        print()
        print("VALIDATED STRATEGIES (refined from live testing):")
        print(f"  momentum_yes: Buy YES when price >0.20% above ref")
        print(f"  momentum_no:  Buy NO when price >0.20% below ref")
        print(f"  (Threshold raised from 0.15% - marginal signals were losing)")
        print()
        print("Trade database:", self.db_path)
        print("=" * 70)
        print("\nPress Ctrl+C to stop\n")

    def _trading_cycle(self):
        """Execute one trading cycle"""
        now = datetime.now()

        # Check for settlement of open position first
        if self.current_position:
            now_utc = datetime.now(timezone.utc)
            if now_utc >= self.current_position["close_time"]:
                self._settle_position()
                return

        # Get market context
        ctx = self.market_data.get_full_context()

        if not ctx.btc_price:
            print(f"[{now.strftime('%H:%M:%S')}] Failed to get BTC price")
            return

        # Get active Kalshi market
        market = self.market_client.get_active_market()

        if not market or market.reference_price <= 0:
            print(f"[{now.strftime('%H:%M:%S')}] No active market")
            return

        # Calculate time remaining
        now_utc = datetime.now(timezone.utc)
        minutes_left = int((market.close_time - now_utc).total_seconds() / 60)

        # Calculate price vs reference
        btc_price = ctx.btc_prices.median_price or ctx.btc_price
        price_vs_ref = (btc_price - market.reference_price) / market.reference_price

        # Display status
        status = f"[{now.strftime('%H:%M:%S')}] {market.ticker} | "
        status += f"{minutes_left}m | "
        status += f"BTC ${btc_price:,.0f} ({price_vs_ref:+.2%}) | "
        status += f"P:{market.implied_up_prob:.0%}"

        if self.current_position:
            pos = self.current_position
            status += f" | HOLDING {pos['contracts']} {pos['side'].upper()}"

        print(status)

        # If we have a position, just wait for settlement
        if self.current_position:
            return

        # Entry rules - only trade in reasonable time window
        if minutes_left < 2:
            return  # Too close to settlement
        if minutes_left > 12:
            return  # Too early, wait for clearer signal

        # Check momentum conditions
        signal = None
        strategy = None

        if price_vs_ref >= self.MOMENTUM_THRESHOLD:
            # Price is above reference - momentum_yes strategy
            signal = "yes"
            strategy = "momentum_yes"
            entry_price = market.yes_ask

        elif price_vs_ref <= -self.MOMENTUM_THRESHOLD:
            # Price is below reference - momentum_no strategy
            signal = "no"
            strategy = "momentum_no"
            entry_price = market.no_ask

        if not signal:
            return  # No signal

        # Skip if entry price is too expensive (>90 cents)
        if entry_price > 0.90:
            print(f"  Skip: Entry too expensive (${entry_price:.2f})")
            return

        # Execute trade
        contracts = int(self.position_size / entry_price)
        if contracts <= 0:
            return

        cost = contracts * entry_price

        # Check capital
        if cost > self.capital:
            print(f"  Skip: Insufficient capital (${cost:.2f} > ${self.capital:.2f})")
            return

        # Enter position
        self.capital -= cost

        self.current_position = {
            "ticker": market.ticker,
            "strategy": strategy,
            "side": signal,
            "contracts": contracts,
            "entry_price": entry_price,
            "entry_time": datetime.now(timezone.utc),
            "btc_price": btc_price,
            "reference_price": market.reference_price,
            "price_vs_ref": price_vs_ref,
            "implied_prob": market.implied_up_prob,
            "minutes_left": minutes_left,
            "close_time": market.close_time
        }

        # Log to database
        trade_id = self._log_trade_entry(self.current_position)
        self.current_position["db_id"] = trade_id

        print(f"\n  *** ENTRY: {strategy} ***")
        print(f"  {contracts} {signal.upper()} @ ${entry_price:.2f} = ${cost:.2f}")
        print(f"  BTC: ${btc_price:,.0f} ({price_vs_ref:+.2%} vs ref)")
        print(f"  Capital: ${self.capital:.2f}")
        print()

    def _settle_position(self):
        """Settle current position at market close"""
        if not self.current_position:
            return

        pos = self.current_position

        # Get current BTC price for settlement
        ctx = self.market_data.get_full_context()
        settlement_price = ctx.btc_prices.median_price or ctx.btc_price

        if not settlement_price:
            print("  Could not get settlement price")
            # Return capital without P&L
            self.capital += pos["contracts"] * pos["entry_price"]
            self.current_position = None
            return

        # Determine outcome
        went_up = settlement_price >= pos["reference_price"]

        if pos["side"] == "yes":
            won = went_up
        else:
            won = not went_up

        # Calculate P&L
        if won:
            gross = pos["contracts"] * 1.0  # $1 per winning contract
            fee = min(gross * 0.01, pos["contracts"] * 0.0099)  # ~1% fee capped
            pnl = gross - fee - (pos["contracts"] * pos["entry_price"])
        else:
            pnl = -(pos["contracts"] * pos["entry_price"])

        # Update capital
        self.capital += (pos["contracts"] * pos["entry_price"]) + pnl

        result = "WIN" if won else "LOSS"

        # Log to database
        self._log_trade_settlement(pos["db_id"], settlement_price, result, pnl)

        # Record trade
        self.trades.append({
            "ticker": pos["ticker"],
            "strategy": pos["strategy"],
            "side": pos["side"],
            "contracts": pos["contracts"],
            "entry_price": pos["entry_price"],
            "result": result,
            "pnl": pnl,
            "settlement_price": settlement_price,
            "price_vs_ref": pos["price_vs_ref"]
        })

        # Print result
        direction = "UP" if went_up else "DOWN"
        margin = (settlement_price - pos["reference_price"]) / pos["reference_price"]

        print(f"\n  *** SETTLEMENT: {result} ***")
        print(f"  {pos['strategy']}: {pos['contracts']} {pos['side'].upper()} @ ${pos['entry_price']:.2f}")
        print(f"  BTC settled {direction} ({margin:+.2%})")
        print(f"  P&L: ${pnl:+.2f}")
        print(f"  Capital: ${self.capital:.2f}")
        print()

        # Clear position
        self.current_position = None

    def _print_summary(self):
        """Print session summary"""
        print("\n" + "=" * 70)
        print("SESSION SUMMARY")
        print("=" * 70)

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

            print(f"\nTotal Trades: {len(self.trades)}")
            print(f"Wins: {len(wins)} ({len(wins)/len(self.trades)*100:.1f}%)")
            print(f"Losses: {len(losses)}")

            if wins:
                avg_win = sum(t["pnl"] for t in wins) / len(wins)
                print(f"Avg Win: ${avg_win:.2f}")
            if losses:
                avg_loss = sum(t["pnl"] for t in losses) / len(losses)
                print(f"Avg Loss: ${avg_loss:.2f}")

            # By strategy
            print("\nBy Strategy:")
            for strategy in ["momentum_yes", "momentum_no"]:
                strat_trades = [t for t in self.trades if t["strategy"] == strategy]
                if strat_trades:
                    strat_wins = sum(1 for t in strat_trades if t["result"] == "WIN")
                    strat_pnl = sum(t["pnl"] for t in strat_trades)
                    print(f"  {strategy}: {len(strat_trades)} trades, {strat_wins}/{len(strat_trades)} wins ({strat_wins/len(strat_trades)*100:.1f}%), ${strat_pnl:+.2f}")

            print("\nRecent Trades:")
            for t in self.trades[-5:]:
                print(f"  {t['ticker']}: {t['strategy']} {t['side'].upper()} -> {t['result']} ${t['pnl']:+.2f}")

        # Load all-time stats from database
        self._print_alltime_stats()

        print("=" * 70)

    def _print_alltime_stats(self):
        """Print all-time statistics from database"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()

            cursor.execute("SELECT COUNT(*) FROM trades WHERE settled = 1")
            total = cursor.fetchone()[0]

            if total == 0:
                conn.close()
                return

            cursor.execute("SELECT COUNT(*) FROM trades WHERE settled = 1 AND result = 'WIN'")
            wins = cursor.fetchone()[0]

            cursor.execute("SELECT SUM(pnl) FROM trades WHERE settled = 1")
            total_pnl = cursor.fetchone()[0] or 0

            print(f"\nALL-TIME STATS (from database):")
            print(f"  Total settled trades: {total}")
            print(f"  Win rate: {wins/total*100:.1f}%")
            print(f"  Total P&L: ${total_pnl:+.2f}")

            # By strategy
            for strategy in ["momentum_yes", "momentum_no"]:
                cursor.execute("""
                    SELECT COUNT(*), SUM(CASE WHEN result='WIN' THEN 1 ELSE 0 END), SUM(pnl)
                    FROM trades WHERE settled = 1 AND strategy = ?
                """, (strategy,))
                row = cursor.fetchone()
                if row[0] > 0:
                    print(f"  {strategy}: {row[0]} trades, {row[1]/row[0]*100:.1f}% win, ${row[2] or 0:+.2f}")

            conn.close()

        except Exception as e:
            print(f"  (Could not load all-time stats: {e})")


def main():
    parser = argparse.ArgumentParser(
        description="Paper trade 15-minute momentum strategies"
    )

    parser.add_argument(
        "--capital",
        type=float,
        default=1000,
        help="Starting capital (default: $1000)"
    )

    parser.add_argument(
        "--size",
        type=float,
        default=10,
        help="Position size per trade (default: $10)"
    )

    parser.add_argument(
        "--interval",
        type=int,
        default=15,
        help="Check interval in seconds (default: 15)"
    )

    parser.add_argument(
        "--db",
        type=str,
        default="data/paper_trades_15m.db",
        help="Database path for trade logging"
    )

    args = parser.parse_args()

    trader = MomentumPaperTrader(
        capital=args.capital,
        position_size=args.size,
        db_path=args.db
    )

    trader.run(interval=args.interval)


if __name__ == "__main__":
    main()
