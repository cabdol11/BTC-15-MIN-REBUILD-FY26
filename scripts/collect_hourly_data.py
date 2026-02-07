#!/usr/bin/env python3
"""
KXBTCD Hourly Data Collector

Collects historical data for hourly Bitcoin strike markets:
- Multiple strike prices per hourly event
- BTC price snapshots
- Kalshi market prices for each strike
- Settlement outcomes

This provides data on:
- How often BTC moves ±$500, ±$1000 in an hour
- Implied vs realized volatility
- Edge at different strike distances

Usage:
    python scripts/collect_hourly_data.py
    python scripts/collect_hourly_data.py --db data/hourly_markets.db
"""
import argparse
import sqlite3
import time
import requests
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, List
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.data.price_feed import PriceFeed


class KXBTCDClient:
    """Client for fetching KXBTCD hourly strike market data"""

    SERIES_TICKER = "KXBTCD"

    def __init__(self):
        self.session = requests.Session()
        self.base_url = "https://api.elections.kalshi.com/trade-api/v2"
        self.last_api_error = False  # Track API failures

    def get_active_events(self, limit: int = 3) -> tuple:
        """Get currently open hourly events. Returns (events, success)."""
        try:
            response = self.session.get(
                f"{self.base_url}/events",
                params={
                    "series_ticker": self.SERIES_TICKER,
                    "status": "open",
                    "limit": limit
                }
            )
            response.raise_for_status()
            self.last_api_error = False
            return response.json().get("events", []), True
        except Exception as e:
            if "429" in str(e):
                self.last_api_error = True
                # Don't print every 429 - too noisy
            else:
                print(f"Error fetching KXBTCD events: {e}")
                self.last_api_error = True
            return [], False

    def get_markets_for_event(self, event_ticker: str) -> tuple:
        """Get all strike markets for an event. Returns (markets, success)."""
        try:
            response = self.session.get(
                f"{self.base_url}/markets",
                params={"event_ticker": event_ticker, "limit": 50}
            )
            response.raise_for_status()
            self.last_api_error = False
            return response.json().get("markets", []), True
        except Exception as e:
            if "429" in str(e):
                self.last_api_error = True
            else:
                print(f"Error fetching markets for {event_ticker}: {e}")
                self.last_api_error = True
            return [], False

    def get_nearest_strikes(self, btc_price: float, limit: int = 5) -> List[Dict]:
        """
        Get markets with strikes nearest to current BTC price.

        Returns the N strikes above and N strikes below current price.
        """
        events, success = self.get_active_events(limit=1)
        if not events or not success:
            return []

        # Get all markets for nearest event
        event_ticker = events[0]["event_ticker"]
        markets, success = self.get_markets_for_event(event_ticker)

        if not markets or not success:
            return []

        # Filter to active markets with valid strikes
        valid_markets = [
            m for m in markets
            if m.get("status") == "active" and m.get("floor_strike", 0) > 0
        ]

        # Sort by distance from current price
        valid_markets.sort(key=lambda m: abs(m["floor_strike"] - btc_price))

        return valid_markets[:limit * 2]  # N above + N below


class HourlyDataCollector:
    """
    Collects KXBTCD hourly market data for statistical analysis.

    Stores:
    - Event metadata (event_ticker, settlement time)
    - Strike markets within each event
    - Snapshots of BTC price and market prices
    - Settlement outcomes for each strike
    """

    def __init__(self, db_path: str = "data/hourly_markets.db"):
        self.db_path = db_path
        self.market_client = KXBTCDClient()
        self.price_feed = PriceFeed()

        # Ensure data directory exists
        os.makedirs(os.path.dirname(db_path), exist_ok=True)

        # Initialize database
        self._init_db()

        # Track current event
        self.current_event_ticker: Optional[str] = None
        self.current_event_id: Optional[int] = None

    def _init_db(self):
        """Initialize SQLite database with schema"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        # Events table - one row per hourly event
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_ticker TEXT UNIQUE NOT NULL,
                title TEXT,
                settlement_time TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Strike markets table - one row per strike within an event
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS strike_markets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                ticker TEXT UNIQUE NOT NULL,
                strike_price REAL NOT NULL,

                -- Settlement outcome (filled after event settles)
                settled INTEGER DEFAULT 0,
                settlement_btc_price REAL,
                settled_yes INTEGER,  -- 1 if BTC >= strike, 0 if not

                FOREIGN KEY (event_id) REFERENCES events(id)
            )
        """)

        # Snapshots table - price data for strikes over time
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS strike_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strike_market_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                minutes_left REAL NOT NULL,

                -- BTC price
                btc_price REAL NOT NULL,
                distance_from_strike REAL NOT NULL,  -- (btc - strike) / strike

                -- Kalshi market data
                yes_bid REAL,
                yes_ask REAL,
                implied_prob REAL,  -- Market's implied probability

                -- HTF context
                htf_bias TEXT,

                FOREIGN KEY (strike_market_id) REFERENCES strike_markets(id)
            )
        """)

        # Index for faster queries
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_strike_snapshots
            ON strike_snapshots(strike_market_id, minutes_left)
        """)

        conn.commit()
        conn.close()

    def _get_or_create_event(self, event: Dict) -> int:
        """Get existing event ID or create new event record"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        event_ticker = event.get("event_ticker")

        # Check if event exists
        cursor.execute("SELECT id FROM events WHERE event_ticker = ?", (event_ticker,))
        row = cursor.fetchone()

        if row:
            event_id = row[0]
        else:
            # Parse settlement time from event
            close_time = event.get("close_time", "")

            cursor.execute("""
                INSERT INTO events (event_ticker, title, settlement_time)
                VALUES (?, ?, ?)
            """, (
                event_ticker,
                event.get("title", ""),
                close_time
            ))
            event_id = cursor.lastrowid
            conn.commit()

        conn.close()
        return event_id

    def _get_or_create_strike_market(self, event_id: int, market: Dict) -> int:
        """Get existing strike market ID or create new record"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        ticker = market.get("ticker")

        cursor.execute("SELECT id FROM strike_markets WHERE ticker = ?", (ticker,))
        row = cursor.fetchone()

        if row:
            market_id = row[0]
        else:
            cursor.execute("""
                INSERT INTO strike_markets (event_id, ticker, strike_price)
                VALUES (?, ?, ?)
            """, (
                event_id,
                ticker,
                market.get("floor_strike", 0)
            ))
            market_id = cursor.lastrowid
            conn.commit()

        conn.close()
        return market_id

    def _record_snapshot(
        self,
        strike_market_id: int,
        market: Dict,
        btc_price: float,
        minutes_left: float,
        htf_bias: Optional[str] = None
    ):
        """Record a price snapshot for a strike market"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        strike = market.get("floor_strike", 0)
        distance = (btc_price - strike) / strike if strike > 0 else 0

        # Calculate implied probability from YES bid/ask
        yes_bid = market.get("yes_bid", 0) / 100  # Convert from cents
        yes_ask = market.get("yes_ask", 100) / 100
        implied_prob = (yes_bid + yes_ask) / 2 if yes_bid > 0 else yes_ask / 2

        cursor.execute("""
            INSERT INTO strike_snapshots (
                strike_market_id, timestamp, minutes_left,
                btc_price, distance_from_strike,
                yes_bid, yes_ask, implied_prob, htf_bias
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            strike_market_id,
            datetime.now(timezone.utc).isoformat(),
            minutes_left,
            btc_price,
            distance,
            yes_bid,
            yes_ask,
            implied_prob,
            htf_bias
        ))

        conn.commit()
        conn.close()

    def _record_settlements(self, event_id: int, settlement_price: float):
        """Record settlement outcomes for all strikes in an event"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        # Get all unsettled strikes for this event
        cursor.execute("""
            SELECT id, strike_price FROM strike_markets
            WHERE event_id = ? AND settled = 0
        """, (event_id,))

        for market_id, strike_price in cursor.fetchall():
            settled_yes = 1 if settlement_price >= strike_price else 0

            cursor.execute("""
                UPDATE strike_markets SET
                    settled = 1,
                    settlement_btc_price = ?,
                    settled_yes = ?
                WHERE id = ?
            """, (settlement_price, settled_yes, market_id))

        conn.commit()
        conn.close()

    def run(self, interval: int = 30, num_strikes: int = 5):
        """
        Main data collection loop.

        Args:
            interval: Seconds between snapshots
            num_strikes: Number of strikes above/below to track
        """
        print("=" * 60)
        print("KXBTCD HOURLY DATA COLLECTOR")
        print("=" * 60)
        print(f"Database: {self.db_path}")
        print(f"Snapshot interval: {interval} seconds")
        print(f"Tracking: {num_strikes} nearest strikes above/below spot")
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

                # Get current BTC price
                btc_price = self.price_feed.get_btc_price()
                if not btc_price:
                    print(f"[{now.strftime('%H:%M:%S')}] Failed to get BTC price")
                    time.sleep(interval)
                    continue

                # Get active events
                events, events_success = self.market_client.get_active_events(limit=5)
                if not events_success:
                    # API rate limited - keep current event, don't change anything
                    print(f"[{now.strftime('%H:%M:%S')}] API rate limited, waiting...")
                    time.sleep(interval * 2)  # Wait longer on rate limit
                    continue

                if not events:
                    print(f"[{now.strftime('%H:%M:%S')}] No active KXBTCD events")
                    time.sleep(interval)
                    continue

                # Sort events by close_time to get soonest first
                # Need to get close_time from markets since events don't have it
                events_with_close = []
                api_failed = False
                for evt in events:
                    evt_ticker = evt.get("event_ticker")
                    markets, markets_success = self.market_client.get_markets_for_event(evt_ticker)
                    if not markets_success:
                        api_failed = True
                        break  # Don't continue if API is failing
                    if markets and markets[0].get("close_time"):
                        evt["close_time"] = markets[0]["close_time"]
                        events_with_close.append(evt)

                if api_failed:
                    # API rate limited - keep current event, don't change anything
                    print(f"[{now.strftime('%H:%M:%S')}] API rate limited, keeping current event...")
                    time.sleep(interval * 2)
                    continue

                if not events_with_close:
                    print(f"[{now.strftime('%H:%M:%S')}] No events with close times")
                    time.sleep(interval)
                    continue

                # Sort by close time (soonest first)
                events_with_close.sort(key=lambda e: e.get("close_time", "9999"))

                # Process soonest event
                event = events_with_close[0]
                event_ticker = event.get("event_ticker")

                # Check for event transition - only if we have a VALID new event
                if self.current_event_ticker != event_ticker:
                    # Verify the new event is actually closer (not an API glitch)
                    # Only record settlement if the current event's close time has passed
                    if self.current_event_id:
                        # Get current time in UTC
                        now_utc = datetime.now(timezone.utc)
                        # Parse the new event's close time
                        new_close = event.get("close_time", "")
                        if new_close:
                            new_close_dt = datetime.fromisoformat(new_close.replace("Z", "+00:00"))
                            # Only transition if the new event closes AFTER now (it's the actual next event)
                            if new_close_dt > now_utc:
                                print(f"\n  [Event {self.current_event_ticker} settled]")
                                self._record_settlements(self.current_event_id, btc_price)
                            else:
                                # Skip - this is likely stale data
                                print(f"[{now.strftime('%H:%M:%S')}] Skipping stale event transition")
                                time.sleep(interval)
                                continue

                    # Start tracking new event
                    self.current_event_ticker = event_ticker
                    self.current_event_id = self._get_or_create_event(event)
                    print(f"\n  [New event: {event_ticker}]")

                # Get markets nearest to current price
                markets, markets_success = self.market_client.get_markets_for_event(event_ticker)
                if not markets_success:
                    print(f"[{now.strftime('%H:%M:%S')}] API rate limited fetching markets...")
                    time.sleep(interval * 2)
                    continue

                valid_markets = [
                    m for m in markets
                    if m.get("status") == "active" and m.get("floor_strike", 0) > 0
                ]

                # Sort by distance from current price and take nearest
                valid_markets.sort(key=lambda m: abs(m["floor_strike"] - btc_price))
                nearest_markets = valid_markets[:num_strikes * 2]

                if not nearest_markets:
                    print(f"[{now.strftime('%H:%M:%S')}] No valid strike markets")
                    time.sleep(interval)
                    continue

                # Calculate time left
                close_time_str = event.get("close_time", "")
                if close_time_str:
                    close_time = datetime.fromisoformat(close_time_str.replace("Z", "+00:00"))
                    now_utc = datetime.now(timezone.utc)
                    minutes_left = (close_time - now_utc).total_seconds() / 60
                else:
                    minutes_left = 60  # Default

                # Record snapshots for each strike
                htf_bias = htf_data.get("bias") if htf_data else None

                for market in nearest_markets:
                    strike_market_id = self._get_or_create_strike_market(
                        self.current_event_id, market
                    )
                    self._record_snapshot(
                        strike_market_id, market, btc_price, minutes_left, htf_bias
                    )

                # Display status
                strikes_above = [m for m in nearest_markets if m["floor_strike"] > btc_price]
                strikes_below = [m for m in nearest_markets if m["floor_strike"] <= btc_price]

                print(
                    f"[{now.strftime('%H:%M:%S')}] "
                    f"{event_ticker} | "
                    f"{minutes_left:.0f}m left | "
                    f"BTC ${btc_price:,.0f} | "
                    f"{len(strikes_below)} below / {len(strikes_above)} above"
                )

                time.sleep(interval)

        except KeyboardInterrupt:
            print("\n\nStopping data collection...")
            self._print_summary()

    def _print_summary(self):
        """Print collection summary"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM events")
        event_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_markets")
        market_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_markets WHERE settled = 1")
        settled_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_snapshots")
        snapshot_count = cursor.fetchone()[0]

        conn.close()

        print("\n" + "=" * 60)
        print("DATA COLLECTION SUMMARY")
        print("=" * 60)
        print(f"Total events tracked: {event_count}")
        print(f"Total strike markets: {market_count}")
        print(f"Settled markets: {settled_count}")
        print(f"Price snapshots: {snapshot_count}")
        print(f"Database: {self.db_path}")
        print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Collect KXBTCD hourly market data")
    parser.add_argument(
        "--db",
        type=str,
        default="data/hourly_markets.db",
        help="Path to SQLite database"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        help="Snapshot interval in seconds (default 60, higher = fewer API calls)"
    )
    parser.add_argument(
        "--strikes",
        type=int,
        default=5,
        help="Number of strikes above/below to track"
    )

    args = parser.parse_args()

    collector = HourlyDataCollector(db_path=args.db)
    collector.run(interval=args.interval, num_strikes=args.strikes)


if __name__ == "__main__":
    main()
