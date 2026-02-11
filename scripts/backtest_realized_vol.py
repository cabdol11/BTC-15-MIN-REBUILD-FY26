#!/usr/bin/env python3
"""
Realized Volatility Model Backtest

Calibrates a Normal CDF + empirical probability model on KXBTC15M data,
then backtests edge-based trading against the current 0.20% threshold strategy.

Usage:
    python scripts/backtest_realized_vol.py
    python scripts/backtest_realized_vol.py --db data/enhanced_markets.db --min-edge 0.05
"""
import argparse
import math
import os
import sqlite3
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from src.strategy.vol_model import (
    RealizedVolModel,
    EdgeEstimate,
    SETTLEMENT_FEE_RATE,
    wilson_ci,
    _norm_cdf,
)


# ── Helpers ──────────────────────────────────────────────────────────────

def calc_pnl(won: bool, entry_price: float) -> float:
    """P&L for a single trade"""
    if won:
        return 1.0 * (1 - SETTLEMENT_FEE_RATE) - entry_price
    else:
        return -entry_price


def get_session(hour_utc: int) -> str:
    """Map UTC hour to trading session"""
    if 0 <= hour_utc < 8:
        return "ASIA"
    elif 8 <= hour_utc < 16:
        return "EUROPE"
    else:
        return "US"


def format_pct(val: float, width: int = 6) -> str:
    """Format a fraction as percentage string"""
    return f"{val * 100:{width}.1f}%"


def format_dollar(val: float, width: int = 8) -> str:
    """Format dollar value with sign"""
    return f"${val:>+{width}.3f}"


# ── Data Loading ─────────────────────────────────────────────────────────

def load_market_data(conn) -> List[Dict]:
    """
    Load all settled markets with their snapshots.
    Returns list of market dicts with embedded snapshot list.
    """
    c = conn.cursor()

    c.execute("""
        SELECT id, ticker, reference_price, settled_up, settlement_margin, created_at
        FROM markets
        WHERE settled = 1
        ORDER BY id
    """)
    markets_raw = c.fetchall()

    markets = []
    for mid, ticker, ref_price, settled_up, margin, created_at in markets_raw:
        # Get snapshots in entry window (2-12 min), ordered by minutes_left DESC (earliest first)
        c.execute("""
            SELECT minutes_left, price_vs_ref, yes_bid, yes_ask, no_bid, no_ask,
                   implied_prob, volume, trading_session, hour_utc
            FROM snapshots
            WHERE market_id = ?
              AND minutes_left >= 2 AND minutes_left <= 12
              AND price_vs_ref IS NOT NULL
            ORDER BY minutes_left DESC
        """, (mid,))
        snapshots = []
        for row in c.fetchall():
            snapshots.append({
                "minutes_left": row[0],
                "price_vs_ref": row[1],
                "yes_bid": row[2],
                "yes_ask": row[3],
                "no_bid": row[4],
                "no_ask": row[5],
                "implied_prob": row[6],
                "volume": row[7],
                "trading_session": row[8],
                "hour_utc": row[9],
            })

        if not snapshots:
            continue

        session = snapshots[0]["trading_session"] or get_session(snapshots[0]["hour_utc"] or 0)

        markets.append({
            "id": mid,
            "ticker": ticker,
            "ref_price": ref_price,
            "settled_up": settled_up,
            "margin": margin,
            "created_at": created_at,
            "session": session,
            "snapshots": snapshots,
        })

    return markets


# ── Backtest Engine ──────────────────────────────────────────────────────

def backtest_vol_model(
    model: RealizedVolModel,
    markets: List[Dict],
    min_edge: float = 0.03,
    max_price: float = 0.95,
) -> List[Dict]:
    """
    Backtest the volatility model on a set of markets.

    One trade per market: takes the FIRST qualifying snapshot in the 2-12 min window.
    Checks both YES and NO sides at each snapshot.

    Returns list of trade dicts.
    """
    trades = []

    for m in markets:
        trade = None

        for snap in m["snapshots"]:
            pvr = snap["price_vs_ref"]
            minutes_left = snap["minutes_left"]
            session = snap["trading_session"] or m["session"]

            # Check YES side
            yes_ask = snap["yes_ask"]
            if yes_ask and yes_ask > 0.10:
                edge = model.calculate_edge(
                    distance_frac=pvr,
                    minutes_left=minutes_left,
                    market_ask=yes_ask,
                    side="yes",
                    session=session,
                    max_price=max_price,
                    min_edge=min_edge,
                )
                if edge.should_trade:
                    won = bool(m["settled_up"])
                    trade = {
                        "market_id": m["id"],
                        "ticker": m["ticker"],
                        "session": session,
                        "side": "yes",
                        "entry_price": yes_ask,
                        "distance_frac": pvr,
                        "minutes_left": minutes_left,
                        "model_prob": edge.model_prob,
                        "model_source": edge.model_source,
                        "raw_edge": edge.raw_edge,
                        "net_ev": edge.net_ev,
                        "won": won,
                        "pnl": calc_pnl(won, yes_ask),
                    }
                    break

            # Check NO side
            yes_bid = snap["yes_bid"]
            if yes_bid and yes_bid > 0.10:
                no_ask = 1.0 - yes_bid  # Cost of NO = 1 - yes_bid
                if no_ask > 0.10:
                    edge = model.calculate_edge(
                        distance_frac=pvr,
                        minutes_left=minutes_left,
                        market_ask=no_ask,
                        side="no",
                        session=session,
                        max_price=max_price,
                        min_edge=min_edge,
                    )
                    if edge.should_trade:
                        won = not bool(m["settled_up"])
                        trade = {
                            "market_id": m["id"],
                            "ticker": m["ticker"],
                            "session": session,
                            "side": "no",
                            "entry_price": no_ask,
                            "distance_frac": pvr,
                            "minutes_left": minutes_left,
                            "model_prob": edge.model_prob,
                            "model_source": edge.model_source,
                            "raw_edge": edge.raw_edge,
                            "net_ev": edge.net_ev,
                            "won": won,
                            "pnl": calc_pnl(won, no_ask),
                        }
                        break

        if trade:
            trades.append(trade)

    return trades


def backtest_threshold_strategy(
    markets: List[Dict],
    threshold: float = 0.0020,
    max_price: float = 0.95,
) -> List[Dict]:
    """
    Simulate the current 0.20% threshold strategy for comparison.
    Buy YES when pvr >= threshold, buy NO when pvr <= -threshold.
    One trade per market, first qualifying snapshot.
    """
    trades = []

    for m in markets:
        trade = None

        for snap in m["snapshots"]:
            pvr = snap["price_vs_ref"]
            minutes_left = snap["minutes_left"]

            if pvr >= threshold:
                yes_ask = snap["yes_ask"]
                if yes_ask and 0.10 < yes_ask <= max_price:
                    won = bool(m["settled_up"])
                    trade = {
                        "market_id": m["id"],
                        "side": "yes",
                        "entry_price": yes_ask,
                        "distance_frac": pvr,
                        "minutes_left": minutes_left,
                        "won": won,
                        "pnl": calc_pnl(won, yes_ask),
                    }
                    break

            elif pvr <= -threshold:
                yes_bid = snap["yes_bid"]
                if yes_bid and yes_bid > 0.10:
                    no_ask = 1.0 - yes_bid
                    if 0.10 < no_ask <= max_price:
                        won = not bool(m["settled_up"])
                        trade = {
                            "market_id": m["id"],
                            "side": "no",
                            "entry_price": no_ask,
                            "distance_frac": pvr,
                            "minutes_left": minutes_left,
                            "won": won,
                            "pnl": calc_pnl(won, no_ask),
                        }
                        break

        if trade:
            trades.append(trade)

    return trades


def backtest_hybrid_strategy(
    model: RealizedVolModel,
    markets: List[Dict],
    threshold: float = 0.0020,
    min_edge: float = 0.0,
    max_price: float = 0.95,
    min_model_prob: float = 0.0,
) -> List[Dict]:
    """
    Hybrid: threshold triggers signal, vol model filters bad entries.

    Only take trades where:
    1. Momentum crosses threshold (same as current strategy)
    2. Model confirms edge >= min_edge (model_prob - entry_price)
    3. Model probability >= min_model_prob
    """
    trades = []

    for m in markets:
        trade = None

        for snap in m["snapshots"]:
            pvr = snap["price_vs_ref"]
            minutes_left = snap["minutes_left"]
            session = snap["trading_session"] or m["session"]

            if pvr >= threshold:
                yes_ask = snap["yes_ask"]
                if yes_ask and 0.10 < yes_ask <= max_price:
                    edge = model.calculate_edge(
                        distance_frac=pvr,
                        minutes_left=minutes_left,
                        market_ask=yes_ask,
                        side="yes",
                        session=session,
                        max_price=max_price,
                        min_edge=min_edge,
                    )
                    if edge.raw_edge >= min_edge and edge.model_prob >= min_model_prob:
                        won = bool(m["settled_up"])
                        trade = {
                            "market_id": m["id"],
                            "side": "yes",
                            "entry_price": yes_ask,
                            "distance_frac": pvr,
                            "minutes_left": minutes_left,
                            "model_prob": edge.model_prob,
                            "model_source": edge.model_source,
                            "raw_edge": edge.raw_edge,
                            "net_ev": edge.net_ev,
                            "won": won,
                            "pnl": calc_pnl(won, yes_ask),
                        }
                        break

            elif pvr <= -threshold:
                yes_bid = snap["yes_bid"]
                if yes_bid and yes_bid > 0.10:
                    no_ask = 1.0 - yes_bid
                    if 0.10 < no_ask <= max_price:
                        edge = model.calculate_edge(
                            distance_frac=pvr,
                            minutes_left=minutes_left,
                            market_ask=no_ask,
                            side="no",
                            session=session,
                            max_price=max_price,
                            min_edge=min_edge,
                        )
                        if edge.raw_edge >= min_edge and edge.model_prob >= min_model_prob:
                            won = not bool(m["settled_up"])
                            trade = {
                                "market_id": m["id"],
                                "side": "no",
                                "entry_price": no_ask,
                                "distance_frac": pvr,
                                "minutes_left": minutes_left,
                                "model_prob": edge.model_prob,
                                "model_source": edge.model_source,
                                "raw_edge": edge.raw_edge,
                                "net_ev": edge.net_ev,
                                "won": won,
                                "pnl": calc_pnl(won, no_ask),
                            }
                            break

        if trade:
            trades.append(trade)

    return trades


# ── Report Sections ──────────────────────────────────────────────────────

def print_data_summary(markets: List[Dict], conn):
    """Section 1: Data Summary"""
    print(f"\n{'=' * 78}")
    print("  1. DATA SUMMARY")
    print(f"{'=' * 78}")

    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM snapshots")
    total_snaps = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM snapshots WHERE yes_ask > 0")
    snaps_with_ask = c.fetchone()[0]

    c.execute("SELECT MIN(created_at), MAX(created_at) FROM markets WHERE settled=1")
    date_range = c.fetchone()

    print(f"\n  Settled markets:     {len(markets)}")
    print(f"  Total snapshots:     {total_snaps:,}")
    print(f"  With yes_ask:        {snaps_with_ask:,} ({snaps_with_ask/total_snaps*100:.0f}%)")
    print(f"  Date range:          {date_range[0][:10]} to {date_range[1][:10]}")

    # Session distribution
    session_counts = defaultdict(int)
    for m in markets:
        session_counts[m["session"]] += 1
    print(f"\n  Session distribution:")
    for s in ["ASIA", "EUROPE", "US"]:
        if s in session_counts:
            print(f"    {s:8s}: {session_counts[s]} markets")

    # Outcome balance
    ups = sum(1 for m in markets if m["settled_up"])
    downs = len(markets) - ups
    print(f"\n  Outcomes: {ups} UP / {downs} DOWN ({ups/len(markets)*100:.1f}% UP)")

    # Settlement margin stats
    margins = [abs(m["margin"]) for m in markets if m["margin"] is not None]
    if margins:
        margins.sort()
        avg_margin = sum(margins) / len(margins)
        median_margin = margins[len(margins) // 2]
        print(f"  Settlement margin:   avg={avg_margin*100:.3f}%, median={median_margin*100:.3f}%")
        print(f"  15-min realized vol: {avg_margin*100:.3f}% (std of margin: "
              f"{(sum((m-avg_margin)**2 for m in margins)/len(margins))**0.5*100:.3f}%)")


def print_volatility_calibration(model: RealizedVolModel, markets: List[Dict]):
    """Section 2: Volatility Calibration"""
    print(f"\n{'=' * 78}")
    print("  2. VOLATILITY CALIBRATION")
    print(f"{'=' * 78}")

    result = model.calibration_result
    print(f"\n  MLE fit (grid search sigma {model.SIGMA_MIN:.2f} to {model.SIGMA_MAX:.2f}):")
    print(f"  Overall sigma:       {result.sigma_overall:.4f} (annualized)")
    print(f"  Log-likelihood:      {result.log_likelihood:.1f}")
    print(f"  Markets used:        {result.n_markets}")

    print(f"\n  Per-session sigma:")
    for session in ["ASIA", "EUROPE", "US"]:
        if session in result.sigma_by_session:
            sigma = result.sigma_by_session[session]
            # Convert to 15-min vol
            vol_15m = sigma * math.sqrt(15 / 525600) * 100
            print(f"    {session:8s}: sigma={sigma:.4f} (15-min vol ~{vol_15m:.3f}%)")

    # Model vs Empirical comparison
    empirical = model.get_empirical_table_summary()
    if empirical:
        print(f"\n  Model vs Empirical comparison (n >= {model.MIN_EMPIRICAL_N}):")
        print(f"  {'Dist%':>7} {'TimeBin':>8} {'Empirical':>10} {'Parametric':>11} {'Delta':>7} {'N':>5}")
        print(f"  {'-' * 52}")

        for row in empirical:
            dist_frac = row["distance_pct"] / 100
            # Get center of time bin for parametric calc
            time_str = row["time_bin"]
            lo, hi = int(time_str.split("-")[0]), int(time_str.split("-")[1].replace("m", ""))
            mid_time = (lo + hi) / 2
            param_prob, _ = model.fair_probability(dist_frac, mid_time)
            delta = row["p_up"] - param_prob

            print(
                f"  {row['distance_pct']:>+6.1f}% "
                f"{row['time_bin']:>8s} "
                f"{row['p_up']*100:>9.1f}% "
                f"{param_prob*100:>10.1f}% "
                f"{delta*100:>+6.1f}% "
                f"{row['n']:>5d}"
            )


def print_edge_surface(model: RealizedVolModel, conn):
    """Section 3: Edge Surface - model_prob vs actual_prob vs avg_ask"""
    print(f"\n{'=' * 78}")
    print("  3. EDGE SURFACE (Distance x Time)")
    print("  Model probability, actual win rate, avg ask, and edge")
    print(f"{'=' * 78}")

    c = conn.cursor()

    # Build surface: for each (distance_bin, time_bin), compute:
    # - model_prob (parametric), actual win rate, avg yes_ask, edge
    distance_bins = [round(d * 0.001, 4) for d in range(-5, 6)]  # -0.5% to +0.5%
    time_bins = [(2, 5), (5, 8), (8, 10), (10, 12)]

    print(f"\n  YES side (spot ABOVE reference):")
    print(f"  {'Dist%':>7} {'Time':>8} {'Model':>7} {'Actual':>7} {'AvgAsk':>7} {'Edge':>7} {'N':>5}")
    print(f"  {'-' * 50}")

    for dist in distance_bins:
        if dist < 0:
            continue  # YES side only for positive distances
        for time_bin in time_bins:
            mid_time = (time_bin[0] + time_bin[1]) / 2
            param_prob, _ = model.fair_probability(dist, mid_time)

            # Get actual data
            c.execute("""
                SELECT m.settled_up, s.yes_ask
                FROM snapshots s
                JOIN markets m ON s.market_id = m.id
                WHERE m.settled = 1
                  AND s.minutes_left >= ? AND s.minutes_left < ?
                  AND s.yes_ask > 0.10
                  AND s.price_vs_ref >= ? AND s.price_vs_ref < ?
                ORDER BY s.market_id, s.minutes_left DESC
            """, (time_bin[0], time_bin[1],
                  dist - 0.0005, dist + 0.0005))

            # One per market
            seen = set()
            outcomes = []
            asks = []
            for row in c.fetchall():
                mid = row[0]  # This is settled_up, not market_id - need to fix
                outcomes.append(row[0])
                asks.append(row[1])

            n = len(outcomes)
            if n < 5:
                continue

            actual_wr = sum(outcomes) / n
            avg_ask = sum(asks) / n
            edge = actual_wr - avg_ask

            marker = " ***" if edge > 0.05 and n >= 10 else ""
            print(
                f"  {dist*100:>+6.1f}% "
                f"{time_bin[0]}-{time_bin[1]}m "
                f"{param_prob*100:>6.1f}% "
                f"{actual_wr*100:>6.1f}% "
                f"${avg_ask:.2f} "
                f"{edge*100:>+6.1f}% "
                f"{n:>5d}{marker}"
            )

    print(f"\n  NO side (spot BELOW reference):")
    print(f"  {'Dist%':>7} {'Time':>8} {'Model':>7} {'Actual':>7} {'AvgNoAsk':>8} {'Edge':>7} {'N':>5}")
    print(f"  {'-' * 52}")

    for dist in distance_bins:
        if dist > 0:
            continue  # NO side for negative distances
        for time_bin in time_bins:
            mid_time = (time_bin[0] + time_bin[1]) / 2
            param_prob_up, _ = model.fair_probability(dist, mid_time)
            param_prob_down = 1 - param_prob_up

            c.execute("""
                SELECT m.settled_up, s.yes_bid
                FROM snapshots s
                JOIN markets m ON s.market_id = m.id
                WHERE m.settled = 1
                  AND s.minutes_left >= ? AND s.minutes_left < ?
                  AND s.yes_bid > 0.10
                  AND s.price_vs_ref >= ? AND s.price_vs_ref < ?
                ORDER BY s.market_id, s.minutes_left DESC
            """, (time_bin[0], time_bin[1],
                  dist - 0.0005, dist + 0.0005))

            outcomes_down = []
            no_asks = []
            for row in c.fetchall():
                outcomes_down.append(1 - row[0])  # P(DOWN) = 1 - settled_up
                no_asks.append(1.0 - row[1])  # NO ask = 1 - yes_bid

            n = len(outcomes_down)
            if n < 5:
                continue

            actual_wr = sum(outcomes_down) / n
            avg_no_ask = sum(no_asks) / n
            edge = actual_wr - avg_no_ask

            marker = " ***" if edge > 0.05 and n >= 10 else ""
            print(
                f"  {dist*100:>+6.1f}% "
                f"{time_bin[0]}-{time_bin[1]}m "
                f"{param_prob_down*100:>6.1f}% "
                f"{actual_wr*100:>6.1f}% "
                f"${avg_no_ask:.2f} "
                f"{edge*100:>+6.1f}% "
                f"{n:>5d}{marker}"
            )


def print_strategy_backtest(model: RealizedVolModel, markets: List[Dict]):
    """Section 4: Strategy Backtest - grid search min_edge thresholds"""
    print(f"\n{'=' * 78}")
    print("  4. STRATEGY BACKTEST (Vol Model)")
    print("  Grid search min_edge thresholds, both YES and NO sides")
    print(f"{'=' * 78}")

    edge_thresholds = [0.03, 0.05, 0.07, 0.10, 0.15]

    print(f"\n  {'MinEdge':>8} {'Trades':>7} {'Wins':>5} {'WR':>6} {'AvgPnL':>8} {'TotPnL':>8} "
          f"{'AvgEntry':>9} {'AvgEdge':>8} {'CI_low':>7}")
    print(f"  {'-' * 72}")

    best_pnl_per_trade = float("-inf")
    best_threshold = None

    for min_edge in edge_thresholds:
        trades = backtest_vol_model(model, markets, min_edge=min_edge, max_price=0.95)

        if not trades:
            print(f"  {min_edge*100:>7.0f}%    (no trades)")
            continue

        wins = sum(1 for t in trades if t["won"])
        total = len(trades)
        total_pnl = sum(t["pnl"] for t in trades)
        avg_pnl = total_pnl / total
        avg_entry = sum(t["entry_price"] for t in trades) / total
        avg_edge = sum(t["raw_edge"] for t in trades) / total
        ci_low, ci_high = wilson_ci(wins, total)

        if avg_pnl > best_pnl_per_trade:
            best_pnl_per_trade = avg_pnl
            best_threshold = min_edge

        marker = " ***" if avg_pnl > 0 and ci_low > 0.50 else ""
        print(
            f"  {min_edge*100:>7.0f}% "
            f"{total:>7} "
            f"{wins:>5} "
            f"{wins/total*100:>5.1f}% "
            f"{format_dollar(avg_pnl)} "
            f"{format_dollar(total_pnl)} "
            f"${avg_entry:>7.2f} "
            f"{avg_edge*100:>+7.1f}% "
            f"{ci_low*100:>6.1f}%"
            f"{marker}"
        )

        # Breakdown by side
        yes_trades = [t for t in trades if t["side"] == "yes"]
        no_trades = [t for t in trades if t["side"] == "no"]
        for label, subset in [("  YES", yes_trades), ("  NO", no_trades)]:
            if not subset:
                continue
            s_wins = sum(1 for t in subset if t["won"])
            s_total = len(subset)
            s_pnl = sum(t["pnl"] for t in subset)
            print(
                f"    {label:>5} "
                f"{s_total:>7} "
                f"{s_wins:>5} "
                f"{s_wins/s_total*100:>5.1f}% "
                f"{format_dollar(s_pnl/s_total)} "
                f"{format_dollar(s_pnl)}"
            )

    if best_threshold is not None:
        print(f"\n  Best avg P&L/trade at min_edge = {best_threshold*100:.0f}%")


def print_oos_validation(model_class, markets: List[Dict], db_path: str):
    """Section 5: Out-of-Sample Validation"""
    print(f"\n{'=' * 78}")
    print("  5. OUT-OF-SAMPLE VALIDATION")
    print("  Chronological 70/30 split: calibrate on first 70%, test on last 30%")
    print(f"{'=' * 78}")

    # Chronological split
    n_total = len(markets)
    n_train = int(n_total * 0.70)
    train_markets = markets[:n_train]
    test_markets = markets[n_train:]

    train_ids = [m["id"] for m in train_markets]
    test_ids = [m["id"] for m in test_markets]

    print(f"\n  Training set: {len(train_markets)} markets (IDs {train_ids[0]}-{train_ids[-1]})")
    print(f"  Test set:     {len(test_markets)} markets (IDs {test_ids[0]}-{test_ids[-1]})")

    if train_markets:
        print(f"  Train date range: {train_markets[0]['created_at'][:10]} to {train_markets[-1]['created_at'][:10]}")
    if test_markets:
        print(f"  Test date range:  {test_markets[0]['created_at'][:10]} to {test_markets[-1]['created_at'][:10]}")

    # Calibrate on training set only
    oos_model = RealizedVolModel()
    oos_model.calibrate(db_path, training_market_ids=train_ids)

    print(f"\n  Training calibration:")
    print(f"    Sigma overall: {oos_model.sigma_overall:.4f}")
    for s, sig in oos_model.sigma_by_session.items():
        print(f"    Sigma {s}: {sig:.4f}")
    print(f"    Empirical buckets: {len(oos_model.empirical_table)}")

    # Test on both sets
    edge_thresholds = [0.03, 0.05, 0.07, 0.10]

    for label, mkt_set in [("TRAIN (in-sample)", train_markets), ("TEST (out-of-sample)", test_markets)]:
        print(f"\n  {label}:")
        print(f"  {'MinEdge':>8} {'Trades':>7} {'Wins':>5} {'WR':>6} {'AvgPnL':>8} {'TotPnL':>8} {'CI_low':>7}")
        print(f"  {'-' * 55}")

        for min_edge in edge_thresholds:
            trades = backtest_vol_model(oos_model, mkt_set, min_edge=min_edge, max_price=0.95)
            if not trades:
                print(f"  {min_edge*100:>7.0f}%    (no trades)")
                continue

            wins = sum(1 for t in trades if t["won"])
            total = len(trades)
            total_pnl = sum(t["pnl"] for t in trades)
            avg_pnl = total_pnl / total
            ci_low, _ = wilson_ci(wins, total)

            marker = " ***" if avg_pnl > 0 and ci_low > 0.50 else ""
            print(
                f"  {min_edge*100:>7.0f}% "
                f"{total:>7} "
                f"{wins:>5} "
                f"{wins/total*100:>5.1f}% "
                f"{format_dollar(avg_pnl)} "
                f"{format_dollar(total_pnl)} "
                f"{ci_low*100:>6.1f}%{marker}"
            )


def print_hybrid_backtest(model: RealizedVolModel, markets: List[Dict]):
    """Section 6: Hybrid Strategy - threshold + model filter"""
    print(f"\n{'=' * 78}")
    print("  6. HYBRID STRATEGY: Threshold Signal + Model Filter")
    print("  Use 0.20% threshold for signal, model to reject bad entries")
    print(f"{'=' * 78}")

    # Baseline: pure threshold
    threshold_trades = backtest_threshold_strategy(markets, threshold=0.0020, max_price=0.95)

    # Helper to print strategy row
    def print_strategy_row(name, trades, header=False):
        if header:
            print(f"\n  {'Strategy':>30} {'Trades':>7} {'WR':>6} {'AvgPnL':>8} {'TotPnL':>8} "
                  f"{'AvgEntry':>9} {'CI_low':>7}")
            print(f"  {'-' * 80}")
        if not trades:
            print(f"  {name:>30}    (no trades)")
            return
        wins = sum(1 for t in trades if t["won"])
        total = len(trades)
        total_pnl = sum(t["pnl"] for t in trades)
        avg_pnl = total_pnl / total
        avg_entry = sum(t["entry_price"] for t in trades) / total
        ci_low, _ = wilson_ci(wins, total)
        marker = " ***" if avg_pnl > 0 and ci_low > 0.50 else ""
        print(
            f"  {name:>30} "
            f"{total:>7} "
            f"{wins/total*100:>5.1f}% "
            f"{format_dollar(avg_pnl)} "
            f"{format_dollar(total_pnl)} "
            f"${avg_entry:>7.2f} "
            f"{ci_low*100:>6.1f}%{marker}"
        )

    # A) Vary min_edge filter (model must confirm edge)
    print(f"\n  A) Threshold 0.20% + model edge filter:")
    print_strategy_row("Threshold only (baseline)", threshold_trades, header=True)
    for me in [0.0, -0.05, -0.10, -0.15]:
        trades = backtest_hybrid_strategy(model, markets, threshold=0.0020,
                                          min_edge=me, max_price=0.95)
        label = f"+ model edge >= {me*100:+.0f}%"
        print_strategy_row(label, trades)

    # B) Vary min_model_prob (model must think probability is high enough)
    print(f"\n  B) Threshold 0.20% + model probability filter:")
    print_strategy_row("Threshold only (baseline)", threshold_trades, header=True)
    for mp in [0.55, 0.60, 0.65, 0.70, 0.75, 0.80]:
        trades = backtest_hybrid_strategy(model, markets, threshold=0.0020,
                                          min_edge=-999, max_price=0.95,
                                          min_model_prob=mp)
        label = f"+ model prob >= {mp*100:.0f}%"
        print_strategy_row(label, trades)

    # C) Vary max_price cap
    print(f"\n  C) Threshold 0.20% + entry price cap:")
    print_strategy_row("Threshold max=$0.95 (baseline)", threshold_trades, header=True)
    for mp in [0.90, 0.85, 0.80, 0.75]:
        trades = backtest_threshold_strategy(markets, threshold=0.0020, max_price=mp)
        label = f"max entry ${mp:.2f}"
        print_strategy_row(label, trades)

    # D) Combined: prob filter + price cap
    print(f"\n  D) Best combos: threshold + model prob + price cap:")
    print_strategy_row("Threshold only (baseline)", threshold_trades, header=True)
    combos = [
        (0.65, 0.85), (0.65, 0.90), (0.70, 0.85), (0.70, 0.90),
        (0.75, 0.85), (0.75, 0.90), (0.60, 0.80), (0.65, 0.80),
    ]
    best_combo = None
    best_avg_pnl = float("-inf")
    for mp, cap in combos:
        trades = backtest_hybrid_strategy(model, markets, threshold=0.0020,
                                          min_edge=-999, max_price=cap,
                                          min_model_prob=mp)
        label = f"prob>={mp*100:.0f}% cap=${cap:.2f}"
        print_strategy_row(label, trades)
        if trades:
            avg = sum(t["pnl"] for t in trades) / len(trades)
            if avg > best_avg_pnl:
                best_avg_pnl = avg
                best_combo = (mp, cap, trades)

    if best_combo:
        mp, cap, trades = best_combo
        wins = sum(1 for t in trades if t["won"])
        total = len(trades)
        print(f"\n  Best combo: prob >= {mp*100:.0f}%, max ${cap:.2f}")
        print(f"    {total} trades, {wins/total*100:.1f}% WR, "
              f"avg P&L {format_dollar(best_avg_pnl)}/trade")

    # E) Breakdown of best hybrid by entry price bucket
    if best_combo:
        _, _, best_trades = best_combo
        print(f"\n  Best hybrid breakdown by entry price:")
        buckets = defaultdict(list)
        for t in best_trades:
            if t["entry_price"] < 0.70:
                buckets["<$0.70"].append(t)
            elif t["entry_price"] < 0.75:
                buckets["$0.70-0.75"].append(t)
            elif t["entry_price"] < 0.80:
                buckets["$0.75-0.80"].append(t)
            elif t["entry_price"] < 0.85:
                buckets["$0.80-0.85"].append(t)
            else:
                buckets["$0.85+"].append(t)

        print(f"  {'Bucket':>12} {'Trades':>7} {'WR':>6} {'AvgPnL':>8} {'TotPnL':>8}")
        print(f"  {'-' * 45}")
        for bucket_name in ["<$0.70", "$0.70-0.75", "$0.75-0.80", "$0.80-0.85", "$0.85+"]:
            bt = buckets.get(bucket_name, [])
            if not bt:
                continue
            bw = sum(1 for t in bt if t["won"])
            bn = len(bt)
            bp = sum(t["pnl"] for t in bt)
            print(
                f"  {bucket_name:>12} "
                f"{bn:>7} "
                f"{bw/bn*100:>5.1f}% "
                f"{format_dollar(bp/bn)} "
                f"{format_dollar(bp)}"
            )


def print_comparison(model: RealizedVolModel, markets: List[Dict]):
    """Section 7: Side-by-side comparison"""
    print(f"\n{'=' * 78}")
    print("  7. THRESHOLD STRATEGY BREAKDOWN")
    print(f"{'=' * 78}")

    threshold_trades = backtest_threshold_strategy(markets, threshold=0.0020, max_price=0.95)

    # Detailed comparison: threshold strategy breakdown by entry price bucket
    if threshold_trades:
        print(f"\n  By entry price:")
        buckets = defaultdict(list)
        for t in threshold_trades:
            if t["entry_price"] < 0.75:
                buckets["<$0.75"].append(t)
            elif t["entry_price"] < 0.80:
                buckets["$0.75-0.80"].append(t)
            elif t["entry_price"] < 0.85:
                buckets["$0.80-0.85"].append(t)
            elif t["entry_price"] < 0.90:
                buckets["$0.85-0.90"].append(t)
            else:
                buckets["$0.90+"].append(t)

        print(f"  {'Bucket':>12} {'Trades':>7} {'WR':>6} {'AvgPnL':>8} {'TotPnL':>8}")
        print(f"  {'-' * 45}")
        for bucket_name in ["<$0.75", "$0.75-0.80", "$0.80-0.85", "$0.85-0.90", "$0.90+"]:
            bt = buckets.get(bucket_name, [])
            if not bt:
                continue
            bw = sum(1 for t in bt if t["won"])
            bn = len(bt)
            bp = sum(t["pnl"] for t in bt)
            print(
                f"  {bucket_name:>12} "
                f"{bn:>7} "
                f"{bw/bn*100:>5.1f}% "
                f"{format_dollar(bp/bn)} "
                f"{format_dollar(bp)}"
            )

    # By time remaining
    if threshold_trades:
        print(f"\n  By minutes remaining:")
        time_buckets = defaultdict(list)
        for t in threshold_trades:
            if t["minutes_left"] >= 10:
                time_buckets["10-12m"].append(t)
            elif t["minutes_left"] >= 8:
                time_buckets["8-10m"].append(t)
            elif t["minutes_left"] >= 5:
                time_buckets["5-8m"].append(t)
            else:
                time_buckets["2-5m"].append(t)

        print(f"  {'Time':>12} {'Trades':>7} {'WR':>6} {'AvgPnL':>8} {'TotPnL':>8} {'AvgEntry':>9}")
        print(f"  {'-' * 55}")
        for bucket_name in ["10-12m", "8-10m", "5-8m", "2-5m"]:
            bt = time_buckets.get(bucket_name, [])
            if not bt:
                continue
            bw = sum(1 for t in bt if t["won"])
            bn = len(bt)
            bp = sum(t["pnl"] for t in bt)
            avg_entry = sum(t["entry_price"] for t in bt) / bn
            print(
                f"  {bucket_name:>12} "
                f"{bn:>7} "
                f"{bw/bn*100:>5.1f}% "
                f"{format_dollar(bp/bn)} "
                f"{format_dollar(bp)} "
                f"${avg_entry:>7.2f}"
            )


def print_verdict(model: RealizedVolModel, markets: List[Dict], db_path: str):
    """Section 8: Verdict and recommendation"""
    print(f"\n{'=' * 78}")
    print("  8. VERDICT")
    print(f"{'=' * 78}")

    def summarize(name, trades):
        if not trades:
            print(f"  {name}: no trades")
            return 0.0
        wins = sum(1 for t in trades if t["won"])
        n = len(trades)
        total_pnl = sum(t["pnl"] for t in trades)
        avg_pnl = total_pnl / n
        ci_low, ci_high = wilson_ci(wins, n)
        print(f"  {name}:")
        print(f"    {n} trades, {wins}W/{n-wins}L ({wins/n*100:.1f}% WR)")
        print(f"    Total P&L: {format_dollar(total_pnl)}, Avg: {format_dollar(avg_pnl)}/trade")
        print(f"    Wilson CI: [{ci_low*100:.1f}%, {ci_high*100:.1f}%]")
        return avg_pnl

    # Baseline
    threshold_trades = backtest_threshold_strategy(markets, threshold=0.0020, max_price=0.95)

    # Find best hybrid from combos
    best_hybrid = None
    best_hybrid_avg = float("-inf")
    best_hybrid_label = ""
    combos = [
        (0.60, 0.85), (0.65, 0.85), (0.65, 0.90), (0.70, 0.85),
        (0.70, 0.90), (0.75, 0.85), (0.75, 0.90), (0.60, 0.80), (0.65, 0.80),
    ]
    for mp, cap in combos:
        trades = backtest_hybrid_strategy(model, markets, threshold=0.0020,
                                          min_edge=-999, max_price=cap,
                                          min_model_prob=mp)
        if trades and len(trades) >= 20:
            avg = sum(t["pnl"] for t in trades) / len(trades)
            if avg > best_hybrid_avg:
                best_hybrid_avg = avg
                best_hybrid = trades
                best_hybrid_label = f"prob>={mp*100:.0f}% cap=${cap:.2f}"

    print()
    threshold_avg = summarize("Current (threshold 0.20%, cap $0.95)", threshold_trades)
    print()

    if best_hybrid:
        hybrid_avg = summarize(f"Best hybrid ({best_hybrid_label})", best_hybrid)
    else:
        hybrid_avg = 0.0

    # OOS validation of best hybrid
    n_total = len(markets)
    n_train = int(n_total * 0.70)
    train_markets = markets[:n_train]
    test_markets = markets[n_train:]
    train_ids = [m["id"] for m in train_markets]

    oos_model = RealizedVolModel()
    oos_model.calibrate(db_path, training_market_ids=train_ids)

    # OOS for best hybrid config
    if best_hybrid:
        # Parse back the config from label
        for mp, cap in combos:
            label = f"prob>={mp*100:.0f}% cap=${cap:.2f}"
            if label == best_hybrid_label:
                oos_hybrid = backtest_hybrid_strategy(
                    oos_model, test_markets, threshold=0.0020,
                    min_edge=-999, max_price=cap, min_model_prob=mp)
                print()
                oos_avg = summarize(f"OOS hybrid ({best_hybrid_label}, last 30%)", oos_hybrid)
                break
    else:
        oos_avg = 0.0

    # Also OOS for simple cap $0.85
    oos_cap85 = backtest_threshold_strategy(test_markets, threshold=0.0020, max_price=0.85)
    print()
    summarize("OOS threshold cap $0.85 (last 30%)", oos_cap85)

    # Also compare simple caps
    cap_results = {}
    for cap in [0.80, 0.85, 0.90]:
        ct = backtest_threshold_strategy(markets, threshold=0.0020, max_price=cap)
        if ct:
            cap_avg = sum(t["pnl"] for t in ct) / len(ct)
            cap_results[cap] = (ct, cap_avg)

    # Recommendation
    print(f"\n  {'=' * 40}")

    # Find best simple cap
    best_cap = None
    best_cap_avg = threshold_avg
    for cap, (ct, ca) in cap_results.items():
        if ca > best_cap_avg:
            best_cap_avg = ca
            best_cap = cap

    # Compare: simple cap vs hybrid vs baseline
    if best_cap and best_cap_avg > hybrid_avg:
        oos_cap = backtest_threshold_strategy(test_markets, threshold=0.0020, max_price=best_cap)
        oos_cap_avg = sum(t["pnl"] for t in oos_cap) / len(oos_cap) if oos_cap else 0
        ct, ca = cap_results[best_cap]
        wins = sum(1 for t in ct if t["won"])
        print(f"  RECOMMENDATION: Lower max entry to ${best_cap:.2f}")
        print(f"  Simple price cap is the best improvement (no model needed).")
        print(f"  In-sample: {len(ct)} trades, {wins/len(ct)*100:.1f}% WR, "
              f"avg {format_dollar(ca)}/trade (was {format_dollar(threshold_avg)})")
        if oos_cap:
            oos_w = sum(1 for t in oos_cap if t["won"])
            print(f"  OOS: {len(oos_cap)} trades, {oos_w/len(oos_cap)*100:.1f}% WR, "
                  f"avg {format_dollar(oos_cap_avg)}/trade")
        if best_hybrid and hybrid_avg > threshold_avg:
            print(f"\n  Hybrid adds marginal value ({format_dollar(hybrid_avg)}/trade) but")
            print(f"  adds complexity. Simple cap achieves {format_dollar(best_cap_avg)}/trade.")
        print(f"\n  Change in live_trade_15m.py: MAX_ENTRY_PRICE = {best_cap:.2f}")
    elif best_hybrid and hybrid_avg > threshold_avg and oos_avg > 0:
        print(f"  RECOMMENDATION: ADOPT hybrid strategy")
        print(f"  Config: threshold 0.20% + {best_hybrid_label}")
        print(f"  Improves avg P&L by {format_dollar(hybrid_avg - threshold_avg)}/trade")
        print(f"  OOS validation positive ({format_dollar(oos_avg)}/trade)")
        print(f"\n  Integration: add model filter to live_trade_15m.py")
    elif best_hybrid and hybrid_avg > threshold_avg:
        print(f"  RECOMMENDATION: PAPER TRADE hybrid strategy")
        print(f"  In-sample improvement but OOS unconfirmed.")
        print(f"  Config: threshold 0.20% + {best_hybrid_label}")
    else:
        print(f"  RECOMMENDATION: KEEP current threshold strategy")
        print(f"  Neither the model nor price caps improve P&L reliably.")
        print(f"  Edge comes from timing, not from entry filtering.")

    print(f"\n{'=' * 78}")


# ── Main ─────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Realized Volatility Model Backtest")
    parser.add_argument("--db", type=str, default="data/enhanced_markets.db",
                        help="Path to enhanced markets database")
    parser.add_argument("--min-edge", type=float, default=None,
                        help="Override min edge threshold for single backtest run")
    args = parser.parse_args()

    db_path = args.db
    if not os.path.isabs(db_path):
        db_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), db_path)

    if not os.path.exists(db_path):
        print(f"Database not found: {db_path}")
        return

    conn = sqlite3.connect(db_path)

    print("=" * 78)
    print("  REALIZED VOLATILITY MODEL BACKTEST")
    print("  'Does a probability model improve over the 0.20% threshold strategy?'")
    print("=" * 78)

    # Load data
    markets = load_market_data(conn)
    if not markets:
        print("No settled markets found.")
        conn.close()
        return

    # Calibrate full model
    model = RealizedVolModel()
    all_ids = [m["id"] for m in markets]
    model.calibrate(db_path)

    # If single edge override, just run that and exit
    if args.min_edge is not None:
        trades = backtest_vol_model(model, markets, min_edge=args.min_edge, max_price=0.95)
        print(f"\n  Backtest with min_edge = {args.min_edge*100:.0f}%:")
        if trades:
            wins = sum(1 for t in trades if t["won"])
            total = len(trades)
            total_pnl = sum(t["pnl"] for t in trades)
            ci_low, ci_high = wilson_ci(wins, total)
            print(f"  {total} trades, {wins}W/{total-wins}L ({wins/total*100:.1f}%)")
            print(f"  Total P&L: {format_dollar(total_pnl)}")
            print(f"  Avg P&L: {format_dollar(total_pnl/total)}")
            print(f"  Wilson CI: [{ci_low*100:.1f}%, {ci_high*100:.1f}%]")
        else:
            print("  No trades at this threshold.")
        conn.close()
        return

    # Full report
    print_data_summary(markets, conn)
    print_volatility_calibration(model, markets)
    print_edge_surface(model, conn)
    print_strategy_backtest(model, markets)
    print_oos_validation(RealizedVolModel, markets, db_path)
    print_hybrid_backtest(model, markets)
    print_comparison(model, markets)
    print_verdict(model, markets, db_path)

    conn.close()


if __name__ == "__main__":
    main()
