"""
Performance Analysis for Backtesting Results
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Dict, Optional
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from src.backtest.simulator import BacktestResult, SimulatedTrade


@dataclass
class PerformanceReport:
    """Detailed performance report"""
    # Basic metrics
    total_return_pct: float
    annualized_return_pct: float
    win_rate: float
    profit_factor: float
    expectancy: float

    # Risk metrics
    max_drawdown_pct: float
    avg_drawdown_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float

    # Trade analysis
    avg_trade_pnl: float
    avg_winning_trade: float
    avg_losing_trade: float
    largest_win: float
    largest_loss: float
    avg_holding_period: float  # minutes

    # Strategy breakdown
    by_signal_type: Dict[str, Dict]
    by_hour: Dict[int, Dict]
    by_confidence: Dict[int, Dict]


class PerformanceAnalyzer:
    """Analyzes backtest results and generates reports"""

    def analyze(self, result: BacktestResult) -> PerformanceReport:
        """Generate comprehensive performance report"""
        trades = result.trades

        if not trades:
            return self._empty_report()

        # Basic metrics
        total_return = (result.final_capital - result.initial_capital) / result.initial_capital
        days = max(1, (result.end_date - result.start_date).days)
        annualized_return = (1 + total_return) ** (365 / days) - 1

        # Profit factor
        gross_profit = sum(t.pnl for t in trades if t.pnl > 0)
        gross_loss = abs(sum(t.pnl for t in trades if t.pnl < 0))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')

        # Expectancy
        expectancy = sum(t.pnl for t in trades) / len(trades)

        # Risk metrics
        returns = [t.pnl / result.initial_capital for t in trades]
        avg_return = sum(returns) / len(returns)

        # Standard deviation
        variance = sum((r - avg_return) ** 2 for r in returns) / len(returns)
        std_dev = variance ** 0.5

        # Downside deviation (for Sortino)
        downside_returns = [r for r in returns if r < 0]
        if downside_returns:
            downside_variance = sum(r ** 2 for r in downside_returns) / len(downside_returns)
            downside_dev = downside_variance ** 0.5
        else:
            downside_dev = 0.0001  # Avoid division by zero

        # Sharpe ratio (annualized, assuming 24 trades/day)
        trades_per_year = 24 * 365
        sharpe = (avg_return * trades_per_year) / (std_dev * trades_per_year ** 0.5) if std_dev > 0 else 0

        # Sortino ratio
        sortino = (avg_return * trades_per_year) / (downside_dev * trades_per_year ** 0.5) if downside_dev > 0 else 0

        # Calmar ratio
        calmar = annualized_return / result.max_drawdown if result.max_drawdown > 0 else float('inf')

        # Average drawdown
        avg_dd = self._calculate_avg_drawdown(result.equity_curve, result.initial_capital)

        # Trade analysis
        winning_trades = [t for t in trades if t.pnl > 0]
        losing_trades = [t for t in trades if t.pnl < 0]

        avg_win = sum(t.pnl for t in winning_trades) / len(winning_trades) if winning_trades else 0
        avg_loss = sum(t.pnl for t in losing_trades) / len(losing_trades) if losing_trades else 0
        largest_win = max(t.pnl for t in trades) if trades else 0
        largest_loss = min(t.pnl for t in trades) if trades else 0

        # Average holding period
        holding_periods = [
            (t.settlement_time - t.entry_time).total_seconds() / 60
            for t in trades
        ]
        avg_holding = sum(holding_periods) / len(holding_periods) if holding_periods else 0

        # Breakdowns
        by_signal_type = self._analyze_by_signal_type(trades)
        by_hour = self._analyze_by_hour(trades)
        by_confidence = self._analyze_by_confidence(trades)

        return PerformanceReport(
            total_return_pct=total_return * 100,
            annualized_return_pct=annualized_return * 100,
            win_rate=result.win_rate * 100,
            profit_factor=profit_factor,
            expectancy=expectancy,
            max_drawdown_pct=result.max_drawdown * 100,
            avg_drawdown_pct=avg_dd * 100,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            calmar_ratio=calmar,
            avg_trade_pnl=expectancy,
            avg_winning_trade=avg_win,
            avg_losing_trade=avg_loss,
            largest_win=largest_win,
            largest_loss=largest_loss,
            avg_holding_period=avg_holding,
            by_signal_type=by_signal_type,
            by_hour=by_hour,
            by_confidence=by_confidence
        )

    def _calculate_avg_drawdown(
        self,
        equity_curve: List,
        initial_capital: float
    ) -> float:
        """Calculate average drawdown from equity curve"""
        if len(equity_curve) < 2:
            return 0

        drawdowns = []
        peak = initial_capital

        for _, equity in equity_curve:
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak
            if dd > 0:
                drawdowns.append(dd)

        return sum(drawdowns) / len(drawdowns) if drawdowns else 0

    def _analyze_by_signal_type(self, trades: List[SimulatedTrade]) -> Dict[str, Dict]:
        """Analyze performance by signal type"""
        by_type = {}

        for trade in trades:
            signal_type = trade.signal_type or "unknown"
            if signal_type not in by_type:
                by_type[signal_type] = {
                    "trades": 0,
                    "wins": 0,
                    "total_pnl": 0
                }

            by_type[signal_type]["trades"] += 1
            if trade.result == "win":
                by_type[signal_type]["wins"] += 1
            by_type[signal_type]["total_pnl"] += trade.pnl

        # Calculate win rates
        for signal_type in by_type:
            data = by_type[signal_type]
            data["win_rate"] = data["wins"] / data["trades"] * 100 if data["trades"] > 0 else 0
            data["avg_pnl"] = data["total_pnl"] / data["trades"] if data["trades"] > 0 else 0

        return by_type

    def _analyze_by_hour(self, trades: List[SimulatedTrade]) -> Dict[int, Dict]:
        """Analyze performance by hour of day"""
        by_hour = {}

        for trade in trades:
            hour = trade.settlement_time.hour
            if hour not in by_hour:
                by_hour[hour] = {
                    "trades": 0,
                    "wins": 0,
                    "total_pnl": 0
                }

            by_hour[hour]["trades"] += 1
            if trade.result == "win":
                by_hour[hour]["wins"] += 1
            by_hour[hour]["total_pnl"] += trade.pnl

        # Calculate win rates
        for hour in by_hour:
            data = by_hour[hour]
            data["win_rate"] = data["wins"] / data["trades"] * 100 if data["trades"] > 0 else 0
            data["avg_pnl"] = data["total_pnl"] / data["trades"] if data["trades"] > 0 else 0

        return by_hour

    def _analyze_by_confidence(self, trades: List[SimulatedTrade]) -> Dict[int, Dict]:
        """Analyze performance by confidence level"""
        by_conf = {}

        for trade in trades:
            conf = trade.confidence
            if conf not in by_conf:
                by_conf[conf] = {
                    "trades": 0,
                    "wins": 0,
                    "total_pnl": 0
                }

            by_conf[conf]["trades"] += 1
            if trade.result == "win":
                by_conf[conf]["wins"] += 1
            by_conf[conf]["total_pnl"] += trade.pnl

        # Calculate win rates
        for conf in by_conf:
            data = by_conf[conf]
            data["win_rate"] = data["wins"] / data["trades"] * 100 if data["trades"] > 0 else 0
            data["avg_pnl"] = data["total_pnl"] / data["trades"] if data["trades"] > 0 else 0

        return by_conf

    def _empty_report(self) -> PerformanceReport:
        """Return empty report for no trades"""
        return PerformanceReport(
            total_return_pct=0,
            annualized_return_pct=0,
            win_rate=0,
            profit_factor=0,
            expectancy=0,
            max_drawdown_pct=0,
            avg_drawdown_pct=0,
            sharpe_ratio=0,
            sortino_ratio=0,
            calmar_ratio=0,
            avg_trade_pnl=0,
            avg_winning_trade=0,
            avg_losing_trade=0,
            largest_win=0,
            largest_loss=0,
            avg_holding_period=0,
            by_signal_type={},
            by_hour={},
            by_confidence={}
        )

    def print_report(self, report: PerformanceReport):
        """Print formatted performance report"""
        print("\n" + "=" * 60)
        print("PERFORMANCE REPORT")
        print("=" * 60)

        print("\n--- Returns ---")
        print(f"Total Return: {report.total_return_pct:+.2f}%")
        print(f"Annualized Return: {report.annualized_return_pct:+.2f}%")
        print(f"Win Rate: {report.win_rate:.1f}%")
        print(f"Profit Factor: {report.profit_factor:.2f}")
        print(f"Expectancy: ${report.expectancy:.2f}/trade")

        print("\n--- Risk Metrics ---")
        print(f"Max Drawdown: {report.max_drawdown_pct:.2f}%")
        print(f"Avg Drawdown: {report.avg_drawdown_pct:.2f}%")
        print(f"Sharpe Ratio: {report.sharpe_ratio:.2f}")
        print(f"Sortino Ratio: {report.sortino_ratio:.2f}")
        print(f"Calmar Ratio: {report.calmar_ratio:.2f}")

        print("\n--- Trade Analysis ---")
        print(f"Avg Trade P&L: ${report.avg_trade_pnl:.2f}")
        print(f"Avg Winning Trade: ${report.avg_winning_trade:.2f}")
        print(f"Avg Losing Trade: ${report.avg_losing_trade:.2f}")
        print(f"Largest Win: ${report.largest_win:.2f}")
        print(f"Largest Loss: ${report.largest_loss:.2f}")
        print(f"Avg Holding Period: {report.avg_holding_period:.0f} minutes")

        if report.by_signal_type:
            print("\n--- By Signal Type ---")
            for signal_type, data in report.by_signal_type.items():
                print(f"  {signal_type}: {data['trades']} trades, "
                      f"{data['win_rate']:.1f}% win rate, "
                      f"${data['avg_pnl']:.2f} avg P&L")

        if report.by_confidence:
            print("\n--- By Confidence Level ---")
            for conf in sorted(report.by_confidence.keys()):
                data = report.by_confidence[conf]
                print(f"  Level {conf}: {data['trades']} trades, "
                      f"{data['win_rate']:.1f}% win rate, "
                      f"${data['avg_pnl']:.2f} avg P&L")

        print("\n" + "=" * 60)


def main():
    """Test the performance analyzer"""
    print("Performance Analyzer Test")
    print("Run backtest first to generate results for analysis.")


if __name__ == "__main__":
    main()
