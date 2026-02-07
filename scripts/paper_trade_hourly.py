#!/usr/bin/env python3
"""
Paper Trading: ATM YES Hourly Strike Strategy (KXBTCD)

Strategy (from analysis: 79.4% win rate, +17.1% edge):
  - Entry: Strike is 0-0.5% above current BTC spot -> buy YES at ask price
  - Exit: Hold to settlement (hourly expiry, no early exit)
  - Win: BTC >= strike at settlement
  - P&L: Win = (1.0 - entry) * contracts - fee; Loss = -entry * contracts
  - Fee: 0.7% on full payout (1.0 * contracts * 0.007)

Usage:
    python scripts/paper_trade_hourly.py
    python scripts/paper_trade_hourly.py --capital 500
    python scripts/paper_trade_hourly.py --dry-run
    python scripts/paper_trade_hourly.py --entry-window 50 35
    python scripts/paper_trade_hourly.py --interval 30
    python scripts/paper_trade_hourly.py --max-hours 168        # auto-stop after 7 days
"""
import argparse
import math
import sqlite3
import signal
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone, date
from typing import Dict, List, Optional, Tuple
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from scripts.collect_hourly_data import KXBTCDClient
from src.data.market_data import EnhancedMarketData
from src.data.price_feed import PriceFeed
from config.settings import SETTLEMENT_FEE_RATE


# ---------------------------------------------------------------------------
# Helpers for KXBTCDClient API compat (methods may return list or tuple)
# ---------------------------------------------------------------------------

def _unpack(result):
    """KXBTCDClient methods return (data, success) tuples or plain lists."""
    if isinstance(result, tuple):
        return result[0]  # (data, success_bool)
    return result


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class PaperPosition:
    """A paper trade position"""
    event_ticker: str
    market_ticker: str
    strike_price: float
    side: str  # "yes"
    contracts: int
    entry_price: float  # decimal (0-1)
    entry_time: datetime
    entry_spot_price: float
    distance_from_strike: float  # (strike - spot) / spot as pct
    settlement_time: Optional[str]  # expected settlement time
    minutes_left_at_entry: float
    trade_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])

    @property
    def cost(self) -> float:
        return self.entry_price * self.contracts

    @property
    def max_payout(self) -> float:
        return 1.0 * self.contracts

    @property
    def fee_if_win(self) -> float:
        return self.max_payout * SETTLEMENT_FEE_RATE

    @property
    def pnl_if_win(self) -> float:
        return (1.0 - self.entry_price) * self.contracts - self.fee_if_win

    @property
    def pnl_if_loss(self) -> float:
        return -self.entry_price * self.contracts


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

class TradeDatabase:
    """SQLite persistence for paper trades"""

    def __init__(self, db_path: str = "data/paper_trades_hourly.db"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()

    def _init_db(self):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()

        c.execute("""
            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                trade_id TEXT NOT NULL,
                event_ticker TEXT NOT NULL,
                market_ticker TEXT NOT NULL,
                strike_price REAL NOT NULL,
                side TEXT NOT NULL,
                contracts INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                entry_time TEXT NOT NULL,
                entry_spot_price REAL NOT NULL,
                distance_pct REAL NOT NULL,
                implied_prob REAL,
                minutes_left_at_entry REAL,
                coinbase_price REAL,
                kraken_price REAL,
                bitstamp_price REAL,
                gemini_price REAL,
                exchange_spread REAL,
                settled INTEGER DEFAULT 0,
                settlement_time TEXT,
                settlement_price REAL,
                won INTEGER,
                gross_pnl REAL,
                fee REAL,
                net_pnl REAL,
                capital_at_entry REAL
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                start_time TEXT NOT NULL,
                end_time TEXT,
                initial_capital REAL NOT NULL,
                final_capital REAL,
                total_trades INTEGER DEFAULT 0,
                wins INTEGER DEFAULT 0,
                losses INTEGER DEFAULT 0,
                net_pnl REAL DEFAULT 0
            )
        """)

        c.execute("""
            CREATE INDEX IF NOT EXISTS idx_paper_trades_session
            ON paper_trades(session_id)
        """)
        c.execute("""
            CREATE INDEX IF NOT EXISTS idx_paper_trades_event
            ON paper_trades(event_ticker, settled)
        """)

        conn.commit()
        conn.close()

    def create_session(self, session_id: str, initial_capital: float):
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO sessions (id, start_time, initial_capital) VALUES (?, ?, ?)",
            (session_id, datetime.now(timezone.utc).isoformat(), initial_capital)
        )
        conn.commit()
        conn.close()

    def record_entry(self, session_id: str, pos: PaperPosition, capital: float,
                     multi_prices=None):
        conn = sqlite3.connect(self.db_path)
        cb = kr = bs = gm = sp = None
        if multi_prices:
            cb = multi_prices.coinbase
            kr = multi_prices.kraken
            bs = multi_prices.bitstamp
            gm = multi_prices.gemini
            sp = multi_prices.spread

        conn.execute("""
            INSERT INTO paper_trades (
                session_id, trade_id, event_ticker, market_ticker, strike_price,
                side, contracts, entry_price, entry_time, entry_spot_price,
                distance_pct, implied_prob, minutes_left_at_entry,
                coinbase_price, kraken_price, bitstamp_price, gemini_price,
                exchange_spread, capital_at_entry
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            session_id, pos.trade_id, pos.event_ticker, pos.market_ticker,
            pos.strike_price, pos.side, pos.contracts, pos.entry_price,
            pos.entry_time.isoformat(), pos.entry_spot_price,
            pos.distance_from_strike, pos.entry_price,  # implied_prob ~ ask
            pos.minutes_left_at_entry,
            cb, kr, bs, gm, sp, capital
        ))
        conn.commit()
        conn.close()

    def record_settlement(self, trade_id: str, settlement_price: float,
                          won: bool, gross_pnl: float, fee: float, net_pnl: float):
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            UPDATE paper_trades SET
                settled = 1,
                settlement_time = ?,
                settlement_price = ?,
                won = ?,
                gross_pnl = ?,
                fee = ?,
                net_pnl = ?
            WHERE trade_id = ?
        """, (
            datetime.now(timezone.utc).isoformat(),
            settlement_price, 1 if won else 0,
            gross_pnl, fee, net_pnl, trade_id
        ))
        conn.commit()
        conn.close()

    def update_session(self, session_id: str, final_capital: float,
                       total_trades: int, wins: int, losses: int, net_pnl: float):
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            UPDATE sessions SET
                end_time = ?, final_capital = ?,
                total_trades = ?, wins = ?, losses = ?, net_pnl = ?
            WHERE id = ?
        """, (
            datetime.now(timezone.utc).isoformat(), final_capital,
            total_trades, wins, losses, net_pnl, session_id
        ))
        conn.commit()
        conn.close()

    def get_session_stats(self, session_id: str) -> Dict:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        conn.close()
        return dict(row) if row else {}

    def get_all_time_stats(self) -> Dict:
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("""
            SELECT
                COUNT(*) as total_trades,
                SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins,
                SUM(CASE WHEN won = 0 THEN 1 ELSE 0 END) as losses,
                SUM(net_pnl) as total_net_pnl,
                SUM(fee) as total_fees,
                AVG(entry_price) as avg_entry,
                AVG(distance_pct) as avg_distance,
                AVG(minutes_left_at_entry) as avg_minutes_left,
                COUNT(DISTINCT session_id) as sessions
            FROM paper_trades WHERE settled = 1
        """)
        row = c.fetchone()
        conn.close()
        if not row or row[0] == 0:
            return {}
        cols = [d[0] for d in c.description]
        return dict(zip(cols, row))


# ---------------------------------------------------------------------------
# Wilson CI (from analyze_hourly_data.py)
# ---------------------------------------------------------------------------

def wilson_confidence_interval(wins: int, n: int, confidence: float = 0.95) -> Tuple[float, float]:
    """Calculate Wilson score confidence interval for a proportion."""
    if n == 0:
        return (0.0, 1.0)
    z = 1.96 if confidence == 0.95 else 1.645
    p_hat = wins / n
    denominator = 1 + z**2 / n
    center = (p_hat + z**2 / (2 * n)) / denominator
    margin = (z / denominator) * math.sqrt(p_hat * (1 - p_hat) / n + z**2 / (4 * n**2))
    return (max(0, center - margin), min(1, center + margin))


# ---------------------------------------------------------------------------
# Main Trader
# ---------------------------------------------------------------------------

class HourlyATMTrader:
    """
    Paper trades ATM YES hourly strikes on KXBTCD.

    Monitors active events, identifies ATM strikes (0-0.5% above spot),
    enters at ask, holds to settlement, tracks P&L.
    """

    # Risk defaults (overridable via CLI)
    MAX_PER_TRADE = 50.0
    MAX_CONCURRENT = 3
    DAILY_LOSS_LIMIT = 100.0
    MIN_EDGE = 0.05          # 5%
    MAX_SPREAD = 0.10        # $0.10
    KELLY_FRACTION = 0.10    # 10% Kelly
    CIRCUIT_BREAKER = 5      # consecutive losses

    # Strategy parameters
    ASSUMED_WIN_RATE = 0.794  # from analysis
    ENTRY_WINDOW_MAX = 50    # minutes before settlement (earliest entry)
    ENTRY_WINDOW_MIN = 35    # minutes before settlement (latest entry)
    ATM_MIN_DIST = 0.0       # 0% above spot
    ATM_MAX_DIST = 0.005     # 0.5% above spot

    def __init__(self, capital: float = 1000.0, dry_run: bool = False,
                 entry_window: Tuple[int, int] = None):
        # Components
        self.client = KXBTCDClient()
        self.market_data = EnhancedMarketData()
        self.price_feed = PriceFeed()

        # State
        self.capital = capital
        self.initial_capital = capital
        self.dry_run = dry_run
        self.open_positions: Dict[str, PaperPosition] = {}  # event_ticker -> pos

        # Session tracking
        self.session_id = str(uuid.uuid4())[:12]
        self.session_start = datetime.now(timezone.utc)
        self.total_trades = 0
        self.wins = 0
        self.losses = 0
        self.net_pnl = 0.0
        self.consecutive_losses = 0
        self.daily_loss = 0.0
        self.daily_loss_date = date.today()

        # Entry timing
        if entry_window:
            self.ENTRY_WINDOW_MAX = entry_window[0]
            self.ENTRY_WINDOW_MIN = entry_window[1]

        # Database
        self.db: Optional[TradeDatabase] = None
        if not dry_run:
            self.db = TradeDatabase()
            self.db.create_session(self.session_id, capital)

        # Shutdown flag
        self._running = True

    def run(self, interval: int = 30, max_hours: float = 0):
        """Main loop — runs until Ctrl+C or max_hours elapsed"""
        signal.signal(signal.SIGINT, self._handle_shutdown)

        print("=" * 70)
        print("  KXBTCD PAPER TRADER — ATM YES Hourly Strategy")
        print("=" * 70)
        print(f"  Session:      {self.session_id}")
        print(f"  Capital:      ${self.capital:,.2f}")
        print(f"  Max/trade:    ${self.MAX_PER_TRADE:.0f}")
        print(f"  Max open:     {self.MAX_CONCURRENT}")
        print(f"  Entry window: {self.ENTRY_WINDOW_MAX}-{self.ENTRY_WINDOW_MIN}m before settlement")
        print(f"  Min edge:     {self.MIN_EDGE:.0%}")
        print(f"  Fee rate:     {SETTLEMENT_FEE_RATE:.1%}")
        print(f"  Dry run:      {self.dry_run}")
        print(f"  Interval:     {interval}s")
        max_hours_str = f"{max_hours:.0f}h" if max_hours > 0 else "unlimited"
        print(f"  Max runtime:  {max_hours_str}")
        print("=" * 70)
        print()

        while self._running:
            try:
                self._trading_cycle()
            except Exception as e:
                print(f"  [ERROR] Cycle failed: {e}")

            if not self._running:
                break

            # Auto-stop after max_hours
            if max_hours > 0:
                elapsed = (datetime.now(timezone.utc) - self.session_start).total_seconds() / 3600
                if elapsed >= max_hours:
                    print(f"\n  Auto-stopping after {elapsed:.1f} hours (max: {max_hours:.0f}h)")
                    break

            time.sleep(interval)

        self._print_summary()

    def _handle_shutdown(self, signum, frame):
        """Handle Ctrl+C gracefully"""
        print("\n\n  Shutting down...")
        self._running = False

    # ------------------------------------------------------------------
    # Core trading cycle
    # ------------------------------------------------------------------

    def _trading_cycle(self):
        """One pass: get spot, scan events, enter/settle"""
        now = datetime.now(timezone.utc)
        ts = now.strftime("%H:%M:%S")

        # Reset daily loss if new day
        if date.today() != self.daily_loss_date:
            self.daily_loss = 0.0
            self.daily_loss_date = date.today()

        # 1. Get BTC spot (multi-exchange median)
        multi = self.market_data.get_multi_exchange_btc()
        spot = multi.best_estimate
        if not spot:
            spot = self.price_feed.get_btc_price()
        if not spot:
            print(f"  [{ts}] No BTC price available")
            return

        # 2. Get active KXBTCD events
        events = _unpack(self.client.get_active_events(limit=5))
        if not events:
            print(f"  [{ts}] BTC ${spot:,.0f} | No active events")
            return

        # 3. Process each event
        entered_this_cycle = False
        for event in events:
            evt_ticker = event.get("event_ticker", "")

            # Get markets to determine close_time
            markets = _unpack(self.client.get_markets_for_event(evt_ticker))
            if not markets:
                continue

            # Determine settlement time from first market's close_time
            close_time_str = markets[0].get("close_time", "")
            if not close_time_str:
                continue

            close_time = datetime.fromisoformat(close_time_str.replace("Z", "+00:00"))
            minutes_left = (close_time - now).total_seconds() / 60

            # Check settlements for positions we hold
            if evt_ticker in self.open_positions:
                if minutes_left <= 0:
                    self._settle_position(evt_ticker, spot, close_time_str)
                continue  # Don't enter same event twice

            # Check if settled events no longer appear
            # (handled by checking positions against active events below)

            # Entry logic
            if entered_this_cycle:
                continue
            if not (self.ENTRY_WINDOW_MIN <= minutes_left <= self.ENTRY_WINDOW_MAX):
                continue

            # Risk checks
            should_stop, reason = self._should_stop()
            if should_stop:
                continue

            if len(self.open_positions) >= self.MAX_CONCURRENT:
                continue

            # Find ATM YES strikes
            candidates = self._find_atm_yes_strikes(markets, spot)
            if not candidates:
                continue

            best = self._select_best_strike(candidates)
            if not best:
                continue

            market, strike, distance = best

            # Validate edge & spread
            if not self._should_enter(minutes_left, market, spot, distance):
                continue

            # Execute paper trade
            self._paper_execute(evt_ticker, market, spot, strike, distance,
                                minutes_left, close_time_str, multi)
            entered_this_cycle = True

        # 4. Check for positions in events that are no longer active
        active_tickers = {e.get("event_ticker") for e in events}
        settled_events = [et for et in self.open_positions if et not in active_tickers]
        for et in settled_events:
            # Event disappeared — it settled. Get fresh spot for settlement.
            self._settle_position(et, spot, None)

        # 5. Print dashboard
        self._print_status(ts, spot, events)

    # ------------------------------------------------------------------
    # ATM strike selection
    # ------------------------------------------------------------------

    def _find_atm_yes_strikes(self, markets: List[Dict], spot: float) -> List[Tuple]:
        """Find strikes 0-0.5% above spot. Returns [(market, strike, distance_pct), ...]"""
        candidates = []
        for m in markets:
            if m.get("status") != "active":
                continue
            strike = m.get("floor_strike", 0)
            if strike <= 0:
                continue

            # Distance: how far strike is above spot (positive = above)
            distance = (strike - spot) / spot

            if self.ATM_MIN_DIST <= distance <= self.ATM_MAX_DIST:
                candidates.append((m, strike, distance))

        return candidates

    def _select_best_strike(self, candidates: List[Tuple]) -> Optional[Tuple]:
        """Pick the candidate closest to spot (smallest positive distance)"""
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[2])  # sort by distance ascending
        return candidates[0]

    # ------------------------------------------------------------------
    # Entry validation
    # ------------------------------------------------------------------

    def _should_enter(self, minutes_left: float, market: Dict,
                      spot: float, distance: float) -> bool:
        """Check edge, spread, and risk limits"""
        yes_bid = market.get("yes_bid", 0) / 100.0
        yes_ask = market.get("yes_ask", 0) / 100.0

        if yes_ask <= 0 or yes_ask >= 1.0:
            return False

        spread = yes_ask - yes_bid
        if spread > self.MAX_SPREAD:
            return False

        # Edge = assumed win rate - implied probability (ask)
        edge = self.ASSUMED_WIN_RATE - yes_ask
        if edge < self.MIN_EDGE:
            return False

        return True

    def _should_stop(self) -> Tuple[bool, str]:
        """Check circuit breaker and daily loss limit"""
        if self.consecutive_losses >= self.CIRCUIT_BREAKER:
            return True, f"Circuit breaker: {self.consecutive_losses} consecutive losses"
        if self.daily_loss >= self.DAILY_LOSS_LIMIT:
            return True, f"Daily loss limit: ${self.daily_loss:.2f}"
        return False, "OK"

    # ------------------------------------------------------------------
    # Paper execution
    # ------------------------------------------------------------------

    def _paper_execute(self, evt_ticker: str, market: Dict, spot: float,
                       strike: float, distance: float, minutes_left: float,
                       settlement_time: str, multi_prices):
        """Simulate fill at ask, deduct capital"""
        yes_ask = market.get("yes_ask", 0) / 100.0
        ticker = market.get("ticker", "")

        # Position sizing: Kelly at 10% fraction
        edge = self.ASSUMED_WIN_RATE - yes_ask
        contracts = self._calculate_position_size(yes_ask, edge)
        if contracts <= 0:
            return

        cost = yes_ask * contracts
        if cost > self.capital:
            contracts = int(self.capital / yes_ask)
            if contracts <= 0:
                return
            cost = yes_ask * contracts

        # Create position
        pos = PaperPosition(
            event_ticker=evt_ticker,
            market_ticker=ticker,
            strike_price=strike,
            side="yes",
            contracts=contracts,
            entry_price=yes_ask,
            entry_time=datetime.now(timezone.utc),
            entry_spot_price=spot,
            distance_from_strike=distance,
            settlement_time=settlement_time,
            minutes_left_at_entry=minutes_left,
        )

        # Deduct capital
        self.capital -= cost
        self.open_positions[evt_ticker] = pos

        # Record to DB
        if self.db:
            self.db.record_entry(self.session_id, pos, self.capital, multi_prices)

        yes_bid = market.get("yes_bid", 0) / 100.0
        spread = yes_ask - yes_bid

        print(f"  >>> ENTERED: {contracts} YES @ ${yes_ask:.2f} | "
              f"Strike ${strike:,.0f} ({distance*100:.2f}% above) | "
              f"Cost ${cost:.2f} | Edge {edge*100:.1f}% | "
              f"Spread ${spread:.2f} | {minutes_left:.0f}m left")

    def _calculate_position_size(self, entry_price: float, edge: float) -> int:
        """Kelly criterion at configured fraction, capped by max per trade"""
        if edge <= 0 or entry_price <= 0 or entry_price >= 1:
            return 0

        # Kelly: f* = (bp - q) / b
        b = (1 - entry_price) / entry_price  # odds
        p = self.ASSUMED_WIN_RATE
        q = 1 - p

        kelly = (b * p - q) / b if b > 0 else 0
        if kelly <= 0:
            return 0

        fractional = kelly * self.KELLY_FRACTION
        position_dollars = self.capital * fractional
        position_dollars = min(position_dollars, self.MAX_PER_TRADE)

        # Don't exceed remaining daily risk budget
        remaining_risk = self.DAILY_LOSS_LIMIT - self.daily_loss
        position_dollars = min(position_dollars, remaining_risk)

        contracts = int(position_dollars / entry_price)
        return max(0, contracts)

    # ------------------------------------------------------------------
    # Settlement
    # ------------------------------------------------------------------

    def _settle_position(self, evt_ticker: str, settlement_price: float,
                         settlement_time_str: Optional[str]):
        """Resolve an open position"""
        pos = self.open_positions.pop(evt_ticker, None)
        if not pos:
            return

        won = settlement_price >= pos.strike_price

        if won:
            gross = (1.0 - pos.entry_price) * pos.contracts
            fee = pos.max_payout * SETTLEMENT_FEE_RATE
            net = gross - fee
            self.wins += 1
            self.consecutive_losses = 0
        else:
            gross = -pos.entry_price * pos.contracts
            fee = 0.0
            net = gross
            self.losses += 1
            self.consecutive_losses += 1

        self.capital += pos.cost + net  # return cost + net P&L
        self.total_trades += 1
        self.net_pnl += net
        if net < 0:
            self.daily_loss += abs(net)

        # Record to DB
        if self.db:
            self.db.record_settlement(pos.trade_id, settlement_price, won, gross, fee, net)

        result = "WIN" if won else "LOSS"
        print(f"  <<< SETTLED: {pos.market_ticker} | BTC ${settlement_price:,.0f} "
              f"vs ${pos.strike_price:,.0f} -> {result} | "
              f"P&L ${net:+.2f} (gross ${gross:+.2f}, fee ${fee:.2f})")

    # ------------------------------------------------------------------
    # Display
    # ------------------------------------------------------------------

    def _print_status(self, ts: str, spot: float, events: List[Dict]):
        """Dashboard line each cycle"""
        pnl_pct = (self.capital - self.initial_capital) / self.initial_capital * 100
        open_count = len(self.open_positions)

        # Format open positions
        pos_info = ""
        for et, pos in self.open_positions.items():
            pos_info += f" | {et[-4:]}: {pos.contracts}@${pos.entry_price:.2f}"

        wr = f"{self.wins}/{self.wins + self.losses}" if self.total_trades > 0 else "0/0"

        print(f"  [{ts}] BTC ${spot:,.0f} | {len(events)} events | "
              f"Capital ${self.capital:,.2f} ({pnl_pct:+.1f}%) | "
              f"Open {open_count}/{self.MAX_CONCURRENT} | "
              f"W/L {wr} | Net ${self.net_pnl:+.2f}{pos_info}")

    def _print_summary(self):
        """Session summary on shutdown"""
        duration = (datetime.now(timezone.utc) - self.session_start).total_seconds()
        hours = duration / 3600

        print()
        print("=" * 70)
        print("  SESSION SUMMARY")
        print("=" * 70)
        print(f"  Session ID:     {self.session_id}")
        print(f"  Duration:       {hours:.1f} hours")
        print(f"  Initial capital: ${self.initial_capital:,.2f}")
        print(f"  Final capital:   ${self.capital:,.2f}")
        print()

        total = self.wins + self.losses
        if total > 0:
            wr = self.wins / total
            ci_lo, ci_hi = wilson_confidence_interval(self.wins, total)

            print(f"  Total trades:   {total}")
            print(f"  Wins:           {self.wins}")
            print(f"  Losses:         {self.losses}")
            print(f"  Win rate:       {wr:.1%}")
            print(f"  95% CI:         [{ci_lo:.1%}, {ci_hi:.1%}]")
            print()
            print(f"  Net P&L:        ${self.net_pnl:+.2f}")
            print(f"  Return:         {(self.capital - self.initial_capital) / self.initial_capital * 100:+.1f}%")

            if total > 0:
                print(f"  Avg P&L/trade:  ${self.net_pnl / total:+.2f}")

            if total < 50:
                print()
                print(f"  WARNING: Only {total} trades. Need 50+ for statistical significance.")
        else:
            print("  No trades executed this session.")

        # Open positions still held
        if self.open_positions:
            print()
            print(f"  Open positions at shutdown: {len(self.open_positions)}")
            for et, pos in self.open_positions.items():
                print(f"    {pos.market_ticker}: {pos.contracts} @ ${pos.entry_price:.2f} "
                      f"(strike ${pos.strike_price:,.0f})")

        # All-time stats
        if self.db:
            alltime = self.db.get_all_time_stats()
            if alltime and alltime.get("total_trades", 0) > 0:
                at = alltime
                at_wr = at["wins"] / at["total_trades"]
                at_ci_lo, at_ci_hi = wilson_confidence_interval(
                    int(at["wins"]), int(at["total_trades"]))
                print()
                print("  --- ALL-TIME STATS ---")
                print(f"  Sessions:       {at['sessions']}")
                print(f"  Total trades:   {int(at['total_trades'])}")
                print(f"  Win rate:       {at_wr:.1%} [{at_ci_lo:.1%}, {at_ci_hi:.1%}]")
                print(f"  Net P&L:        ${at['total_net_pnl']:+.2f}")
                print(f"  Fees paid:      ${at['total_fees']:.2f}")
                if at.get("avg_entry"):
                    print(f"  Avg entry:      ${at['avg_entry']:.2f}")
                if at.get("avg_distance"):
                    print(f"  Avg distance:   {at['avg_distance']*100:.2f}%")
                if at.get("avg_minutes_left"):
                    print(f"  Avg entry time: {at['avg_minutes_left']:.0f}m before settlement")

        print()
        print("=" * 70)

        # Update session in DB
        if self.db:
            self.db.update_session(
                self.session_id, self.capital,
                self.total_trades, self.wins, self.losses, self.net_pnl
            )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Paper trade ATM YES hourly strikes on KXBTCD")
    parser.add_argument("--capital", type=float, default=1000.0,
                        help="Starting paper capital (default: $1000)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print signals only, no DB writes")
    parser.add_argument("--entry-window", type=int, nargs=2, metavar=("MAX", "MIN"),
                        default=None,
                        help="Entry window: MAX MIN minutes before settlement (default: 50 35)")
    parser.add_argument("--interval", type=int, default=30,
                        help="Poll interval in seconds (default: 30)")
    parser.add_argument("--max-per-trade", type=float, default=50.0,
                        help="Max dollars per trade (default: $50)")
    parser.add_argument("--max-concurrent", type=int, default=3,
                        help="Max concurrent positions (default: 3)")
    parser.add_argument("--max-hours", type=float, default=0,
                        help="Auto-stop after N hours (default: 0 = run forever)")

    args = parser.parse_args()

    trader = HourlyATMTrader(
        capital=args.capital,
        dry_run=args.dry_run,
        entry_window=tuple(args.entry_window) if args.entry_window else None,
    )
    trader.MAX_PER_TRADE = args.max_per_trade
    trader.MAX_CONCURRENT = args.max_concurrent

    trader.run(interval=args.interval, max_hours=args.max_hours)


if __name__ == "__main__":
    main()
