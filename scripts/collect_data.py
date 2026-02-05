#!/usr/bin/env python3
"""
KXBTC15M Data Collector

Collects historical data for statistical analysis:
- Every KXBTC15M market from open to settlement
- BTC price snapshots every 10 seconds
- Kalshi market prices (YES/NO bids/asks)
- Settlement outcomes

Run this continuously to build a dataset for backtesting.

Usage:
    python scripts/collect_data.py
    python scripts/collect_data.py --db data/markets.db
"""
import argparse
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, List
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.btc_15m import BTC15MClient, BTC15MMarket
from src.data.price_feed import PriceFeed


class DataCollector:
    """
    Collects KXBTC15M market data for statistical analysis.

    Stores:
    - Market metadata (ticker, reference price, settlement time)
    - Price snapshots every 10 seconds (BTC price, YES/NO prices, implied prob)
    - Settlement outcomes (final price, result)
    - Higher timeframe context (1h/4h momentum at various points)
    """

    def __init__(self, db_path: str = "data/markets.db"):
        self.db_path = db_path
        self.market_client = BTC15MClient()
        self.price_feed = PriceFeed()

        # Ensure data directory exists
        os.makedirs(os.path.dirname(db_path), exist_ok=True)

        # Initialize database
        self._init_db()

        # Track current market
        self.current_market_id: Optional[int] = None
        self.current_ticker: Optional[str] = None
        self.current_reference_price: Optional[float] = None

    def _init_db(self):
        """Initialize SQLite database with schema"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        # Markets table - one row per 15-minute market
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS markets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT UNIQUE NOT NULL,
                event_ticker TEXT,
                reference_price REAL NOT NULL,
                open_time TEXT,
                close_time TEXT,
                settlement_time TEXT,

                -- Settlement outcome (filled after market closes)
                settled INTEGER DEFAULT 0,
                settlement_price REAL,
                settled_up INTEGER,  -- 1 if price >= reference, 0 if not
                settlement_margin REAL,  -- (settlement_price - reference) / reference

                -- Metadata
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Snapshots table - price data every ~10 seconds
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                minutes_left REAL NOT NULL,

                -- BTC price data
                btc_price REAL NOT NULL,
                price_vs_ref REAL NOT NULL,  -- (btc - ref) / ref

                -- Kalshi market data
                yes_bid REAL,
                yes_ask REAL,
                no_bid REAL,
                no_ask REAL,
                implied_prob REAL,  -- Market's implied UP probability
                spread REAL,
                volume INTEGER,

                -- Higher timeframe context (sampled periodically)
                htf_1h_change REAL,
                htf_4h_change REAL,
                htf_bias TEXT,  -- UP, DOWN, NEUTRAL

                FOREIGN KEY (market_id) REFERENCES markets(id)
            )
        """)

        # Index for faster queries
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_snapshots_market
            ON snapshots(market_id, minutes_left)
        """)

        conn.commit()
        conn.close()

    def _get_or_create_market(self, market: BTC15MMarket) -> int:
        """Get existing market ID or create new market record"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        # Check if market exists
        cursor.execute("SELECT id FROM markets WHERE ticker = ?", (market.ticker,))
        row = cursor.fetchone()

        if row:
            market_id = row[0]
        else:
            # Create new market record
            cursor.execute("""
                INSERT INTO markets (
                    ticker, event_ticker, reference_price,
                    open_time, close_time, settlement_time
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (
                market.ticker,
                market.event_ticker,
                market.reference_price,
                market.open_time.isoformat() if market.open_time else None,
                market.close_time.isoformat() if market.close_time else None,
                market.settlement_time.isoformat() if market.settlement_time else None
            ))
            market_id = cursor.lastrowid
            conn.commit()

        conn.close()
        return market_id

    def _record_snapshot(
        self,
        market_id: int,
        market: BTC15MMarket,
        btc_price: float,
        minutes_left: float,
        htf_data: Optional[Dict] = None
    ):
        """Record a price snapshot"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        price_vs_ref = (btc_price - market.reference_price) / market.reference_price

        cursor.execute("""
            INSERT INTO snapshots (
                market_id, timestamp, minutes_left,
                btc_price, price_vs_ref,
                yes_bid, yes_ask, no_bid, no_ask,
                implied_prob, spread, volume,
                htf_1h_change, htf_4h_change, htf_bias
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            market_id,
            datetime.now(timezone.utc).isoformat(),
            minutes_left,
            btc_price,
            price_vs_ref,
            market.yes_bid,
            market.yes_ask,
            market.no_bid,
            market.no_ask,
            market.implied_up_prob,
            market.spread,
            market.volume,
            htf_data.get("h1_change") if htf_data else None,
            htf_data.get("h4_change") if htf_data else None,
            htf_data.get("bias") if htf_data else None
        ))

        conn.commit()
        conn.close()

    def _record_settlement(self, market_id: int, settlement_price: float, reference_price: float):
        """Record market settlement outcome"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        settled_up = 1 if settlement_price >= reference_price else 0
        margin = (settlement_price - reference_price) / reference_price

        cursor.execute("""
            UPDATE markets SET
                settled = 1,
                settlement_price = ?,
                settled_up = ?,
                settlement_margin = ?
            WHERE id = ?
        """, (settlement_price, settled_up, margin, market_id))

        conn.commit()
        conn.close()

        return settled_up, margin

    def run(self, interval: int = 10):
        """Main data collection loop"""
        print("=" * 60)
        print("KXBTC15M DATA COLLECTOR")
        print("=" * 60)
        print(f"Database: {self.db_path}")
        print(f"Snapshot interval: {interval} seconds")
        print("=" * 60)
        print("\nCollecting data... Press Ctrl+C to stop.\n")

        last_htf_update = None
        htf_data = None

        try:
            while True:
                now = datetime.now()

                # Update HTF data every 2 minutes
                if last_htf_update is None or (now - last_htf_update).seconds >= 120:
                    try:
                        htf_data = self.price_feed.calculate_htf_momentum()
                        last_htf_update = now
                    except:
                        pass

                # Get current market
                market = self.market_client.get_active_market()

                if not market or market.reference_price <= 0:
                    print(f"[{now.strftime('%H:%M:%S')}] No active market")
                    time.sleep(interval)
                    continue

                # Get current BTC price
                btc_price = self.price_feed.get_btc_price()
                if not btc_price:
                    time.sleep(interval)
                    continue

                # Calculate minutes left
                now_utc = datetime.now(timezone.utc)
                minutes_left = (market.close_time - now_utc).total_seconds() / 60

                # Check for market transition
                if self.current_ticker != market.ticker:
                    # New market - check if previous market settled
                    if self.current_market_id and self.current_ticker and self.current_reference_price:
                        # Record settlement of previous market using STORED reference price
                        print(f"\n  [Market {self.current_ticker} settled]")
                        self._record_settlement(
                            self.current_market_id,
                            btc_price,
                            self.current_reference_price
                        )

                    # Start tracking new market
                    self.current_ticker = market.ticker
                    self.current_market_id = self._get_or_create_market(market)
                    self.current_reference_price = market.reference_price
                    print(f"\n  [New market: {market.ticker}, ref=${market.reference_price:,.2f}]")

                # Record snapshot
                self._record_snapshot(
                    self.current_market_id,
                    market,
                    btc_price,
                    minutes_left,
                    htf_data
                )

                # Display status
                price_vs_ref = (btc_price - market.reference_price) / market.reference_price
                print(
                    f"[{now.strftime('%H:%M:%S')}] "
                    f"{market.ticker} | "
                    f"{minutes_left:.1f}m left | "
                    f"BTC ${btc_price:,.0f} ({price_vs_ref:+.2%}) | "
                    f"Prob {market.implied_up_prob:.0%} UP"
                )

                time.sleep(interval)

        except KeyboardInterrupt:
            print("\n\nStopping data collection...")
            self._print_summary()

    def _print_summary(self):
        """Print collection summary"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM markets")
        market_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM markets WHERE settled = 1")
        settled_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM snapshots")
        snapshot_count = cursor.fetchone()[0]

        conn.close()

        print("\n" + "=" * 60)
        print("DATA COLLECTION SUMMARY")
        print("=" * 60)
        print(f"Total markets tracked: {market_count}")
        print(f"Settled markets: {settled_count}")
        print(f"Price snapshots: {snapshot_count}")
        print(f"Database: {self.db_path}")
        print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Collect KXBTC15M market data")
    parser.add_argument(
        "--db",
        type=str,
        default="data/markets.db",
        help="Path to SQLite database"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=10,
        help="Snapshot interval in seconds"
    )

    args = parser.parse_args()

    collector = DataCollector(db_path=args.db)
    collector.run(interval=args.interval)


if __name__ == "__main__":
    main()
