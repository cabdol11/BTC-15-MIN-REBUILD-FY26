"""
Order Management for Live Trading
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Dict, Any
from enum import Enum
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from src.data.kalshi_client import KalshiClient, Order, KalshiMarket
from src.execution.risk_manager import RiskManager


class OrderStatus(Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass
class ManagedOrder:
    """An order managed by the system"""
    internal_id: str
    kalshi_order_id: Optional[str]
    ticker: str
    event_ticker: str
    strike_price: float
    side: str  # "yes" or "no"
    action: str  # "buy" or "sell"
    quantity: int
    limit_price: float
    status: OrderStatus
    created_time: datetime
    filled_quantity: int = 0
    avg_fill_price: float = 0.0
    signal_type: str = ""
    confidence: int = 0
    notes: str = ""


class OrderManager:
    """
    Manages order lifecycle for the trading system

    Responsibilities:
    - Submit orders to Kalshi
    - Track order status
    - Handle fills and partial fills
    - Coordinate with risk manager
    """

    def __init__(
        self,
        kalshi_client: KalshiClient,
        risk_manager: RiskManager,
        paper_trading: bool = True
    ):
        self.kalshi = kalshi_client
        self.risk = risk_manager
        self.paper_trading = paper_trading

        self.orders: Dict[str, ManagedOrder] = {}  # internal_id -> order
        self.order_counter = 0

    def _generate_order_id(self) -> str:
        """Generate unique internal order ID"""
        self.order_counter += 1
        return f"ORD-{datetime.now().strftime('%Y%m%d%H%M%S')}-{self.order_counter:04d}"

    def submit_order(
        self,
        market: KalshiMarket,
        side: str,
        quantity: int,
        limit_price: float,
        signal_type: str = "",
        confidence: int = 0
    ) -> Optional[ManagedOrder]:
        """
        Submit a new order

        Args:
            market: The Kalshi market to trade
            side: "yes" or "no"
            quantity: Number of contracts
            limit_price: Limit price (0-1)
            signal_type: Strategy signal type
            confidence: Signal confidence (1-10)

        Returns:
            ManagedOrder if successful, None otherwise
        """
        # Check risk limits
        can_trade, reason = self.risk.can_trade()
        if not can_trade:
            print(f"Order rejected by risk manager: {reason}")
            return None

        # Check position limits
        adjusted_qty, msg = self.risk.check_position_limit(
            market.ticker, quantity, limit_price
        )
        if adjusted_qty <= 0:
            print(f"Order rejected: {msg}")
            return None

        if adjusted_qty != quantity:
            print(f"Quantity adjusted: {msg}")
            quantity = adjusted_qty

        # Create managed order
        internal_id = self._generate_order_id()
        order = ManagedOrder(
            internal_id=internal_id,
            kalshi_order_id=None,
            ticker=market.ticker,
            event_ticker=market.event_ticker,
            strike_price=market.strike_price or 0,
            side=side,
            action="buy",
            quantity=quantity,
            limit_price=limit_price,
            status=OrderStatus.PENDING,
            created_time=datetime.now(),
            signal_type=signal_type,
            confidence=confidence
        )

        # Submit to Kalshi (or simulate in paper trading)
        if self.paper_trading:
            # Simulate immediate fill in paper trading
            order.status = OrderStatus.FILLED
            order.filled_quantity = quantity
            order.avg_fill_price = limit_price
            order.kalshi_order_id = f"PAPER-{internal_id}"

            # Register position
            self.risk.register_position(
                ticker=market.ticker,
                strike_price=market.strike_price or 0,
                side=side,
                quantity=quantity,
                entry_price=limit_price,
                event_ticker=market.event_ticker
            )

            print(f"[PAPER] Order filled: {quantity} {side.upper()} @ ${limit_price:.2f}")
        else:
            # Submit to real Kalshi API
            kalshi_order = self.kalshi.place_order(
                ticker=market.ticker,
                side=side,
                action="buy",
                price=limit_price,
                quantity=quantity
            )

            if kalshi_order:
                order.kalshi_order_id = kalshi_order.order_id
                order.status = OrderStatus.SUBMITTED
                print(f"Order submitted: {kalshi_order.order_id}")
            else:
                order.status = OrderStatus.REJECTED
                order.notes = "Kalshi API rejection"
                print("Order rejected by Kalshi")
                return None

        self.orders[internal_id] = order
        return order

    def cancel_order(self, internal_id: str) -> bool:
        """Cancel an open order"""
        if internal_id not in self.orders:
            return False

        order = self.orders[internal_id]

        if order.status not in [OrderStatus.PENDING, OrderStatus.SUBMITTED]:
            print(f"Cannot cancel order in status {order.status}")
            return False

        if self.paper_trading:
            order.status = OrderStatus.CANCELLED
            print(f"[PAPER] Order cancelled: {internal_id}")
            return True
        else:
            if order.kalshi_order_id:
                success = self.kalshi.cancel_order(order.kalshi_order_id)
                if success:
                    order.status = OrderStatus.CANCELLED
                return success
            return False

    def update_order_status(self, internal_id: str) -> Optional[OrderStatus]:
        """Update order status from Kalshi"""
        if internal_id not in self.orders:
            return None

        order = self.orders[internal_id]

        if self.paper_trading:
            return order.status

        # Query Kalshi for order status
        # (In a real implementation, you'd use the Kalshi API to check order status)
        # For now, return current status
        return order.status

    def get_open_orders(self) -> List[ManagedOrder]:
        """Get all open orders"""
        return [
            o for o in self.orders.values()
            if o.status in [OrderStatus.PENDING, OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED]
        ]

    def get_filled_orders(self) -> List[ManagedOrder]:
        """Get all filled orders"""
        return [o for o in self.orders.values() if o.status == OrderStatus.FILLED]

    def record_settlement(
        self,
        ticker: str,
        settlement_price: float,
        strike_price: float
    ) -> float:
        """
        Record settlement outcome for a position

        Args:
            ticker: Market ticker
            settlement_price: BTC price at settlement
            strike_price: Strike price of the binary

        Returns:
            P&L from the settlement
        """
        # Find the position
        positions = self.risk.get_open_positions()
        position = next((p for p in positions if p.ticker == ticker), None)

        if not position:
            print(f"No position found for {ticker}")
            return 0

        # Determine outcome
        yes_wins = settlement_price >= strike_price

        if position.side == "yes":
            won = yes_wins
        else:
            won = not yes_wins

        # Calculate P&L
        if won:
            gross_pnl = (1.0 - position.entry_price) * position.quantity
            fee = 1.0 * position.quantity * 0.007  # 0.7% fee on winnings
            pnl = gross_pnl - fee
        else:
            pnl = -position.entry_price * position.quantity
            fee = 0

        # Record in risk manager
        self.risk.close_position(ticker, pnl, fee)

        result = "WON" if won else "LOST"
        print(f"Settlement: {ticker} {result} - P&L: ${pnl:.2f}")

        return pnl

    def get_trade_summary(self) -> Dict[str, Any]:
        """Get summary of trading activity"""
        filled = self.get_filled_orders()

        return {
            "total_orders": len(self.orders),
            "filled_orders": len(filled),
            "open_orders": len(self.get_open_orders()),
            "total_contracts": sum(o.filled_quantity for o in filled),
            "total_notional": sum(o.filled_quantity * o.avg_fill_price for o in filled),
            "by_signal_type": self._group_by_signal_type(filled)
        }

    def _group_by_signal_type(self, orders: List[ManagedOrder]) -> Dict[str, int]:
        """Group orders by signal type"""
        by_type = {}
        for order in orders:
            signal = order.signal_type or "unknown"
            by_type[signal] = by_type.get(signal, 0) + 1
        return by_type


class ExecutionEngine:
    """
    Main execution engine that coordinates trading

    Brings together:
    - Signal generation (from strategies)
    - Risk management
    - Order execution
    """

    def __init__(
        self,
        kalshi_client: KalshiClient,
        paper_trading: bool = True
    ):
        self.kalshi = kalshi_client
        self.risk = RiskManager()
        self.orders = OrderManager(kalshi_client, self.risk, paper_trading)
        self.paper_trading = paper_trading

    def initialize(self, capital: float):
        """Initialize the execution engine"""
        self.risk.initialize(capital)
        print(f"Execution engine initialized with ${capital:,.2f}")
        print(f"Paper trading: {self.paper_trading}")

    def execute_signal(
        self,
        signal,  # Signal from strategy
        market: KalshiMarket,
        available_capital: float
    ) -> Optional[ManagedOrder]:
        """
        Execute a trading signal

        Args:
            signal: Signal from strategy (has side, entry_price, confidence)
            market: Target Kalshi market
            available_capital: Capital available for trading

        Returns:
            ManagedOrder if executed, None otherwise
        """
        # Calculate position size
        win_prob = 0.50 + (signal.confidence - 5) * 0.02
        quantity = self.risk.calculate_kelly_size(
            win_probability=win_prob,
            entry_price=signal.entry_price,
            available_capital=available_capital
        )

        if quantity <= 0:
            print("Position size is 0 - skipping trade")
            return None

        # Submit order
        order = self.orders.submit_order(
            market=market,
            side=signal.side,
            quantity=quantity,
            limit_price=signal.entry_price,
            signal_type=getattr(signal, 'signal_type', 'unknown'),
            confidence=signal.confidence
        )

        return order

    def process_settlement(self, ticker: str, settlement_price: float, strike_price: float):
        """Process settlement for a position"""
        return self.orders.record_settlement(ticker, settlement_price, strike_price)

    def get_status(self) -> str:
        """Get execution engine status"""
        lines = [
            "=== Execution Engine Status ===",
            f"Mode: {'Paper Trading' if self.paper_trading else 'LIVE TRADING'}",
            "",
            self.risk.get_status_report(),
            "",
            "--- Order Summary ---",
        ]

        summary = self.orders.get_trade_summary()
        lines.extend([
            f"Total Orders: {summary['total_orders']}",
            f"Filled: {summary['filled_orders']}",
            f"Open: {summary['open_orders']}",
            f"Total Contracts: {summary['total_contracts']}",
            f"Total Notional: ${summary['total_notional']:.2f}",
        ])

        return "\n".join(lines)


def main():
    """Test order manager"""
    print("Order Manager Test")
    print("=" * 50)

    # Create mock components
    kalshi = KalshiClient()
    risk = RiskManager()
    risk.initialize(10000)

    om = OrderManager(kalshi, risk, paper_trading=True)

    # Create a mock market
    from src.data.kalshi_client import KalshiMarket
    mock_market = KalshiMarket(
        ticker="KXBTCD-26FEB0417-T95000.00",
        event_ticker="KXBTCD-26FEB0417",
        title="Test Market",
        subtitle="$95,000 or above",
        status="active",
        close_time=datetime.now(),
        expiration_time=datetime.now(),
        yes_bid=0.48,
        yes_ask=0.52,
        no_bid=0.48,
        no_ask=0.52,
        last_price=0.50,
        volume=100,
        open_interest=50,
        liquidity=5000,
        strike_price=95000.0
    )

    # Submit test order
    print("\nSubmitting test order...")
    order = om.submit_order(
        market=mock_market,
        side="yes",
        quantity=10,
        limit_price=0.52,
        signal_type="test",
        confidence=7
    )

    if order:
        print(f"Order created: {order.internal_id}")
        print(f"Status: {order.status}")
        print(f"Filled: {order.filled_quantity} contracts @ ${order.avg_fill_price:.2f}")

    # Check summary
    print("\n" + "=" * 50)
    summary = om.get_trade_summary()
    print(f"Trade Summary: {summary}")

    print("\n" + risk.get_status_report())


if __name__ == "__main__":
    main()
