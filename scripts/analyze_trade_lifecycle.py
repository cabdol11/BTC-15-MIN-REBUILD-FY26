#!/usr/bin/env python3
"""
Simons-Grade Trade Lifecycle Analysis

Instead of asking "does momentum predict direction?" (near-tautological),
this asks the real question:

    "If I ENTER at minute M with momentum X%, paying entry price P,
     what is my actual net P&L after fees?"

This simulates the full trade lifecycle using snapshot data:
1. At each snapshot, check if momentum threshold is met
2. Use the ACTUAL yes_ask/no_ask as entry price (not theoretical)
3. Calculate P&L using known settlement outcome
4. Account for fees (0.7% on wins)

This reveals:
- Whether affordable entry prices exist when signals trigger
- How entry timing affects P&L (early = cheap but uncertain, late = expensive)
- The REAL net EV per dollar wagered (not just win rate)
- Cross-asset correlation risk

Usage:
    python scripts/analyze_trade_lifecycle.py
    python scripts/analyze_trade_lifecycle.py --db data/multi_asset_15m.db
"""
import argparse
import math
import sqlite3
from collections import defaultdict
from typing import Dict, List, Tuple
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from src.strategy.crypto_15m import ALL_CONFIGS

SETTLEMENT_FEE_RATE = 0.007
MAX_ENTRY_PRICE = 0.95  # Won't pay more than $0.95


def wilson_ci(wins: int, total: int, z: float = 1.96) -> Tuple[float, float]:
    if total == 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denom
    return max(0, center - spread), min(1, center + spread)


def calc_pnl(won: bool, entry_price: float, contracts: int = 1) -> float:
    """Calculate actual P&L for a trade"""
    if won:
        gross = contracts * 1.0
        fee = gross * SETTLEMENT_FEE_RATE
        return gross - fee - (contracts * entry_price)
    else:
        return -(contracts * entry_price)


class TradeLifecycleAnalyzer:
    def __init__(self, db_path: str = "data/multi_asset_15m.db"):
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row

    def close(self):
        self.conn.close()

    def get_all_entry_scenarios(self, asset: str) -> List[Dict]:
        """
        For each settled market, get ALL snapshots as potential entry points.

        Each row represents: "If I had entered THIS market at THIS moment,
        with THIS entry price, would I have won, and what's my P&L?"
        """
        c = self.conn.cursor()
        c.execute("""
            SELECT m.ticker, m.reference_price, m.settlement_price, m.went_up,
                   s.minutes_left, s.price_vs_ref, s.median_price,
                   s.yes_bid, s.yes_ask, s.no_bid, s.no_ask,
                   s.implied_prob, s.spread, s.volume
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.asset = ? AND m.settled = 1
              AND s.price_vs_ref IS NOT NULL
              AND s.minutes_left IS NOT NULL
              AND s.minutes_left >= 0
            ORDER BY m.ticker, s.minutes_left DESC
        """, (asset,))

        results = []
        for row in c.fetchall():
            pvr = row["price_vs_ref"]
            went_up = row["went_up"]
            yes_ask = row["yes_ask"]
            no_ask = row["no_ask"]
            minutes_left = row["minutes_left"]

            # Simulate momentum_yes entry
            if pvr > 0 and yes_ask and yes_ask > 0 and yes_ask <= MAX_ENTRY_PRICE:
                won = bool(went_up)
                results.append({
                    "ticker": row["ticker"],
                    "strategy": "momentum_yes",
                    "minutes_left": minutes_left,
                    "momentum": pvr,
                    "abs_momentum": abs(pvr),
                    "entry_price": yes_ask,
                    "won": won,
                    "pnl": calc_pnl(won, yes_ask),
                    "implied_prob": row["implied_prob"],
                    "spread": row["spread"],
                    "volume": row["volume"],
                })

            # Simulate momentum_no entry
            if pvr < 0 and no_ask and no_ask > 0 and no_ask <= MAX_ENTRY_PRICE:
                won = not bool(went_up)
                results.append({
                    "ticker": row["ticker"],
                    "strategy": "momentum_no",
                    "minutes_left": minutes_left,
                    "momentum": pvr,
                    "abs_momentum": abs(pvr),
                    "entry_price": no_ask,
                    "won": won,
                    "pnl": calc_pnl(won, no_ask),
                    "implied_prob": 1 - row["implied_prob"] if row["implied_prob"] else None,
                    "spread": row["spread"],
                    "volume": row["volume"],
                })

        return results

    def analyze_by_time_and_threshold(self, asset: str) -> Dict:
        """
        The core analysis: P&L by (minutes_left, momentum_threshold).

        This answers: "At minute M, with momentum >= T%, what's my actual net P&L?"
        """
        scenarios = self.get_all_entry_scenarios(asset)
        if not scenarios:
            return {}

        thresholds = [0.0010, 0.0015, 0.0020, 0.0025, 0.0030, 0.0040, 0.0050]
        time_buckets = [(1, 3), (3, 5), (5, 8), (8, 12)]  # (min_left_low, min_left_high)

        results = {}
        for t in thresholds:
            for t_low, t_high in time_buckets:
                key = (t, t_low, t_high)
                filtered = [
                    s for s in scenarios
                    if s["abs_momentum"] >= t
                    and t_low <= s["minutes_left"] <= t_high
                ]

                if not filtered:
                    continue

                # Deduplicate: only take FIRST entry per market per threshold
                seen_tickers = set()
                unique_trades = []
                for s in filtered:
                    if s["ticker"] not in seen_tickers:
                        seen_tickers.add(s["ticker"])
                        unique_trades.append(s)

                wins = sum(1 for s in unique_trades if s["won"])
                total = len(unique_trades)
                total_pnl = sum(s["pnl"] for s in unique_trades)
                avg_entry = sum(s["entry_price"] for s in unique_trades) / total
                avg_pnl = total_pnl / total
                ci_low, ci_high = wilson_ci(wins, total)

                results[key] = {
                    "threshold": t,
                    "time_window": f"{t_low}-{t_high}m",
                    "trades": total,
                    "wins": wins,
                    "win_rate": wins / total,
                    "ci_low": ci_low,
                    "ci_high": ci_high,
                    "avg_entry_price": avg_entry,
                    "avg_pnl": avg_pnl,
                    "total_pnl": total_pnl,
                    "significant": ci_low > 0.50,
                }

        return results

    def analyze_entry_price_distribution(self, asset: str, threshold: float = 0.002) -> Dict:
        """What entry prices do we actually get at different times?"""
        scenarios = self.get_all_entry_scenarios(asset)
        filtered = [s for s in scenarios if s["abs_momentum"] >= threshold]

        buckets = defaultdict(list)
        for s in filtered:
            bucket = int(s["minutes_left"])
            buckets[bucket].append(s["entry_price"])

        results = {}
        for minute, prices in sorted(buckets.items()):
            results[minute] = {
                "count": len(prices),
                "avg_price": sum(prices) / len(prices),
                "min_price": min(prices),
                "max_price": max(prices),
                "pct_above_90": sum(1 for p in prices if p > 0.90) / len(prices),
                "pct_above_95": sum(1 for p in prices if p > 0.95) / len(prices),
            }

        return results

    def analyze_correlation(self) -> Dict:
        """
        Measure directional correlation between assets.

        If all 3 go the same way every time, we have 1 bet not 3.
        """
        c = self.conn.cursor()

        # Get settlement direction for each market, keyed by event time
        asset_directions = defaultdict(dict)
        c.execute("""
            SELECT asset, event_ticker, went_up
            FROM markets
            WHERE settled = 1
        """)
        for row in c.fetchall():
            # Extract time portion from event_ticker (e.g., KXBTC15M-26FEB080000)
            event_time = row[1].split("-", 1)[1] if "-" in row[1] else row[1]
            asset_directions[event_time][row[0]] = row[2]

        # Calculate pairwise agreement
        pairs = [("BTC", "ETH"), ("BTC", "SOL"), ("ETH", "SOL")]
        pair_stats = {}

        for a1, a2 in pairs:
            agree = 0
            total = 0
            for event_time, dirs in asset_directions.items():
                if a1 in dirs and a2 in dirs:
                    total += 1
                    if dirs[a1] == dirs[a2]:
                        agree += 1

            if total > 0:
                pair_stats[f"{a1}-{a2}"] = {
                    "total": total,
                    "agree": agree,
                    "agreement_rate": agree / total,
                }

        # All-3 agreement
        all_agree = 0
        all_total = 0
        for event_time, dirs in asset_directions.items():
            if "BTC" in dirs and "ETH" in dirs and "SOL" in dirs:
                all_total += 1
                if dirs["BTC"] == dirs["ETH"] == dirs["SOL"]:
                    all_agree += 1

        pair_stats["ALL_THREE"] = {
            "total": all_total,
            "agree": all_agree,
            "agreement_rate": all_agree / all_total if all_total > 0 else 0,
        }

        return pair_stats

    def print_full_report(self):
        print("=" * 74)
        print("  SIMONS-GRADE TRADE LIFECYCLE ANALYSIS")
        print("  'What is the actual P&L if I enter at time T with momentum M?'")
        print("=" * 74)

        # === SECTION 1: Per-asset lifecycle analysis ===
        for asset in ALL_CONFIGS:
            c = self.conn.cursor()
            c.execute("SELECT COUNT(*) FROM markets WHERE asset = ? AND settled = 1", (asset,))
            settled = c.fetchone()[0]
            if settled < 10:
                print(f"\n  {asset}: Insufficient data ({settled} settled)")
                continue

            print(f"\n{'='*74}")
            print(f"  {asset} — TRADE LIFECYCLE ({settled} settled markets)")
            print(f"{'='*74}")

            # Core analysis: P&L by time window and threshold
            results = self.analyze_by_time_and_threshold(asset)
            if results:
                print(f"\n  Net P&L per trade by Entry Time x Momentum Threshold")
                print(f"  (deduplicated: first entry per market per window)")
                print()

                # Group by threshold
                thresholds = sorted(set(k[0] for k in results.keys()))
                time_windows = sorted(set((k[1], k[2]) for k in results.keys()))

                # Header
                header = f"  {'Thresh':>7} |"
                for t_low, t_high in time_windows:
                    header += f" {t_low}-{t_high}m left".center(24) + "|"
                print(header)

                subheader = f"  {'':>7} |"
                for _ in time_windows:
                    subheader += f" {'Trades':>6} {'WR':>5} {'AvgP':>5} {'P&L':>6} |"
                print(subheader)
                print("  " + "-" * (8 + 25 * len(time_windows)))

                for t in thresholds:
                    row = f"  {t*100:>6.2}% |"
                    for t_low, t_high in time_windows:
                        key = (t, t_low, t_high)
                        if key in results:
                            r = results[key]
                            row += f" {r['trades']:>6} {r['win_rate']*100:>4.0f}% ${r['avg_entry_price']:>.2f} {r['avg_pnl']:>+5.2f} |"
                        else:
                            row += f" {'--':>6} {'--':>5} {'--':>5} {'--':>6} |"
                    print(row)

                # Find best scenario
                best_key = None
                best_ev = -999
                for key, r in results.items():
                    if r["trades"] >= 10 and r["avg_pnl"] > best_ev:
                        best_ev = r["avg_pnl"]
                        best_key = key

                if best_key:
                    r = results[best_key]
                    print(f"\n  BEST SCENARIO: threshold={best_key[0]*100:.2f}%, window={r['time_window']}")
                    print(f"    {r['trades']} trades, {r['win_rate']*100:.1f}% WR, avg entry ${r['avg_entry_price']:.2f}")
                    print(f"    Avg P&L: ${r['avg_pnl']:+.3f}/trade, Total: ${r['total_pnl']:+.2f}")
                    if r["significant"]:
                        print(f"    95% CI: [{r['ci_low']*100:.1f}%, {r['ci_high']*100:.1f}%] — SIGNIFICANT")
                    else:
                        print(f"    95% CI: [{r['ci_low']*100:.1f}%, {r['ci_high']*100:.1f}%] — not yet significant")

            # Entry price distribution
            entry_prices = self.analyze_entry_price_distribution(asset, threshold=0.002)
            if entry_prices:
                print(f"\n  Entry Price Distribution (at 0.20% threshold)")
                print(f"  {'Min Left':>8} {'Count':>6} {'Avg$':>6} {'Min$':>6} {'Max$':>6} {'>$0.90':>7} {'>$0.95':>7}")
                print("  " + "-" * 50)
                for minute in sorted(entry_prices.keys(), reverse=True):
                    ep = entry_prices[minute]
                    if ep["count"] >= 3:
                        print(
                            f"  {minute:>7}m {ep['count']:>6} "
                            f"${ep['avg_price']:.2f} ${ep['min_price']:.2f} "
                            f"${ep['max_price']:.2f} "
                            f"{ep['pct_above_90']*100:>6.0f}% "
                            f"{ep['pct_above_95']*100:>6.0f}%"
                        )

        # === SECTION 2: Cross-asset correlation ===
        print(f"\n{'='*74}")
        print(f"  CROSS-ASSET CORRELATION")
        print(f"  (If assets always move together, 3 trades = 1 bet)")
        print(f"{'='*74}")

        corr = self.analyze_correlation()
        for pair, stats in corr.items():
            label = pair.replace("_", " ")
            print(f"  {label:>12}: {stats['agree']}/{stats['total']} same direction ({stats['agreement_rate']*100:.1f}%)")

        if "ALL_THREE" in corr:
            rate = corr["ALL_THREE"]["agreement_rate"]
            if rate > 0.80:
                print(f"\n  WARNING: {rate*100:.0f}% all-3 agreement — these are essentially the SAME trade.")
                print(f"  Position size should be divided by 3, not multiplied.")
            elif rate > 0.60:
                print(f"\n  CAUTION: {rate*100:.0f}% all-3 agreement — moderate correlation.")
                print(f"  Some diversification benefit, but not fully independent.")
            else:
                print(f"\n  Good: {rate*100:.0f}% all-3 agreement — meaningful diversification.")

        # === SECTION 3: Key takeaways ===
        print(f"\n{'='*74}")
        print(f"  KEY TAKEAWAYS")
        print(f"{'='*74}")
        print()
        print("  1. Compare avg P&L across time windows — earlier entry = cheaper")
        print("     but less certain. Later entry = expensive but more likely to win.")
        print("  2. If avg entry price > $0.90 in a window, the edge is thin even")
        print("     with high win rates. $0.95 entry needs 97%+ WR to break even.")
        print("  3. High correlation means position sizing should account for the")
        print("     fact that all 3 assets often move together.")
        print("  4. The BEST scenario balances win rate, entry price, and trade count.")
        print(f"\n{'='*74}")


def main():
    parser = argparse.ArgumentParser(description="Simons-grade trade lifecycle analysis")
    parser.add_argument("--db", type=str, default="data/multi_asset_15m.db", help="Database path")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        return

    analyzer = TradeLifecycleAnalyzer(db_path=args.db)
    analyzer.print_full_report()
    analyzer.close()


if __name__ == "__main__":
    main()
