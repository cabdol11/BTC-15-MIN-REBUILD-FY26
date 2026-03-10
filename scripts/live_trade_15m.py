#!/usr/bin/env python3
"""
LIVE Trader for 15-Minute Counter-Trend Strategy (V2)

IMPORTANT: This script executes REAL trades with REAL money.

Strategy V2 (rebuilt March 2026 based on Feb 17 failure analysis):
- TRIGGER: BTC must be >0.20% above OR below reference price
- DIRECTION: Bet AGAINST the 30-minute BTC trend (mean-reversion)
    Against trend: 86% WR | With trend: 53% WR (from live data analysis)
- VOL FILTER: Skip medium-volatility regime (0.0019-0.0069% std dev)
    Low vol: 91% WR | Medium vol: 35% WR (SKIP) | High vol: 78% WR
- ENTRY CAP: $0.80 hard cap (entries above have negative EV)
- HOLD to settlement (no early exit)

Safety Features:
- Kill switch after 3 consecutive losses (persists across restarts via DB)
- Only 0.20%+ momentum threshold activates signals
- Volatility regime filter blocks dangerous medium-vol markets
- Database logging for all trades and snapshots

Usage:
    python scripts/live_trade_15m.py                    # Live trading
    python scripts/live_trade_15m.py --dry-run          # Show signals without trading
    python scripts/live_trade_15m.py --size 5           # $5 per trade
"""
import argparse
from collections import deque
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, List
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.btc_15m import BTC15MClient, BTC15MMarket
from src.data.market_data import EnhancedMarketData
from src.data.kalshi_client import KalshiClient


class LiveMomentumTrader:
    """
    LIVE trader for validated 15-minute momentum strategy.

    ONLY trades 0.20%+ signals which showed 100% win rate in paper testing.

    All positions held to settlement (no early exit).
    Stop loss feature DISABLED (Feb 8, 2026) due to execution issues.
    """

    MOMENTUM_THRESHOLD = 0.0020  # 0.20% - activation threshold
    STRONG_SIGNAL_THRESHOLD = 0.0025  # 0.25% - signals above this don't use stop loss

    # -------------------------------------------------------------------------
    # FIX 1: Volatility regime filter (Feb 17 analysis — U-shaped WR curve)
    #   LOW  vol (<0.0019% std dev): 91% WR  → TRADE
    #   MED  vol (0.0019-0.0069%):  35% WR  → SKIP (danger zone)
    #   HIGH vol (>0.0069%):        78% WR  → TRADE
    # -------------------------------------------------------------------------
    VOL_LOW_THRESHOLD = 0.000019    # 0.0019% as decimal std dev per 0.5s cycle
    VOL_MED_UPPER     = 0.000069    # 0.0069% as decimal std dev per 0.5s cycle
    VOL_LOOKBACK_COUNT = 60         # ~30s of prices at 0.5s/cycle for vol calc

    # -------------------------------------------------------------------------
    # FIX 2: Counter-trend signal (Feb 17 analysis)
    #   AGAINST 30-min trend: 86% WR  ← use this
    #   WITH    30-min trend: 53% WR
    # -------------------------------------------------------------------------
    TREND_LOOKBACK_MINUTES = 30
    PRICE_HISTORY_MAXLEN   = 4800   # ~40 min of prices at 0.5s/cycle

    def __init__(
        self,
        position_size: float = 10,  # Fixed $10 per trade
        max_consecutive_losses: int = 3,  # Kill switch
        db_path: str = "data/live_trades_15m.db",
        dry_run: bool = False
    ):
        self.position_size = position_size
        self.max_consecutive_losses = max_consecutive_losses
        self.db_path = db_path
        self.dry_run = dry_run

        # Initialize components - KalshiClient first for authenticated requests
        self.kalshi = KalshiClient(use_public_api=False)
        self.market_data = EnhancedMarketData()
        # Pass KalshiClient for authenticated market queries
        self.market_client = BTC15MClient(kalshi_client=self.kalshi)

        # Verify API connection
        self.balance = self._verify_connection()

        # Current position
        self.current_position: Optional[Dict] = None
        self.stop_attempted = False  # Flag to prevent repeated stop attempts
        self._last_cancelled_ticker: Optional[str] = None  # Block re-entry after cancel

        # Session tracking
        self.session_start = datetime.now()
        self.trades: List[Dict] = []
        self.consecutive_losses = 0

        # Initialize database
        self._init_db()

        # Reconcile any unsettled trades from previous sessions
        self._reconcile_unsettled_trades()

        # FIX 4: Restore kill switch state from DB (survives process restarts)
        self._load_kill_switch_state()

        # Cycle counter for periodic balance sync
        self._cycle_count = 0

        # Rolling price history for vol regime + counter-trend calculations
        self._price_history: deque = deque(maxlen=self.PRICE_HISTORY_MAXLEN)

    def _verify_connection(self) -> float:
        """Verify Kalshi API connection and return balance"""
        try:
            balance = self.kalshi.get_balance()
            print(f"Kalshi API connected. Balance: ${balance:.2f}")
            return balance
        except Exception as e:
            print(f"FATAL: Cannot connect to Kalshi API: {e}")
            sys.exit(1)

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

                -- Order details
                order_id TEXT,
                fill_price REAL,

                -- Settlement
                settled INTEGER DEFAULT 0,
                settlement_price REAL,
                settlement_time TEXT,
                result TEXT,
                pnl REAL,

                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Snapshots table - captures every 2-second polling cycle
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,

                -- Market info
                ticker TEXT,
                reference_price REAL,
                minutes_left INTEGER,

                -- Multi-exchange BTC prices
                coinbase_price REAL,
                kraken_price REAL,
                bitstamp_price REAL,
                gemini_price REAL,
                median_price REAL,
                exchange_spread REAL,

                -- Derived metrics
                price_vs_ref REAL,

                -- Kalshi market data
                yes_bid REAL,
                yes_ask REAL,
                no_bid REAL,
                no_ask REAL,
                implied_prob REAL,

                -- Position state
                has_position INTEGER DEFAULT 0,
                position_side TEXT,
                position_contracts INTEGER,

                -- Signal state
                signal TEXT,
                signal_skipped INTEGER DEFAULT 0,
                skip_reason TEXT
            )
        """)

        # Index for faster queries
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_snapshots_timestamp
            ON snapshots(timestamp)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_snapshots_ticker
            ON snapshots(ticker)
        """)

        # Migration: add kalshi_result column if missing
        try:
            cursor.execute("ALTER TABLE trades ADD COLUMN kalshi_result TEXT")
        except sqlite3.OperationalError:
            pass  # Column already exists

        # Migration: add V2 strategy columns to snapshots
        for col_def in ["vol_regime TEXT", "trend_30m REAL"]:
            try:
                cursor.execute(f"ALTER TABLE snapshots ADD COLUMN {col_def}")
            except sqlite3.OperationalError:
                pass

        conn.commit()
        conn.close()

    def _reconcile_unsettled_trades(self):
        """Reconcile unsettled trades from previous sessions using Kalshi's authoritative result."""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT id, ticker, side, contracts, entry_price FROM trades WHERE settled = 0")
        unsettled = cursor.fetchall()
        conn.close()

        if not unsettled:
            return

        print(f"\n--- STARTUP RECONCILIATION: {len(unsettled)} unsettled trade(s) ---")

        for trade_id, ticker, side, contracts, entry_price in unsettled:
            raw = self.kalshi.get_market_raw(ticker)
            if not raw:
                print(f"  [{trade_id}] {ticker}: Could not fetch from API, skipping")
                continue

            status = raw.get("status", "")
            result_field = raw.get("result", "")

            if status == "settled" and result_field:
                # Kalshi has settled this market - determine win/loss
                # result_field is "yes" or "no"
                won = (side == result_field)

                if won:
                    gross = contracts * 1.0
                    fee = gross * 0.007
                    pnl = gross - fee - (contracts * entry_price)
                else:
                    pnl = -(contracts * entry_price)

                result_str = "WIN" if won else "LOSS"
                self._log_trade_settlement(trade_id, 0, result_str, pnl, kalshi_result=result_field)

                print(f"  [{trade_id}] {ticker}: {result_str} (kalshi={result_field}, side={side}, pnl=${pnl:+.2f})")

                if won:
                    self.consecutive_losses = 0
                else:
                    self.consecutive_losses += 1

            elif status == "active":
                # Market still active - check if close_time is in the future
                close_time = self._parse_close_time_from_ticker(ticker)
                if close_time > datetime.now(timezone.utc):
                    print(f"  [{trade_id}] {ticker}: Still active, adopting as current position")
                    self.current_position = {
                        "ticker": ticker,
                        "side": side,
                        "contracts": contracts,
                        "entry_price": entry_price,
                        "entry_time": datetime.now(timezone.utc),
                        "close_time": close_time,
                        "strategy": f"momentum_{side}",
                        "reference_price": raw.get("floor_strike", 0) or 0,
                        "price_vs_ref": 0,
                        "db_id": trade_id,
                    }
                else:
                    print(f"  [{trade_id}] {ticker}: Active but past close_time, will settle soon")
            else:
                print(f"  [{trade_id}] {ticker}: status={status}, result={result_field} - unknown state")

        # Sync balance from Kalshi after reconciliation
        self._sync_balance()
        print("--- RECONCILIATION COMPLETE ---\n")

    def _sync_balance(self):
        """Sync local balance with Kalshi's authoritative balance."""
        if self.dry_run:
            return
        try:
            actual = self.kalshi.get_balance()
            if actual <= 0:
                return  # API error, don't overwrite
            drift = abs(actual - self.balance)
            if drift > 1.00:
                print(f"  BALANCE DRIFT: local=${self.balance:.2f} kalshi=${actual:.2f} (drift=${drift:.2f})")
            self.balance = actual
        except Exception as e:
            print(f"  Balance sync error: {e}")

    def _log_trade_entry(self, trade: Dict) -> int:
        """Log trade entry to database, returns trade ID"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO trades (
                ticker, strategy, side, contracts, entry_price, entry_time,
                btc_price, reference_price, price_vs_ref, implied_prob, minutes_left,
                order_id, fill_price
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            trade["minutes_left"],
            trade.get("order_id"),
            trade.get("fill_price")
        ))

        trade_id = cursor.lastrowid
        conn.commit()
        conn.close()

        return trade_id

    def _log_trade_settlement(self, trade_id: int, settlement_price: float, result: str, pnl: float, kalshi_result: str = None):
        """Log trade settlement to database"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE trades SET
                settled = 1,
                settlement_price = ?,
                settlement_time = ?,
                result = ?,
                pnl = ?,
                kalshi_result = ?
            WHERE id = ?
        """, (
            settlement_price,
            datetime.now(timezone.utc).isoformat(),
            result,
            pnl,
            kalshi_result,
            trade_id
        ))

        conn.commit()
        conn.close()

    def _log_snapshot(
        self,
        market: Optional[BTC15MMarket],
        btc_prices,
        price_vs_ref: Optional[float],
        minutes_left: Optional[int],
        signal: Optional[str] = None,
        signal_skipped: bool = False,
        skip_reason: Optional[str] = None,
        vol_regime: Optional[str] = None,
        trend_30m: Optional[float] = None
    ):
        """Log a 2-second polling snapshot to database"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()

            # Calculate exchange spread
            exchange_spread = None
            if btc_prices:
                prices = [p for p in [btc_prices.coinbase, btc_prices.kraken,
                                      btc_prices.bitstamp, btc_prices.gemini] if p]
                if len(prices) >= 2:
                    exchange_spread = max(prices) - min(prices)

            cursor.execute("""
                INSERT INTO snapshots (
                    timestamp, ticker, reference_price, minutes_left,
                    coinbase_price, kraken_price, bitstamp_price, gemini_price,
                    median_price, exchange_spread, price_vs_ref,
                    yes_bid, yes_ask, no_bid, no_ask, implied_prob,
                    has_position, position_side, position_contracts,
                    signal, signal_skipped, skip_reason,
                    vol_regime, trend_30m
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.now(timezone.utc).isoformat(),
                market.ticker if market else None,
                market.reference_price if market else None,
                minutes_left,
                btc_prices.coinbase if btc_prices else None,
                btc_prices.kraken if btc_prices else None,
                btc_prices.bitstamp if btc_prices else None,
                btc_prices.gemini if btc_prices else None,
                btc_prices.median_price if btc_prices else None,
                exchange_spread,
                price_vs_ref,
                market.yes_bid if market else None,
                market.yes_ask if market else None,
                market.no_bid if market else None,
                market.no_ask if market else None,
                market.implied_up_prob if market else None,
                1 if self.current_position else 0,
                self.current_position["side"] if self.current_position else None,
                self.current_position["contracts"] if self.current_position else None,
                signal,
                1 if signal_skipped else 0,
                skip_reason,
                vol_regime,
                trend_30m
            ))

            conn.commit()
            conn.close()
        except Exception as e:
            # Don't let snapshot logging crash the trader
            pass

    def _check_stop_loss(self, current_btc: float) -> bool:
        """
        Check if signal invalidation stop loss should trigger.

        Returns True if we should exit the position.

        Logic:
        - Only applies to marginal signals (< 0.25%)
        - Triggers when BTC crosses back through reference price
        - YES position: stop if BTC < reference
        - NO position: stop if BTC > reference

        CRITICAL: Only attempts stop ONCE per position to prevent order cascade.
        (Bug fix Feb 8, 2026: Repeated stop attempts caused $372 loss)
        """
        if not self.current_position:
            return False

        # CRITICAL: Only attempt stop ONCE per position
        if self.stop_attempted:
            return False

        pos = self.current_position

        # Only apply stop to marginal signals
        signal_strength = abs(pos["price_vs_ref"])
        if signal_strength >= self.STRONG_SIGNAL_THRESHOLD:
            return False  # Strong signal - let it ride

        ref_price = pos["reference_price"]

        if pos["side"] == "yes":
            # YES position wins if BTC > reference
            # Stop if BTC drops BELOW reference (signal invalidated)
            return current_btc < ref_price
        else:
            # NO position wins if BTC < reference
            # Stop if BTC rises ABOVE reference (signal invalidated)
            return current_btc > ref_price

    def _execute_stop_loss(self, current_btc: float):
        """
        Execute stop loss by selling the position.

        Sells at current market price (which should be ~$0.50 when at reference).

        CRITICAL: Sets stop_attempted flag FIRST to prevent repeated attempts.
        (Bug fix Feb 8, 2026: Repeated stop attempts caused $372 loss)
        """
        if not self.current_position:
            return

        # CRITICAL: Set flag BEFORE any order attempt to prevent cascade
        self.stop_attempted = True

        pos = self.current_position

        print(f"\n  *** STOP LOSS TRIGGERED ***")
        print(f"  Signal strength: {abs(pos['price_vs_ref'])*100:.2f}% (marginal)")
        print(f"  BTC: ${current_btc:,.0f} crossed reference ${pos['reference_price']:,.0f}")

        if self.dry_run:
            print(f"  [DRY RUN] Would sell {pos['contracts']} {pos['side'].upper()}")
            self.current_position = None
            return

        try:
            # Sell the position - price should be around $0.50 at reference crossover
            # Use a limit price slightly below current to ensure fill
            sell_price = 0.45  # Conservative - willing to take $0.45 to exit

            order = self.kalshi.place_order(
                ticker=pos["ticker"],
                side=pos["side"],
                action="sell",
                price=sell_price,
                quantity=pos["contracts"]
            )

            if order and order.status == "executed":
                fill_price = sell_price  # Assume fill at limit
                proceeds = pos["contracts"] * fill_price
                cost = pos["contracts"] * pos["entry_price"]
                pnl = proceeds - cost

                print(f"  STOP EXECUTED: Sold {pos['contracts']} @ ${fill_price:.2f}")
                print(f"  Loss: ${pnl:.2f} (vs ${-cost:.2f} if held to full loss)")
                print(f"  Saved: ${-cost - pnl:.2f}")

                # Update balance
                self.balance += proceeds

                # Log to database
                self._log_trade_settlement(pos["db_id"], current_btc, "STOP", pnl)

                # Count as a loss for kill switch
                self.consecutive_losses += 1

                # Record trade
                self.trades.append({
                    "ticker": pos["ticker"],
                    "strategy": pos["strategy"],
                    "side": pos["side"],
                    "contracts": pos["contracts"],
                    "entry_price": pos["entry_price"],
                    "result": "STOP",
                    "pnl": pnl,
                    "settlement_price": current_btc,
                    "price_vs_ref": pos["price_vs_ref"]
                })

                print(f"  Balance: ${self.balance:.2f}")
                if self.consecutive_losses > 0:
                    print(f"  Consecutive losses: {self.consecutive_losses}/{self.max_consecutive_losses}")

            else:
                print(f"  STOP ORDER FAILED - status: {order.status if order else 'None'}")
                print(f"  Will hold to settlement instead (stop will NOT retry)")
                return  # Don't clear position - will settle normally

        except Exception as e:
            print(f"  STOP ORDER ERROR: {e}")
            print(f"  Will hold to settlement instead (stop will NOT retry)")
            return

        # Clear position
        self.current_position = None

    def run(self, interval: float = 0.5):
        """Main live trading loop.

        With parallel API fetching, each cycle takes ~450-600ms.
        The interval parameter sets a MINIMUM cycle time floor to respect
        rate limits (Gemini: 2/sec, Coinbase: 3/sec).
        Default 0.5s = max ~2 cycles/sec, well within all limits.
        """
        self._print_header()

        try:
            while True:
                # Check kill switch
                if self.consecutive_losses >= self.max_consecutive_losses:
                    print(f"\n*** KILL SWITCH: {self.consecutive_losses} consecutive losses ***")
                    print("Trading halted. Review strategy before continuing.")
                    break

                cycle_start = time.monotonic()
                self._trading_cycle()
                cycle_elapsed = time.monotonic() - cycle_start

                # Dynamic sleep: only sleep if cycle was faster than minimum interval
                remaining = interval - cycle_elapsed
                if remaining > 0:
                    time.sleep(remaining)

        except KeyboardInterrupt:
            print("\n\nShutting down...")
            if self.current_position:
                pos = self.current_position
                print(f"\n  OPEN POSITION (will reconcile on next startup):")
                print(f"    Ticker: {pos['ticker']}")
                print(f"    Side: {pos['side'].upper()}")
                print(f"    Contracts: {pos['contracts']}")
                print(f"    Entry: ${pos['entry_price']:.2f}")
                print(f"    DB ID: {pos.get('db_id', 'N/A')}")
            self._print_summary()

    def _print_header(self):
        """Print startup header"""
        mode = "DRY RUN" if self.dry_run else "LIVE TRADING"
        print("\n" + "=" * 70)
        print(f"15-MINUTE MOMENTUM TRADER - {mode}")
        print("=" * 70)
        print(f"Balance: ${self.balance:.2f}")
        print(f"Position Size: ${self.position_size:.2f} per trade")
        print(f"Kill Switch: {self.max_consecutive_losses} consecutive losses")
        print(f"Started: {self.session_start.strftime('%Y-%m-%d %H:%M:%S')}")
        print()
        print("STRATEGY V2 (counter-trend + volatility regime filter):")
        print(f"  Trigger:   BTC must move >0.20% from reference (activation)")
        print(f"  Direction: BET AGAINST 30-min BTC trend (86% WR vs 53% with-trend)")
        print(f"  Vol filter: Skip medium-vol 0.0019-0.0069% (35% WR danger zone)")
        print(f"  Fallback:  Momentum-following if <30 min of session history")
        print(f"  Entry cap: $0.80 hard cap | Hold all positions to settlement")
        print()
        if not self.dry_run:
            print("*** WARNING: EXECUTING REAL TRADES ***")
        print("Trade database:", self.db_path)
        print("=" * 70)
        print("\nPress Ctrl+C to stop\n")

    def _parse_close_time_from_ticker(self, ticker: str) -> datetime:
        """Parse close time from KXBTC15M ticker. E.g., KXBTC15M-26FEB081600-00 -> 16:00 on Feb 8, 2026"""
        try:
            # Format: KXBTC15M-YYMMMDDTTMM-SS
            # E.g., KXBTC15M-26FEB081600-00
            parts = ticker.split('-')
            if len(parts) >= 2:
                date_time_part = parts[1]  # 26FEB081600
                year = 2000 + int(date_time_part[0:2])  # 26 -> 2026
                month_str = date_time_part[2:5]  # FEB
                day = int(date_time_part[5:7])  # 08
                hour = int(date_time_part[7:9])  # 16
                minute = int(date_time_part[9:11])  # 00

                months = {'JAN': 1, 'FEB': 2, 'MAR': 3, 'APR': 4, 'MAY': 5, 'JUN': 6,
                          'JUL': 7, 'AUG': 8, 'SEP': 9, 'OCT': 10, 'NOV': 11, 'DEC': 12}
                month = months.get(month_str.upper(), 1)

                return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
        except:
            pass
        # Fallback: 1 hour from now (safe default)
        return datetime.now(timezone.utc) + timedelta(hours=1)

    def _sync_position(self, market_ticker: str = None):
        """Sync internal position state with Kalshi's actual positions"""
        if self.dry_run:
            return

        try:
            positions = self.kalshi.get_positions()
            for p in positions:
                ticker = p.get('ticker', '')
                pos_count = p.get('position', 0)

                # Skip if not a KXBTC15M position or no contracts
                if not ticker.startswith('KXBTC15M') or pos_count == 0:
                    continue

                # Skip if we already know about this position
                if self.current_position and self.current_position.get('ticker') == ticker:
                    continue

                # Found a position we don't know about!
                side = 'yes' if pos_count > 0 else 'no'
                contracts = abs(pos_count)
                exposure = p.get('market_exposure', 0) / 100
                entry_price = exposure / contracts if contracts > 0 else 0

                # Parse close time from ticker (don't rely on active market matching)
                close_time = self._parse_close_time_from_ticker(ticker)

                # Skip if market already settled (close time in the past)
                if close_time <= datetime.now(timezone.utc):
                    continue

                # Get reference price from active market if available
                market = self.market_client.get_active_market()
                ref_price = market.reference_price if market and market.ticker == ticker else 0

                print(f"\n  *** SYNCED POSITION FROM KALSHI ***")
                print(f"  Found: {contracts} {side.upper()} on {ticker}")

                self.current_position = {
                    "ticker": ticker,
                    "side": side,
                    "contracts": contracts,
                    "entry_price": entry_price,
                    "entry_time": datetime.now(timezone.utc),
                    "close_time": close_time,
                    "strategy": f"momentum_{side}",
                    "reference_price": ref_price,
                    "price_vs_ref": 0,
                    "btc_price": 0,
                    "implied_prob": 0,
                    "minutes_left": 0,
                }

                # Log to DB if no unsettled trade exists for this ticker
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                cursor.execute("SELECT id FROM trades WHERE ticker = ? AND settled = 0", (ticker,))
                existing = cursor.fetchone()
                conn.close()

                if existing:
                    self.current_position["db_id"] = existing[0]
                else:
                    db_id = self._log_trade_entry(self.current_position)
                    self.current_position["db_id"] = db_id

                return
        except Exception as e:
            # Don't crash on sync errors
            pass

        # If we got here, no ghost position found — safe to clear cancel cooldown
        self._last_cancelled_ticker = None

    def _load_kill_switch_state(self):
        """
        FIX 4: Load consecutive loss count from DB on startup.

        Prevents the kill switch from resetting to zero when the process
        is restarted after hitting it. Reads the last N settled trades from
        the DB and counts trailing losses from the most recent backward.
        """
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute("""
                SELECT result FROM trades
                WHERE settled = 1
                ORDER BY id DESC
                LIMIT ?
            """, (self.max_consecutive_losses,))
            recent = cursor.fetchall()
            conn.close()

            if not recent:
                return

            trailing_losses = 0
            for (result,) in recent:
                if result in ("LOSS", "STOP"):
                    trailing_losses += 1
                else:
                    break  # Hit a win — streak is over

            if trailing_losses > self.consecutive_losses:
                self.consecutive_losses = trailing_losses
                if trailing_losses >= self.max_consecutive_losses:
                    print(f"\n*** KILL SWITCH PRE-ARMED: {trailing_losses} trailing losses from previous sessions ***")
                elif trailing_losses > 0:
                    print(f"  Loaded {trailing_losses} trailing loss(es) from previous session")
        except Exception as e:
            print(f"  Kill switch state load error: {e}")

    # =========================================================================
    # FIX 1 + FIX 2 — Helper methods added March 2026
    # =========================================================================

    def _get_volatility(self) -> float:
        """
        Realized volatility: std dev of recent per-cycle BTC returns.
        Uses last VOL_LOOKBACK_COUNT prices (~30s at 0.5s/cycle).
        """
        prices = [p for _, p in list(self._price_history)[-self.VOL_LOOKBACK_COUNT:]]
        if len(prices) < 5:
            return 0.0
        returns = [(prices[i] - prices[i-1]) / prices[i-1] for i in range(1, len(prices))]
        mean_r = sum(returns) / len(returns)
        variance = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        return variance ** 0.5

    def _classify_vol_regime(self, vol: float) -> str:
        """
        Classify volatility into regime.
        Returns: "low" | "medium" | "high"
        Medium (0.0019-0.0069% std dev) = danger zone (35% WR) — skip it.
        """
        if vol < self.VOL_LOW_THRESHOLD:
            return "low"        # 91% WR — trade
        elif vol < self.VOL_MED_UPPER:
            return "medium"     # 35% WR — SKIP
        else:
            return "high"       # 78% WR — trade

    def _get_trend_30min(self) -> float:
        """
        30-minute BTC price trend as a fractional return.
        Positive = uptrend, negative = downtrend, 0.0 = insufficient history.

        Returns 0.0 if we have less than 25 minutes of data (early session).
        """
        if len(self._price_history) < 10:
            return 0.0
        now_utc = datetime.now(timezone.utc)
        target = now_utc - timedelta(minutes=self.TREND_LOOKBACK_MINUTES)
        history = list(self._price_history)

        # Find price closest to the 30-min-ago timestamp
        best_price = None
        best_diff = float('inf')
        for ts, price in history:
            diff = abs((ts - target).total_seconds())
            if diff < best_diff:
                best_diff = diff
                best_price = price

        # Require a price within 5 minutes of target (session too short otherwise)
        if best_price is None or best_diff > 300:
            return 0.0

        current = history[-1][1]
        return (current - best_price) / best_price

    def _trading_cycle(self):
        """Execute one trading cycle.
        Kalshi market fetch and exchange price fetches run in parallel
        to minimize cycle time (~450ms vs ~2400ms sequential)."""
        now = datetime.now()

        # Periodic balance sync (~every 10 minutes at ~500ms interval = 1200 cycles)
        self._cycle_count += 1
        if self._cycle_count % 1200 == 0:
            self._sync_balance()

        # PARALLEL FETCH: Kalshi market + all exchange prices simultaneously
        # This is the critical optimization — cuts cycle from ~2.4s to ~450ms
        market = None
        btc_prices = None

        with ThreadPoolExecutor(max_workers=2) as pool:
            kalshi_future = pool.submit(self.market_client.get_active_market)
            btc_future = pool.submit(self.market_data.get_multi_exchange_btc_parallel)

            try:
                market = kalshi_future.result(timeout=3.0)
            except Exception:
                market = None

            try:
                btc_prices = btc_future.result(timeout=3.0)
            except Exception:
                from src.data.market_data import MultiExchangePrice
                btc_prices = MultiExchangePrice(
                    timestamp=datetime.now(timezone.utc),
                    coinbase=None, kraken=None, bitstamp=None, gemini=None
                )

        btc_price = btc_prices.median_price or btc_prices.coinbase

        if not btc_price:
            print(f"[{now.strftime('%H:%M:%S')}] Failed to get BTC price")
            self._log_snapshot(None, btc_prices, None, None)
            return

        # Sync with Kalshi's actual positions (catches race conditions)
        if not self.current_position:
            self._sync_position()

        # Check for settlement on open position
        if self.current_position:
            now_utc = datetime.now(timezone.utc)
            if now_utc >= self.current_position["close_time"]:
                self._log_snapshot(None, btc_prices, None, None)
                self._settle_position()
                return

        if not market or market.reference_price <= 0:
            print(f"[{now.strftime('%H:%M:%S')}] No active market")
            self._log_snapshot(None, btc_prices, None, None)
            return

        # Calculate time remaining
        now_utc = datetime.now(timezone.utc)
        minutes_left = int((market.close_time - now_utc).total_seconds() / 60)

        # Calculate price vs reference (btc_price already set above)
        price_vs_ref = (btc_price - market.reference_price) / market.reference_price

        # Display status
        mode = "[DRY]" if self.dry_run else "[LIVE]"
        status = f"{mode} [{now.strftime('%H:%M:%S')}] {market.ticker} | "
        status += f"{minutes_left}m | "
        status += f"BTC ${btc_price:,.0f} ({price_vs_ref:+.2%}) | "
        status += f"P:{market.implied_up_prob:.0%}"

        if self.current_position:
            pos = self.current_position
            status += f" | HOLDING {pos['contracts']} {pos['side'].upper()}"

        print(status)

        # If we have a position, just wait for settlement
        if self.current_position:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left)
            return

        # Block re-entry after a cancelled resting order until _sync_position confirms clean
        if self._last_cancelled_ticker == market.ticker:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal_skipped=True, skip_reason="cancel_cooldown")
            return

        # Skip US session (16-24 UTC) - 72.7% WR vs 85%+ in ASIA/EUROPE
        current_hour = datetime.now(timezone.utc).hour
        if 16 <= current_hour < 24:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal_skipped=True, skip_reason="us_session")
            return

        # Entry rules: 9-12 min window only
        # >12 min: too early, signal not reliable yet
        # <9 min: toxic zone (60-73% WR from live data — skip)
        # 9-12 min: valid window (82-93% WR by minute)
        if minutes_left > 12:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal_skipped=True, skip_reason="too_early")
            return
        if minutes_left < 9:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal_skipped=True, skip_reason="late_entry_window")
            return

        # =====================================================================
        # STRATEGY V2: Volatility regime filter + counter-trend signal
        # =====================================================================

        # Record current BTC price for rolling history (vol + trend calcs)
        self._price_history.append((datetime.now(timezone.utc), btc_price))

        # Constants
        PRICE_BUFFER          = 0.04
        MIN_ASK_FOR_LIQUIDITY = 0.10
        MAX_ENTRY_PRICE       = 0.80

        # --- FIX 1: Volatility regime filter ---
        # Skip the medium-vol danger zone (0.0019-0.0069% std dev = 35% WR)
        vol = self._get_volatility()
        vol_regime = self._classify_vol_regime(vol)

        if vol_regime == "medium":
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal_skipped=True, skip_reason="medium_vol",
                              vol_regime=vol_regime)
            return

        # --- Momentum activation: price must have moved enough to trade ---
        if abs(price_vs_ref) < self.MOMENTUM_THRESHOLD:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              vol_regime=vol_regime)
            return  # No activation

        # --- FIX 2: Counter-trend direction ---
        # Bet AGAINST the 30-minute BTC trend (86% WR) not WITH it (53% WR).
        # If no trend history yet (<30 min), fall back to momentum-following.
        signal = None
        strategy = None
        trend_30m = self._get_trend_30min()

        if trend_30m > 0:
            # 30-min uptrend → fade it → bet DOWN (NO)
            signal = "no"
            strategy = "counter_trend_no"
        elif trend_30m < 0:
            # 30-min downtrend → fade it → bet UP (YES)
            signal = "yes"
            strategy = "counter_trend_yes"
        else:
            # Insufficient price history (<30 min in session) — fall back
            if price_vs_ref >= self.MOMENTUM_THRESHOLD:
                signal = "yes"
                strategy = "momentum_yes"
            elif price_vs_ref <= -self.MOMENTUM_THRESHOLD:
                signal = "no"
                strategy = "momentum_no"

        if not signal:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              vol_regime=vol_regime, trend_30m=trend_30m)
            return

        # --- Liquidity check + entry price (by determined signal direction) ---
        if signal == "yes":
            if market.yes_ask < MIN_ASK_FOR_LIQUIDITY:
                self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                                  signal="yes", signal_skipped=True,
                                  skip_reason="no_liquidity",
                                  vol_regime=vol_regime, trend_30m=trend_30m)
                return
            entry_price = min(market.yes_ask + PRICE_BUFFER, MAX_ENTRY_PRICE)
        else:  # "no"
            if market.no_ask < MIN_ASK_FOR_LIQUIDITY:
                self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                                  signal="no", signal_skipped=True,
                                  skip_reason="no_liquidity",
                                  vol_regime=vol_regime, trend_30m=trend_30m)
                return
            entry_price = min(market.no_ask + PRICE_BUFFER, MAX_ENTRY_PRICE)

        # Calculate contracts
        contracts = int(self.position_size / entry_price)
        if contracts <= 0:
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal=signal, signal_skipped=True, skip_reason="zero_contracts")
            return

        cost = contracts * entry_price

        # Check balance
        if cost > self.balance:
            print(f"  Skip: Insufficient balance (${cost:.2f} > ${self.balance:.2f})")
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal=signal, signal_skipped=True, skip_reason="insufficient_balance")
            return

        # Execute trade
        if self.dry_run:
            print(f"\n  *** DRY RUN: Would buy {contracts} {signal.upper()} @ ${entry_price:.2f} ***")
            print(f"  Strategy: {strategy}, Signal: {price_vs_ref:+.2%}")
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left, signal=signal)
            return

        # LIVE ORDER
        print(f"\n  *** PLACING LIVE ORDER ***")
        print(f"  {contracts} {signal.upper()} @ ${entry_price:.2f} = ${cost:.2f}")

        try:
            order = self.kalshi.place_order(
                ticker=market.ticker,
                side=signal,
                action="buy",
                price=entry_price,
                quantity=contracts
            )

            if not order:
                print(f"  ORDER FAILED: No order returned")
                return

            print(f"  Order ID: {order.order_id}")
            print(f"  Status: {order.status}")

            # Handle order status
            if order.status == "executed":
                # Filled immediately - great!
                pass
            elif order.status == "resting":
                # Order is in the book - wait for it to fill
                print(f"  Order resting, waiting up to 3s for fill...")
                filled = False
                for i in range(3):
                    time.sleep(1)
                    try:
                        # Check order status via authenticated API
                        order_data = self.kalshi._make_auth_request(
                            "GET", f"/portfolio/orders/{order.order_id}"
                        ).get("order", {})
                        current_status = order_data.get("status", "")
                        if current_status == "executed":
                            print(f"  Order filled after {i+1}s!")
                            filled = True
                            break
                        elif current_status == "canceled":
                            print(f"  Order was cancelled externally")
                            return
                    except Exception as e:
                        pass  # Continue waiting

                if not filled:
                    # Cancel the order
                    print(f"  Order not filled, cancelling...")
                    try:
                        self.kalshi.cancel_order(order.order_id)
                    except:
                        pass

                    # CRITICAL: Check if order filled right before cancel
                    time.sleep(0.5)
                    try:
                        positions = self.kalshi.get_positions()
                        for p in positions:
                            if p.get("ticker") == market.ticker:
                                pos_count = p.get("position", 0)
                                if pos_count != 0:
                                    actual_contracts = abs(pos_count)
                                    print(f"  WARNING: Found {actual_contracts} contracts despite cancel!")
                                    print(f"  Tracking position with actual fill count")
                                    contracts = actual_contracts
                                    filled = True
                                    break
                    except Exception as e:
                        print(f"  Error checking positions: {e}")

                    if not filled:
                        print(f"  No position - order successfully cancelled")
                        # Block re-entry on this market until _sync_position confirms clean state
                        self._last_cancelled_ticker = market.ticker
                        self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                                          signal=signal, signal_skipped=True, skip_reason="order_cancelled")
                        return
            else:
                # Unknown status - don't proceed
                print(f"  ORDER NOT FILLED - status: {order.status}")
                self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                                  signal=signal, signal_skipped=True,
                                  skip_reason=f"order_status_{order.status}")
                return

            fill_price = entry_price

            self.balance -= cost

            # Reset stop flag for new position
            self.stop_attempted = False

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
                "close_time": market.close_time,
                "order_id": order.order_id,
                "fill_price": fill_price
            }

            # Log to database
            trade_id = self._log_trade_entry(self.current_position)
            self.current_position["db_id"] = trade_id

            print(f"  ENTRY CONFIRMED: {strategy}")
            print(f"  BTC: ${btc_price:,.0f} ({price_vs_ref:+.2%} vs ref)")
            print(f"  Balance: ${self.balance:.2f}")
            print()

            # Log snapshot with trade signal
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left, signal=signal)

        except Exception as e:
            print(f"  ORDER ERROR: {e}")
            self._log_snapshot(market, btc_prices, price_vs_ref, minutes_left,
                              signal=signal, signal_skipped=True, skip_reason=f"order_error")

    def _settle_position(self):
        """Settle current position at market close using Kalshi's authoritative result."""
        if not self.current_position:
            return

        pos = self.current_position
        kalshi_result = None
        result_source = "LOCAL"

        # Try Kalshi's authoritative result first
        raw = self.kalshi.get_market_raw(pos["ticker"])
        if raw and raw.get("status") == "settled" and raw.get("result"):
            kalshi_result = raw["result"]  # "yes" or "no"
            won = (pos["side"] == kalshi_result)
            result_source = "KALSHI"
        else:
            # Fallback: local BTC price determination (Kalshi may take 1-5 min to settle)
            ctx = self.market_data.get_full_context()
            settlement_price = ctx.btc_prices.median_price or ctx.btc_price

            if not settlement_price:
                print("  Could not get settlement price - waiting...")
                return

            ref = pos.get("reference_price", 0)
            if ref > 0:
                went_up = settlement_price >= ref
                won = (pos["side"] == "yes") == went_up
            else:
                print("  No reference price for local fallback - waiting...")
                return

        # Calculate P&L
        if won:
            gross = pos["contracts"] * 1.0  # $1 per winning contract
            fee = gross * 0.007  # 0.7% fee
            pnl = gross - fee - (pos["contracts"] * pos["entry_price"])
            self.consecutive_losses = 0  # Reset kill switch
        else:
            pnl = -(pos["contracts"] * pos["entry_price"])
            self.consecutive_losses += 1

        # Update balance
        self.balance += (pos["contracts"] * pos["entry_price"]) + pnl

        result = "WIN" if won else "LOSS"

        # Log to database (skip if synced position without db_id)
        if pos.get("db_id"):
            self._log_trade_settlement(pos["db_id"], 0, result, pnl, kalshi_result=kalshi_result)

        # Record trade
        self.trades.append({
            "ticker": pos["ticker"],
            "strategy": pos["strategy"],
            "side": pos["side"],
            "contracts": pos["contracts"],
            "entry_price": pos["entry_price"],
            "result": result,
            "pnl": pnl,
            "settlement_price": 0,
            "price_vs_ref": pos.get("price_vs_ref", 0)
        })

        # Print result
        print(f"\n  *** SETTLEMENT: {result} (source: {result_source}) ***")
        print(f"  {pos['strategy']}: {pos['contracts']} {pos['side'].upper()} @ ${pos['entry_price']:.2f}")
        if kalshi_result:
            print(f"  Kalshi result: {kalshi_result}")
        print(f"  P&L: ${pnl:+.2f}")
        print(f"  Balance: ${self.balance:.2f}")
        if self.consecutive_losses > 0:
            print(f"  Consecutive losses: {self.consecutive_losses}/{self.max_consecutive_losses}")
        print()

        # Sync balance after every settlement
        self._sync_balance()

        # Clear position
        self.current_position = None

    def _print_summary(self):
        """Print session summary"""
        print("\n" + "=" * 70)
        print("SESSION SUMMARY")
        print("=" * 70)

        duration = datetime.now() - self.session_start
        print(f"Duration: {duration}")
        print(f"Final Balance: ${self.balance:.2f}")

        if self.trades:
            wins = [t for t in self.trades if t["result"] == "WIN"]
            losses = [t for t in self.trades if t["result"] == "LOSS"]
            total_pnl = sum(t["pnl"] for t in self.trades)

            print(f"\nTotal Trades: {len(self.trades)}")
            print(f"Wins: {len(wins)} ({len(wins)/len(self.trades)*100:.1f}%)")
            print(f"Losses: {len(losses)}")
            print(f"Total P&L: ${total_pnl:+.2f}")

        print("=" * 70)


def main():
    parser = argparse.ArgumentParser(
        description="LIVE trade 15-minute momentum strategy"
    )

    parser.add_argument(
        "--size",
        type=float,
        default=50,
        help="Position size per trade (default: $50)"
    )

    parser.add_argument(
        "--interval",
        type=float,
        default=0.5,
        help="Minimum cycle interval in seconds (default: 0.5)"
    )

    parser.add_argument(
        "--max-losses",
        type=int,
        default=3,
        help="Kill switch after N consecutive losses (default: 3)"
    )

    parser.add_argument(
        "--db",
        type=str,
        default="data/live_trades_15m.db",
        help="Database path for trade logging"
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show signals without executing trades"
    )

    parser.add_argument(
        "--no-confirm",
        action="store_true",
        help="Skip confirmation prompt (for automated restarts)"
    )

    args = parser.parse_args()

    if not args.dry_run and not args.no_confirm:
        print("\n" + "!" * 70)
        print("  WARNING: LIVE TRADING MODE")
        print("  This will execute REAL trades with REAL money!")
        print("!" * 70)
        confirm = input("\nType 'LIVE' to confirm: ")
        if confirm != "LIVE":
            print("Cancelled.")
            return

    trader = LiveMomentumTrader(
        position_size=args.size,
        max_consecutive_losses=args.max_losses,
        db_path=args.db,
        dry_run=args.dry_run
    )

    trader.run(interval=args.interval)


if __name__ == "__main__":
    main()
