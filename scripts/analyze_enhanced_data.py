#!/usr/bin/env python3
"""
Enhanced KXBTC15M Data Analyzer (Simons-Grade)

Analyzes comprehensive market data:
- Win rates by time/price/session
- Multi-exchange price divergence impact
- Funding rate predictive power
- ETH correlation analysis
- Session-based patterns
- Statistical significance testing

Usage:
    python scripts/analyze_enhanced_data.py
    python scripts/analyze_enhanced_data.py --db data/enhanced_markets.db
"""
import argparse
import sqlite3
import math
from datetime import datetime
from typing import Dict, List, Tuple, Optional
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


def wilson_ci(wins: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson score confidence interval"""
    if n == 0:
        return (0.0, 1.0)
    p = wins / n
    denom = 1 + z**2/n
    center = (p + z**2/(2*n)) / denom
    margin = (z/denom) * math.sqrt(p*(1-p)/n + z**2/(4*n**2))
    return (max(0, center-margin), min(1, center+margin))


def is_significant(wins: int, n: int, null_rate: float = 0.5) -> bool:
    """Check if result is statistically significant at 95% level"""
    if n < 10:
        return False
    lower, upper = wilson_ci(wins, n)
    return null_rate < lower or null_rate > upper


class EnhancedDataAnalyzer:
    """Comprehensive analyzer for Simons-grade data"""

    def __init__(self, db_path: str = "data/enhanced_markets.db"):
        self.db_path = db_path

    def _get_connection(self):
        return sqlite3.connect(self.db_path)

    def get_summary(self) -> Dict:
        """Get data summary"""
        conn = self._get_connection()
        cursor = conn.cursor()

        stats = {}
        cursor.execute("SELECT COUNT(*) FROM markets")
        stats["total_markets"] = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM markets WHERE settled = 1")
        stats["settled_markets"] = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM snapshots")
        stats["total_snapshots"] = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(DISTINCT trading_session) FROM snapshots")
        stats["sessions_covered"] = cursor.fetchone()[0]

        cursor.execute("SELECT AVG(btc_spread) FROM snapshots WHERE btc_spread IS NOT NULL")
        avg_spread = cursor.fetchone()[0]
        stats["avg_exchange_spread"] = avg_spread if avg_spread else 0

        conn.close()
        return stats

    def analyze_by_session(self) -> List[Dict]:
        """
        Analyze win rates by trading session.

        Key question: Does BTC behave differently in Asia vs Europe vs US?
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.trading_session,
                s.price_vs_ref,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.minutes_left BETWEEN 5 AND 10
            AND s.trading_session IS NOT NULL
        """)

        rows = cursor.fetchall()
        conn.close()

        # Group by session
        sessions = {}
        for session, price_vs_ref, settled_up in rows:
            if session not in sessions:
                sessions[session] = {"total": 0, "up": 0, "bullish_signals": 0, "bullish_wins": 0}

            sessions[session]["total"] += 1
            if settled_up:
                sessions[session]["up"] += 1

            # Track bullish signal accuracy
            if price_vs_ref and price_vs_ref > 0.001:
                sessions[session]["bullish_signals"] += 1
                if settled_up:
                    sessions[session]["bullish_wins"] += 1

        results = []
        for session, data in sessions.items():
            if data["total"] < 5:
                continue

            up_rate = data["up"] / data["total"]
            lower, upper = wilson_ci(data["up"], data["total"])

            signal_accuracy = (data["bullish_wins"] / data["bullish_signals"]
                              if data["bullish_signals"] > 0 else 0)

            results.append({
                "session": session,
                "samples": data["total"],
                "up_rate": up_rate,
                "ci_lower": lower,
                "ci_upper": upper,
                "bullish_signal_accuracy": signal_accuracy,
                "is_significant": is_significant(data["up"], data["total"])
            })

        return sorted(results, key=lambda x: -x["samples"])

    def analyze_funding_predictive_power(self) -> Dict:
        """
        Analyze if funding rate predicts market direction.

        High funding = crowded longs = potential reversal?
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.funding_rate,
                s.funding_sentiment,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.funding_rate IS NOT NULL
            AND s.minutes_left BETWEEN 5 AND 10
        """)

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return {"error": "No funding data"}

        # Group by sentiment
        sentiments = {}
        for funding_rate, sentiment, settled_up in rows:
            if sentiment not in sentiments:
                sentiments[sentiment] = {"total": 0, "up": 0, "rates": []}

            sentiments[sentiment]["total"] += 1
            if settled_up:
                sentiments[sentiment]["up"] += 1
            sentiments[sentiment]["rates"].append(funding_rate)

        results = []
        for sentiment, data in sentiments.items():
            if data["total"] < 3:
                continue

            up_rate = data["up"] / data["total"]
            avg_rate = sum(data["rates"]) / len(data["rates"])

            results.append({
                "sentiment": sentiment,
                "samples": data["total"],
                "up_rate": up_rate,
                "avg_funding": avg_rate,
                "contrarian_edge": up_rate - 0.5 if sentiment == "CROWDED_LONG" else 0.5 - up_rate if sentiment == "CROWDED_SHORT" else 0
            })

        return {"by_sentiment": results, "total_samples": len(rows)}

    def analyze_exchange_spread_impact(self) -> Dict:
        """
        Analyze if exchange price spread affects settlement accuracy.

        High spread = more uncertainty = harder to predict?
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.btc_spread,
                s.price_vs_ref,
                m.settled_up,
                m.settle_spread
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.btc_spread IS NOT NULL
            AND s.minutes_left BETWEEN 5 AND 10
        """)

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return {"error": "No spread data"}

        # Bucket by spread size
        low_spread = {"total": 0, "correct": 0}  # <0.05%
        high_spread = {"total": 0, "correct": 0}  # >0.1%

        for btc_spread, price_vs_ref, settled_up, settle_spread in rows:
            if price_vs_ref is None:
                continue

            # "Correct" = our prediction (based on price_vs_ref) matched outcome
            predicted_up = price_vs_ref > 0
            was_correct = (predicted_up and settled_up) or (not predicted_up and not settled_up)

            if btc_spread < 0.0005:  # <0.05%
                low_spread["total"] += 1
                if was_correct:
                    low_spread["correct"] += 1
            elif btc_spread > 0.001:  # >0.1%
                high_spread["total"] += 1
                if was_correct:
                    high_spread["correct"] += 1

        return {
            "low_spread_accuracy": low_spread["correct"] / low_spread["total"] if low_spread["total"] > 0 else 0,
            "low_spread_samples": low_spread["total"],
            "high_spread_accuracy": high_spread["correct"] / high_spread["total"] if high_spread["total"] > 0 else 0,
            "high_spread_samples": high_spread["total"],
            "insight": "Higher spread = more exchange disagreement = harder to predict settlement"
        }

    def analyze_eth_correlation(self) -> Dict:
        """
        Analyze if ETH movement correlates with/predicts BTC settlement.

        Does ETH lead BTC?
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        # Get ETH/BTC ratio changes within markets
        cursor.execute("""
            SELECT
                m.id,
                MIN(s.eth_btc_ratio) as start_ratio,
                MAX(s.eth_btc_ratio) as end_ratio,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.eth_btc_ratio IS NOT NULL
            GROUP BY m.id
        """)

        rows = cursor.fetchall()
        conn.close()

        if len(rows) < 10:
            return {"error": "Insufficient ETH data"}

        # Analyze ratio changes
        eth_leading = {"total": 0, "correct": 0}

        for market_id, start_ratio, end_ratio, settled_up in rows:
            if start_ratio and end_ratio:
                ratio_change = (end_ratio - start_ratio) / start_ratio
                # If ETH/BTC ratio increased = ETH outperformed = BTC relatively weak?
                eth_stronger = ratio_change > 0.001

                eth_leading["total"] += 1
                # If ETH stronger and BTC settled down, or ETH weaker and BTC settled up
                if (eth_stronger and not settled_up) or (not eth_stronger and settled_up):
                    eth_leading["correct"] += 1

        return {
            "samples": eth_leading["total"],
            "eth_inverse_correlation": eth_leading["correct"] / eth_leading["total"] if eth_leading["total"] > 0 else 0,
            "insight": "Does ETH outperformance predict BTC weakness?"
        }

    def calculate_realistic_edge(self) -> List[Dict]:
        """
        Calculate net edge after ALL costs for various strategies.

        This is the final answer: Can we make money?
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                s.price_vs_ref,
                s.minutes_left,
                s.yes_ask,
                s.trading_session,
                s.funding_sentiment,
                m.settled_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.settled = 1
            AND s.yes_ask IS NOT NULL
            AND s.minutes_left BETWEEN 3 AND 10
        """)

        rows = cursor.fetchall()
        conn.close()

        # Define strategies
        strategies = {
            "momentum_yes": {
                "desc": "Buy YES when price >0.15% above ref",
                "filter": lambda r: r[0] and r[0] > 0.0015,
                "is_yes": True
            },
            "momentum_no": {
                "desc": "Buy NO when price >0.15% below ref",
                "filter": lambda r: r[0] and r[0] < -0.0015,
                "is_yes": False
            },
            "us_session_momentum": {
                "desc": "Momentum trades during US session only",
                "filter": lambda r: r[3] == "US" and r[0] and abs(r[0]) > 0.0015,
                "is_yes": lambda r: r[0] > 0
            },
            "fade_crowded_longs": {
                "desc": "Buy NO when funding shows crowded longs",
                "filter": lambda r: r[4] == "CROWDED_LONG",
                "is_yes": False
            }
        }

        results = []
        for name, strat in strategies.items():
            trades = []
            for row in rows:
                if not strat["filter"](row):
                    continue

                yes_ask = row[2]
                settled_up = row[5]

                # Determine if we're buying YES or NO
                if callable(strat.get("is_yes")):
                    buying_yes = strat["is_yes"](row)
                else:
                    buying_yes = strat["is_yes"]

                if buying_yes:
                    entry = yes_ask
                    won = settled_up == 1
                else:
                    entry = 1.0 - yes_ask  # NO price
                    won = settled_up == 0

                # Calculate P&L
                if won:
                    gross = 1.0 - entry
                    fee = min(gross * 0.01, 0.0099)
                    net_pnl = gross - fee
                else:
                    net_pnl = -entry

                trades.append({"pnl": net_pnl, "won": won})

            if len(trades) < 5:
                continue

            wins = sum(1 for t in trades if t["won"])
            avg_pnl = sum(t["pnl"] for t in trades) / len(trades)
            total_pnl = sum(t["pnl"] for t in trades)

            lower, upper = wilson_ci(wins, len(trades))

            results.append({
                "strategy": name,
                "description": strat["desc"],
                "trades": len(trades),
                "wins": wins,
                "win_rate": wins / len(trades),
                "ci_lower": lower,
                "ci_upper": upper,
                "avg_net_pnl": avg_pnl,
                "total_net_pnl": total_pnl,
                "is_significant": is_significant(wins, len(trades)),
                "profitable": avg_pnl > 0
            })

        return sorted(results, key=lambda x: -x["avg_net_pnl"])

    def print_full_report(self):
        """Print comprehensive analysis"""
        print("=" * 75)
        print("ENHANCED KXBTC15M ANALYSIS (Simons-Grade)")
        print("=" * 75)

        # Summary
        summary = self.get_summary()
        print(f"\n## DATA SUMMARY")
        print(f"Markets: {summary['total_markets']} total, {summary['settled_markets']} settled")
        print(f"Snapshots: {summary['total_snapshots']}")
        print(f"Sessions covered: {summary['sessions_covered']}")
        print(f"Avg exchange spread: {summary['avg_exchange_spread']*100:.3f}%")

        if summary['settled_markets'] < 20:
            print(f"\n[!] Need 50+ settled markets for reliable analysis.")
            print(f"   Current: {summary['settled_markets']}")
            return

        # Session analysis
        print(f"\n## WIN RATE BY TRADING SESSION")
        print("-" * 75)
        session_data = self.analyze_by_session()
        for row in session_data:
            sig = "[SIG]" if row["is_significant"] else ""
            print(
                f"{row['session']:<8} | {row['samples']:>4} samples | "
                f"UP: {row['up_rate']:.1%} [{row['ci_lower']:.0%}-{row['ci_upper']:.0%}] | "
                f"Signal acc: {row['bullish_signal_accuracy']:.1%} {sig}"
            )

        # Funding analysis
        print(f"\n## FUNDING RATE PREDICTIVE POWER")
        print("-" * 75)
        funding_data = self.analyze_funding_predictive_power()
        if "error" not in funding_data:
            for row in funding_data.get("by_sentiment", []):
                print(
                    f"{row['sentiment']:<15} | {row['samples']:>4} samples | "
                    f"UP rate: {row['up_rate']:.1%} | "
                    f"Contrarian edge: {row['contrarian_edge']:+.1%}"
                )
        else:
            print(f"  {funding_data['error']}")

        # Exchange spread analysis
        print(f"\n## EXCHANGE SPREAD IMPACT")
        print("-" * 75)
        spread_data = self.analyze_exchange_spread_impact()
        if "error" not in spread_data:
            print(f"Low spread (<0.05%):  {spread_data['low_spread_accuracy']:.1%} prediction accuracy ({spread_data['low_spread_samples']} samples)")
            print(f"High spread (>0.1%):  {spread_data['high_spread_accuracy']:.1%} prediction accuracy ({spread_data['high_spread_samples']} samples)")
            print(f"Insight: {spread_data['insight']}")
        else:
            print(f"  {spread_data['error']}")

        # ETH correlation
        print(f"\n## ETH/BTC CORRELATION")
        print("-" * 75)
        eth_data = self.analyze_eth_correlation()
        if "error" not in eth_data:
            print(f"Samples: {eth_data['samples']}")
            print(f"ETH inverse correlation: {eth_data['eth_inverse_correlation']:.1%}")
            print(f"Insight: {eth_data['insight']}")
        else:
            print(f"  {eth_data['error']}")

        # Final edge calculation
        print(f"\n## NET EXPECTED VALUE BY STRATEGY (After ALL Costs)")
        print("-" * 75)
        print(f"{'Strategy':<25} {'N':>5} {'Win%':>7} {'95% CI':>12} {'Avg P&L':>10} {'Status':>12}")
        print("-" * 75)

        edge_data = self.calculate_realistic_edge()
        for row in edge_data:
            ci = f"{row['ci_lower']:.0%}-{row['ci_upper']:.0%}"
            if row["profitable"] and row["is_significant"]:
                status = "PROFITABLE"
            elif row["profitable"]:
                status = "promising"
            else:
                status = "unprofitable"

            print(
                f"{row['strategy']:<25} {row['trades']:>5} "
                f"{row['win_rate']:>6.1%} {ci:>12} "
                f"${row['avg_net_pnl']:>+8.3f} {status:>12}"
            )
            print(f"  -> {row['description']}")

        # Final verdict
        print(f"\n## VERDICT")
        print("-" * 75)
        profitable_sig = [r for r in edge_data if r["profitable"] and r["is_significant"]]
        if profitable_sig:
            print(f"[+] Found {len(profitable_sig)} statistically significant profitable strategy(s)!")
            print(f"  Ready for paper trading validation.")
        else:
            profitable_any = [r for r in edge_data if r["profitable"]]
            if profitable_any:
                print(f"[?] {len(profitable_any)} strategy(s) show profit but NOT statistically significant.")
                print(f"  Need more data to confirm edge is real.")
            else:
                print(f"[-] NO profitable strategies found after costs.")
                print(f"  Do NOT trade until we find positive expected value.")

        print("\n" + "=" * 75)


def main():
    parser = argparse.ArgumentParser(description="Analyze enhanced KXBTC15M data")
    parser.add_argument(
        "--db",
        type=str,
        default="data/enhanced_markets.db",
        help="Path to SQLite database"
    )

    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        print("Run the enhanced collector first: python scripts/collect_enhanced_data.py")
        return

    analyzer = EnhancedDataAnalyzer(db_path=args.db)
    analyzer.print_full_report()


if __name__ == "__main__":
    main()
