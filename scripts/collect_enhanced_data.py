#!/usr/bin/env python3
"""
Enhanced KXBTC15M Data Collector (Simons-Grade)

Collects ALL data required for rigorous quantitative analysis:
- Multi-exchange BTC prices (BRTI approximation)
- Funding rates (market positioning)
- ETH price (correlation)
- Trading session context
- Full Kalshi market data
- Settlement outcomes

Usage:
    python scripts/collect_enhanced_data.py
    python scripts/collect_enhanced_data.py --db data/enhanced_markets.db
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
from src.data.market_data import EnhancedMarketData, MarketContext
from src.data.price_feed import PriceFeed


class EnhancedDataCollector:
    """
    Simons-grade data collector for KXBTC15M markets.

    Captures everything needed for rigorous statistical analysis:
    - Multi-exchange prices for accurate BRTI approximation
    - Funding rates for sentiment/positioning signals
    - Cross-asset data (ETH) for correlation
    - Time-of-day/session context for regime detection
    - Complete Kalshi market data
    """

    def __init__(self, db_path: str = "data/enhanced_markets.db"):
        self.db_path = db_path
        self.market_client = BTC15MClient()
        self.market_data = EnhancedMarketData()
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
        """Initialize SQLite database with comprehensive schema"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        # Markets table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS markets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT UNIQUE NOT NULL,
                event_ticker TEXT,
                reference_price REAL NOT NULL,
                open_time TEXT,
                close_time TEXT,

                -- Settlement outcome
                settled INTEGER DEFAULT 0,
                settlement_price REAL,
                settled_up INTEGER,
                settlement_margin REAL,

                -- Multi-exchange settlement prices (for BRTI comparison)
                settle_coinbase REAL,
                settle_kraken REAL,
                settle_bitstamp REAL,
                settle_gemini REAL,
                settle_median REAL,
                settle_spread REAL,

                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Enhanced snapshots table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                minutes_left REAL NOT NULL,

                -- Multi-exchange BTC prices
                btc_coinbase REAL,
                btc_kraken REAL,
                btc_bitstamp REAL,
                btc_gemini REAL,
                btc_median REAL,
                btc_spread REAL,
                price_vs_ref REAL,

                -- Kalshi market data
                yes_bid REAL,
                yes_ask REAL,
                no_bid REAL,
                no_ask REAL,
                implied_prob REAL,
                kalshi_spread REAL,
                volume INTEGER,

                -- ETH correlation data
                eth_price REAL,
                eth_btc_ratio REAL,

                -- Funding rate (sentiment)
                funding_rate REAL,
                funding_sentiment TEXT,

                -- Time context
                hour_utc INTEGER,
                trading_session TEXT,
                is_weekend INTEGER,

                -- HTF momentum
                htf_1h_change REAL,
                htf_4h_change REAL,
                htf_bias TEXT,

                FOREIGN KEY (market_id) REFERENCES markets(id)
            )
        """)

        # Indices
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_snapshots_market
            ON snapshots(market_id, minutes_left)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_snapshots_session
            ON snapshots(trading_session, hour_utc)
        """)

        conn.commit()
        conn.close()

    def _get_or_create_market(self, market: BTC15MMarket) -> int:
        """Get existing market ID or create new record"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("SELECT id FROM markets WHERE ticker = ?", (market.ticker,))
        row = cursor.fetchone()

        if row:
            market_id = row[0]
        else:
            cursor.execute("""
                INSERT INTO markets (
                    ticker, event_ticker, reference_price,
                    open_time, close_time
                ) VALUES (?, ?, ?, ?, ?)
            """, (
                market.ticker,
                market.event_ticker,
                market.reference_price,
                market.open_time.isoformat() if market.open_time else None,
                market.close_time.isoformat() if market.close_time else None
            ))
            market_id = cursor.lastrowid
            conn.commit()

        conn.close()
        return market_id

    def _record_snapshot(
        self,
        market_id: int,
        market: BTC15MMarket,
        ctx: MarketContext,
        minutes_left: float,
        htf_data: Optional[Dict] = None
    ):
        """Record comprehensive price snapshot"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        btc_median = ctx.btc_prices.median_price or 0
        price_vs_ref = (btc_median - market.reference_price) / market.reference_price if btc_median else 0

        cursor.execute("""
            INSERT INTO snapshots (
                market_id, timestamp, minutes_left,
                btc_coinbase, btc_kraken, btc_bitstamp, btc_gemini,
                btc_median, btc_spread, price_vs_ref,
                yes_bid, yes_ask, no_bid, no_ask,
                implied_prob, kalshi_spread, volume,
                eth_price, eth_btc_ratio,
                funding_rate, funding_sentiment,
                hour_utc, trading_session, is_weekend,
                htf_1h_change, htf_4h_change, htf_bias
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            market_id,
            ctx.timestamp.isoformat(),
            minutes_left,
            ctx.btc_prices.coinbase,
            ctx.btc_prices.kraken,
            ctx.btc_prices.bitstamp,
            ctx.btc_prices.gemini,
            btc_median,
            ctx.btc_prices.spread,
            price_vs_ref,
            market.yes_bid,
            market.yes_ask,
            market.no_bid,
            market.no_ask,
            market.implied_up_prob,
            market.spread,
            market.volume,
            ctx.eth_price,
            ctx.eth_btc_ratio,
            ctx.funding.rate if ctx.funding else None,
            ctx.funding.sentiment if ctx.funding else None,
            ctx.hour_utc,
            ctx.session,
            1 if ctx.is_weekend else 0,
            htf_data.get("h1_change") if htf_data else None,
            htf_data.get("h4_change") if htf_data else None,
            htf_data.get("bias") if htf_data else None
        ))

        conn.commit()
        conn.close()

    def _record_settlement(self, market_id: int, ctx: MarketContext, reference_price: float):
        """Record settlement with multi-exchange price data"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        btc_median = ctx.btc_prices.median_price or 0
        settled_up = 1 if btc_median >= reference_price else 0
        margin = (btc_median - reference_price) / reference_price if btc_median else 0

        cursor.execute("""
            UPDATE markets SET
                settled = 1,
                settlement_price = ?,
                settled_up = ?,
                settlement_margin = ?,
                settle_coinbase = ?,
                settle_kraken = ?,
                settle_bitstamp = ?,
                settle_gemini = ?,
                settle_median = ?,
                settle_spread = ?
            WHERE id = ?
        """, (
            btc_median,
            settled_up,
            margin,
            ctx.btc_prices.coinbase,
            ctx.btc_prices.kraken,
            ctx.btc_prices.bitstamp,
            ctx.btc_prices.gemini,
            btc_median,
            ctx.btc_prices.spread,
            market_id
        ))

        conn.commit()
        conn.close()

        return settled_up, margin

    def run(self, interval: int = 10):
        """Main data collection loop"""
        print("=" * 70)
        print("ENHANCED KXBTC15M DATA COLLECTOR (Simons-Grade)")
        print("=" * 70)
        print(f"Database: {self.db_path}")
        print(f"Snapshot interval: {interval} seconds")
        print()
        print("Data captured per snapshot:")
        print("  - Multi-exchange BTC (Coinbase, Kraken, Bitstamp, Gemini)")
        print("  - Median price (BRTI approximation)")
        print("  - ETH price + ETH/BTC ratio")
        print("  - Funding rate + sentiment")
        print("  - Trading session (ASIA/EUROPE/US)")
        print("  - Kalshi market data")
        print("  - HTF momentum")
        print("=" * 70)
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

                # Get full market context
                ctx = self.market_data.get_full_context()

                if not ctx.btc_price:
                    print(f"[{now.strftime('%H:%M:%S')}] Failed to get BTC price")
                    time.sleep(interval)
                    continue

                # Get current Kalshi market
                market = self.market_client.get_active_market()

                if not market or market.reference_price <= 0:
                    print(f"[{now.strftime('%H:%M:%S')}] No active market")
                    time.sleep(interval)
                    continue

                # Calculate minutes left
                now_utc = datetime.now(timezone.utc)
                minutes_left = (market.close_time - now_utc).total_seconds() / 60

                # Check for market transition
                if self.current_ticker != market.ticker:
                    if self.current_market_id and self.current_ticker and self.current_reference_price:
                        # Record settlement of previous market
                        settled_up, margin = self._record_settlement(
                            self.current_market_id,
                            ctx,
                            self.current_reference_price
                        )
                        result = "UP" if settled_up else "DOWN"
                        print(f"\n  [Market {self.current_ticker} settled {result} ({margin:+.2%})]")

                    # Start tracking new market
                    self.current_ticker = market.ticker
                    self.current_market_id = self._get_or_create_market(market)
                    self.current_reference_price = market.reference_price
                    print(f"\n  [New market: {market.ticker}, ref=${market.reference_price:,.2f}]")

                # Record snapshot
                self._record_snapshot(
                    self.current_market_id,
                    market,
                    ctx,
                    minutes_left,
                    htf_data
                )

                # Display status
                price_vs_ref = (ctx.btc_price - market.reference_price) / market.reference_price
                funding_str = f"F:{ctx.funding.rate*100:.3f}%" if ctx.funding else "F:N/A"

                print(
                    f"[{now.strftime('%H:%M:%S')}] "
                    f"{market.ticker} | "
                    f"{minutes_left:.1f}m | "
                    f"${ctx.btc_price:,.0f} ({price_vs_ref:+.2%}) | "
                    f"P:{market.implied_up_prob:.0%} | "
                    f"{ctx.session} | "
                    f"{funding_str}"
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

        # Session breakdown
        cursor.execute("""
            SELECT trading_session, COUNT(*) FROM snapshots
            GROUP BY trading_session
        """)
        sessions = cursor.fetchall()

        conn.close()

        print("\n" + "=" * 70)
        print("DATA COLLECTION SUMMARY")
        print("=" * 70)
        print(f"Total markets tracked: {market_count}")
        print(f"Settled markets: {settled_count}")
        print(f"Price snapshots: {snapshot_count}")
        print(f"\nBy trading session:")
        for session, count in sessions:
            print(f"  {session}: {count} snapshots")
        print(f"\nDatabase: {self.db_path}")
        print("=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Collect enhanced KXBTC15M data")
    parser.add_argument(
        "--db",
        type=str,
        default="data/enhanced_markets.db",
        help="Path to SQLite database"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=20,
        help="Snapshot interval in seconds (default 20, higher = fewer API calls)"
    )

    args = parser.parse_args()

    collector = EnhancedDataCollector(db_path=args.db)
    collector.run(interval=args.interval)


if __name__ == "__main__":
    main()
