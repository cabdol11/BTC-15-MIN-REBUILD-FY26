"""
Configuration settings for Kalshi Crypto Trading System
"""
from dataclasses import dataclass
from typing import Optional
import os
from pathlib import Path

# Load .env file if it exists
env_path = Path(__file__).parent.parent / ".env"
if env_path.exists():
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())

# API Keys
POLYGON_API_KEY = os.getenv("POLYGON_API_KEY", "")  # Set in .env — never hardcode
KALSHI_API_KEY = os.getenv("KALSHI_API_KEY", "")
KALSHI_API_SECRET = os.getenv("KALSHI_API_SECRET", "")

# Polygon API Settings
POLYGON_BASE_URL = "https://api.polygon.io"
POLYGON_RATE_LIMIT = 5  # calls per minute (free tier)

# Kalshi API Settings
KALSHI_BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_DEMO_URL = "https://demo-api.kalshi.co/trade-api/v2"

# Market Settings
KXBTCD_SERIES = "KXBTCD"
STRIKE_INCREMENT = 500  # $500 increments
SETTLEMENT_FEE_RATE = 0.007  # 0.7% fee on winnings

@dataclass
class RiskParameters:
    """Risk management settings - V3 (aggressive high-probability capture)"""
    max_position_per_strike: float = 75.0  # Max $ per strike
    max_daily_loss: float = 200.0  # Daily loss limit
    max_open_positions: int = 5  # Max concurrent positions
    min_edge_threshold: float = 0.005  # V3: 0.5% minimum edge (lowered for high-prob trades)
    kelly_fraction: float = 0.15  # 15% Kelly for safety

@dataclass
class StrategyParameters:
    """Strategy-specific parameters"""
    # Support/Resistance Fade
    sr_proximity_threshold: float = 0.005  # 0.5% from level
    sr_bounce_confirmation: float = 0.002  # 0.2% bounce required
    sr_entry_window_minutes: int = 60  # Enter 30-60 min before settlement

    # Momentum Breakout
    momentum_threshold: float = 0.015  # 1.5% move required
    rsi_overbought: float = 65.0
    rsi_oversold: float = 35.0
    volume_surge_multiplier: float = 2.0  # 2x average volume

    # Volatility
    vol_mispricing_threshold: float = 0.20  # 20% vol difference

    # General
    min_signal_confidence: int = 6  # 1-10 scale
    lookback_hours: int = 24

@dataclass
class BacktestSettings:
    """Backtesting configuration"""
    start_date: str = "2024-01-01"
    end_date: str = "2024-06-30"
    initial_capital: float = 10000.0
    slippage_cents: float = 0.02  # 2 cents slippage assumption
    spread_cents: float = 0.03  # 3 cents spread assumption

# Default instances
RISK_PARAMS = RiskParameters()
STRATEGY_PARAMS = StrategyParameters()
BACKTEST_SETTINGS = BacktestSettings()

# Psychological price levels for BTC
BTC_ROUND_LEVELS = [
    50000, 55000, 60000, 65000, 70000, 75000, 80000,
    85000, 90000, 95000, 100000, 105000, 110000, 115000, 120000
]

# Data storage paths
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
CANDLE_CACHE_DIR = os.path.join(DATA_DIR, "candles")
