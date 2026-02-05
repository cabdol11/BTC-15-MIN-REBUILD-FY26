#!/usr/bin/env python3
"""
KXBTCD Hourly Data Analyzer

Analyzes collected hourly strike market data:
- Win rates by strike distance from spot
- Implied vs realized volatility
- Optimal strike selection
- Transaction cost impact

Usage:
    python scripts/analyze_hourly_data.py
    python scripts/analyze_hourly_data.py --db data/hourly_markets.db
"""
import argparse
import sqlite3
import math
from datetime import datetime
from typing import Dict, List, Tuple
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


def wilson_confidence_interval(wins: int, n: int, confidence: float = 0.95) -> Tuple[float, float]:
    """Calculate Wilson score confidence interval for a proportion."""
    if n == 0:
        return (0.0, 1.0)

    z = 1.96 if confidence == 0.95 else 1.645

    p_hat = wins / n
    denominator = 1 + z**2 / n
    center = (p_hat + z**2 / (2*n)) / denominator
    margin = (z / denominator) * math.sqrt(p_hat * (1 - p_hat) / n + z**2 / (4 * n**2))

    return (max(0, center - margin), min(1, center + margin))


class HourlyDataAnalyzer:
    """Analyzes collected KXBTCD hourly data for statistical patterns"""

    def __init__(self, db_path: str = "data/hourly_markets.db"):
        self.db_path = db_path

    def _get_connection(self):
        return sqlite3.connect(self.db_path)

    def get_summary(self) -> Dict:
        """Get basic data summary"""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM events")
        total_events = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_markets")
        total_markets = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_markets WHERE settled = 1")
        settled_markets = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_markets WHERE settled = 1 AND settled_yes = 1")
        yes_settlements = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM strike_snapshots")
        total_snapshots = cursor.fetchone()[0]

        conn.close()

        return {
            "total_events": total_events,
            "total_markets": total_markets,
            "settled_markets": settled_markets,
            "yes_settlements": yes_settlements,
            "no_settlements": settled_markets - yes_settlements if settled_markets > 0 else 0,
            "total_snapshots": total_snapshots
        }

    def analyze_by_strike_distance(self) -> List[Dict]:
        """
        Analyze win rates by how far strike is from spot price.

        This answers: "If I buy YES on a strike X% above current price,
        how often does BTC actually reach that level?"
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        # Get snapshots with settlement outcomes
        cursor.execute("""
            SELECT
                s.distance_from_strike,
                s.minutes_left,
                s.implied_prob,
                sm.settled_yes,
                sm.strike_price,
                sm.settlement_btc_price
            FROM strike_snapshots s
            JOIN strike_markets sm ON s.strike_market_id = sm.id
            WHERE sm.settled = 1
            AND s.minutes_left BETWEEN 30 AND 60
        """)

        rows = cursor.fetchall()
        conn.close()

        # Bucket by strike distance
        buckets = {}
        for distance, minutes_left, implied_prob, settled_yes, strike, settle_price in rows:
            # Create buckets by distance percentage
            if distance >= 0.02:
                bucket = ">2% above"
            elif distance >= 0.01:
                bucket = "1-2% above"
            elif distance >= 0.005:
                bucket = "0.5-1% above"
            elif distance >= 0:
                bucket = "0-0.5% above (ATM)"
            elif distance >= -0.005:
                bucket = "0-0.5% below (ATM)"
            elif distance >= -0.01:
                bucket = "0.5-1% below"
            elif distance >= -0.02:
                bucket = "1-2% below"
            else:
                bucket = ">2% below"

            if bucket not in buckets:
                buckets[bucket] = {"total": 0, "yes_wins": 0, "implied_probs": []}

            buckets[bucket]["total"] += 1
            if settled_yes:
                buckets[bucket]["yes_wins"] += 1
            if implied_prob:
                buckets[bucket]["implied_probs"].append(implied_prob)

        # Calculate results
        results = []
        for bucket, data in sorted(buckets.items(), key=lambda x: -x[1].get("total", 0)):
            if data["total"] < 3:
                continue

            avg_implied = sum(data["implied_probs"]) / len(data["implied_probs"]) if data["implied_probs"] else 0
            actual_rate = data["yes_wins"] / data["total"]
            edge = actual_rate - avg_implied

            lower, upper = wilson_confidence_interval(data["yes_wins"], data["total"])

            results.append({
                "distance": bucket,
                "samples": data["total"],
                "yes_rate": actual_rate,
                "avg_implied": avg_implied,
                "edge": edge,
                "ci_lower": lower,
                "ci_upper": upper
            })

        return results

    def analyze_volatility(self) -> Dict:
        """
        Compare implied volatility (from option prices) to realized volatility.

        Implied vol = what market expects
        Realized vol = what actually happened
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        # Get settlement data with pre-settlement snapshots
        cursor.execute("""
            SELECT
                sm.strike_price,
                sm.settlement_btc_price,
                s.btc_price as entry_price,
                s.minutes_left,
                s.implied_prob
            FROM strike_markets sm
            JOIN strike_snapshots s ON s.strike_market_id = sm.id
            WHERE sm.settled = 1
            AND s.minutes_left BETWEEN 55 AND 65
        """)

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return {"error": "No data"}

        # Calculate realized moves
        moves = []
        implied_vols = []

        for strike, settle_price, entry_price, minutes_left, implied_prob in rows:
            if entry_price and settle_price:
                # Realized hourly move
                realized_move = abs(settle_price - entry_price) / entry_price
                moves.append(realized_move)

                # Implied vol from binary option pricing (rough estimate)
                # If prob = 0.5 at ATM, vol is moderate
                # Higher prob at strikes = lower implied vol
                if implied_prob and 0.1 < implied_prob < 0.9:
                    implied_vols.append(implied_prob)

        if not moves:
            return {"error": "Insufficient data"}

        avg_move = sum(moves) / len(moves)
        max_move = max(moves)

        # Annualized vol (rough: hourly * sqrt(24*365))
        hourly_vol = avg_move
        annualized_vol = hourly_vol * math.sqrt(24 * 365)

        return {
            "avg_hourly_move": avg_move,
            "max_hourly_move": max_move,
            "annualized_vol_estimate": annualized_vol,
            "sample_count": len(moves),
            "interpretation": f"BTC moves ~{avg_move*100:.2f}% per hour on average"
        }

    def calculate_optimal_strike_strategy(self) -> Dict:
        """
        Find the optimal strike selection strategy.

        For each distance bucket, calculate expected P&L after costs.
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.distance_from_strike,
                s.yes_ask,
                sm.settled_yes
            FROM strike_snapshots s
            JOIN strike_markets sm ON s.strike_market_id = sm.id
            WHERE sm.settled = 1
            AND s.minutes_left BETWEEN 30 AND 60
            AND s.yes_ask IS NOT NULL
        """)

        rows = cursor.fetchall()
        conn.close()

        # Group by strategy type
        strategies = {
            "atm_yes": {"trades": [], "desc": "Buy YES on ATM strikes (0-0.5% from spot)"},
            "otm_yes": {"trades": [], "desc": "Buy YES on OTM strikes (0.5-1% above spot)"},
            "itm_yes": {"trades": [], "desc": "Buy YES on ITM strikes (0.5-1% below spot)"},
            "deep_otm_yes": {"trades": [], "desc": "Buy YES on deep OTM (1-2% above spot)"},
        }

        for distance, yes_ask, settled_yes in rows:
            if yes_ask is None or yes_ask <= 0:
                continue

            entry = yes_ask  # Already in decimal

            if settled_yes:
                gross = 1.0 - entry
                fee = min(gross * 0.01, 0.0099)
                net_pnl = gross - fee
            else:
                net_pnl = -entry

            # Categorize
            if 0 <= distance < 0.005:
                strategies["atm_yes"]["trades"].append(net_pnl)
            elif 0.005 <= distance < 0.01:
                strategies["otm_yes"]["trades"].append(net_pnl)
            elif -0.01 <= distance < -0.005:
                strategies["itm_yes"]["trades"].append(net_pnl)
            elif 0.01 <= distance < 0.02:
                strategies["deep_otm_yes"]["trades"].append(net_pnl)

        # Calculate results
        results = []
        for name, data in strategies.items():
            if len(data["trades"]) < 5:
                continue

            trades = data["trades"]
            wins = sum(1 for t in trades if t > 0)
            avg_pnl = sum(trades) / len(trades)
            total_pnl = sum(trades)

            results.append({
                "strategy": name,
                "description": data["desc"],
                "trades": len(trades),
                "wins": wins,
                "win_rate": wins / len(trades),
                "avg_net_pnl": avg_pnl,
                "total_net_pnl": total_pnl,
                "profitable": avg_pnl > 0
            })

        return sorted(results, key=lambda x: -x["avg_net_pnl"])

    def print_full_report(self):
        """Print comprehensive analysis report"""
        print("=" * 70)
        print("KXBTCD HOURLY DATA ANALYSIS REPORT")
        print("=" * 70)

        # Summary
        summary = self.get_summary()
        print(f"\n## DATA SUMMARY")
        print(f"Total events tracked: {summary['total_events']}")
        print(f"Total strike markets: {summary['total_markets']}")
        print(f"Settled markets: {summary['settled_markets']}")
        print(f"Total snapshots: {summary['total_snapshots']}")

        if summary['settled_markets'] < 20:
            print(f"\n⚠️  Not enough data yet. Need at least 50+ settled markets.")
            print(f"   Current: {summary['settled_markets']} settled markets")
            print(f"   Keep the collector running!")
            return

        # Strike distance analysis
        print(f"\n## WIN RATE BY STRIKE DISTANCE")
        print("-" * 70)
        print(f"{'Distance':<20} {'N':<8} {'YES Rate':<10} {'Implied':<10} {'Edge':<10} {'95% CI':<15}")
        print("-" * 70)

        distance_analysis = self.analyze_by_strike_distance()
        for row in distance_analysis:
            ci_str = f"{row['ci_lower']:.0%}-{row['ci_upper']:.0%}"
            print(
                f"{row['distance']:<20} {row['samples']:<8} "
                f"{row['yes_rate']:.1%}      {row['avg_implied']:.1%}      "
                f"{row['edge']:+.1%}      {ci_str}"
            )

        # Volatility analysis
        print(f"\n## VOLATILITY ANALYSIS")
        print("-" * 70)

        vol = self.analyze_volatility()
        if "error" not in vol:
            print(f"Average hourly BTC move: {vol['avg_hourly_move']*100:.2f}%")
            print(f"Max hourly move observed: {vol['max_hourly_move']*100:.2f}%")
            print(f"Annualized vol estimate: {vol['annualized_vol_estimate']*100:.0f}%")
            print(f"Samples: {vol['sample_count']}")
        else:
            print(f"  {vol['error']}")

        # Optimal strategy
        print(f"\n## NET EXPECTED VALUE BY STRATEGY (After Costs)")
        print("-" * 70)
        print(f"{'Strategy':<15} {'Trades':<8} {'Win Rate':<10} {'Avg Net P&L':<12} {'Profitable?':<10}")
        print("-" * 70)

        strategies = self.calculate_optimal_strike_strategy()
        for row in strategies:
            profitable = "YES ✓" if row["profitable"] else "NO ✗"
            print(
                f"{row['strategy']:<15} {row['trades']:<8} "
                f"{row['win_rate']:.1%}      ${row['avg_net_pnl']:+.3f}       {profitable}"
            )
            print(f"  → {row['description']}")

        if strategies:
            profitable_strats = [s for s in strategies if s["profitable"]]
            if not profitable_strats:
                print(f"\n  ⚠️  NO STRATEGIES ARE PROFITABLE AFTER COSTS!")
            else:
                print(f"\n  Found {len(profitable_strats)} profitable strategy(s).")

        print("\n" + "=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Analyze KXBTCD hourly market data")
    parser.add_argument(
        "--db",
        type=str,
        default="data/hourly_markets.db",
        help="Path to SQLite database"
    )

    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        print("Run the hourly data collector first: python scripts/collect_hourly_data.py")
        return

    analyzer = HourlyDataAnalyzer(db_path=args.db)
    analyzer.print_full_report()


if __name__ == "__main__":
    main()
