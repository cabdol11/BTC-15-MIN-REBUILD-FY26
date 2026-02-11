#!/usr/bin/env python3
"""
Multi-Asset 15-Minute Market Data Collector

Collects snapshots and settlement outcomes for BTC, ETH, and SOL
15-minute up/down markets simultaneously. Records ALL momentum levels
(no threshold filter) so we can retroactively find optimal thresholds.

Database: data/multi_asset_15m.db

Usage:
    python scripts/collect_multi_asset_15m.py
    python scripts/collect_multi_asset_15m.py --interval 20 --db data/multi_asset_15m.db
"""
import argparse
import sqlite3
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.crypto_15m import (
    AssetConfig, ALL_CONFIGS, Crypto15MClient, Crypto15MMarket,
    parse_crypto15m_market
)
from src.data.multi_asset_prices import MultiAssetPriceData, MultiExchangePrice


class MultiAssetCollector:
    """
    Collects 15-minute market data for BTC, ETH, and SOL.

    For each asset:
    - Discovers active events/markets
    - Takes snapshots of market prices + multi-exchange spot prices
    - Tracks market lifecycle (open -> active -> settled)
    - Records settlement outcomes for backtesting
    """

    def __init__(self, db_path: str = "data/multi_asset_15m.db"):
        self.db_path = db_path
        self.price_data = MultiAssetPriceData()

        # One client per asset
        self.clients: Dict[str, Crypto15MClient] = {}
        for symbol, config in ALL_CONFIGS.items():
            self.clients[symbol] = Crypto15MClient(config)

        # Track known markets to detect new ones and settlements
        self.known_markets: Dict[str, Dict] = {}  # ticker -> market info

        self._init_db()

    def _init_db(self):
        """Create database schema"""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()

        c.execute("""
            CREATE TABLE IF NOT EXISTS markets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset TEXT NOT NULL,
                ticker TEXT UNIQUE NOT NULL,
                event_ticker TEXT NOT NULL,
                reference_price REAL NOT NULL,
                open_time TEXT,
                close_time TEXT,
                first_seen TEXT NOT NULL,

                -- Settlement
                settled INTEGER DEFAULT 0,
                settlement_time TEXT,
                settlement_price REAL,
                went_up INTEGER,

                -- Market metadata
                volume_at_close INTEGER,
                liquidity_at_close REAL
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                minutes_left REAL,

                -- Multi-exchange prices
                coinbase_price REAL,
                kraken_price REAL,
                bitstamp_price REAL,
                gemini_price REAL,
                median_price REAL,
                exchange_spread REAL,

                -- Price vs reference (key metric for momentum)
                price_vs_ref REAL,

                -- Kalshi market data
                yes_bid REAL,
                yes_ask REAL,
                no_bid REAL,
                no_ask REAL,
                implied_prob REAL,
                spread REAL,
                volume INTEGER,
                open_interest INTEGER,

                FOREIGN KEY (market_id) REFERENCES markets(id)
            )
        """)

        c.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_market ON snapshots(market_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_markets_asset ON markets(asset)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_markets_settled ON markets(settled)")

        conn.commit()
        conn.close()

    def _get_or_create_market(self, conn: sqlite3.Connection, market: Crypto15MMarket) -> int:
        """Get existing market ID or create new one"""
        c = conn.cursor()
        c.execute("SELECT id FROM markets WHERE ticker = ?", (market.ticker,))
        row = c.fetchone()
        if row:
            return row[0]

        c.execute("""
            INSERT INTO markets (asset, ticker, event_ticker, reference_price,
                                 open_time, close_time, first_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            market.asset,
            market.ticker,
            market.event_ticker,
            market.reference_price,
            market.open_time.isoformat() if market.open_time else None,
            market.close_time.isoformat() if market.close_time else None,
            datetime.now(timezone.utc).isoformat()
        ))
        conn.commit()
        return c.lastrowid

    def _save_snapshot(
        self,
        conn: sqlite3.Connection,
        market_id: int,
        market: Crypto15MMarket,
        prices: MultiExchangePrice,
        minutes_left: float
    ):
        """Save a single snapshot"""
        median = prices.median_price
        price_vs_ref = None
        if median and market.reference_price > 0:
            price_vs_ref = (median - market.reference_price) / market.reference_price

        c = conn.cursor()
        c.execute("""
            INSERT INTO snapshots (
                market_id, timestamp, minutes_left,
                coinbase_price, kraken_price, bitstamp_price, gemini_price,
                median_price, exchange_spread, price_vs_ref,
                yes_bid, yes_ask, no_bid, no_ask,
                implied_prob, spread, volume, open_interest
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            market_id,
            datetime.now(timezone.utc).isoformat(),
            minutes_left,
            prices.coinbase,
            prices.kraken,
            prices.bitstamp,
            prices.gemini,
            median,
            prices.spread,
            price_vs_ref,
            market.yes_bid,
            market.yes_ask,
            market.no_bid,
            market.no_ask,
            market.implied_up_prob,
            market.spread,
            market.volume,
            market.open_interest
        ))
        conn.commit()

    def _settle_market(
        self,
        conn: sqlite3.Connection,
        ticker: str,
        settlement_price: float,
        reference_price: float,
        volume: int,
        liquidity: float
    ):
        """Mark a market as settled"""
        went_up = 1 if settlement_price >= reference_price else 0
        c = conn.cursor()
        c.execute("""
            UPDATE markets SET
                settled = 1,
                settlement_time = ?,
                settlement_price = ?,
                went_up = ?,
                volume_at_close = ?,
                liquidity_at_close = ?
            WHERE ticker = ? AND settled = 0
        """, (
            datetime.now(timezone.utc).isoformat(),
            settlement_price,
            went_up,
            volume,
            liquidity,
            ticker
        ))
        conn.commit()

    def collect_cycle(self):
        """Run one collection cycle for all assets"""
        now = datetime.now(timezone.utc)
        now_str = now.strftime("%H:%M:%S")

        # Fetch all prices once (saves API calls)
        all_prices = self.price_data.get_all_prices()

        conn = sqlite3.connect(self.db_path)
        active_count = 0
        settled_count = 0

        for i, (symbol, client) in enumerate(self.clients.items()):
            config = ALL_CONFIGS[symbol]
            prices = all_prices.get(symbol)
            if not prices or not prices.median_price:
                continue

            # Stagger API calls between assets to avoid rate limits
            if i > 0:
                time.sleep(0.5)

            # Get open events
            try:
                events = client.get_events(status="open", limit=5)
            except Exception as e:
                print(f"  [{now_str}] {symbol}: Error getting events: {e}")
                continue

            # Process each event's markets
            current_tickers = set()
            for event in events:
                event_ticker = event["event_ticker"]
                raw_markets = client.get_market_raw(event_ticker)
                time.sleep(0.1)  # Rate limit protection

                for m_data in raw_markets:
                    market = parse_crypto15m_market(m_data, symbol)
                    if market.reference_price <= 0:
                        continue

                    current_tickers.add(market.ticker)
                    market_id = self._get_or_create_market(conn, market)

                    # Calculate minutes left
                    minutes_left = (market.close_time - now).total_seconds() / 60

                    # Save snapshot
                    self._save_snapshot(conn, market_id, market, prices, minutes_left)
                    active_count += 1

                    # Track for settlement detection
                    self.known_markets[market.ticker] = {
                        "asset": symbol,
                        "reference_price": market.reference_price,
                        "close_time": market.close_time,
                        "volume": market.volume,
                        "liquidity": market.liquidity
                    }

            # Check for settlements: markets we were tracking that are no longer open
            for ticker, info in list(self.known_markets.items()):
                if info["asset"] != symbol:
                    continue
                if ticker not in current_tickers and info["close_time"] <= now:
                    # Market has settled
                    median = prices.median_price
                    if median:
                        self._settle_market(
                            conn, ticker, median,
                            info["reference_price"],
                            info["volume"],
                            info["liquidity"]
                        )
                        settled_count += 1
                        direction = "UP" if median >= info["reference_price"] else "DOWN"
                        margin = (median - info["reference_price"]) / info["reference_price"]
                        print(f"  [{now_str}] {symbol} SETTLED: {ticker} -> {direction} ({margin:+.3%})")
                    del self.known_markets[ticker]

        conn.close()

        # Status line
        stats = self._get_stats()
        print(
            f"[{now_str}] "
            f"Active: {active_count} | "
            f"Settled this cycle: {settled_count} | "
            f"DB: {stats['total_markets']} markets, {stats['total_snapshots']} snapshots, "
            f"{stats['settled_markets']} settled"
        )

    def _get_stats(self) -> Dict:
        """Get database statistics"""
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()

        c.execute("SELECT COUNT(*) FROM markets")
        total_markets = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM snapshots")
        total_snapshots = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM markets WHERE settled = 1")
        settled_markets = c.fetchone()[0]

        conn.close()
        return {
            "total_markets": total_markets,
            "total_snapshots": total_snapshots,
            "settled_markets": settled_markets
        }

    def run(self, interval: int = 20):
        """Main collection loop"""
        print("=" * 70)
        print("MULTI-ASSET 15-MINUTE DATA COLLECTOR")
        print("=" * 70)
        print(f"Assets: {', '.join(ALL_CONFIGS.keys())}")
        print(f"Interval: {interval}s")
        print(f"Database: {self.db_path}")
        print()

        # Show current prices
        all_prices = self.price_data.get_all_prices()
        for symbol, prices in all_prices.items():
            if prices.median_price:
                n_sources = len(prices.available_prices)
                print(f"  {symbol}: ${prices.median_price:,.2f} ({n_sources} exchanges)")
            else:
                print(f"  {symbol}: NO PRICE DATA")

        print()
        print("Collecting... (Ctrl+C to stop)")
        print("=" * 70)

        try:
            while True:
                try:
                    self.collect_cycle()
                except Exception as e:
                    print(f"  [ERROR] Collection cycle failed: {e}")
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n\nStopping collector...")
            stats = self._get_stats()
            print(f"\nFinal stats:")
            print(f"  Markets: {stats['total_markets']}")
            print(f"  Snapshots: {stats['total_snapshots']}")
            print(f"  Settled: {stats['settled_markets']}")

            # Per-asset breakdown
            conn = sqlite3.connect(self.db_path)
            c = conn.cursor()
            for symbol in ALL_CONFIGS:
                c.execute(
                    "SELECT COUNT(*), SUM(settled) FROM markets WHERE asset = ?",
                    (symbol,)
                )
                row = c.fetchone()
                total = row[0] or 0
                settled = row[1] or 0
                print(f"  {symbol}: {total} markets ({settled} settled)")
            conn.close()


def main():
    parser = argparse.ArgumentParser(
        description="Collect multi-asset 15-minute market data"
    )
    parser.add_argument(
        "--interval", type=int, default=20,
        help="Collection interval in seconds (default: 20)"
    )
    parser.add_argument(
        "--db", type=str, default="data/multi_asset_15m.db",
        help="Database path (default: data/multi_asset_15m.db)"
    )
    args = parser.parse_args()

    collector = MultiAssetCollector(db_path=args.db)
    collector.run(interval=args.interval)


if __name__ == "__main__":
    main()
