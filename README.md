# Kalshi Crypto Low-Timeframe Trading System

A trading system for exploiting short-term Bitcoin price movements through Kalshi's hourly Bitcoin markets (KXBTCD).

## Quick Start

```bash
# Install dependencies
pip install -r requirements.txt

# Run live trader (paper trading mode)
python scripts/live_trader.py

# Run backtest
python scripts/backtest.py --strategy combined --days 30
```

## Strategies

### 1. Support/Resistance Fade (`sr_fade`)
Identifies key technical levels and bets that price respects them at settlement.

- Entry: 30-60 minutes before settlement
- Signal: Price bouncing off support or rejecting resistance
- Edge: ~58% win rate on strong levels

### 2. Momentum Breakout (`momentum`)
When BTC makes a strong directional move, bet that momentum continues.

- Entry: Within 30 minutes of settlement
- Signal: 60-min return > 1.5%, RSI confirms, volume surge > 2x
- Edge: ~55% win rate on breakouts

### 3. Combined Strategy
Uses both strategies together for diversification.

## API Configuration

### Polygon.io (Price Data)
Set your API key in `config/settings.py` or environment:
```bash
export POLYGON_API_KEY="your_key_here"
```

### Kalshi (Trading)
For live trading, set credentials:
```bash
export KALSHI_API_KEY="your_key"
export KALSHI_API_SECRET="your_secret"
```

## Project Structure

```
kalshi-crypto-trader/
├── config/
│   └── settings.py           # API keys, risk parameters
├── src/
│   ├── data/
│   │   ├── polygon_client.py # Polygon.io data fetcher
│   │   ├── kalshi_client.py  # Kalshi market data
│   │   └── candle_store.py   # Local data cache
│   ├── signals/
│   │   ├── levels.py         # S/R level detection
│   │   ├── momentum.py       # Momentum indicators
│   │   └── volatility.py     # Vol calculations
│   ├── strategy/
│   │   ├── sr_fade.py        # S/R Fade strategy
│   │   └── momentum_breakout.py
│   ├── backtest/
│   │   ├── simulator.py      # Kalshi market simulator
│   │   └── analyzer.py       # Performance analysis
│   └── execution/
│       ├── order_manager.py  # Order placement
│       └── risk_manager.py   # Position limits
├── scripts/
│   ├── backtest.py           # Run backtests
│   └── live_trader.py        # Production trading
└── tests/
```

## Risk Management

Default limits (configurable in `config/settings.py`):
- Max position per strike: $100
- Max daily loss: $500
- Max open positions: 10
- Minimum edge threshold: 5%
- Position sizing: Quarter Kelly

## Usage Examples

### Paper Trading
```bash
# Default combined strategy
python scripts/live_trader.py

# Specific strategy with custom capital
python scripts/live_trader.py --strategy momentum --capital 5000
```

### Backtesting
```bash
# Backtest S/R Fade strategy for 30 days
python scripts/backtest.py --strategy sr_fade --days 30

# Compare all strategies
python scripts/backtest.py --strategy all --days 30
```

### Preload Historical Data
```python
from src.data.candle_store import CandleStore
store = CandleStore()
store.preload_historical_data(days=90)
```

## Market Structure (KXBTCD)

- **Frequency**: Hourly (24 events per day)
- **Strike Prices**: $500 increments around current BTC price
- **Contract Type**: Binary - pays $1 if BTC above strike at settlement
- **Settlement**: CF Benchmarks BRTI price
- **Ticker Format**: `KXBTCD-YYMMMDDTT-TXXXXX.XX`
  - Example: `KXBTCD-26FEB0617-T94249.99` = Feb 6, 2026 at 5pm EST, $94,249.99 strike

## Fees

- Settlement fee: 0.7% on winnings
- No trading fees on limit orders

## Disclaimer

This is experimental trading software. Use at your own risk. Past performance does not guarantee future results. Always start with paper trading before using real money.
