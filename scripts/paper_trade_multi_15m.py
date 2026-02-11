#!/usr/bin/env python3
"""
Multi-Asset 15-Minute Momentum Paper Trader

Trades BTC, ETH, and SOL 15-minute up/down markets simultaneously.
Same momentum strategy as paper_trade_15m.py but generalized for multiple assets
with independent positions and per-asset thresholds.

Usage:
    python scripts/paper_trade_multi_15m.py
    python scripts/paper_trade_multi_15m.py --capital 1000 --size 10 --interval 15
    python scripts/paper_trade_multi_15m.py --assets BTC,ETH,SOL
"""
import argparse
import sqlite3
import time
from datetime import datetime, timezone
from typing import Optional, Dict, List
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.strategy.crypto_15m import (
    AssetConfig, ALL_CONFIGS, Crypto15MClient, Crypto15MMarket
)
from src.data.multi_asset_prices import MultiAssetPriceData

# Fee structure (same as BTC paper trader)
SETTLEMENT_FEE_RATE = 0.007  # 0.7% on winning payout (from config/settings.py)
FEE_CAP_RATE = 0.0099


class MultiAssetPaperTrader:
    """
    Paper trader for multi-asset 15-minute momentum strategies.

    Runs independent positions for each asset with a shared capital pool.
    Circuit breaker triggers on correlated losses across all assets.
    """

    def __init__(
        self,
        assets: List[str] = None,
        capital: float = 1000,
        position_size: float = 10,
        db_path: str = "data/paper_trades_multi_15m.db"
    ):
        self.asset_symbols = assets or list(ALL_CONFIGS.keys())
        self.initial_capital = capital
        self.capital = capital
        self.position_size = position_size
        self.db_path = db_path

        # Asset clients and configs
        self.configs: Dict[str, AssetConfig] = {}
        self.clients: Dict[str, Crypto15MClient] = {}
        for symbol in self.asset_symbols:
            if symbol in ALL_CONFIGS:
                self.configs[symbol] = ALL_CONFIGS[symbol]
                self.clients[symbol] = Crypto15MClient(ALL_CONFIGS[symbol])

        # Price data
        self.price_data = MultiAssetPriceData()

        # Per-asset positions (one at a time per asset)
        self.positions: Dict[str, Optional[Dict]] = {s: None for s in self.asset_symbols}

        # Session tracking
        self.session_start = datetime.now()
        self.trades: List[Dict] = []

        # Circuit breaker
        self.consecutive_losses = 0
        self.max_consecutive_losses = 5
        self.daily_loss = 0
        self.max_daily_loss = 100

        self._init_db()

    def _init_db(self):
        """Initialize SQLite database"""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()

        c.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset TEXT NOT NULL,
                ticker TEXT NOT NULL,
                strategy TEXT NOT NULL,
                side TEXT NOT NULL,
                contracts INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                entry_time TEXT NOT NULL,

                -- Entry conditions
                spot_price REAL,
                reference_price REAL,
                price_vs_ref REAL,
                implied_prob REAL,
                minutes_left INTEGER,
                momentum_threshold REAL,

                -- Settlement
                settled INTEGER DEFAULT 0,
                settlement_price REAL,
                settlement_time TEXT,
                result TEXT,
                pnl REAL,

                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        c.execute("CREATE INDEX IF NOT EXISTS idx_trades_asset ON trades(asset)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_trades_settled ON trades(settled)")

        conn.commit()
        conn.close()

    def _log_trade_entry(self, trade: Dict) -> int:
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO trades (
                asset, ticker, strategy, side, contracts, entry_price, entry_time,
                spot_price, reference_price, price_vs_ref, implied_prob,
                minutes_left, momentum_threshold
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade["asset"],
            trade["ticker"],
            trade["strategy"],
            trade["side"],
            trade["contracts"],
            trade["entry_price"],
            trade["entry_time"].isoformat(),
            trade["spot_price"],
            trade["reference_price"],
            trade["price_vs_ref"],
            trade["implied_prob"],
            trade["minutes_left"],
            trade["momentum_threshold"]
        ))
        trade_id = c.lastrowid
        conn.commit()
        conn.close()
        return trade_id

    def _log_trade_settlement(self, trade_id: int, settlement_price: float, result: str, pnl: float):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE trades SET settled = 1, settlement_price = ?,
                   settlement_time = ?, result = ?, pnl = ?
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
        """Main trading loop"""
        self._print_header()

        try:
            while True:
                self._trading_cycle()
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n\nShutting down...")
            self._print_summary()

    def _print_header(self):
        print("\n" + "=" * 70)
        print("MULTI-ASSET 15-MINUTE MOMENTUM PAPER TRADER")
        print("=" * 70)
        print(f"Assets: {', '.join(self.asset_symbols)}")
        print(f"Capital: ${self.capital:,.2f}")
        print(f"Position Size: ${self.position_size:.2f} per trade")
        print(f"Started: {self.session_start.strftime('%Y-%m-%d %H:%M:%S')}")
        print()

        for symbol in self.asset_symbols:
            config = self.configs[symbol]
            print(f"  {symbol}: threshold={config.momentum_threshold*100:.2f}% ({config.series_ticker})")
        print()
        print(f"Database: {self.db_path}")
        print(f"Circuit breaker: {self.max_consecutive_losses} consecutive losses or ${self.max_daily_loss} daily loss")
        print("=" * 70)
        print("\nPress Ctrl+C to stop\n")

    def _trading_cycle(self):
        """Execute one trading cycle for all assets"""
        now = datetime.now()
        now_utc = datetime.now(timezone.utc)
        now_str = now.strftime("%H:%M:%S")

        # Circuit breaker check
        if self.consecutive_losses >= self.max_consecutive_losses:
            print(f"[{now_str}] CIRCUIT BREAKER: {self.consecutive_losses} consecutive losses. Halted.")
            return
        if self.daily_loss >= self.max_daily_loss:
            print(f"[{now_str}] DAILY LOSS LIMIT: ${self.daily_loss:.2f} >= ${self.max_daily_loss:.2f}. Halted.")
            return

        # Get all prices once
        all_prices = self.price_data.get_all_prices()

        for symbol in self.asset_symbols:
            config = self.configs[symbol]
            client = self.clients[symbol]
            prices = all_prices.get(symbol)

            if not prices or not prices.median_price:
                continue

            spot_price = prices.median_price

            # Check for settlement first
            if self.positions[symbol]:
                pos = self.positions[symbol]
                if now_utc >= pos["close_time"]:
                    self._settle_position(symbol, spot_price)
                    continue

            # Get active market
            try:
                market = client.get_active_market()
            except Exception:
                continue

            if not market or market.reference_price <= 0:
                continue

            # Calculate state
            minutes_left = int((market.close_time - now_utc).total_seconds() / 60)
            price_vs_ref = (spot_price - market.reference_price) / market.reference_price

            # Status line
            pos = self.positions[symbol]
            pos_str = ""
            if pos:
                pos_str = f" | HOLD {pos['contracts']} {pos['side'].upper()}"

            status = (
                f"[{now_str}] {symbol} {market.ticker[-8:]} | "
                f"{minutes_left}m | "
                f"${spot_price:,.2f} ({price_vs_ref:+.2%}) | "
                f"P:{market.implied_up_prob:.0%}"
                f"{pos_str}"
            )
            print(status)

            # Skip if holding position
            if pos:
                continue

            # Entry rules
            if minutes_left < 2 or minutes_left > 12:
                continue

            # Check momentum with per-asset threshold
            threshold = config.momentum_threshold
            signal = None
            strategy = None

            if price_vs_ref >= threshold:
                signal = "yes"
                strategy = "momentum_yes"
                entry_price = market.yes_ask
            elif price_vs_ref <= -threshold:
                signal = "no"
                strategy = "momentum_no"
                entry_price = market.no_ask

            if not signal:
                continue

            # Entry price check
            if entry_price > 0.90:
                print(f"  {symbol} Skip: Entry too expensive (${entry_price:.2f})")
                continue
            if entry_price <= 0:
                continue

            # Calculate contracts
            contracts = int(self.position_size / entry_price)
            if contracts <= 0:
                continue

            cost = contracts * entry_price
            if cost > self.capital:
                print(f"  {symbol} Skip: Insufficient capital (${cost:.2f} > ${self.capital:.2f})")
                continue

            # Enter position
            self.capital -= cost
            self.positions[symbol] = {
                "asset": symbol,
                "ticker": market.ticker,
                "strategy": strategy,
                "side": signal,
                "contracts": contracts,
                "entry_price": entry_price,
                "entry_time": now_utc,
                "spot_price": spot_price,
                "reference_price": market.reference_price,
                "price_vs_ref": price_vs_ref,
                "implied_prob": market.implied_up_prob,
                "minutes_left": minutes_left,
                "close_time": market.close_time,
                "momentum_threshold": threshold
            }

            trade_id = self._log_trade_entry(self.positions[symbol])
            self.positions[symbol]["db_id"] = trade_id

            print(f"\n  *** {symbol} ENTRY: {strategy} ***")
            print(f"  {contracts} {signal.upper()} @ ${entry_price:.2f} = ${cost:.2f}")
            print(f"  Spot: ${spot_price:,.2f} ({price_vs_ref:+.2%} vs ref ${market.reference_price:,.2f})")
            print(f"  Capital: ${self.capital:.2f}")
            print()

            time.sleep(0.15)  # Rate limit between asset API calls

    def _settle_position(self, symbol: str, settlement_price: float):
        """Settle position for an asset"""
        pos = self.positions[symbol]
        if not pos:
            return

        if not settlement_price:
            # Return capital without P&L
            self.capital += pos["contracts"] * pos["entry_price"]
            self.positions[symbol] = None
            return

        # Determine outcome
        went_up = settlement_price >= pos["reference_price"]
        won = (pos["side"] == "yes" and went_up) or (pos["side"] == "no" and not went_up)

        # Calculate P&L (same as BTC paper trader)
        if won:
            gross = pos["contracts"] * 1.0
            fee = gross * SETTLEMENT_FEE_RATE
            pnl = gross - fee - (pos["contracts"] * pos["entry_price"])
        else:
            pnl = -(pos["contracts"] * pos["entry_price"])

        # Update capital
        self.capital += (pos["contracts"] * pos["entry_price"]) + pnl
        self.daily_loss -= min(0, pnl)  # Track losses

        result = "WIN" if won else "LOSS"

        # Circuit breaker tracking
        if won:
            self.consecutive_losses = 0
        else:
            self.consecutive_losses += 1

        # Log to DB
        self._log_trade_settlement(pos["db_id"], settlement_price, result, pnl)

        # Record
        self.trades.append({
            "asset": symbol,
            "ticker": pos["ticker"],
            "strategy": pos["strategy"],
            "side": pos["side"],
            "contracts": pos["contracts"],
            "entry_price": pos["entry_price"],
            "result": result,
            "pnl": pnl,
            "price_vs_ref": pos["price_vs_ref"]
        })

        direction = "UP" if went_up else "DOWN"
        margin = (settlement_price - pos["reference_price"]) / pos["reference_price"]

        print(f"\n  *** {symbol} SETTLEMENT: {result} ***")
        print(f"  {pos['strategy']}: {pos['contracts']} {pos['side'].upper()} @ ${pos['entry_price']:.2f}")
        print(f"  Settled {direction} ({margin:+.3%})")
        print(f"  P&L: ${pnl:+.2f}")
        print(f"  Capital: ${self.capital:.2f} | Losses streak: {self.consecutive_losses}")
        print()

        self.positions[symbol] = None

    def _print_summary(self):
        """Print session and all-time summary"""
        print("\n" + "=" * 70)
        print("SESSION SUMMARY")
        print("=" * 70)

        duration = datetime.now() - self.session_start
        print(f"Duration: {duration}")
        print(f"Initial Capital: ${self.initial_capital:,.2f}")
        print(f"Final Capital: ${self.capital:,.2f}")

        total_pnl = self.capital - self.initial_capital
        print(f"Total P&L: ${total_pnl:+,.2f}")

        if self.trades:
            wins = [t for t in self.trades if t["result"] == "WIN"]
            losses = [t for t in self.trades if t["result"] == "LOSS"]
            wr = len(wins) / len(self.trades) * 100

            print(f"\nSession Trades: {len(self.trades)} ({len(wins)}W/{len(losses)}L, {wr:.1f}%)")

            # Per asset
            for symbol in self.asset_symbols:
                asset_trades = [t for t in self.trades if t["asset"] == symbol]
                if asset_trades:
                    asset_wins = sum(1 for t in asset_trades if t["result"] == "WIN")
                    asset_pnl = sum(t["pnl"] for t in asset_trades)
                    asset_wr = asset_wins / len(asset_trades) * 100
                    print(f"  {symbol}: {len(asset_trades)} trades, {asset_wr:.1f}% WR, ${asset_pnl:+.2f}")

        # All-time from DB
        self._print_alltime_stats()
        print("=" * 70)

    def _print_alltime_stats(self):
        """Print all-time stats from database"""
        try:
            conn = sqlite3.connect(self.db_path)
            c = conn.cursor()

            c.execute("SELECT COUNT(*) FROM trades WHERE settled = 1")
            total = c.fetchone()[0]
            if total == 0:
                conn.close()
                return

            c.execute("SELECT COUNT(*) FROM trades WHERE settled = 1 AND result = 'WIN'")
            wins = c.fetchone()[0]

            c.execute("SELECT SUM(pnl) FROM trades WHERE settled = 1")
            total_pnl = c.fetchone()[0] or 0

            print(f"\nALL-TIME STATS:")
            print(f"  Total: {total} trades, {wins/total*100:.1f}% WR, ${total_pnl:+.2f}")

            for symbol in self.asset_symbols:
                c.execute("""
                    SELECT COUNT(*), SUM(CASE WHEN result='WIN' THEN 1 ELSE 0 END), SUM(pnl)
                    FROM trades WHERE settled = 1 AND asset = ?
                """, (symbol,))
                row = c.fetchone()
                if row[0] > 0:
                    wr = row[1] / row[0] * 100
                    pnl = row[2] or 0
                    print(f"  {symbol}: {row[0]} trades, {wr:.1f}% WR, ${pnl:+.2f}")

            conn.close()
        except Exception as e:
            print(f"  (Could not load all-time stats: {e})")


def main():
    parser = argparse.ArgumentParser(
        description="Paper trade multi-asset 15-minute momentum strategies"
    )
    parser.add_argument(
        "--assets", type=str, default="BTC,ETH,SOL",
        help="Comma-separated asset list (default: BTC,ETH,SOL)"
    )
    parser.add_argument(
        "--capital", type=float, default=1000,
        help="Starting capital (default: $1000)"
    )
    parser.add_argument(
        "--size", type=float, default=10,
        help="Position size per trade (default: $10)"
    )
    parser.add_argument(
        "--interval", type=int, default=15,
        help="Check interval in seconds (default: 15)"
    )
    parser.add_argument(
        "--db", type=str, default="data/paper_trades_multi_15m.db",
        help="Database path"
    )
    args = parser.parse_args()

    assets = [a.strip().upper() for a in args.assets.split(",")]

    trader = MultiAssetPaperTrader(
        assets=assets,
        capital=args.capital,
        position_size=args.size,
        db_path=args.db
    )
    trader.run(interval=args.interval)


if __name__ == "__main__":
    main()
