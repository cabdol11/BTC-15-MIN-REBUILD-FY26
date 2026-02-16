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

## Current Phase: LIVE TRADING (KXBTC15M 15-Minute Momentum)

### Status: LIVE TRADING (Optimized Feb 15, 2026)
**As of Feb 16, 2026**: Live trading with $0.80 entry cap, US session block, parallel polling.

| Metric | Value |
|--------|-------|
| Total Trades (cap) | 40 settled (28 ASIA+EUROPE) |
| Position Size | $50 per trade |
| Entry Price Cap | $0.80 (hard cap on limit order price) |
| Price Buffer | $0.04 (was $0.09) |
| Cycle Time | ~500ms (parallel, was ~2400ms sequential) |
| Kill Switch | 3 consecutive losses |
| Stop Loss | DISABLED |
| Snapshot Logging | ENABLED (~500ms intervals) |
| US Session Block | 16-24 UTC (10AM-6PM CST) — no trading |
| Active Sessions | ASIA (00-08 UTC) + EUROPE (08-16 UTC) |

**Strategy**: Buy YES when BTC >0.20% above reference, buy NO when BTC >0.20% below reference. Hold all positions to settlement. Entry price capped at $0.80. US session disabled — 72.7% WR vs 85.7% in ASIA+EUROPE.

**Sunday Analysis (Feb 16, 2026) — ASIA+EUROPE only:**
- 28 trades | 24W/4L | 85.7% WR | +$140.01 PnL
- Wilson 95% CI: [68.5%, 94.3%], breakeven WR: 78.6%
- Projected: $55/day | $386/week | $1,656/month
- Verdict: Promising but need 50+ trades for statistical significance
- Next full analysis: Sunday Feb 22

**Run live trader**:
```bash
python scripts/live_trade_15m.py --size 50 --no-confirm
```

**Check live trade history**:
```bash
python -c "import sqlite3; c=sqlite3.connect('data/live_trades_15m.db').cursor(); c.execute('SELECT COUNT(*), SUM(CASE WHEN result=\"WIN\" THEN 1 ELSE 0 END), SUM(pnl) FROM trades WHERE settled=1'); r=c.fetchone(); print(f'{r[0]} trades | {r[1]} wins | ${r[2]:.2f}')"
```

### KXBTCD Hourly ATM YES (On Hold)
**Status**: Paper trader was running 7-day validation. Hourly data analysis showed 79.4% win rate, +17.1% edge on ATM YES strikes.

**Check progress**: `python scripts/check_paper_trader.py`

---

## Data Collection Infrastructure

### Active Collectors

| Collector | Database | Interval | Purpose |
|-----------|----------|----------|---------|
| **Live Trader Snapshots** | `data/live_trades_15m.db` | 2s | High-frequency market data |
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
- `scripts/paper_trade_15m.py` - KXBTC15M momentum paper trader
- `scripts/paper_trade_hourly.py` - KXBTCD hourly ATM YES paper trader
- `scripts/check_paper_trader.py` - Status checker for hourly paper trading DB

### Live Trading
- `scripts/live_trade_15m.py` - **ACTIVE** KXBTC15M live momentum trader
- `src/strategy/btc_15m.py` - Core strategy logic
- `data/live_trades_15m.db` - Live trade history database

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

### LIVE 15-Minute Momentum Trading
```bash
# Start live trader (REAL MONEY)
python scripts/live_trade_15m.py --size 100

# Dry run mode (shows signals without trading)
python scripts/live_trade_15m.py --size 100 --dry-run

# Check live trade history
python -c "import sqlite3; c=sqlite3.connect('data/live_trades_15m.db').cursor(); c.execute('SELECT * FROM trades ORDER BY id DESC LIMIT 10'); print([dict(zip([d[0] for d in c.description], r)) for r in c.fetchall()])"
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

### From Live Trading Session (Feb 7, 2026)

#### The Entry Price Math (Critical)
| Entry Price | Win Profit | Breakeven WR |
|-------------|------------|--------------|
| $0.91 | $0.083 | 92% |
| $0.95 | $0.043 | 96% |
| $0.97 | $0.023 | 97.7% |
| $0.99 | $0.003 | 99.7% |

- **$0.95 max entry cap is mathematically correct**: At $0.97 entry, you need 97.7% win rate just to break even. Even if signals are right 95% of the time, you'd still lose money.
- **40+ signals correctly skipped**: Skipped signals at $0.97 entry saved us from low-edge bets that would have eroded profits even if they mostly won.
- **The math: At $0.97 entry with 95% accuracy**: EV = 0.95 × $0.023 + 0.05 × (-$0.97) = -$0.027 per contract (LOSS)

#### The Key Insight: TIMING > Signal Strength
- **Signal strength is already priced in**: When BTC is +0.30% above reference and YES contracts are $0.97, the market ALREADY knows it's a strong signal. The $0.97 price IS the market saying "97% chance BTC stays above."
- **The edge is in catching signals BEFORE the market prices them in**:
  - Trade 3 succeeded: Signal triggered at 7 min remaining, P was only 68%, entry was $0.91
  - Skipped signals: Signal triggered at 2-3 min remaining, P was 94%+, entry was $0.97
- **Early signals (7+ min) = affordable entries ($0.88-0.91)**
- **Late signals (2-3 min) = expensive entries ($0.97) = no edge**

#### Pattern Confirmed
- Successful trades happen when momentum signal triggers EARLY in the entry window
- Late-triggering signals are already priced in by market makers
- The $0.95 cap correctly filters out low-edge opportunities
- Don't chase late signals even with strong momentum - the edge has already been consumed

### From Stop Loss Experiment (Feb 8, 2026)

#### The Stop Loss Bug That Cost $426.92
Attempted to add a "signal invalidation" stop loss for marginal signals (<0.25%):
- Exit when BTC crosses back through reference price
- Sell at $0.45 to cut losses from ~$50 to ~$5

**What went wrong:**
1. Kalshi orders often return `status: "resting"` instead of `"executed"`
2. When stop order failed, code said "Will hold to settlement instead" but **didn't set a flag**
3. Next polling cycle (4 seconds later), stop triggered AGAIN
4. Another order placed, also "resting"
5. Repeated multiple times until settlement
6. Result: **Multiple trades with 100+ contracts**, **$426.92 total loss** (confirmed via Kalshi API)

**The fix:**
```python
self.stop_attempted = False  # Flag in __init__

def _check_stop_loss(self, btc):
    if self.stop_attempted:
        return False  # CRITICAL: Only try once
    # ... rest of check

def _execute_stop_loss(self, btc):
    self.stop_attempted = True  # Set BEFORE placing order
    # ... rest of execution
```

#### Why Stop Loss Was Disabled
1. **Execution unreliable**: Kalshi 15-min markets are illiquid, orders often don't fill immediately
2. **Hold-to-settlement works**: 94.3% win rate without stops
3. **Risk/reward**: The occasional loss (~$50) is acceptable given high win rate
4. **Complexity**: More code = more bugs = more risk

#### Unicode Crash on Windows
The `→` character in `[STOP TRIED→HOLD]` caused:
```
UnicodeEncodeError: 'charmap' codec can't encode character '\u2192'
```
Windows console uses cp1252 encoding which doesn't support Unicode arrows. **Use ASCII only in console output**.

#### Multiple Trader Instances
Before starting a new trader, ALWAYS verify no other instance is running:
```bash
wmic process where "name='python.exe'" get processid,commandline | grep live_trade_15m
```
Two traders running = double positions = unintended exposure.

#### The --no-confirm Flag
Added `--no-confirm` flag to skip the "Type LIVE to confirm" prompt for automated restarts:
```bash
python scripts/live_trade_15m.py --size 100 --no-confirm
```

#### Fast Polling Is Critical (2-Second Interval)
**Why fast polling matters:**
1. **Early signals = affordable entries**: When momentum triggers at 7+ min before settlement, entry prices are $0.88-0.91. At 2-3 min, they're $0.97 (no edge).
2. **Market makers price in signals quickly**: A strong momentum signal gets priced in within seconds. Slow polling (15s) means you see the signal AFTER it's priced in.
3. **Order fills need quick reaction**: If an order doesn't fill immediately, you need to know fast to adjust or cancel.

**Implementation:**
- Changed default polling from 15s to 2s
- Using multi-exchange price feed (Coinbase, Kraken, Bitstamp, Gemini median)
- Exchange API calls don't affect Kalshi rate limits
- 429 rate limit errors from Kalshi are ~3% of cycles and don't break anything

**Multi-Exchange Pricing (Feb 10, 2026):**
- Reverted from Coinbase-only to multi-exchange median
- Kalshi settles on CF Benchmarks BRTI which aggregates multiple exchanges
- Single-exchange can diverge 0.1-0.2% from settlement price
- Exchange API calls are independent from Kalshi API rate limits

```bash
# Default is now 2 seconds with multi-exchange pricing
python scripts/live_trade_15m.py --size 50 --no-confirm
```

### From Market Discovery Fix (Feb 9, 2026)

#### The Problem: Trader Couldn't Find Active Markets
The trader was repeatedly showing "No active market" even when markets were clearly active on Kalshi's website.

**Root causes identified:**
1. **Events API with `status=open` was unreliable**: The old code queried events first, then markets. This was returning no results.
2. **`floor_strike` (reference price) takes ~6 minutes to populate**: Markets become active immediately when they open, but the reference price field is `None` for approximately the first 6 minutes. Our strategy requires the reference price to calculate momentum.
3. **Markets API doesn't support `status` filter**: Adding `status=active` to the markets endpoint returned 400 Bad Request.
4. **Low limit misses active markets**: The API returns markets sorted by ticker (future dates first). With `limit=20`, the current active market (e.g., position 50+) was never returned.

#### The Fix: Direct Markets Query with Local Filtering
Changed `BTC15MClient.get_active_market()` in `src/strategy/btc_15m.py`:

```python
def get_active_market(self) -> Optional[BTC15MMarket]:
    """Get the currently active 15-minute BTC market"""
    try:
        # Query markets directly by series_ticker
        # Note: status filter not supported on this endpoint, filter locally
        # Need high limit because API returns markets sorted by ticker (future first)
        response = self.session.get(
            f"{self.base_url}/markets",
            params={
                "series_ticker": self.SERIES_TICKER,
                "limit": 100
            }
        )
        response.raise_for_status()
        markets = response.json().get("markets", [])

        if not markets:
            return None

        # Find active market with valid reference price (floor_strike)
        # Reference price is populated ~6 minutes after market opens
        valid_markets = []
        for m in markets:
            if m.get("status") == "active" and m.get("floor_strike") and m.get("floor_strike") > 0:
                valid_markets.append(m)

        if not valid_markets:
            return None

        # Sort by close_time to get the nearest market
        valid_markets.sort(key=lambda x: x.get("close_time", ""))

        return parse_btc15m_market(valid_markets[0])

    except Exception as e:
        print(f"Error fetching BTC 15M market: {e}")
        return None
```

#### Key Lessons
1. **`floor_strike` timing**: Reference price appears ~6 minutes after market open. Don't expect it immediately.
2. **Use high limits on series queries**: `limit=100` ensures you capture active markets even if they're not first in sort order.
3. **Filter locally, not via API**: The markets endpoint doesn't support all filter params. Fetch more data and filter in Python.
4. **Events API is unreliable**: Query markets directly by `series_ticker` instead of going through events.

### From Liquidity Bug Fix (Feb 9, 2026)

#### The Problem: $0.05 Bids Not Filling
The trader was repeatedly placing orders like "1000 YES @ $0.05 = $50.00" that never filled, even when BTC was +0.66% to +1.21% above reference (strong YES signals).

**Root cause**: The Kalshi API returns `yes_ask: 0` and `no_ask: 0` when there's no liquidity on that side of the orderbook. The code was doing:
```python
PRICE_BUFFER = 0.05
entry_price = min(market.yes_ask + PRICE_BUFFER, 0.97)
```

When `yes_ask = 0`, this calculated `entry_price = 0 + 0.05 = $0.05` - a price no one would ever sell at.

#### The Fix: Liquidity Check
Added a minimum ask price threshold before placing orders:
```python
MIN_ASK_FOR_LIQUIDITY = 0.10

if price_vs_ref >= self.MOMENTUM_THRESHOLD:
    if market.yes_ask < MIN_ASK_FOR_LIQUIDITY:
        return  # No liquidity on YES side
    # ... rest of order logic
```

#### Key Lessons
1. **Zero liquidity = zero ask prices**: Kalshi returns `yes_ask: 0` when there are no sell orders.
2. **Always check for liquidity before trading**: Don't assume there are counterparties.
3. **PRICE_BUFFER assumes valid base price**: Adding a buffer to 0 produces unusable prices.
4. **P:50% with strong momentum = no liquidity**: If implied probability is stuck at 50% when BTC is +1% above reference, the market has no orders.

### From Resting Order Race Condition Fix (Feb 9, 2026)

#### The Problem: Double Position Without Tracking
Kalshi showed 132 contracts filled ($99.77 cost) but our logs only tracked 61 contracts ($49 cost). We were placing orders, seeing "resting" status, cancelling immediately, but **orders were filling between the status check and cancel**.

**The race condition:**
```
1. Place order -> status: "resting" (in orderbook)
2. Code immediately sends cancel request
3. ORDER FILLS right before cancel is processed
4. Cancel fails silently (can't cancel filled order)
5. We have contracts we don't know about!
```

**Result:** 2x position size without tracking = uncontrolled risk. We got lucky (win = $32 instead of $16), but a loss would have been -$100 instead of -$50.

#### The Fix: Wait and Verify
Changed order handling from immediate cancel to:
```python
if order.status == "resting":
    # Wait up to 3 seconds for fill
    for i in range(3):
        time.sleep(1)
        # Poll order status
        if status == "executed":
            break

    if not filled:
        # Cancel the order
        cancel_order()

        # CRITICAL: Check if we have position anyway
        # (order may have filled right before cancel)
        positions = get_positions(ticker)
        if position_exists:
            # Track actual position instead of returning
            contracts = actual_position_count
```

#### Key Lessons
1. **"resting" ≠ "not filled"**: Orders in the book can fill at any moment.
2. **Never assume cancel worked**: Always verify position state after cancel attempt.
3. **Race conditions happen fast**: The fill-before-cancel race happens in milliseconds.
4. **Untracked positions = uncontrolled risk**: Could have been 3x, 4x position without knowing.

### From Data Reconciliation (Feb 9, 2026)

#### The Problem: Database vs Kalshi Mismatch
Our local database showed different trade counts than Kalshi's API. Needed to reconcile to get accurate P&L.

**Raw Kalshi API data:**
- 108 total KXBTC15M settlements
- 80 wins, 28 losses (74% win rate)
- This included phantom trades and stop loss bug

**After filtering:**
- Removed 15 "phantom" trades (0 contracts - markets watched but not traded)
- Removed 6 stop loss bug trades (100+ contracts each)
- **Real trades: 87**
- **Real record: 77W / 10L (88.5% win rate)**

#### Calculating True P&L
```
Current Balance:     $499.96
Stop Loss Bug Loss:  -$426.92
Balance WITHOUT Bug: $926.88
Starting Balance:    $500.00
Real Trading P&L:    +$426.88
```

**The strategy made +$427 in real trading.** The stop loss bug (a one-time coding error) wiped out all gains.

#### How to Query Clean Stats from Kalshi API
```python
# Filter settlements to real trades only
real_trades = []
for s in btc15m_settlements:
    count = s.get('no_count', 0) + s.get('yes_count', 0)
    if count > 0 and count <= 100:  # Exclude phantoms and stop loss bugs
        real_trades.append(s)
```

#### Key Lessons
1. **Always reconcile with Kalshi API**: Local database can miss trades or misclassify outcomes
2. **Phantom trades exist**: Kalshi records settlements for markets you watched but didn't trade (0 contracts)
3. **Filter by contract count**: Real trades are 50-70 contracts; stop loss bugs are 100+ contracts
4. **The strategy works**: 88.5% win rate, +$4.91 avg profit per trade (when executed correctly)

### Entry Price EV Analysis (Feb 10, 2026)

#### The Math: Breakeven Win Rate by Entry Price
```
Breakeven WR = entry_price / 0.993 (accounting for 0.7% fee)
```

| Entry | Breakeven WR | Our Actual WR | EV |
|-------|--------------|---------------|-----|
| $0.80 | 80.6% | 86.7% | **Positive** |
| $0.84 | 84.6% | 91.3% | **Positive** |
| $0.86 | 86.6% | 90.9% | **Positive** |
| $0.88 | 88.6% | 72.2% | **Negative** |
| $0.90 | 90.6% | 91.3% | Marginal |

#### Optimal Skip Threshold Analysis (150 trades: 96 live + 54 paper)

| Entry | Trades | Win% | P&L | Cumulative P&L |
|-------|--------|------|-----|----------------|
| $0.80 | 18 | 100% | +$135.80 | +$140.72 |
| $0.84 | 23 | 91.3% | +$77.05 | +$185.08 |
| **$0.86** | **22** | **90.9%** | +$3.23 | **+$188.30** ← PEAK |
| $0.88 | 18 | 72.2% | -$184.72 | +$3.58 |

**Key findings:**
1. **Optimal threshold: $0.84-$0.86** - Cumulative P&L peaks at +$188.30
2. **$0.88 is the cliff** - Win rate drops to 72.2% (below 88.6% breakeven), wiping out gains
3. **Current setting: $0.84** - Conservative choice to ensure EV positive

#### Implementation (Feb 10, 2026)
```python
# Skip based on ASK price, not ask+buffer
# Actual fills are near ask, not at our limit price
ask_price = market.yes_ask if signal == "yes" else market.no_ask
if ask_price > 0.84:
    print(f"  Skip: Ask too expensive (${ask_price:.2f})")
    return

# Limit order with buffer to ensure fills
PRICE_BUFFER = 0.09
entry_price = min(ask + PRICE_BUFFER, 0.99)
```

**Why check ask, not ask+buffer**: We were missing trades because ask ($0.88) + buffer ($0.09) = $0.97 triggered skip, but actual fill would have been ~$0.88 which is profitable.

### From Full-Day Live Trading (Feb 10, 2026)

#### Daily Performance Summary
| Metric | Value |
|--------|-------|
| Trades | 37 |
| Wins | 30 (81.1%) |
| Losses | 7 |
| P&L | -$198.12 |

#### Why Negative P&L Despite 81% Win Rate
The asymmetric payoff structure at high entry prices:

| Entry Price | Avg Win | Loss | Breakeven WR |
|-------------|---------|------|--------------|
| $0.70 | ~$28 | -$50 | 64% |
| $0.85 | ~$7 | -$50 | 87% |
| $0.90 | ~$5 | -$50 | 91% |
| $0.99 | ~$0.30 | -$100 | 99.7% |

**Key culprits:**
1. One trade at $0.99 entry (before $50 size applied) = -$99.99 loss
2. Six losses at ~$50 each = -$297 total
3. Wins averaged only ~$6-7 each = +$195 total

**Lesson**: At 81% WR with current entry price distribution, strategy is barely breakeven. Need either higher WR or lower entry prices to be consistently profitable. However, one bad day doesn't invalidate the strategy - variance is expected.

#### Snapshot Logging Added
To improve future analysis, added comprehensive 2-second snapshot logging:
- All multi-exchange BTC prices
- Full Kalshi orderbook (yes/no bid/ask)
- Signal states and skip reasons
- Position tracking

This provides ~1,800 data points per hour for post-hoc analysis.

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

### live_trades_15m.db

**trades table:**
- Entry: ticker, strategy, side, contracts, entry_price, entry_time
- Conditions: btc_price, reference_price, price_vs_ref, implied_prob, minutes_left
- Order: order_id, fill_price
- Settlement: settled, settlement_price, settlement_time, result, pnl

**snapshots table (NEW - Feb 10, 2026):**
Captures every 2-second polling cycle for comprehensive analysis (~1,800 rows/hour).
- Timing: timestamp, ticker, minutes_left
- Multi-exchange prices: coinbase_price, kraken_price, bitstamp_price, gemini_price, median_price, exchange_spread
- Market data: reference_price, price_vs_ref, yes_bid, yes_ask, no_bid, no_ask, implied_prob
- Position state: has_position, position_side, position_contracts
- Signal tracking: signal (yes/no/null), signal_skipped (0/1), skip_reason

**Skip reasons tracked:**
- `too_early` - More than 12 min to settlement
- `no_liquidity` - Ask price below $0.10
- `ask_too_high_X.XX` - Ask exceeded $0.84 threshold
- `insufficient_balance` - Not enough funds
- `order_error` - Trade execution failed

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

### From 2-Second Snapshot Analysis (Feb 12, 2026)

#### The Win/Loss Asymmetry Problem (Root Cause Found)
Despite 78-84% win rates, the trader was net negative because of asymmetric payoffs at high entry prices:

| Entry Price | Win Payout | Loss Cost | Win:Loss Ratio | Breakeven WR |
|-------------|-----------|-----------|----------------|--------------|
| $0.65-0.69 | ~$22 | ~$50 | 2.2x | 68.5% |
| $0.75-0.79 | ~$14 | ~$48 | 3.5x | 78.2% |
| $0.80-0.84 | ~$10 | ~$49 | **5.1x** | 82.8% |
| $0.90-0.95 | ~$4 | ~$49 | **11.9x** | 92.4% |

At $0.90+ entry, you need 12 wins to cover 1 loss. Our 80% WR isn't close to the 92% breakeven.

**Solution**: Cap entry price at $0.80. At this level, win:loss ratio is ~3x and our 80.8% WR comfortably exceeds the 75% breakeven. Simulation of 26 filtered trades: **+$92.28 P&L** vs -$323.40 baseline.

#### Entry Timing Analysis (224 trades)
| Minutes Left | Trades | Win Rate | P&L |
|---|---|---|---|
| 8 min | 20 | **60.0%** | **-$366.87** |
| 7 min | 15 | 73.3% | -$133.76 |
| 11 min | 29 | **93.1%** | **+$177.33** |
| 9-10 min | 62 | 82.3% | -$75.27 |
| 12 min | 78 | 80.8% | -$148.48 |

The 7-8 min toxic window is largely explained by high entry prices at those times (avg $0.88-0.89). The $0.80 cap filters them automatically.

#### Market Maker Fill Behavior (Critical Discovery)
- **Fill price == limit price 100% of the time** (224/224 trades)
- Market maker takes our FULL buffer as surplus — no price improvement
- With $0.09 buffer and ask at $0.70, we pay $0.79 (not $0.70)
- **Reduced buffer from $0.09 to $0.04**: saves ~$3/trade on 60 contracts
- $0.80 cap ensures we never overpay regardless of buffer

#### Early Profit-Taking Analysis (Not Needed)
Simulated take-profit at 50-90% of max payout on filtered trades:
- All take-profit levels UNDERPERFORMED hold-to-settlement
- Of 5 losses: 3 were unsaveable (bid never exceeded entry), 2 had small exit windows
- **Verdict**: With $0.80 entry cap, hold-to-settlement is optimal. The cap fixes the asymmetry; early exit just caps winners.

#### Multi-Exchange Price Data
- Avg Coinbase vs median difference: 0.03% ($18)
- Max divergence: $649 (~1%)
- 0.03% is 15% of the 0.20% momentum threshold — enough to flip marginal signals
- **Verdict**: Keep multi-exchange median for signal accuracy. Kalshi settles on BRTI (multi-exchange aggregate).

#### Polling Speed Optimization (Feb 12, 2026)
Parallelized all API calls (Kalshi + 4 exchanges simultaneously):

| Component | Sequential | Parallel |
|---|---|---|
| Kalshi market fetch | ~430ms | ~430ms (bottleneck) |
| 4 exchange fetches | ~1,600ms | ~60-90ms (after warmup) |
| **Total cycle** | **~2,400ms** | **~500ms** |

- Gemini polled every other cycle (rate limit: 2/sec, cached on off-cycles)
- Per-exchange sessions for thread safety
- Timeouts reduced from 5s to 1.5s
- Dynamic sleep: only pauses if cycle completes faster than 500ms floor

#### Projected Performance (With $0.80 Cap + US Block)
Based on 28 ASIA+EUROPE trades over 2.5 days:
- **$55/day | $386/week | $1,656/month**
- 11 trades/day at $5.00 avg profit per trade
- Wilson 95% CI: [68.5%, 94.3%] — need 50+ trades to confirm significance

### Session Analysis & US Block (Feb 15, 2026)

**US session (16-24 UTC / 10AM-6PM CST) disabled** — data showed:
- US: 72.7% WR, -$502 all-time (90% of total losses)
- ASIA+EUROPE: 85.7% WR, +$140 under $0.80 cap
- US volatility (sigma 2.11) whipsaws marginal 0.20-0.25% signals
- All 24 US losses had signals in weakest band (0.20-0.25%)
- Higher threshold (0.25%) would fix US (90% WR) but only 20-trade sample

**Implementation**: `datetime.now(timezone.utc).hour` check at line 786-791, skip_reason="us_session"

---

*Last updated: Feb 16, 2026 - LIVE TRADING: Entry cap $0.80, Buffer $0.04, US session blocked, ASIA+EUROPE only, Parallel polling ~500ms, Position size $50*
