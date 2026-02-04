"""
Risk Management for Live Trading
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, date
from typing import Dict, List, Optional
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import RISK_PARAMS


@dataclass
class Position:
    """An open position"""
    ticker: str
    strike_price: float
    side: str  # "yes" or "no"
    quantity: int
    entry_price: float
    entry_time: datetime
    event_ticker: str


@dataclass
class DailyStats:
    """Daily trading statistics"""
    date: date
    trades: int = 0
    wins: int = 0
    losses: int = 0
    gross_pnl: float = 0.0
    fees: float = 0.0
    net_pnl: float = 0.0


class RiskManager:
    """
    Manages trading risk limits and position sizing

    Enforces:
    - Maximum position per strike
    - Maximum open positions
    - Daily loss limits
    - Minimum edge threshold
    """

    def __init__(self, params: RISK_PARAMS = RISK_PARAMS):
        self.params = params
        self.positions: Dict[str, Position] = {}  # ticker -> Position
        self.daily_stats: Dict[date, DailyStats] = {}
        self.start_of_day_capital: float = 0

    def initialize(self, starting_capital: float):
        """Initialize risk manager with starting capital"""
        self.start_of_day_capital = starting_capital
        today = date.today()
        if today not in self.daily_stats:
            self.daily_stats[today] = DailyStats(date=today)

    def can_trade(self, expected_edge: float = 0) -> tuple[bool, str]:
        """
        Check if trading is allowed based on current risk state

        Args:
            expected_edge: Expected edge of the trade (0-1)

        Returns:
            Tuple of (allowed, reason)
        """
        today = date.today()
        stats = self.daily_stats.get(today, DailyStats(date=today))

        # Check daily loss limit
        if stats.net_pnl <= -self.params.max_daily_loss:
            return False, f"Daily loss limit reached (${stats.net_pnl:.2f})"

        # Check max open positions
        if len(self.positions) >= self.params.max_open_positions:
            return False, f"Max open positions reached ({len(self.positions)})"

        # Check minimum edge
        if expected_edge < self.params.min_edge_threshold:
            return False, f"Edge below threshold ({expected_edge:.2%} < {self.params.min_edge_threshold:.2%})"

        return True, "OK"

    def check_position_limit(
        self,
        ticker: str,
        proposed_quantity: int,
        entry_price: float
    ) -> tuple[int, str]:
        """
        Check position limits and return adjusted quantity

        Args:
            ticker: Market ticker
            proposed_quantity: Desired number of contracts
            entry_price: Entry price per contract

        Returns:
            Tuple of (adjusted_quantity, message)
        """
        proposed_value = proposed_quantity * entry_price

        # Check against max position per strike
        if proposed_value > self.params.max_position_per_strike:
            adjusted_quantity = int(self.params.max_position_per_strike / entry_price)
            return adjusted_quantity, f"Reduced to {adjusted_quantity} contracts (max position limit)"

        # Check if we already have a position in this ticker
        if ticker in self.positions:
            existing = self.positions[ticker]
            total_quantity = existing.quantity + proposed_quantity
            total_value = total_quantity * entry_price

            if total_value > self.params.max_position_per_strike:
                max_additional = int(
                    (self.params.max_position_per_strike - existing.quantity * existing.entry_price)
                    / entry_price
                )
                return max(0, max_additional), f"Reduced to {max_additional} contracts (existing position)"

        return proposed_quantity, "OK"

    def register_position(
        self,
        ticker: str,
        strike_price: float,
        side: str,
        quantity: int,
        entry_price: float,
        event_ticker: str
    ):
        """Register a new position"""
        self.positions[ticker] = Position(
            ticker=ticker,
            strike_price=strike_price,
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            entry_time=datetime.now(),
            event_ticker=event_ticker
        )

    def close_position(self, ticker: str, pnl: float, fee: float = 0):
        """Close a position and record P&L"""
        if ticker in self.positions:
            del self.positions[ticker]

        today = date.today()
        if today not in self.daily_stats:
            self.daily_stats[today] = DailyStats(date=today)

        stats = self.daily_stats[today]
        stats.trades += 1
        stats.gross_pnl += pnl
        stats.fees += fee
        stats.net_pnl = stats.gross_pnl - stats.fees

        if pnl > 0:
            stats.wins += 1
        else:
            stats.losses += 1

    def get_open_positions(self) -> List[Position]:
        """Get all open positions"""
        return list(self.positions.values())

    def get_position_value(self) -> float:
        """Get total value of open positions"""
        return sum(p.quantity * p.entry_price for p in self.positions.values())

    def get_daily_pnl(self) -> float:
        """Get today's P&L"""
        today = date.today()
        stats = self.daily_stats.get(today)
        return stats.net_pnl if stats else 0

    def get_remaining_daily_risk(self) -> float:
        """Get remaining risk budget for today"""
        daily_pnl = self.get_daily_pnl()
        return self.params.max_daily_loss + daily_pnl  # Positive = room to lose more

    def calculate_kelly_size(
        self,
        win_probability: float,
        entry_price: float,
        available_capital: float
    ) -> int:
        """
        Calculate position size using Kelly criterion

        Args:
            win_probability: Estimated win probability (0-1)
            entry_price: Entry price per contract
            available_capital: Capital available for trading

        Returns:
            Number of contracts to trade
        """
        if win_probability <= 0.5:
            return 0

        # Kelly formula for binary options
        # f* = (bp - q) / b
        # where b = odds received on win, p = prob of win, q = prob of loss
        b = (1 - entry_price) / entry_price  # Odds
        p = win_probability
        q = 1 - p

        kelly = (b * p - q) / b if b > 0 else 0

        # Apply fractional Kelly for safety
        kelly_fraction = max(0, kelly * self.params.kelly_fraction)

        # Calculate position
        position_dollars = available_capital * kelly_fraction
        position_dollars = min(position_dollars, self.params.max_position_per_strike)
        position_dollars = min(position_dollars, self.get_remaining_daily_risk())

        num_contracts = int(position_dollars / entry_price)
        return max(0, num_contracts)

    def should_stop_trading(self) -> tuple[bool, str]:
        """Check if trading should stop for the day"""
        today = date.today()
        stats = self.daily_stats.get(today)

        if not stats:
            return False, "No trades today"

        # Stop if daily loss limit hit
        if stats.net_pnl <= -self.params.max_daily_loss:
            return True, f"Daily loss limit reached (${stats.net_pnl:.2f})"

        # Stop if too many consecutive losses (circuit breaker)
        if stats.losses >= 5 and stats.wins == 0:
            return True, "5 consecutive losses - circuit breaker"

        return False, "OK"

    def get_status_report(self) -> str:
        """Generate status report"""
        today = date.today()
        stats = self.daily_stats.get(today, DailyStats(date=today))

        report = [
            "=== Risk Manager Status ===",
            f"Date: {today}",
            f"Open Positions: {len(self.positions)} / {self.params.max_open_positions}",
            f"Position Value: ${self.get_position_value():.2f}",
            f"",
            f"Today's Stats:",
            f"  Trades: {stats.trades}",
            f"  Wins: {stats.wins}",
            f"  Losses: {stats.losses}",
            f"  Win Rate: {stats.wins/stats.trades*100:.1f}%" if stats.trades > 0 else "  Win Rate: N/A",
            f"  Gross P&L: ${stats.gross_pnl:.2f}",
            f"  Fees: ${stats.fees:.2f}",
            f"  Net P&L: ${stats.net_pnl:.2f}",
            f"",
            f"Risk Budget Remaining: ${self.get_remaining_daily_risk():.2f}"
        ]

        return "\n".join(report)


def main():
    """Test risk manager"""
    print("Risk Manager Test")
    print("=" * 50)

    rm = RiskManager()
    rm.initialize(starting_capital=10000)

    print(rm.get_status_report())

    # Test position size calculation
    print("\n--- Position Sizing Test ---")
    size = rm.calculate_kelly_size(
        win_probability=0.60,
        entry_price=0.50,
        available_capital=10000
    )
    print(f"Kelly size for 60% win prob, $0.50 entry: {size} contracts")

    # Test trading check
    can_trade, reason = rm.can_trade(expected_edge=0.10)
    print(f"\nCan trade with 10% edge: {can_trade} ({reason})")

    can_trade, reason = rm.can_trade(expected_edge=0.02)
    print(f"Can trade with 2% edge: {can_trade} ({reason})")


if __name__ == "__main__":
    main()
