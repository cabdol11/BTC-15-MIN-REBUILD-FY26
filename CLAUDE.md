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

### V4: Momentum Following
- **Core Philosophy**: Follow the market, don't fight it. Accept losses as part of the system.
- Added **10% pullback rule**: If was in profit and position moves 10%+ against entry, exit to protect gains
- Added **position flip**: Can close losing position and immediately take opposite side if strong signal appears

### V5-V6: Scalping Approach
- Added stop loss (initially 5%, then widened to 12%)
- Added trailing stop (activate at 5% profit, trail 3% behind peak)
- Added min price distance filter (0.15% from reference to avoid choppy markets)
- Added cool-down period (30s after stop loss before re-entry)
- **Problem**: Stop losses too wide (12%) causing larger losses than gains
- **Result**: Wins averaged +$4.82, losses averaged -$8.69 (unfavorable ratio)

### V7: Balanced Scalping
- **Key Insight**: Winning trades need to be larger, losing trades need to be smaller
- **Changes**:
  1. **Tighter stop loss**: 8% (was 12%) - cut losses faster
  2. **Fixed take profit**: 10% - lock in gains instead of waiting
  3. **Position sizing by time**: 50% size when >5 min left, 100% when ≤5 min
- **Result**: Much better win/loss ratio, reduced risk on early trades

### V8: Filtered Strategy (Current)
- **Key Insight**: Avoid bad markets entirely, not just bad entries. The 2100-00 "nightmare market" caused 5 consecutive stop losses due to price oscillating around reference.
- **New Filters Added**:
  1. **Choppiness Filter**: Detect oscillating markets using reference crosses, direction changes, and range/movement ratio. Skip when 2+ indicators agree.
  2. **Volume Surge Detection**: Fetch 1-min candles from Coinbase, compare current volume to 30-min average. Adjust position size: +25% on surge (≥2x), -50% on low volume (<0.5x).
  3. **Probability Stability Filter**: Track Kalshi probability history. Skip if swing >15% or 4+ direction reversals. Prevents trading flip-flopping markets.
  4. **Prior Market Momentum**: Track how previous market settled. Boost +25% for momentum continuation (aligned with strong prior), reduce -25% for counter-trend trades.
- **Result**: Successfully avoided chaotic markets (e.g., 2230-30 with 51% prob swing). Counter-trend sizing limited losses on adverse trades.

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
- **Position flips are expensive but necessary**: Losing -$59 on a flip hurts, but recovering +$12 on the other side is better than losing the full position

## Session Results (Feb 4, 2026)

### V6 Session (Earlier)
Starting capital: $1,000 → $998.05 (-0.20%)

| Trade | Position | Exit | P&L |
|-------|----------|------|-----|
| 80 NO @ $0.75 | Stop Loss @ $0.64 | -$8.80 |
| 77 NO @ $0.77 | Stop Loss @ $0.63 | -$10.78 |
| 67 NO @ $0.87 | Settlement WIN | +$8.24 |
| 69 YES @ $0.85 | Trailing Stop | +$0.69 |
| 60 YES @ $0.98 | Early Exit | +$0.60 |
| 64 NO @ $0.77 | Trailing Stop | +$8.26 |
| 54 NO @ $0.92 | Stop Loss | -$6.48 |
| 56 NO @ $0.88 | Settlement WIN | +$6.33 |

**Problem**: 5 wins (+$24.12), 3 losses (-$26.06) = unfavorable ratio

### V7 Session (Latest)
Starting capital: $1,000 → $1,015.36 (+1.54%)

| Trade | Position | Exit | P&L |
|-------|----------|------|-----|
| 68 NO @ $0.88 | **Take Profit** @ $0.98 (+11.4%) | +$6.75 |
| 71 NO @ $0.99 | Settlement WIN | +$0.21 |
| 38 YES @ $0.78 | Trailing Stop (50% sizing) | +$3.77 |
| 54 YES @ $0.92 | Settlement WIN | +$3.94 |

**Result**: 5+ consecutive wins, 0 stop losses triggered

### V8 Session (Evening, Feb 4, 2026)
Starting capital: $1,000 → $992.44 (-0.76%)

| # | Position | Exit | P&L |
|---|----------|------|-----|
| 1 | 27 NO @ $0.99 | Settlement WIN | +$0.08 |
| 2 | 19 YES @ $0.75 | Stop Loss | -$1.33 |
| 3 | 15 YES @ $0.71 | Trailing Stop | +$0.15 |
| 4 | 19 YES @ $0.75 | Stop Loss | -$1.14 |
| 5 | 20 YES @ $0.73 | Stop Loss | -$5.20 |
| 6 | 48 YES @ $0.92 | Settlement WIN | +$3.50 |
| 7 | 30 NO @ $0.65 | Take Profit | +$2.38 |
| 8 | 26 NO @ $0.76 | Stop Loss | -$2.60 |
| 9 | 31 NO @ $0.63 | Stop Loss | -$3.41 |

**V8 Filters in Action:**
- **Prob Stability Filter**: Blocked 2230-30 market (51% prob swing) - avoided likely losses
- **Counter-trend sizing**: Reduced position sizes on trades 2-5, limiting losses
- **Choppiness filter**: Blocked multiple entries in oscillating markets

### Key Learnings from V5-V8 Evolution

**The Win/Loss Ratio Problem:**
- V6 had larger losses than wins (avg loss -$8.69 vs avg win +$4.82)
- Binary option prices swing 10-20% in seconds
- 12% stop loss was too wide - often got jumped past

**V7 Fixes That Worked:**
1. **Tighter stop (8%)**: Cut losses faster before they grow
2. **Fixed take profit (10%)**: Lock in gains instead of waiting for trailing stop
3. **Position sizing by time**: 50% size on early trades reduces risk when volatility is higher

**V8 Fixes That Worked:**
1. **Choppiness filter**: Avoid markets where price oscillates around reference
2. **Probability stability**: Skip flip-flopping markets (>15% swing or 4+ reversals)
3. **Volume-based sizing**: Reduce size in low-volume (less conviction) periods
4. **Prior momentum**: Reduce size on counter-trend trades, boost on continuation

**Market Characteristics:**
- Price within 0.15% of reference = choppy, directionless market (avoid)
- Price 0.15%+ from reference = clearer direction signal
- High-probability trades (>85%) should wait for final 5 minutes
- Binary prices swing wildly near settlement - expect volatility
- **Probability swings >15%** = uncertain market, skip entirely
- **Low volume (<0.5x avg)** = reduced conviction, smaller positions

## V8 Strategy Parameters (Current)

### Entry Filters (must pass all)
1. **Time window**: 1-13 minutes before settlement
2. **Min price distance**: Price must be 0.15%+ from reference
3. **Probability stability**: Market prob swing <15% and <4 reversals
4. **Choppiness filter**: Not oscillating (based on ref crosses, direction changes, range/movement)
5. **Cool-down**: 30s must pass after any stop loss

### Entry Logic
1. **Late-market momentum** (5 min window): Market 65%+ skewed AND price confirms direction
2. **High-probability** (last 5 min only): Market 85%+ AND price confirms
3. **Standard edge trades**: Price 0.15%+ from reference AND market leans same direction

### Position Management
- **Stop Loss**: 8% below entry
- **Take Profit**: 10% above entry (fixed target)
- **Trailing Stop**: Activates at 5% profit, trails 3% behind peak
- **Near settlement**: Lock in any profit with <1 minute left

### Position Sizing (Multiplicative)
```
final_size = base_size × time_mult × volume_mult × momentum_mult
```

| Factor | Condition | Multiplier |
|--------|-----------|------------|
| **Time** | >5 min left | 50% |
| **Time** | ≤5 min left | 100% |
| **Volume** | Surge (≥2x avg) | +25% |
| **Volume** | Low (<0.5x avg) | -50% |
| **Momentum** | Aligned + strong (≥0.5%) | +25% |
| **Momentum** | Aligned + moderate | +10% |
| **Momentum** | Counter-trend + strong | -25% |
| **Momentum** | Counter-trend + moderate | -10% |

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
