"""
Kalshi Market Simulator for Backtesting

Simulates Kalshi binary options settlement using historical price data.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Tuple
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import BACKTEST_SETTINGS, SETTLEMENT_FEE_RATE
from src.data.polygon_client import Candle


@dataclass
class SimulatedTrade:
    """A simulated trade for backtesting"""
    entry_time: datetime
    settlement_time: datetime
    strike_price: float
    side: str  # "yes" or "no"
    entry_price: float
    contracts: int
    settlement_price: float = 0.0
    result: str = ""  # "win" or "lose"
    pnl: float = 0.0
    signal_type: str = ""
    confidence: int = 0


@dataclass
class BacktestResult:
    """Results from a backtest run"""
    start_date: datetime
    end_date: datetime
    initial_capital: float
    final_capital: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    total_pnl: float
    win_rate: float
    avg_win: float
    avg_loss: float
    max_drawdown: float
    sharpe_ratio: float
    trades: List[SimulatedTrade] = field(default_factory=list)
    equity_curve: List[Tuple[datetime, float]] = field(default_factory=list)


class KalshiSimulator:
    """
    Simulates Kalshi binary option settlements

    Uses historical price data to determine settlement outcomes.
    """

    def __init__(
        self,
        slippage_cents: float = BACKTEST_SETTINGS.slippage_cents,
        spread_cents: float = BACKTEST_SETTINGS.spread_cents,
        fee_rate: float = SETTLEMENT_FEE_RATE
    ):
        self.slippage = slippage_cents
        self.spread = spread_cents
        self.fee_rate = fee_rate

    def simulate_settlement(
        self,
        settlement_price: float,
        strike_price: float,
        side: str,
        entry_price: float,
        contracts: int
    ) -> Tuple[str, float]:
        """
        Simulate a single trade settlement

        Args:
            settlement_price: Actual BTC price at settlement
            strike_price: The strike price of the binary
            side: "yes" or "no"
            entry_price: Price paid to enter (0-1)
            contracts: Number of contracts

        Returns:
            Tuple of (result, pnl)
        """
        # Binary settles to 1 if price >= strike, 0 otherwise
        yes_wins = settlement_price >= strike_price

        if side == "yes":
            won = yes_wins
        else:
            won = not yes_wins

        if won:
            # Winner gets $1 minus fee
            gross_payout = 1.0 * contracts
            fee = gross_payout * self.fee_rate
            net_payout = gross_payout - fee
            pnl = net_payout - (entry_price * contracts)
            result = "win"
        else:
            # Loser loses entry cost
            pnl = -(entry_price * contracts)
            result = "lose"

        return result, pnl

    def get_settlement_price(
        self,
        candles: List[Candle],
        settlement_time: datetime
    ) -> Optional[float]:
        """
        Get the price at settlement time from candle data

        Kalshi uses the average of prices in the minute before settlement.
        """
        # Find candles in the minute before settlement
        settlement_candles = [
            c for c in candles
            if (settlement_time - timedelta(minutes=1)) <= c.timestamp < settlement_time
        ]

        if not settlement_candles:
            # Fall back to closest candle
            closest = min(
                candles,
                key=lambda c: abs((c.timestamp - settlement_time).total_seconds()),
                default=None
            )
            return closest.close if closest else None

        # Average of OHLC (approximation of real-time prices)
        prices = []
        for c in settlement_candles:
            prices.extend([c.open, c.high, c.low, c.close])

        return sum(prices) / len(prices) if prices else None

    def apply_slippage(self, entry_price: float, side: str) -> float:
        """Apply realistic slippage to entry price"""
        # Always assume we cross the spread and get some slippage
        adjusted = entry_price + self.slippage
        return max(0.01, min(0.99, adjusted))


class Backtester:
    """
    Runs backtests on historical data

    Simulates hourly Kalshi settlements and tracks performance.
    """

    def __init__(
        self,
        initial_capital: float = BACKTEST_SETTINGS.initial_capital
    ):
        self.initial_capital = initial_capital
        self.simulator = KalshiSimulator()

    def run_backtest(
        self,
        candles: List[Candle],
        strategy,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None
    ) -> BacktestResult:
        """
        Run backtest over historical data

        Args:
            candles: Historical minute candles
            strategy: Strategy instance with analyze() method
            start_date: Start of backtest period
            end_date: End of backtest period

        Returns:
            BacktestResult with performance metrics
        """
        if not candles:
            return self._empty_result()

        # Set date range
        if not start_date:
            start_date = candles[0].timestamp
        if not end_date:
            end_date = candles[-1].timestamp

        # Filter candles to date range
        candles = [c for c in candles if start_date <= c.timestamp <= end_date]

        if not candles:
            return self._empty_result()

        # Initialize tracking
        capital = self.initial_capital
        trades: List[SimulatedTrade] = []
        equity_curve: List[Tuple[datetime, float]] = [(start_date, capital)]
        peak_capital = capital

        # Simulate each hour
        current_time = start_date.replace(minute=0, second=0, microsecond=0)

        while current_time <= end_date:
            # Get candles for this hour (lookback + current)
            lookback_start = current_time - timedelta(hours=2)
            hour_candles = [
                c for c in candles
                if lookback_start <= c.timestamp < current_time
            ]

            if len(hour_candles) >= 60:
                # Create mock event and markets for the strategy
                mock_event = self._create_mock_event(current_time)
                current_price = hour_candles[-1].close
                mock_markets = self._create_mock_markets(current_price)

                # Get signal from strategy
                # Simulate 45 minutes before settlement
                signal = strategy.analyze(
                    candles=hour_candles,
                    event=mock_event,
                    markets=mock_markets,
                    minutes_to_settlement=45
                )

                if signal and hasattr(signal, 'confidence') and signal.confidence >= 6:
                    # Calculate position size
                    position_size = strategy.calculate_position_size(signal, capital)

                    if position_size > 0:
                        # Apply slippage
                        entry_price = self.simulator.apply_slippage(
                            signal.entry_price, signal.side
                        )

                        # Get settlement price
                        settlement_price = self.simulator.get_settlement_price(
                            candles, current_time
                        )

                        if settlement_price:
                            # Simulate trade
                            result, pnl = self.simulator.simulate_settlement(
                                settlement_price=settlement_price,
                                strike_price=signal.target_strike,
                                side=signal.side,
                                entry_price=entry_price,
                                contracts=position_size
                            )

                            # Record trade
                            trade = SimulatedTrade(
                                entry_time=current_time - timedelta(minutes=45),
                                settlement_time=current_time,
                                strike_price=signal.target_strike,
                                side=signal.side,
                                entry_price=entry_price,
                                contracts=position_size,
                                settlement_price=settlement_price,
                                result=result,
                                pnl=pnl,
                                signal_type=getattr(signal, 'signal_type', 'momentum'),
                                confidence=signal.confidence
                            )
                            trades.append(trade)

                            # Update capital
                            capital += pnl
                            equity_curve.append((current_time, capital))

                            # Track peak for drawdown
                            if capital > peak_capital:
                                peak_capital = capital

            # Move to next hour
            current_time += timedelta(hours=1)

        # Calculate metrics
        return self._calculate_metrics(
            trades=trades,
            equity_curve=equity_curve,
            start_date=start_date,
            end_date=end_date,
            initial_capital=self.initial_capital,
            final_capital=capital
        )

    def _create_mock_event(self, settlement_time: datetime):
        """Create a mock Kalshi event for backtesting"""
        from src.data.kalshi_client import KalshiEvent

        month_names = ["", "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                       "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

        event_ticker = (
            f"KXBTCD-{settlement_time.year % 100}"
            f"{month_names[settlement_time.month]}"
            f"{settlement_time.day:02d}{settlement_time.hour:02d}"
        )

        return KalshiEvent(
            event_ticker=event_ticker,
            series_ticker="KXBTCD",
            title=f"Bitcoin price on {settlement_time.date()}",
            subtitle=f"At {settlement_time.hour}:00",
            category="Crypto",
            strike_date=settlement_time
        )

    def _create_mock_markets(self, current_price: float):
        """Create mock Kalshi markets around current price"""
        from src.data.kalshi_client import KalshiMarket

        markets = []
        # Create strikes at $500 increments around current price
        base_strike = round(current_price / 500) * 500

        for offset in range(-10, 11):
            strike = base_strike + (offset * 500)

            # Estimate probability based on distance from current price
            distance_pct = (strike - current_price) / current_price
            # Simple linear probability model
            prob = 0.5 - distance_pct * 5  # 5% per 1% move
            prob = max(0.05, min(0.95, prob))

            markets.append(KalshiMarket(
                ticker=f"MOCK-T{strike:.2f}",
                event_ticker="MOCK",
                title="Mock Market",
                subtitle=f"${strike:,.0f} or above",
                status="active",
                close_time=datetime.now(),
                expiration_time=datetime.now(),
                yes_bid=max(0, prob - 0.02),
                yes_ask=min(1, prob + 0.02),
                no_bid=max(0, (1 - prob) - 0.02),
                no_ask=min(1, (1 - prob) + 0.02),
                last_price=prob,
                volume=1000,
                open_interest=500,
                liquidity=10000,
                strike_price=strike
            ))

        return markets

    def _calculate_metrics(
        self,
        trades: List[SimulatedTrade],
        equity_curve: List[Tuple[datetime, float]],
        start_date: datetime,
        end_date: datetime,
        initial_capital: float,
        final_capital: float
    ) -> BacktestResult:
        """Calculate performance metrics from trades"""
        if not trades:
            return BacktestResult(
                start_date=start_date,
                end_date=end_date,
                initial_capital=initial_capital,
                final_capital=final_capital,
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
                total_pnl=0,
                win_rate=0,
                avg_win=0,
                avg_loss=0,
                max_drawdown=0,
                sharpe_ratio=0,
                trades=[],
                equity_curve=equity_curve
            )

        winning = [t for t in trades if t.result == "win"]
        losing = [t for t in trades if t.result == "lose"]

        total_pnl = sum(t.pnl for t in trades)
        win_rate = len(winning) / len(trades) if trades else 0
        avg_win = sum(t.pnl for t in winning) / len(winning) if winning else 0
        avg_loss = sum(t.pnl for t in losing) / len(losing) if losing else 0

        # Calculate max drawdown
        peak = initial_capital
        max_dd = 0
        for _, equity in equity_curve:
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak
            if dd > max_dd:
                max_dd = dd

        # Calculate Sharpe ratio (simplified)
        if len(trades) > 1:
            returns = [t.pnl / initial_capital for t in trades]
            avg_return = sum(returns) / len(returns)
            std_return = (sum((r - avg_return) ** 2 for r in returns) / len(returns)) ** 0.5
            # Annualize assuming 24 trades per day
            sharpe = (avg_return * 24 * 365) / (std_return * (24 * 365) ** 0.5) if std_return > 0 else 0
        else:
            sharpe = 0

        return BacktestResult(
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            final_capital=final_capital,
            total_trades=len(trades),
            winning_trades=len(winning),
            losing_trades=len(losing),
            total_pnl=total_pnl,
            win_rate=win_rate,
            avg_win=avg_win,
            avg_loss=avg_loss,
            max_drawdown=max_dd,
            sharpe_ratio=sharpe,
            trades=trades,
            equity_curve=equity_curve
        )

    def _empty_result(self) -> BacktestResult:
        """Return empty result for no-data case"""
        return BacktestResult(
            start_date=datetime.now(),
            end_date=datetime.now(),
            initial_capital=self.initial_capital,
            final_capital=self.initial_capital,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            total_pnl=0,
            win_rate=0,
            avg_win=0,
            avg_loss=0,
            max_drawdown=0,
            sharpe_ratio=0
        )


def main():
    """Test the backtester with sample data"""
    print("Backtester Test")
    print("=" * 60)
    print("\nNote: Full backtest requires historical data.")
    print("Use scripts/backtest.py for actual backtesting.")


if __name__ == "__main__":
    main()
