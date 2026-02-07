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

## Current Phase: Paper Trading (Two Strategies)

### 1. KXBTC15M 15-Minute Momentum (This Session)
**Status**: Paper trading toward 50-trade validation threshold. Currently 10/50 trades, 100% win rate, +$18.26 P&L.

**Strategy**: Buy YES when price >0.20% above reference, buy NO when price >0.20% below reference.

**Check progress**:
```bash
python -c "import sqlite3; c=sqlite3.connect('data/paper_trades_15m.db').cursor(); c.execute('SELECT COUNT(*), SUM(CASE WHEN result=\"WIN\" THEN 1 ELSE 0 END), SUM(pnl) FROM trades WHERE settled=1 AND ABS(price_vs_ref)>=0.002'); r=c.fetchone(); print(f'{r[0]}/50 trades | {r[1]} wins ({r[1]/r[0]*100:.1f}%) | ${r[2]:.2f}')"
```

### 2. KXBTCD Hourly ATM YES (Separate Session)
**Status**: Paper trader running 7-day validation. Hourly data analysis showed 79.4% win rate, +17.1% edge on ATM YES strikes.

**Check progress**: `python scripts/check_paper_trader.py`

**Kill/proceed checkpoints** (both strategies): 20 trades (quick kill), 50 trades (first test), 75-100 trades (final verdict)

---

## Data Collection Infrastructure

### Active Collectors

| Collector | Database | Interval | Purpose |
|-----------|----------|----------|---------|
| Enhanced 15-min | `data/enhanced_markets.db` | 20s | Primary strategy data |
| Hourly Strikes | `data/hourly_markets.db` | 60s | Volatility/strike analysis |
| Hourly Paper Trader | `data/paper_trades_hourly.db` | 30s | ATM YES paper trading |
| 15-min Paper Trader | `data/paper_trades_15m.db` | 15s | Momentum paper trading |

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

### Paper Trading
- `scripts/paper_trade_15m.py` - KXBTC15M momentum paper trader (active)
- `scripts/paper_trade_hourly.py` - KXBTCD hourly ATM YES paper trader (active)
- `scripts/check_paper_trader.py` - Status checker for hourly paper trading DB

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

### Paper Trading (KXBTCD Hourly ATM YES)
```bash
# Launch paper trader (runs as persistent background process)
# Use --max-hours to auto-stop (168h = 7 days)
python -u scripts/paper_trade_hourly.py --interval 30 --entry-window 55 25 --max-hours 168

# Check paper trader status
python scripts/check_paper_trader.py
python scripts/check_paper_trader.py --trades 20    # last 20 trades
python scripts/check_paper_trader.py --sessions      # all sessions

# Tail the log (when running as background process)
powershell -Command "Get-Content data/paper_trader.log -Tail 20 -Wait"
```

### 15-min Trading (On Hold)
```bash
# Paper trading - DO NOT USE until analysis shows positive EV
python scripts/trade_btc_15m.py --capital 1000
```

---

## Milestones

### Phase 1: Data Collection
- [x] Build multi-exchange price feed
- [x] Add funding rate collection
- [x] Add ETH correlation data
- [x] Add session/time context
- [x] Build statistical analysis framework
- [x] Collect 100+ settled hourly strikes

### Phase 2: Analysis
- [x] Identify statistically significant patterns (KXBTCD ATM YES: 79.4% WR)
- [x] Calculate net EV after all costs (+17.1% edge after 0.7% fee)
- [x] Find profitable scenarios: ATM YES strikes 0-0.5% above spot
- [ ] Validate out-of-sample (paper trading in progress)

### Phase 3: Paper Trading (Current — KXBTCD Hourly ATM YES)
- [x] Implement paper trader based on proven ATM YES pattern
- [ ] Paper trade 75-100 markets (7-day run started Feb 7)
- [ ] Verify live results match backtest (79.4% WR, +17.1% edge)
- [ ] Decision: proceed to live or kill strategy

### Phase 4: Live Trading
- [ ] Start with minimal capital ($100)
- [ ] Scale only if results match expectations
- [ ] Continuous monitoring and adjustment

---

## KXBTC15M 15-Minute Momentum Strategy

### The Edge (From Analysis of 236 Settled Markets)

- **Strategy**: Buy YES when BTC >0.20% above reference, buy NO when BTC >0.20% below reference
- **Win condition**: BTC ends above (YES) or below (NO) the reference price
- **Backtest**: momentum_yes 82.8%, momentum_no 86.3% at 0.15% threshold
- **Live refinement**: Threshold raised to 0.20% based on paper trading results

### Critical Discovery: Threshold Matters

Initial backtest used 0.15% threshold. Live paper trading revealed:

| Signal Strength | Trades | Win Rate | P&L |
|-----------------|--------|----------|-----|
| Marginal (<0.18%) | 4 | 50% | -$11.00 |
| Good (0.18-0.30%) | 3 | 100% | +$8.41 |
| Strong (>0.30%) | 1 | 100% | +$1.32 |

**Lesson**: Signals just above threshold are noise. Raised threshold from 0.15% to 0.20%.

### Paper Trading Results (After Threshold Fix)

| Metric | Value |
|--------|-------|
| Trades (0.20%+ signals) | 10 |
| Win Rate | 100% (10/10) |
| Total P&L | +$18.26 |
| Avg P&L/Trade | +$1.83 |

### Key Parameters

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| Momentum threshold | 0.20% | Marginal signals (<0.18%) were losing |
| Entry window | 2-12 min before settlement | Too early = uncertain, too late = bad prices |
| Position size | $10 per trade | Fixed size for validation |
| Max entry price | $0.90 | Avoid expensive contracts with low upside |

### Paper Trader Architecture

```
scripts/paper_trade_15m.py
  -> BTC15MClient — market discovery
  -> EnhancedMarketData — multi-exchange BTC price
  -> TradeDatabase — SQLite at data/paper_trades_15m.db
```

### Statistical Validation Plan

| Milestone | Trades | Action |
|-----------|--------|--------|
| Current | 10 | Continue collecting |
| First test | 50 | Wilson CI analysis |
| Final verdict | 100 | High-confidence decision |

---

## KXBTCD Hourly ATM YES Strategy

### The Edge (From Analysis of 175+ Settled Strikes)

- **Strategy**: Buy YES on strikes 0-0.5% above current BTC spot
- **Win condition**: BTC >= strike price at hourly settlement
- **Backtest**: 79.4% win rate, +17.1% edge after fees
- **Fee**: 0.7% on full payout (only charged on wins)
- **ATM logic**: Strikes just above spot have high probability of being reached but are priced below fair value

### Paper Trader Architecture

```
scripts/paper_trade_hourly.py
  -> KXBTCDClient (from collect_hourly_data.py) — event/market discovery
  -> EnhancedMarketData (market_data.py) — multi-exchange BTC price
  -> PriceFeed (price_feed.py) — fallback price source
  -> TradeDatabase — SQLite at data/paper_trades_hourly.db
```

### Key Parameters

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| Entry window | 55-25 min before settlement | Too early = ATM may invalidate, too late = edge consumed |
| ATM range | 0-0.5% above spot | From analysis: optimal distance band |
| Position sizing | 10% Kelly fraction | Conservative for paper validation |
| Max per trade | $50 | Limits single-trade risk |
| Max concurrent | 3 | Capital efficiency |
| Daily loss limit | $100 | Circuit breaker |
| Min edge | 5% | Assumed win rate - ask price |
| Max spread | $0.10 | Liquidity filter |
| Circuit breaker | 5 consecutive losses | Auto-halt on regime change |

### KXBTCDClient API Gotcha

The `KXBTCDClient` methods (`get_active_events`, `get_markets_for_event`) return **tuples `(data, success_bool)`** in the compiled bytecache, but the `.py` source shows plain list returns. The `_unpack()` helper handles both:

```python
def _unpack(result):
    if isinstance(result, tuple):
        return result[0]
    return result
```

Always wrap KXBTCDClient calls with `_unpack()`.

### Settlement Detection

Two mechanisms:
1. `minutes_left <= 0` — event still visible but past settlement time
2. Event disappears from `get_active_events()` — Kalshi removed it post-settlement

Both are needed because Kalshi API is intermittent (returns "No active events" ~40% of cycles).

### P&L Math

- **Win**: `(1.0 - entry_price) * contracts - (1.0 * contracts * 0.007)`
- **Loss**: `-entry_price * contracts` (no fee on losses)
- **Capital flow**: cost deducted on entry, `cost + net_pnl` returned on settlement

### Statistical Validation Plan

| Milestone | Trades | Duration | Action |
|-----------|--------|----------|--------|
| Quick kill | 20 | ~1.5 days | Abort if WR < 40% |
| First test | 50 | ~3 days | Wilson CI lower bound > 55% = proceed |
| Final verdict | 75-100 | 5-7 days | High-confidence decision |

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

### From Building the Hourly Paper Trader (Feb 7, 2026)
- **`.pyc` vs `.py` mismatch**: Python bytecache can diverge from source. Always test with actual imports, not just reading source.
- **Kalshi API intermittency**: `get_active_events()` returns empty ~40% of cycles — not an error, just API flakiness. Don't panic on "No active events" lines.
- **Entry window matters**: Default 50-35 min was too narrow in practice. 55-25 min captures more opportunities without hurting edge.
- **Kalshi settlement fee is 0.7%** (not 1% as earlier assumed). Confirmed from `config/settings.py` `SETTLEMENT_FEE_RATE = 0.007`.
- **Multi-exchange median is critical**: BTC can differ $50-100 across exchanges. BRTI settles on aggregated price, so single-exchange would cause systematic mispricing.
- **Python stdout buffering**: Use `python -u` flag when running in background to see real-time output.
- **Windows persistent processes**: Use `powershell Start-Process -WindowStyle Hidden` to launch truly detached background processes that survive terminal closure.

### From Building the 15-Minute Momentum Paper Trader (Feb 7, 2026)
- **Backtest thresholds need live validation**: 0.15% looked good in backtest, but live trading showed marginal signals (0.15-0.18%) were coin flips. Always validate thresholds out-of-sample.
- **Signal strength predicts success**: Stronger momentum signals (>0.20%) had 100% win rate; weak signals (<0.18%) had 50%. The edge is in conviction, not frequency.
- **API rate limiting corrupts data**: Kalshi 429 errors caused hourly collector to record false settlements. Fixed by tracking API success and not changing events during failures.
- **Increased polling intervals reduce errors**: Changed enhanced collector from 10s to 20s, hourly collector from 30s to 60s. Fewer API calls = fewer rate limit issues.
- **Selection bias is real**: Choosing threshold based on same data used to validate is circular. The 0.20% threshold was picked BECAUSE it worked on first 7 trades. Need 50+ out-of-sample trades to confirm.
- **100% win rate on small sample is suspicious**: 10/10 wins is great but could be luck. Jim Simons would want 50+ trades minimum before concluding the edge is real.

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

### paper_trades_hourly.db

**paper_trades table:**
- Entry: session_id, event_ticker, market_ticker, strike_price, side, contracts, entry_price, entry_time, entry_spot_price, distance_pct, implied_prob, minutes_left_at_entry
- Multi-exchange: coinbase_price, kraken_price, bitstamp_price, gemini_price, exchange_spread
- Settlement: settled, settlement_time, settlement_price, won, gross_pnl, fee, net_pnl, capital_at_entry

**sessions table:**
- id (UUID), start_time, end_time, initial_capital, final_capital, total_trades, wins, losses, net_pnl

---

## Quotes to Remember

> "The goal is to find things that are predictable, even if only slightly." - Jim Simons

> "We're right 50.75% of the time... but we're 100% right 50.75% of the time." - Renaissance employee

> "Past performance is not indicative of future results, but it's the best indicator we have if the sample size is large enough."

---

*Last updated: Feb 7, 2026 - KXBTCD hourly ATM YES paper trader running 7-day validation*
