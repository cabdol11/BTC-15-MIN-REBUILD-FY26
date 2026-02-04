# CLAUDE.md - Strategy Development Notes

## Project Overview
Kalshi crypto trading system for KXBTC15M (15-minute Bitcoin up/down) markets.

## Strategy Evolution

### V1-V2: Conservative Approach
- Required high edge (12%+) to trade
- Contrarian fading (bet against extreme market sentiment)
- Result: Missed many profitable opportunities

### V3: Aggressive High-Probability Capture
- Lowered edge threshold to 0.5%
- Added late-market momentum trades
- Added profit-taking and loss-cutting logic
- Result: Too aggressive with loss-cutting, exited positions too early

### V4: Momentum Following (Current)
- **Core Philosophy**: Follow the market, don't fight it. Accept losses as part of the system.

## Key Learnings from Paper Trading

### What Works
1. **Late-market momentum trades**: Joining heavily skewed markets (65%+) in the final 7 minutes works well. Scalping small profits repeatedly was profitable.
2. **High-probability trades**: Buying at 85%+ probability (even $0.90 entry for 10% max profit) is valid when price confirms direction.
3. **Profit-taking**: Taking profits when hitting 40-50% of max potential prevents gains from evaporating.
4. **Trusting the market**: When market shows 80%+ in one direction and price confirms, join it.

### What Doesn't Work
1. **Contrarian fading**: Betting against market sentiment when price doesn't strongly confirm caused losses (e.g., buying YES when market shows 30% UP).
2. **Aggressive loss-cutting**: Cutting losses when market moved against us sometimes exited positions that would have recovered.
3. **Fighting late swings**: Final-minute price spikes happen - losses are inevitable, don't avoid all late trades to prevent them.

### Accepted Realities
- **Losses are inevitable**: Focus on long-term profitability, not avoiding every loss
- **Late swings happen**: A position can be winning all the way until the last minute and still lose
- **Small profits add up**: Multiple $1-3 scalps are valuable

## V4 Strategy Parameters

### Entry Logic
1. **Late-market momentum** (7 min window): Market 65%+ skewed AND price confirms direction
2. **Very high probability**: Market 85%+ AND price confirms
3. **High-probability**: Price 0.10%+ from reference AND market leans same direction
4. **Edge trades**: Standard trades when market is mispriced (5%+ edge)

### Position Management
- **No cut-loss logic**: Accept losses, let positions run to settlement or profit target
- **Profit target**: 50% of max potential profit
- **Profit protection**: Once up 25%+, exit if drops 40% from peak
- **Near settlement**: Lock in any profit with <2 minutes left

### Risk Parameters
- Max position per strike: $75
- Min edge threshold: 0.5%
- Trade window: 1-13 minutes before settlement

## Trade Examples

### Good Trade Pattern
- Market: 85% DOWN, price -0.15% below reference
- Entry: NO @ $0.85
- Exit: Profit-take at $0.90 or settlement win
- Result: +$0.05-$0.15 per contract

### Risky But Valid Trade
- Market: 90% DOWN, price -0.05% below reference
- Entry: NO @ $0.90
- Max profit: $0.10 per contract
- Max loss: $0.90 per contract
- Valid if: Price confirms direction, accept the risk/reward

## Commands
```bash
# Paper trading
python scripts/trade_btc_15m.py --capital 1000

# Live trading (NOT YET IMPLEMENTED)
python scripts/trade_btc_15m.py --live --capital 1000
```

## Files
- `src/strategy/btc_15m.py` - Core strategy logic
- `scripts/trade_btc_15m.py` - Trading script with profit-taking
- `config/settings.py` - Risk parameters
