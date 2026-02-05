#!/usr/bin/env python3
"""
KXBTC15M Data Analyzer

Analyzes collected market data to find statistical edges:
- Win rates by price distance from reference
- Win rates by time remaining
- Win rates by market probability
- Win rates by HTF momentum
- Optimal entry conditions

Usage:
    python scripts/analyze_data.py
    python scripts/analyze_data.py --db data/markets.db
"""
import argparse
import sqlite3
import math
from datetime import datetime
from typing import Dict, List, Tuple, Optional
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


def wilson_confidence_interval(wins: int, n: int, confidence: float = 0.95) -> Tuple[float, float]:
    """
    Calculate Wilson score confidence interval for a proportion.

    More accurate than normal approximation for small samples or extreme proportions.
    This is what Simons would use - not naive win_rate ± some arbitrary margin.

    Returns (lower_bound, upper_bound) for the true win rate.
    """
    if n == 0:
        return (0.0, 1.0)

    # Z-score for confidence level (1.96 for 95%)
    z = 1.96 if confidence == 0.95 else 1.645 if confidence == 0.90 else 2.576

    p_hat = wins / n

    denominator = 1 + z**2 / n
    center = (p_hat + z**2 / (2*n)) / denominator
    margin = (z / denominator) * math.sqrt(p_hat * (1 - p_hat) / n + z**2 / (4 * n**2))

    return (max(0, center - margin), min(1, center + margin))


def is_statistically_significant(wins: int, n: int, null_rate: float = 0.5, confidence: float = 0.95) -> Tuple[bool, str]:
    """
    Test if observed win rate is statistically significantly different from null hypothesis.

    Args:
        wins: Number of successes
        n: Total trials
        null_rate: The rate we're testing against (e.g., 0.5 for random, or market implied prob)
        confidence: Confidence level (0.95 = 95%)

    Returns:
        (is_significant, explanation)
    """
    if n < 10:
        return (False, f"Need more data (n={n}, min=10)")

    lower, upper = wilson_confidence_interval(wins, n, confidence)
    observed_rate = wins / n

    if null_rate < lower:
        return (True, f"Significantly BETTER than {null_rate:.1%} (95% CI: {lower:.1%}-{upper:.1%})")
    elif null_rate > upper:
        return (True, f"Significantly WORSE than {null_rate:.1%} (95% CI: {lower:.1%}-{upper:.1%})")
    else:
        return (False, f"Not significant (95% CI: {lower:.1%}-{upper:.1%} includes {null_rate:.1%})")


def min_samples_for_significance(observed_rate: float, null_rate: float = 0.5) -> int:
    """
    Estimate minimum samples needed to confirm an edge is real.

    Rule of thumb: need enough samples that the confidence interval
    doesn't overlap with the null rate.
    """
    if abs(observed_rate - null_rate) < 0.01:
        return 10000  # Very small edge needs huge sample

    # Rough approximation using normal distribution
    z = 1.96
    effect_size = abs(observed_rate - null_rate)
    variance = observed_rate * (1 - observed_rate)

    n_needed = int((z**2 * variance) / (effect_size**2)) + 1
    return max(30, min(n_needed, 10000))


class DataAnalyzer:
    """Analyzes collected KXBTC15M data for statistical patterns"""

    def __init__(self, db_path: str = "data/markets.db"):
        self.db_path = db_path

    def _get_connection(self):
        return sqlite3.connect(self.db_path)

    def get_summary(self) -> Dict:
        """Get basic data summary"""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM markets")
        total_markets = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM markets WHERE settled = 1")
        settled_markets = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM markets WHERE settled = 1 AND settled_up = 1")
        up_settlements = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM snapshots")
        total_snapshots = cursor.fetchone()[0]

        conn.close()

        return {
            "total_markets": total_markets,
            "settled_markets": settled_markets,
            "up_settlements": up_settlements,
            "down_settlements": settled_markets - up_settlements if settled_markets > 0 else 0,
            "up_rate": up_settlements / settled_markets if settled_markets > 0 else 0,
            "total_snapshots": total_snapshots
        }

    def analyze_by_price_distance(self) -> List[Dict]:
        """
        Analyze win rates by price distance from reference at various times.

        This answers: "If price is X% above/below reference with Y minutes left,
        what's the probability of settling UP?"
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        # Get snapshots with settlement outcomes
        cursor.execute("""
            SELECT
                s.price_vs_ref,
                s.minutes_left,
                s.implied_prob,
                m.settled_up,
                m.settlement_margin
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            ORDER BY s.market_id, s.minutes_left DESC
        """)

        rows = cursor.fetchall()
        conn.close()

        # Bucket by price distance and time
        buckets = {}
        for price_vs_ref, minutes_left, implied_prob, settled_up, margin in rows:
            # Create buckets
            if minutes_left > 10:
                time_bucket = "10+ min"
            elif minutes_left > 5:
                time_bucket = "5-10 min"
            elif minutes_left > 2:
                time_bucket = "2-5 min"
            else:
                time_bucket = "0-2 min"

            if price_vs_ref >= 0.005:
                price_bucket = ">0.5% above"
            elif price_vs_ref >= 0.002:
                price_bucket = "0.2-0.5% above"
            elif price_vs_ref >= 0.001:
                price_bucket = "0.1-0.2% above"
            elif price_vs_ref > -0.001:
                price_bucket = "near ref (±0.1%)"
            elif price_vs_ref > -0.002:
                price_bucket = "0.1-0.2% below"
            elif price_vs_ref > -0.005:
                price_bucket = "0.2-0.5% below"
            else:
                price_bucket = ">0.5% below"

            key = (time_bucket, price_bucket)
            if key not in buckets:
                buckets[key] = {"total": 0, "up": 0, "implied_probs": []}

            buckets[key]["total"] += 1
            if settled_up:
                buckets[key]["up"] += 1
            if implied_prob:
                buckets[key]["implied_probs"].append(implied_prob)

        # Calculate win rates
        results = []
        for (time_bucket, price_bucket), data in sorted(buckets.items()):
            avg_implied = sum(data["implied_probs"]) / len(data["implied_probs"]) if data["implied_probs"] else 0
            actual_rate = data["up"] / data["total"] if data["total"] > 0 else 0
            edge = actual_rate - avg_implied

            results.append({
                "time": time_bucket,
                "price": price_bucket,
                "samples": data["total"],
                "up_rate": actual_rate,
                "avg_implied": avg_implied,
                "edge": edge
            })

        return results

    def analyze_by_htf_momentum(self) -> List[Dict]:
        """
        Analyze win rates by higher timeframe momentum.

        This answers: "When HTF is bullish/bearish, how often does the market
        settle in that direction?"
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.htf_bias,
                s.htf_1h_change,
                s.htf_4h_change,
                m.settled_up,
                s.minutes_left
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1 AND s.htf_bias IS NOT NULL
            AND s.minutes_left BETWEEN 5 AND 10
        """)

        rows = cursor.fetchall()
        conn.close()

        # Analyze by HTF bias
        buckets = {"UP": {"total": 0, "aligned": 0}, "DOWN": {"total": 0, "aligned": 0}, "NEUTRAL": {"total": 0, "aligned": 0}}

        for htf_bias, h1_change, h4_change, settled_up, minutes_left in rows:
            if htf_bias not in buckets:
                continue

            buckets[htf_bias]["total"] += 1

            # Check if settlement aligned with HTF bias
            if htf_bias == "UP" and settled_up:
                buckets[htf_bias]["aligned"] += 1
            elif htf_bias == "DOWN" and not settled_up:
                buckets[htf_bias]["aligned"] += 1
            elif htf_bias == "NEUTRAL":
                buckets[htf_bias]["aligned"] += 1  # Neutral is always "aligned"

        results = []
        for bias, data in buckets.items():
            rate = data["aligned"] / data["total"] if data["total"] > 0 else 0
            results.append({
                "htf_bias": bias,
                "samples": data["total"],
                "aligned_rate": rate,
                "edge_vs_random": rate - 0.5
            })

        return results

    def analyze_market_probability_accuracy(self) -> List[Dict]:
        """
        Analyze how accurate Kalshi market probabilities are.

        This answers: "When market says 80% UP, how often does it actually settle UP?"
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        # Get final snapshots (closest to settlement) for each market
        cursor.execute("""
            SELECT
                s.implied_prob,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.minutes_left = (
                SELECT MIN(s2.minutes_left)
                FROM snapshots s2
                WHERE s2.market_id = s.market_id
            )
        """)

        rows = cursor.fetchall()
        conn.close()

        # Bucket by implied probability
        buckets = {}
        for implied_prob, settled_up in rows:
            if implied_prob >= 0.9:
                bucket = "90%+"
            elif implied_prob >= 0.8:
                bucket = "80-90%"
            elif implied_prob >= 0.7:
                bucket = "70-80%"
            elif implied_prob >= 0.6:
                bucket = "60-70%"
            elif implied_prob >= 0.5:
                bucket = "50-60%"
            elif implied_prob >= 0.4:
                bucket = "40-50%"
            elif implied_prob >= 0.3:
                bucket = "30-40%"
            elif implied_prob >= 0.2:
                bucket = "20-30%"
            elif implied_prob >= 0.1:
                bucket = "10-20%"
            else:
                bucket = "<10%"

            if bucket not in buckets:
                buckets[bucket] = {"total": 0, "up": 0, "probs": []}

            buckets[bucket]["total"] += 1
            if settled_up:
                buckets[bucket]["up"] += 1
            buckets[bucket]["probs"].append(implied_prob)

        # Calculate accuracy
        results = []
        for bucket, data in sorted(buckets.items(), key=lambda x: -sum(x[1]["probs"])/len(x[1]["probs"]) if x[1]["probs"] else 0):
            avg_implied = sum(data["probs"]) / len(data["probs"]) if data["probs"] else 0
            actual_rate = data["up"] / data["total"] if data["total"] > 0 else 0
            calibration_error = actual_rate - avg_implied

            results.append({
                "prob_bucket": bucket,
                "samples": data["total"],
                "avg_implied": avg_implied,
                "actual_up_rate": actual_rate,
                "calibration_error": calibration_error
            })

        return results

    def find_best_entry_conditions(self) -> Dict:
        """
        Find the entry conditions with the highest edge.

        Looks for combinations of:
        - Price distance from reference
        - Time remaining
        - Market probability
        - HTF momentum

        that have the highest win rate vs implied probability.
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.price_vs_ref,
                s.minutes_left,
                s.implied_prob,
                s.htf_bias,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
        """)

        rows = cursor.fetchall()
        conn.close()

        # Find conditions with highest edge for YES (UP) trades
        yes_conditions = []
        no_conditions = []

        for price_vs_ref, minutes_left, implied_prob, htf_bias, settled_up in rows:
            if price_vs_ref is None or minutes_left is None:
                continue

            # Potential YES trade conditions
            if price_vs_ref > 0.002 and implied_prob and implied_prob > 0.6:
                yes_conditions.append({
                    "price_vs_ref": price_vs_ref,
                    "minutes_left": minutes_left,
                    "implied_prob": implied_prob,
                    "htf_bias": htf_bias,
                    "won": settled_up == 1
                })

            # Potential NO trade conditions
            if price_vs_ref < -0.002 and implied_prob and implied_prob < 0.4:
                no_conditions.append({
                    "price_vs_ref": price_vs_ref,
                    "minutes_left": minutes_left,
                    "implied_prob": implied_prob,
                    "htf_bias": htf_bias,
                    "won": settled_up == 0
                })

        # Calculate win rates
        yes_wins = sum(1 for c in yes_conditions if c["won"])
        no_wins = sum(1 for c in no_conditions if c["won"])

        return {
            "yes_trades": {
                "total": len(yes_conditions),
                "wins": yes_wins,
                "win_rate": yes_wins / len(yes_conditions) if yes_conditions else 0
            },
            "no_trades": {
                "total": len(no_conditions),
                "wins": no_wins,
                "win_rate": no_wins / len(no_conditions) if no_conditions else 0
            }
        }

    def analyze_transaction_costs(self) -> Dict:
        """
        Analyze realistic transaction costs that would eat into any edge.

        Kalshi costs:
        - Fee: ~1% on winnings (capped at $0.99/contract on KXBTC)
        - Spread: Must cross bid-ask spread to enter/exit

        This is CRITICAL - any edge must exceed transaction costs to be profitable.
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.yes_bid,
                s.yes_ask,
                s.spread,
                s.implied_prob,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.yes_bid IS NOT NULL
            AND s.yes_ask IS NOT NULL
            AND s.minutes_left BETWEEN 1 AND 10
        """)

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return {"error": "No data with bid/ask prices"}

        # Calculate average spread (cost of entry)
        spreads = [r[2] for r in rows if r[2] is not None]
        avg_spread = sum(spreads) / len(spreads) if spreads else 0

        # Simulate realistic trading with costs
        # Assume: Buy at ASK, contract settles to $1 (win) or $0 (lose)
        # Fee: 1% of profit on wins

        simulated_trades = []
        for yes_bid, yes_ask, spread, implied_prob, settled_up in rows:
            if yes_ask is None or implied_prob is None:
                continue

            # YES trade simulation (buy YES at ask)
            entry_price = yes_ask
            if settled_up:
                # Won: payout is $1, profit = 1 - entry_price
                gross_profit = 1.0 - entry_price
                fee = min(gross_profit * 0.01, 0.0099)  # 1% capped at ~1 cent
                net_profit = gross_profit - fee
            else:
                # Lost: lose entire entry
                net_profit = -entry_price

            expected_value_yes = (implied_prob * (1.0 - entry_price - 0.01)) + ((1 - implied_prob) * -entry_price)

            # NO trade simulation (buy NO at 1-yes_bid, i.e., sell YES at bid)
            no_entry = 1.0 - yes_bid if yes_bid else None
            if no_entry and no_entry < 1.0:
                if not settled_up:
                    gross_profit = 1.0 - no_entry
                    fee = min(gross_profit * 0.01, 0.0099)
                    net_profit_no = gross_profit - fee
                else:
                    net_profit_no = -no_entry

                expected_value_no = ((1 - implied_prob) * (1.0 - no_entry - 0.01)) + (implied_prob * -no_entry)
            else:
                net_profit_no = None
                expected_value_no = None

            simulated_trades.append({
                "spread": spread,
                "yes_ev": expected_value_yes,
                "no_ev": expected_value_no
            })

        # Calculate breakeven win rate given typical entry prices
        # If avg entry is $0.70, need to win > 70% + fees to profit
        avg_yes_ask = sum(r[1] for r in rows if r[1]) / len([r for r in rows if r[1]])
        breakeven_rate = avg_yes_ask + 0.01  # Entry + 1% fee

        return {
            "avg_spread_cents": avg_spread * 100 if avg_spread else 0,
            "avg_spread_pct": avg_spread * 100,  # As percentage points
            "kalshi_fee_pct": 1.0,
            "total_cost_pct": (avg_spread + 0.01) * 100,
            "avg_entry_price": avg_yes_ask,
            "breakeven_win_rate": breakeven_rate,
            "sample_count": len(simulated_trades),
            "note": "Any strategy must achieve win_rate > breakeven to be profitable"
        }

    def calculate_net_expected_value(self) -> List[Dict]:
        """
        Calculate NET expected value after costs for different scenarios.

        This is what Simons would look at - not gross edge, but NET edge after ALL costs.
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.price_vs_ref,
                s.minutes_left,
                s.yes_ask,
                s.no_ask,
                s.implied_prob,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.yes_ask IS NOT NULL
        """)

        rows = cursor.fetchall()
        conn.close()

        # Group by scenario and calculate net EV
        scenarios = {}

        for price_vs_ref, minutes_left, yes_ask, no_ask, implied_prob, settled_up in rows:
            if price_vs_ref is None or yes_ask is None:
                continue

            # Categorize scenario
            if price_vs_ref >= 0.002:
                price_cat = "bullish"
                should_buy_yes = True
            elif price_vs_ref <= -0.002:
                price_cat = "bearish"
                should_buy_yes = False
            else:
                continue  # Skip neutral

            if minutes_left > 5:
                time_cat = "early"
            else:
                time_cat = "late"

            key = f"{price_cat}_{time_cat}"

            if key not in scenarios:
                scenarios[key] = {"trades": [], "wins": 0, "total": 0}

            # Calculate actual P&L for this trade
            if should_buy_yes:
                entry = yes_ask
                won = settled_up == 1
            else:
                entry = 1.0 - (1.0 - yes_ask) if no_ask is None else no_ask
                won = settled_up == 0

            if won:
                gross = 1.0 - entry
                fee = min(gross * 0.01, 0.0099)
                net_pnl = gross - fee
            else:
                net_pnl = -entry

            scenarios[key]["trades"].append(net_pnl)
            scenarios[key]["total"] += 1
            if won:
                scenarios[key]["wins"] += 1

        # Calculate results
        results = []
        for scenario, data in scenarios.items():
            if data["total"] < 5:
                continue

            avg_pnl = sum(data["trades"]) / len(data["trades"])
            win_rate = data["wins"] / data["total"]
            total_pnl = sum(data["trades"])

            results.append({
                "scenario": scenario,
                "trades": data["total"],
                "win_rate": win_rate,
                "avg_net_pnl": avg_pnl,
                "total_net_pnl": total_pnl,
                "profitable": avg_pnl > 0
            })

        return sorted(results, key=lambda x: -x["avg_net_pnl"])

    def print_full_report(self):
        """Print comprehensive analysis report"""
        print("=" * 70)
        print("KXBTC15M DATA ANALYSIS REPORT")
        print("=" * 70)

        # Summary
        summary = self.get_summary()
        print(f"\n## DATA SUMMARY")
        print(f"Total markets tracked: {summary['total_markets']}")
        print(f"Settled markets: {summary['settled_markets']}")
        print(f"Total snapshots: {summary['total_snapshots']}")

        if summary['settled_markets'] < 10:
            print(f"\n⚠️  Not enough data yet. Need at least 50+ settled markets for reliable analysis.")
            print(f"   Current: {summary['settled_markets']} settled markets")
            print(f"   Keep the collector running!")
            return

        print(f"\nBase rate: {summary['up_rate']:.1%} UP / {1-summary['up_rate']:.1%} DOWN")

        # Price distance analysis
        print(f"\n## WIN RATE BY PRICE DISTANCE & TIME")
        print("-" * 70)
        print(f"{'Time':<12} {'Price Distance':<20} {'Samples':<10} {'UP Rate':<10} {'Implied':<10} {'Edge':<10}")
        print("-" * 70)

        price_analysis = self.analyze_by_price_distance()
        for row in price_analysis:
            if row["samples"] >= 5:  # Only show buckets with enough data
                print(
                    f"{row['time']:<12} {row['price']:<20} {row['samples']:<10} "
                    f"{row['up_rate']:.1%}      {row['avg_implied']:.1%}      {row['edge']:+.1%}"
                )

        # Market probability accuracy
        print(f"\n## MARKET PROBABILITY ACCURACY")
        print("-" * 70)
        print(f"{'Implied Prob':<15} {'Samples':<10} {'Avg Implied':<12} {'Actual UP':<12} {'Calibration':<12}")
        print("-" * 70)

        prob_analysis = self.analyze_market_probability_accuracy()
        for row in prob_analysis:
            if row["samples"] >= 3:
                print(
                    f"{row['prob_bucket']:<15} {row['samples']:<10} "
                    f"{row['avg_implied']:.1%}        {row['actual_up_rate']:.1%}        {row['calibration_error']:+.1%}"
                )

        # HTF momentum analysis
        print(f"\n## HTF MOMENTUM ANALYSIS")
        print("-" * 70)

        htf_analysis = self.analyze_by_htf_momentum()
        for row in htf_analysis:
            if row["samples"] >= 5:
                print(
                    f"HTF {row['htf_bias']:<8}: {row['samples']} samples, "
                    f"{row['aligned_rate']:.1%} aligned with bias "
                    f"(edge vs random: {row['edge_vs_random']:+.1%})"
                )

        # Best entry conditions with STATISTICAL SIGNIFICANCE
        print(f"\n## POTENTIAL EDGE CONDITIONS (with Statistical Testing)")
        print("-" * 70)

        best = self.find_best_entry_conditions()

        # YES trades
        yes_n = best['yes_trades']['total']
        yes_wins = best['yes_trades']['wins']
        yes_rate = best['yes_trades']['win_rate']
        print(f"YES trades (price >0.2% above, prob >60%):")
        print(f"  {yes_n} samples, {yes_rate:.1%} win rate")
        if yes_n > 0:
            yes_sig, yes_reason = is_statistically_significant(yes_wins, yes_n, 0.5)
            lower, upper = wilson_confidence_interval(yes_wins, yes_n)
            print(f"  95% Confidence Interval: {lower:.1%} - {upper:.1%}")
            print(f"  vs 50% baseline: {yes_reason}")
            if not yes_sig and yes_n < min_samples_for_significance(yes_rate, 0.5):
                needed = min_samples_for_significance(yes_rate, 0.5)
                print(f"  Need ~{needed} samples to confirm this edge is real")

        # NO trades
        no_n = best['no_trades']['total']
        no_wins = best['no_trades']['wins']
        no_rate = best['no_trades']['win_rate']
        print(f"\nNO trades (price >0.2% below, prob <40%):")
        print(f"  {no_n} samples, {no_rate:.1%} win rate")
        if no_n > 0:
            no_sig, no_reason = is_statistically_significant(no_wins, no_n, 0.5)
            lower, upper = wilson_confidence_interval(no_wins, no_n)
            print(f"  95% Confidence Interval: {lower:.1%} - {upper:.1%}")
            print(f"  vs 50% baseline: {no_reason}")
            if not no_sig and no_n < min_samples_for_significance(no_rate, 0.5):
                needed = min_samples_for_significance(no_rate, 0.5)
                print(f"  Need ~{needed} samples to confirm this edge is real")

        # Transaction cost analysis (CRITICAL)
        print(f"\n## TRANSACTION COST REALITY CHECK")
        print("-" * 70)

        costs = self.analyze_transaction_costs()
        if "error" not in costs:
            print(f"Average bid-ask spread: {costs['avg_spread_cents']:.1f}¢ ({costs['avg_spread_pct']:.1f}%)")
            print(f"Kalshi fee on wins: {costs['kalshi_fee_pct']:.1f}%")
            print(f"Total round-trip cost: ~{costs['total_cost_pct']:.1f}%")
            print(f"Average entry price: ${costs['avg_entry_price']:.2f}")
            print(f"BREAKEVEN WIN RATE: {costs['breakeven_win_rate']:.1%}")
            print(f"\n  ⚠️  Any strategy must beat {costs['breakeven_win_rate']:.1%} win rate to be profitable!")
        else:
            print(f"  {costs['error']}")

        # Net expected value by scenario
        print(f"\n## NET EXPECTED VALUE BY SCENARIO (After Costs)")
        print("-" * 70)
        print(f"{'Scenario':<20} {'Trades':<10} {'Win Rate':<12} {'Avg Net P&L':<15} {'Profitable?':<12}")
        print("-" * 70)

        net_ev = self.calculate_net_expected_value()
        for row in net_ev:
            profitable = "YES ✓" if row["profitable"] else "NO ✗"
            print(
                f"{row['scenario']:<20} {row['trades']:<10} "
                f"{row['win_rate']:.1%}        ${row['avg_net_pnl']:+.3f}         {profitable}"
            )

        if net_ev:
            profitable_scenarios = [r for r in net_ev if r["profitable"]]
            if not profitable_scenarios:
                print(f"\n  ⚠️  NO SCENARIOS ARE PROFITABLE AFTER COSTS!")
                print(f"      This is the reality check. Don't trade until you find positive EV.")
            else:
                print(f"\n  Found {len(profitable_scenarios)} profitable scenario(s) after costs.")

        print("\n" + "=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Analyze KXBTC15M market data")
    parser.add_argument(
        "--db",
        type=str,
        default="data/markets.db",
        help="Path to SQLite database"
    )

    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        print("Run the data collector first: python scripts/collect_data.py")
        return

    analyzer = DataAnalyzer(db_path=args.db)
    analyzer.print_full_report()


if __name__ == "__main__":
    main()
