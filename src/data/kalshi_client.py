"""
Kalshi API client for market data and order execution

Optimized for crypto markets using series/event/market hierarchy:
- Series (e.g., KXBTCD) = Bitcoin hourly price markets
- Events (e.g., KXBTCD-26FEB0417) = One hourly settlement
- Markets = Individual strikes within an event
"""
import time
import hmac
import hashlib
import base64
import requests
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
from dataclasses import dataclass, field
import sys
import os

# RSA signing for Kalshi API
try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.backends import default_backend
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import KALSHI_API_KEY, KALSHI_API_SECRET, KALSHI_BASE_URL, KALSHI_DEMO_URL

# Public API base URL (no auth required for market data)
KALSHI_PUBLIC_URL = "https://api.elections.kalshi.com/trade-api/v2"


@dataclass
class KalshiEvent:
    """Kalshi event (one hourly settlement)"""
    event_ticker: str
    series_ticker: str
    title: str
    subtitle: str
    category: str
    strike_date: datetime

    @property
    def settlement_hour_est(self) -> int:
        """Extract settlement hour in EST from event ticker"""
        # Format: KXBTCD-26FEB0417 -> 17 (5pm EST)
        try:
            return int(self.event_ticker[-2:])
        except (ValueError, IndexError):
            return 0


@dataclass
class KalshiMarket:
    """Kalshi market data"""
    ticker: str
    event_ticker: str
    title: str
    subtitle: str
    status: str
    close_time: datetime
    expiration_time: datetime
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    last_price: Optional[float]
    volume: int
    open_interest: int
    liquidity: float
    strike_price: Optional[float] = None

    @property
    def mid_price(self) -> float:
        """Calculate mid price from yes bid/ask"""
        if self.yes_bid > 0 and self.yes_ask > 0:
            return (self.yes_bid + self.yes_ask) / 2
        elif self.yes_ask > 0:
            return self.yes_ask
        elif self.yes_bid > 0:
            return self.yes_bid
        return 0.5

    @property
    def spread(self) -> float:
        """Calculate bid-ask spread"""
        if self.yes_bid > 0 and self.yes_ask > 0:
            return self.yes_ask - self.yes_bid
        return 1.0  # Max spread if no quotes

    @property
    def implied_probability(self) -> float:
        """Get implied probability from mid price"""
        return self.mid_price


@dataclass
class OrderBook:
    """Kalshi orderbook data"""
    ticker: str
    yes_bids: List[Dict[str, Any]] = field(default_factory=list)
    yes_asks: List[Dict[str, Any]] = field(default_factory=list)
    no_bids: List[Dict[str, Any]] = field(default_factory=list)
    no_asks: List[Dict[str, Any]] = field(default_factory=list)
    timestamp: datetime = field(default_factory=datetime.now)


@dataclass
class Order:
    """Kalshi order"""
    order_id: str
    ticker: str
    side: str  # "yes" or "no"
    action: str  # "buy" or "sell"
    price: float
    quantity: int
    status: str
    created_time: datetime
    filled_quantity: int = 0


class KalshiClient:
    """
    Client for Kalshi trading API

    Uses public API for market data (no auth required).
    Auth only needed for trading operations.
    """

    # Crypto series tickers
    SERIES_BTC_HOURLY = "KXBTCD"

    def __init__(
        self,
        api_key: str = KALSHI_API_KEY,
        api_secret: str = KALSHI_API_SECRET,
        demo: bool = False,
        use_public_api: bool = True
    ):
        self.api_key = api_key
        self.api_secret = api_secret
        self.trading_url = KALSHI_DEMO_URL if demo else KALSHI_BASE_URL
        self.public_url = KALSHI_PUBLIC_URL
        self.use_public_api = use_public_api
        self.session = requests.Session()

    def _get_auth_headers(self, method: str, path: str, body: str = "") -> Dict[str, str]:
        """Generate authentication headers for Kalshi API v2 using RSA-PSS signing"""
        timestamp = str(int(time.time() * 1000))
        # Note: path should include /trade-api/v2 prefix, body is NOT included in signature
        msg = f"{timestamp}{method}{path}"

        if HAS_CRYPTO and self.api_secret:
            # Use RSA-PSS signing (Kalshi's required method)
            try:
                # Load the private key
                pem_key = f"-----BEGIN RSA PRIVATE KEY-----\n{self.api_secret}\n-----END RSA PRIVATE KEY-----"
                private_key = serialization.load_pem_private_key(
                    pem_key.encode(),
                    password=None,
                    backend=default_backend()
                )

                # Sign with RSA-PSS, SHA256, MGF1, salt_length=digest_size
                signature_bytes = private_key.sign(
                    msg.encode(),
                    padding.PSS(
                        mgf=padding.MGF1(hashes.SHA256()),
                        salt_length=hashes.SHA256().digest_size
                    ),
                    hashes.SHA256()
                )
                signature = base64.b64encode(signature_bytes).decode()
            except Exception as e:
                print(f"RSA signing error: {e}")
                raise
        else:
            raise RuntimeError("cryptography package required for Kalshi API authentication")

        return {
            "KALSHI-ACCESS-KEY": self.api_key,
            "KALSHI-ACCESS-SIGNATURE": signature,
            "KALSHI-ACCESS-TIMESTAMP": timestamp,
            "Content-Type": "application/json"
        }

    def _make_public_request(
        self,
        endpoint: str,
        params: Optional[Dict] = None
    ) -> Dict:
        """Make unauthenticated request to public API"""
        url = f"{self.public_url}{endpoint}"
        response = self.session.get(url, params=params)
        response.raise_for_status()
        return response.json()

    def _make_auth_request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict] = None,
        data: Optional[Dict] = None
    ) -> Dict:
        """Make authenticated request to trading API"""
        import json
        url = f"{self.trading_url}{endpoint}"
        # Full path for signature (includes /trade-api/v2 prefix)
        full_path = f"/trade-api/v2{endpoint}"
        headers = self._get_auth_headers(method, full_path)

        if method == "GET":
            response = self.session.get(url, headers=headers, params=params)
        elif method == "POST":
            response = self.session.post(url, headers=headers, json=data)
        elif method == "DELETE":
            response = self.session.delete(url, headers=headers)
        else:
            raise ValueError(f"Unsupported method: {method}")

        response.raise_for_status()
        return response.json()

    # ========== Series Methods ==========

    def get_series(self, series_ticker: str) -> Optional[Dict]:
        """Get series information"""
        try:
            data = self._make_public_request(f"/series/{series_ticker}")
            return data.get("series")
        except Exception as e:
            print(f"Error fetching series {series_ticker}: {e}")
            return None

    # ========== Events Methods (Efficient!) ==========

    def get_events(
        self,
        series_ticker: str = "KXBTCD",
        status: str = "open",
        limit: int = 50
    ) -> List[KalshiEvent]:
        """
        Get events for a series (each event = one hourly settlement)

        This is the efficient way to find trading opportunities.
        """
        params = {
            "series_ticker": series_ticker,
            "status": status,
            "limit": limit
        }

        try:
            data = self._make_public_request("/events", params=params)
            events = []

            for e in data.get("events", []):
                strike_date = datetime.now()
                if e.get("strike_date"):
                    strike_date = datetime.fromisoformat(
                        e["strike_date"].replace("Z", "+00:00")
                    )

                events.append(KalshiEvent(
                    event_ticker=e.get("event_ticker", ""),
                    series_ticker=e.get("series_ticker", ""),
                    title=e.get("title", ""),
                    subtitle=e.get("sub_title", ""),
                    category=e.get("category", ""),
                    strike_date=strike_date
                ))

            return events
        except Exception as e:
            print(f"Error fetching events: {e}")
            return []

    def get_upcoming_btc_events(self, hours_ahead: int = 24) -> List[KalshiEvent]:
        """Get upcoming BTC hourly events"""
        events = self.get_events(series_ticker=self.SERIES_BTC_HOURLY, status="open")

        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(hours=hours_ahead)

        upcoming = [
            e for e in events
            if e.strike_date.replace(tzinfo=timezone.utc) <= cutoff
        ]

        # Sort by settlement time
        upcoming.sort(key=lambda e: e.strike_date)
        return upcoming

    # ========== Markets Methods ==========

    def get_markets_for_event(
        self,
        event_ticker: str,
        limit: int = 100
    ) -> List[KalshiMarket]:
        """
        Get all markets (strikes) for a specific event

        This is the efficient way to get strike prices for trading.
        """
        params = {
            "event_ticker": event_ticker,
            "limit": limit
        }

        try:
            data = self._make_public_request("/markets", params=params)
            return self._parse_markets(data.get("markets", []))
        except Exception as e:
            print(f"Error fetching markets for {event_ticker}: {e}")
            return []

    def get_market(self, ticker: str) -> Optional[KalshiMarket]:
        """Fetch single market by ticker"""
        try:
            data = self._make_public_request(f"/markets/{ticker}")
            markets = self._parse_markets([data.get("market", {})])
            return markets[0] if markets else None
        except Exception as e:
            print(f"Error fetching market {ticker}: {e}")
            return None

    def get_market_raw(self, ticker: str) -> Optional[Dict]:
        """Fetch single market by ticker, returning raw API dict.

        Unlike get_market(), this preserves 'status' and 'result' fields
        needed for settlement reconciliation.
        """
        try:
            data = self._make_public_request(f"/markets/{ticker}")
            return data.get("market")
        except Exception as e:
            print(f"Error fetching raw market {ticker}: {e}")
            return None

    def _parse_markets(self, markets_data: List[Dict]) -> List[KalshiMarket]:
        """Parse market data from API response"""
        markets = []
        for m in markets_data:
            ticker = m.get("ticker", "")

            # Parse strike price from ticker or floor_strike
            strike_price = m.get("floor_strike")
            if strike_price is None and "-T" in ticker:
                try:
                    strike_str = ticker.split("-T")[-1]
                    strike_price = float(strike_str)
                except (ValueError, IndexError):
                    pass

            # Parse timestamps
            close_time = datetime.now()
            if m.get("close_time"):
                close_time = datetime.fromisoformat(
                    m["close_time"].replace("Z", "+00:00")
                )

            exp_time = datetime.now()
            if m.get("expected_expiration_time"):
                exp_time = datetime.fromisoformat(
                    m["expected_expiration_time"].replace("Z", "+00:00")
                )

            market = KalshiMarket(
                ticker=ticker,
                event_ticker=m.get("event_ticker", ""),
                title=m.get("title", ""),
                subtitle=m.get("subtitle", ""),
                status=m.get("status", ""),
                close_time=close_time,
                expiration_time=exp_time,
                yes_bid=m.get("yes_bid", 0) / 100,
                yes_ask=m.get("yes_ask", 0) / 100,
                no_bid=m.get("no_bid", 0) / 100,
                no_ask=m.get("no_ask", 0) / 100,
                last_price=m.get("last_price", 0) / 100 if m.get("last_price") else None,
                volume=m.get("volume", 0),
                open_interest=m.get("open_interest", 0),
                liquidity=m.get("liquidity", 0) / 100,
                strike_price=strike_price
            )
            markets.append(market)

        # Sort by strike price
        markets.sort(key=lambda m: m.strike_price or 0)
        return markets

    # ========== Convenience Methods ==========

    def get_btc_markets_for_hour(self, settlement_hour: datetime) -> List[KalshiMarket]:
        """
        Get all BTC markets settling at a specific hour

        Args:
            settlement_hour: Target settlement time (will find closest event)
        """
        events = self.get_events(series_ticker=self.SERIES_BTC_HOURLY)

        # Find event closest to target hour
        target = settlement_hour.replace(tzinfo=timezone.utc)

        closest_event = None
        min_diff = timedelta(days=365)

        for event in events:
            event_time = event.strike_date.replace(tzinfo=timezone.utc)
            diff = abs(event_time - target)
            if diff < min_diff:
                min_diff = diff
                closest_event = event

        if not closest_event:
            return []

        return self.get_markets_for_event(closest_event.event_ticker)

    def find_atm_market(
        self,
        current_price: float,
        event_ticker: str
    ) -> Optional[KalshiMarket]:
        """Find the at-the-money market closest to current BTC price"""
        markets = self.get_markets_for_event(event_ticker)

        if not markets:
            return None

        return min(
            markets,
            key=lambda m: abs((m.strike_price or 0) - current_price)
        )

    def get_strikes_around_price(
        self,
        current_price: float,
        event_ticker: str,
        num_strikes: int = 5
    ) -> List[KalshiMarket]:
        """Get strikes around current price (N above, N below)"""
        markets = self.get_markets_for_event(event_ticker)

        if not markets:
            return []

        # Find ATM index
        atm_idx = 0
        min_diff = float('inf')
        for i, m in enumerate(markets):
            diff = abs((m.strike_price or 0) - current_price)
            if diff < min_diff:
                min_diff = diff
                atm_idx = i

        # Get range around ATM
        start = max(0, atm_idx - num_strikes)
        end = min(len(markets), atm_idx + num_strikes + 1)

        return markets[start:end]

    # ========== Order Book ==========

    def get_orderbook(self, ticker: str, depth: int = 10) -> Optional[OrderBook]:
        """Fetch orderbook for a market"""
        try:
            params = {"depth": depth}
            data = self._make_public_request(f"/markets/{ticker}/orderbook", params=params)

            ob = data.get("orderbook", {})
            return OrderBook(
                ticker=ticker,
                yes_bids=[{"price": b[0] / 100, "quantity": b[1]} for b in ob.get("yes", [])],
                yes_asks=[{"price": a[0] / 100, "quantity": a[1]} for a in ob.get("yes", [])],
                no_bids=[{"price": b[0] / 100, "quantity": b[1]} for b in ob.get("no", [])],
                no_asks=[{"price": a[0] / 100, "quantity": a[1]} for a in ob.get("no", [])],
                timestamp=datetime.now()
            )
        except Exception as e:
            print(f"Error fetching orderbook for {ticker}: {e}")
            return None

    # ========== Trading Methods (Require Auth) ==========

    def place_order(
        self,
        ticker: str,
        side: str,
        action: str,
        price: float,
        quantity: int
    ) -> Optional[Order]:
        """Place an order on Kalshi (requires authentication)"""
        data = {
            "ticker": ticker,
            "side": side,
            "action": action,
            "type": "limit",
            "count": quantity,
            "yes_price" if side == "yes" else "no_price": int(price * 100)
        }

        try:
            response = self._make_auth_request("POST", "/portfolio/orders", data=data)
            order_data = response.get("order", {})

            return Order(
                order_id=order_data.get("order_id", ""),
                ticker=ticker,
                side=side,
                action=action,
                price=price,
                quantity=quantity,
                status=order_data.get("status", "pending"),
                created_time=datetime.now(),
                filled_quantity=order_data.get("filled_count", 0)
            )
        except Exception as e:
            print(f"Error placing order: {e}")
            return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancel an open order"""
        try:
            self._make_auth_request("DELETE", f"/portfolio/orders/{order_id}")
            return True
        except Exception as e:
            print(f"Error canceling order {order_id}: {e}")
            return False

    def get_positions(self) -> List[Dict[str, Any]]:
        """Get current positions"""
        try:
            data = self._make_auth_request("GET", "/portfolio/positions")
            return data.get("market_positions", [])
        except Exception as e:
            print(f"Error fetching positions: {e}")
            return []

    def get_balance(self) -> float:
        """Get account balance in dollars"""
        try:
            data = self._make_auth_request("GET", "/portfolio/balance")
            return data.get("balance", 0) / 100
        except Exception as e:
            print(f"Error fetching balance: {e}")
            return 0.0


# ========== Utility Functions ==========

def parse_kxbtcd_ticker(ticker: str) -> Dict[str, Any]:
    """
    Parse KXBTCD ticker format

    Format: KXBTCD-YYMMMDDTT-TXXXXX.XX
    Example: KXBTCD-26FEB0617-T94249.99
    """
    parts = ticker.split("-")
    if len(parts) != 3:
        return {}

    date_part = parts[1]
    year = int("20" + date_part[:2])
    month_str = date_part[2:5]
    day = int(date_part[5:7])
    hour = int(date_part[7:9])

    month_map = {
        "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
        "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12
    }
    month = month_map.get(month_str, 1)
    settlement_time = datetime(year, month, day, hour, 0, 0)

    strike_str = parts[2].replace("T", "")
    strike_price = float(strike_str)

    return {
        "settlement_time": settlement_time,
        "strike_price": strike_price,
        "event_ticker": f"{parts[0]}-{parts[1]}"
    }


def generate_kxbtcd_ticker(settlement_time: datetime, strike_price: float) -> str:
    """Generate KXBTCD ticker from parameters"""
    month_map = {
        1: "JAN", 2: "FEB", 3: "MAR", 4: "APR", 5: "MAY", 6: "JUN",
        7: "JUL", 8: "AUG", 9: "SEP", 10: "OCT", 11: "NOV", 12: "DEC"
    }

    year_str = str(settlement_time.year)[-2:]
    month_str = month_map[settlement_time.month]
    day_str = f"{settlement_time.day:02d}"
    hour_str = f"{settlement_time.hour:02d}"

    return f"KXBTCD-{year_str}{month_str}{day_str}{hour_str}-T{strike_price:.2f}"


def main():
    """Test the optimized Kalshi client"""
    print("Kalshi Client Test (Optimized)")
    print("=" * 60)

    client = KalshiClient()

    # Test 1: Get series info
    print("\n1. Series Info:")
    series = client.get_series("KXBTCD")
    if series:
        print(f"   Title: {series.get('title')}")
        print(f"   Category: {series.get('category')}")
        print(f"   Frequency: {series.get('frequency')}")

    # Test 2: Get upcoming events (efficient!)
    print("\n2. Upcoming BTC Events (next 6 hours):")
    events = client.get_upcoming_btc_events(hours_ahead=6)
    for event in events[:5]:
        print(f"   {event.event_ticker}: {event.subtitle}")

    # Test 3: Get markets for first event
    if events:
        event = events[0]
        print(f"\n3. Markets for {event.event_ticker}:")
        markets = client.get_markets_for_event(event.event_ticker)
        print(f"   Found {len(markets)} strike prices")

        if markets:
            # Show a few markets around the middle
            mid = len(markets) // 2
            for m in markets[max(0, mid-2):mid+3]:
                print(f"   ${m.strike_price:,.2f}: bid={m.yes_bid:.2f} ask={m.yes_ask:.2f} spread={m.spread:.2f}")

    # Test 4: Parse ticker
    print("\n4. Ticker Parsing:")
    test_ticker = "KXBTCD-26FEB0617-T94249.99"
    parsed = parse_kxbtcd_ticker(test_ticker)
    print(f"   {test_ticker}")
    print(f"   Event: {parsed.get('event_ticker')}")
    print(f"   Settlement: {parsed.get('settlement_time')}")
    print(f"   Strike: ${parsed.get('strike_price'):,.2f}")


if __name__ == "__main__":
    main()
