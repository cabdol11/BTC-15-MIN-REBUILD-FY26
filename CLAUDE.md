# CLAUDE.md - Kalshi Crypto Trading System

## Guiding Philosophy: Jim Simons & Renaissance Technologies

> "We don't override the models." - Jim Simons

This project follows the quantitative principles that made Renaissance Technologies the most successful hedge fund in history:

### Core Principles

1. **Data First, Always**
   - Never trade on heuristics or intuition alone
   - Every strategy must be backed by statistical evidence
   - Collect more data than you think you need

2. **Transaction Costs Are Everything**
   - Gross edge means nothing if fees eat it all
   - Model realistic execution: spreads, slippage, fees
   - A "60% win rate" that loses money after costs is worthless

3. **Statistical Significance or Nothing**
   - A pattern on 20 samples is noise, not signal
   - Use proper hypothesis testing (Wilson confidence intervals)
   - Know how many samples you need to confirm an edge

4. **Out-of-Sample Validation**
   - In-sample results prove nothing
   - Always hold out data for testing
   - If it doesn't work out-of-sample, it doesn't work

5. **Multi-Source Data**
   - Single data sources have single points of failure
   - Cross-validate with multiple sources
   - Look for correlations others miss

---

## Project Overview

Kalshi cryptocurrency trading system targeting:
- **KXBTC15M**: 15-minute Bitcoin up/down markets
- **KXBTCD**: Hourly Bitcoin strike markets

## Current Phase: Data Collection

**Status**: Gathering statistical evidence before deploying capital.

We learned the hard way that trading on untested heuristics leads to losses. Now we're doing it right.

---

## Data Collection Infrastructure

### Active Collectors

| Collector | Database | Interval | Purpose |
|-----------|----------|----------|---------|
| Enhanced 15-min | `data/enhanced_markets.db` | 10s | Primary strategy data |
| Hourly Strikes | `data/hourly_markets.db` | 30s | Volatility/strike analysis |

### Data Points Captured (Simons-Grade)

#### Multi-Exchange BTC Prices (BRTI Approximation)
Kalshi settles on CF Benchmarks BRTI, which aggregates multiple exchanges. We capture:
- Coinbase, Kraken, Bitstamp, Gemini prices
- Median price (BRTI approximation)
- Exchange spread (data quality metric)

**Why it matters**: Single-exchange prices can diverge 0.1-0.2% from settlement price. This could cause systematic prediction errors.

#### Funding Rates (Sentiment Signal)
From Bybit/OKX perpetual futures:
- Current funding rate
- Funding sentiment (CROWDED_LONG, CROWDED_SHORT, NEUTRAL, BULLISH, BEARISH)

**Why it matters**: High positive funding = crowded longs = potential reversal signal. This is proven alpha in crypto markets.

#### Cross-Asset Correlation
- ETH price
- ETH/BTC ratio

**Why it matters**: Does ETH lead BTC? Cross-asset signals may reveal hidden predictive power.

#### Time Context
- Hour (UTC)
- Trading session (ASIA 00-08, EUROPE 08-16, US 16-24)
- Weekend flag

**Why it matters**: Markets behave differently by session. Pattern that works in US session may fail in Asia.

#### Kalshi Market Data
- YES/NO bid/ask prices
- Implied probability
- Spread
- Volume

#### Higher Timeframe Momentum
- 1-hour price change
- 4-hour price change
- HTF bias (UP/DOWN/NEUTRAL)

### Analysis Capabilities

```bash
# Enhanced 15-minute analysis (Simons-grade)
python scripts/analyze_enhanced_data.py

# Hourly strike analysis
python scripts/analyze_hourly_data.py

# Basic 15-minute analysis
python scripts/analyze_data.py
```

### What Analysis Shows

1. **Win rates by scenario** - Price distance × time × session
2. **Transaction cost reality check** - Breakeven win rate after fees
3. **Statistical significance** - 95% confidence intervals on all metrics
4. **Net expected value** - P&L AFTER all costs (the only number that matters)
5. **Funding predictive power** - Do crowded positions predict reversals?
6. **Session patterns** - ASIA vs EUROPE vs US
7. **Exchange spread impact** - Does high spread = harder to predict?

---

## Strategy Evolution (Historical)

### V1-V8: Heuristic-Based Trading (Deprecated)

We built increasingly complex rule-based strategies:
- V1-V2: Conservative, high-edge requirements
- V3-V4: Momentum following
- V5-V6: Scalping with stops
- V7: Balanced position sizing
- V8: Market filters (choppiness, volume, probability stability)

**Result**: Mixed results, no statistical foundation. We were gambling with fancy rules.

### V8.1: Added Protections
- Per-market loss limits
- Min profit potential checks
- HTF momentum alignment

**Critical Realization**: All these rules were untested heuristics. We had no statistical evidence any of them actually worked.

---

## The Jim Simons Pivot (Feb 4, 2026)

After evaluating our approach through Simons' lens, we identified fatal flaws:

### What We Were Doing Wrong

1. **No baseline measurement** - We didn't know the true win rate of our signals
2. **No transaction cost modeling** - Ignored fees and spreads
3. **No statistical testing** - Treated 20-sample patterns as reliable
4. **Single price source** - Used Coinbase while Kalshi settles on BRTI
5. **No cross-validation** - Never tested out-of-sample

### What We're Doing Now

1. **Collecting comprehensive data** before trading
2. **Modeling all costs** - Kalshi fees (1% on wins), spreads
3. **Requiring statistical significance** - Wilson confidence intervals
4. **Multi-exchange prices** - Approximating BRTI settlement
5. **Cross-asset data** - ETH, funding rates for additional signals

---

## Key Files

### Data Collection
- `src/data/market_data.py` - Enhanced multi-source data collection
- `src/data/price_feed.py` - Basic price feeds and HTF momentum
- `scripts/collect_enhanced_data.py` - Simons-grade 15-min collector
- `scripts/collect_hourly_data.py` - Hourly strike collector

### Analysis
- `scripts/analyze_enhanced_data.py` - Comprehensive analysis with significance testing
- `scripts/analyze_hourly_data.py` - Strike distance and volatility analysis
- `scripts/analyze_data.py` - Basic analysis

### Trading (On Hold)
- `src/strategy/btc_15m.py` - Core strategy logic
- `scripts/trade_btc_15m.py` - V8.1 trading script

---

## Commands

### Data Collection
```bash
# Start enhanced 15-minute collector
python scripts/collect_enhanced_data.py --db data/enhanced_markets.db --interval 10

# Start hourly strike collector
python scripts/collect_hourly_data.py --db data/hourly_markets.db --interval 30

# Both should run continuously to gather data
```

### Analysis
```bash
# Run after 50+ markets have settled
python scripts/analyze_enhanced_data.py
python scripts/analyze_hourly_data.py
```

### Trading (Only After Statistical Validation)
```bash
# Paper trading - DO NOT USE until analysis shows positive EV
python scripts/trade_btc_15m.py --capital 1000
```

---

## Milestones

### Phase 1: Data Collection (Current)
- [x] Build multi-exchange price feed
- [x] Add funding rate collection
- [x] Add ETH correlation data
- [x] Add session/time context
- [x] Build statistical analysis framework
- [ ] Collect 50+ settled 15-min markets
- [ ] Collect 100+ settled hourly strikes

### Phase 2: Analysis
- [ ] Identify statistically significant patterns
- [ ] Calculate net EV after all costs
- [ ] Find profitable scenarios (if any exist)
- [ ] Validate out-of-sample

### Phase 3: Paper Trading
- [ ] Implement strategy based on proven patterns
- [ ] Paper trade 100+ markets
- [ ] Verify live results match backtest

### Phase 4: Live Trading
- [ ] Start with minimal capital ($100)
- [ ] Scale only if results match expectations
- [ ] Continuous monitoring and adjustment

---

## Important Lessons

### From Paper Trading (V6-V8)
- Binary prices swing 10-20% in seconds
- Stop losses get jumped past
- Kalshi spreads are 2-3 cents (2-3% on cheap contracts)
- Volume varies wildly by time of day
- Probability can swing 50%+ in final minutes

### From Simons Analysis
- **Gross edge ≠ Net edge** - Costs matter enormously
- **Sample size matters** - 20 trades proves nothing
- **Multiple data sources** - Don't trust single exchange
- **Time context** - Sessions behave differently
- **Sentiment data** - Funding rates have predictive value

---

## Risk Management Rules (For Future Trading)

These rules apply once we have statistically validated strategies:

1. **Never trade without positive expected value** - If analysis doesn't show profit after costs, don't trade
2. **Respect confidence intervals** - If CI includes breakeven, edge isn't proven
3. **Size by conviction** - Stronger statistical significance = larger position
4. **Session-aware** - Only trade sessions where edge is proven
5. **Daily loss limit** - Stop trading after X consecutive losses
6. **Continuous validation** - Track live results vs expected, halt if divergent

---

## Database Schemas

### enhanced_markets.db

**markets table:**
- Settlement outcome with multi-exchange prices
- Tracks which exchange was closest to actual settlement

**snapshots table:**
- Multi-exchange BTC prices (coinbase, kraken, bitstamp, gemini, median, spread)
- ETH price and ETH/BTC ratio
- Funding rate and sentiment
- Trading session and hour
- Full Kalshi market data
- HTF momentum

### hourly_markets.db

**events table:**
- Hourly KXBTCD events

**strike_markets table:**
- Individual strikes within each event
- Settlement outcomes

**strike_snapshots table:**
- Distance from strike over time
- Implied probability at each strike

---

## Quotes to Remember

> "The goal is to find things that are predictable, even if only slightly." - Jim Simons

> "We're right 50.75% of the time... but we're 100% right 50.75% of the time." - Renaissance employee

> "Past performance is not indicative of future results, but it's the best indicator we have if the sample size is large enough."

---

*Last updated: Feb 5, 2026 - Shifted to data-first quantitative approach*
