#!/usr/bin/env python3
"""
Multi-Asset 15-Minute Data Analysis & Threshold Calibration

Analyzes collected data from collect_multi_asset_15m.py to:
1. Find optimal momentum thresholds per asset
2. Calculate win rates and net EV after fees
3. Test statistical significance (Wilson CI)
4. Compare volatility profiles across assets

Usage:
    python scripts/analyze_multi_asset_data.py
    python scripts/analyze_multi_asset_data.py --db data/multi_asset_15m.db
"""
import argparse
import math
import sqlite3
from typing import Dict, List, Tuple, Optional
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from src.strategy.crypto_15m import ALL_CONFIGS

# Fee structure
SETTLEMENT_FEE_RATE = 0.007  # 0.7% on winning payout


def wilson_ci(wins: int, total: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson score confidence interval for binomial proportion"""
    if total == 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denom
    return max(0, center - spread), min(1, center + spread)


def net_ev_per_trade(
    win_rate: float,
    avg_entry_price: float = 0.50,
    fee_rate: float = SETTLEMENT_FEE_RATE
) -> float:
    """
    Calculate net expected value per $1 wagered.

    Win: pays $1 - entry - fee on payout
    Loss: loses entry price
    """
    win_payout = 1.0 - avg_entry_price - (1.0 * fee_rate)
    loss_cost = avg_entry_price
    return win_rate * win_payout - (1 - win_rate) * loss_cost


class MultiAssetAnalyzer:
    def __init__(self, db_path: str = "data/multi_asset_15m.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row

    def close(self):
        self.conn.close()

    def get_summary(self) -> Dict:
        """Get overall database summary"""
        c = self.conn.cursor()
        result = {}

        for asset in ALL_CONFIGS:
            c.execute("""
                SELECT COUNT(*) as total,
                       SUM(settled) as settled,
                       SUM(CASE WHEN went_up = 1 THEN 1 ELSE 0 END) as went_up,
                       SUM(CASE WHEN went_up = 0 THEN 1 ELSE 0 END) as went_down
                FROM markets WHERE asset = ?
            """, (asset,))
            row = c.fetchone()
            result[asset] = {
                "total": row["total"],
                "settled": row["settled"] or 0,
                "went_up": row["went_up"] or 0,
                "went_down": row["went_down"] or 0
            }

        c.execute("SELECT COUNT(*) FROM snapshots")
        result["total_snapshots"] = c.fetchone()[0]

        return result

    def get_settled_outcomes(self, asset: str) -> List[Dict]:
        """
        Get settled market outcomes with the last snapshot before settlement.

        Returns list of dicts with:
        - ticker, reference_price, settlement_price, went_up
        - last_price_vs_ref (from last snapshot)
        - last_implied_prob, last_minutes_left
        - avg_spread, avg_volume
        """
        c = self.conn.cursor()

        c.execute("""
            SELECT m.ticker, m.reference_price, m.settlement_price, m.went_up,
                   -- Last snapshot before settlement
                   (SELECT s.price_vs_ref FROM snapshots s
                    WHERE s.market_id = m.id ORDER BY s.timestamp DESC LIMIT 1) as last_pvr,
                   (SELECT s.implied_prob FROM snapshots s
                    WHERE s.market_id = m.id ORDER BY s.timestamp DESC LIMIT 1) as last_imp,
                   (SELECT s.minutes_left FROM snapshots s
                    WHERE s.market_id = m.id ORDER BY s.timestamp DESC LIMIT 1) as last_min,
                   -- Averages over all snapshots
                   (SELECT AVG(s.spread) FROM snapshots s WHERE s.market_id = m.id) as avg_spread,
                   (SELECT MAX(s.volume) FROM snapshots s WHERE s.market_id = m.id) as max_volume,
                   -- Snapshot at earliest time (near market open)
                   (SELECT s.price_vs_ref FROM snapshots s
                    WHERE s.market_id = m.id ORDER BY s.timestamp ASC LIMIT 1) as first_pvr
            FROM markets m
            WHERE m.asset = ? AND m.settled = 1
            ORDER BY m.settlement_time
        """, (asset,))

        results = []
        for row in c.fetchall():
            results.append({
                "ticker": row["ticker"],
                "reference_price": row["reference_price"],
                "settlement_price": row["settlement_price"],
                "went_up": row["went_up"],
                "last_pvr": row["last_pvr"],
                "last_imp": row["last_imp"],
                "last_min": row["last_min"],
                "avg_spread": row["avg_spread"],
                "max_volume": row["max_volume"],
                "first_pvr": row["first_pvr"]
            })

        return results

    def analyze_momentum_threshold(
        self,
        asset: str,
        thresholds: Optional[List[float]] = None
    ) -> List[Dict]:
        """
        Sweep momentum thresholds to find optimal entry point.

        For each threshold T:
        - momentum_yes: markets where last_pvr >= T, check if went_up
        - momentum_no: markets where last_pvr <= -T, check if went_down
        """
        if thresholds is None:
            # Sweep from 0.05% to 0.60% in 0.02% steps
            thresholds = [round(i * 0.0002, 4) for i in range(2, 31)]  # 0.04% to 0.60%

        outcomes = self.get_settled_outcomes(asset)
        if not outcomes:
            return []

        results = []
        for threshold in thresholds:
            # momentum_yes: last snapshot shows price >= threshold above ref
            yes_trades = [o for o in outcomes if o["last_pvr"] is not None and o["last_pvr"] >= threshold]
            yes_wins = sum(1 for o in yes_trades if o["went_up"])

            # momentum_no: last snapshot shows price <= -threshold below ref
            no_trades = [o for o in outcomes if o["last_pvr"] is not None and o["last_pvr"] <= -threshold]
            no_wins = sum(1 for o in no_trades if not o["went_up"])

            total_trades = len(yes_trades) + len(no_trades)
            total_wins = yes_wins + no_wins

            if total_trades == 0:
                continue

            win_rate = total_wins / total_trades
            ci_low, ci_high = wilson_ci(total_wins, total_trades)

            # EV calculation (assume avg entry ~0.55 for momentum trades)
            ev = net_ev_per_trade(win_rate, avg_entry_price=0.55)

            results.append({
                "threshold": threshold,
                "total_trades": total_trades,
                "yes_trades": len(yes_trades),
                "no_trades": len(no_trades),
                "yes_wins": yes_wins,
                "no_wins": no_wins,
                "win_rate": win_rate,
                "ci_low": ci_low,
                "ci_high": ci_high,
                "net_ev": ev,
                "significant": ci_low > 0.50  # Statistically significant edge
            })

        return results

    def analyze_time_window(self, asset: str, threshold: float = 0.002) -> List[Dict]:
        """
        Analyze win rate by time remaining when entering.

        Uses snapshots at different minutes_left to simulate entering at various times.
        """
        c = self.conn.cursor()

        # Get snapshots for settled markets with pvr above threshold
        c.execute("""
            SELECT s.minutes_left, s.price_vs_ref, m.went_up
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.asset = ? AND m.settled = 1
              AND s.price_vs_ref IS NOT NULL
            ORDER BY s.minutes_left
        """, (asset,))

        # Bin by minutes_left
        bins = {}  # (min_left_bucket) -> {trades, wins}
        for row in c.fetchall():
            min_left = row[0]
            pvr = row[1]
            went_up = row[2]

            if min_left is None or min_left < 0:
                continue

            bucket = int(min_left)  # Round to nearest minute
            if bucket not in bins:
                bins[bucket] = {"yes_trades": 0, "yes_wins": 0, "no_trades": 0, "no_wins": 0}

            if pvr >= threshold:
                bins[bucket]["yes_trades"] += 1
                if went_up:
                    bins[bucket]["yes_wins"] += 1
            elif pvr <= -threshold:
                bins[bucket]["no_trades"] += 1
                if not went_up:
                    bins[bucket]["no_wins"] += 1

        results = []
        for bucket in sorted(bins.keys()):
            b = bins[bucket]
            total = b["yes_trades"] + b["no_trades"]
            wins = b["yes_wins"] + b["no_wins"]
            if total > 0:
                results.append({
                    "minutes_left": bucket,
                    "total_trades": total,
                    "wins": wins,
                    "win_rate": wins / total
                })

        return results

    def analyze_volatility_profile(self, asset: str) -> Dict:
        """Analyze volatility characteristics from snapshot data"""
        c = self.conn.cursor()

        # Get price_vs_ref for all snapshots of settled markets
        c.execute("""
            SELECT s.price_vs_ref, s.exchange_spread, s.spread as market_spread,
                   s.volume, s.minutes_left
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.asset = ? AND m.settled = 1 AND s.price_vs_ref IS NOT NULL
        """, (asset,))

        pvrs = []
        exchange_spreads = []
        market_spreads = []
        volumes = []

        for row in c.fetchall():
            pvrs.append(row[0])
            if row[1] is not None:
                exchange_spreads.append(row[1])
            if row[2] is not None:
                market_spreads.append(row[2])
            if row[3] is not None:
                volumes.append(row[3])

        if not pvrs:
            return {"asset": asset, "samples": 0}

        abs_pvrs = [abs(p) for p in pvrs]
        return {
            "asset": asset,
            "samples": len(pvrs),
            "mean_abs_pvr": sum(abs_pvrs) / len(abs_pvrs),
            "max_abs_pvr": max(abs_pvrs),
            "std_pvr": (sum((p - sum(pvrs)/len(pvrs))**2 for p in pvrs) / len(pvrs)) ** 0.5,
            "pct_above_020": sum(1 for p in pvrs if p >= 0.002) / len(pvrs),
            "pct_below_neg020": sum(1 for p in pvrs if p <= -0.002) / len(pvrs),
            "avg_exchange_spread": sum(exchange_spreads) / len(exchange_spreads) if exchange_spreads else None,
            "avg_market_spread": sum(market_spreads) / len(market_spreads) if market_spreads else None,
            "avg_volume": sum(volumes) / len(volumes) if volumes else None,
        }

    def print_full_report(self):
        """Print comprehensive analysis report"""
        print("=" * 70)
        print("MULTI-ASSET 15-MINUTE ANALYSIS REPORT")
        print("=" * 70)

        summary = self.get_summary()

        # Overview
        print("\n--- DATABASE SUMMARY ---")
        print(f"Total snapshots: {summary['total_snapshots']:,}")
        print()
        print(f"{'Asset':<6} {'Total':>6} {'Settled':>8} {'Up':>5} {'Down':>5} {'Up%':>6}")
        print("-" * 40)
        for asset in ALL_CONFIGS:
            s = summary[asset]
            up_pct = f"{s['went_up']/s['settled']*100:.1f}%" if s['settled'] > 0 else "N/A"
            print(f"{asset:<6} {s['total']:>6} {s['settled']:>8} {s['went_up']:>5} {s['went_down']:>5} {up_pct:>6}")

        # Per-asset analysis
        for asset in ALL_CONFIGS:
            s = summary[asset]
            if s["settled"] < 5:
                print(f"\n--- {asset}: Insufficient data ({s['settled']} settled, need 5+) ---")
                continue

            print(f"\n{'='*70}")
            print(f"  {asset} ANALYSIS ({s['settled']} settled markets)")
            print(f"{'='*70}")

            # Volatility profile
            vol = self.analyze_volatility_profile(asset)
            if vol["samples"] > 0:
                print(f"\n  Volatility Profile:")
                print(f"    Mean |price_vs_ref|: {vol['mean_abs_pvr']*100:.3f}%")
                print(f"    Max  |price_vs_ref|: {vol['max_abs_pvr']*100:.3f}%")
                print(f"    Std dev pvr:         {vol['std_pvr']*100:.3f}%")
                print(f"    % snapshots >0.20%:  {vol['pct_above_020']*100:.1f}%")
                print(f"    % snapshots <-0.20%: {vol['pct_below_neg020']*100:.1f}%")
                if vol['avg_exchange_spread']:
                    print(f"    Avg exchange spread:  {vol['avg_exchange_spread']*100:.4f}%")
                if vol['avg_market_spread']:
                    print(f"    Avg market spread:    ${vol['avg_market_spread']:.2f}")
                if vol['avg_volume']:
                    print(f"    Avg volume:           {vol['avg_volume']:.0f}")

            # Threshold sweep
            threshold_results = self.analyze_momentum_threshold(asset)
            if threshold_results:
                print(f"\n  Momentum Threshold Sweep:")
                print(f"    {'Thresh':>7} {'Trades':>7} {'WR':>7} {'95% CI':>14} {'Net EV':>8} {'Sig':>4}")
                print("    " + "-" * 52)

                best = None
                for r in threshold_results:
                    sig = "*" if r["significant"] else ""
                    print(
                        f"    {r['threshold']*100:>6.2f}% "
                        f"{r['total_trades']:>7} "
                        f"{r['win_rate']*100:>6.1f}% "
                        f"[{r['ci_low']*100:>5.1f}%-{r['ci_high']*100:>5.1f}%] "
                        f"{r['net_ev']:>+7.3f} "
                        f"{sig:>4}"
                    )

                    # Best threshold = highest net EV with >= 10 trades
                    if r["total_trades"] >= 10:
                        if best is None or r["net_ev"] > best["net_ev"]:
                            best = r

                if best:
                    print(f"\n  RECOMMENDED THRESHOLD: {best['threshold']*100:.2f}%")
                    print(f"    Win rate: {best['win_rate']*100:.1f}% ({best['total_trades']} trades)")
                    print(f"    Net EV: {best['net_ev']:+.3f} per dollar wagered")
                    if best["significant"]:
                        print(f"    95% CI: [{best['ci_low']*100:.1f}%, {best['ci_high']*100:.1f}%] — SIGNIFICANT")
                    else:
                        print(f"    95% CI: [{best['ci_low']*100:.1f}%, {best['ci_high']*100:.1f}%] — not yet significant")
                        trades_needed = max(0, 50 - best["total_trades"])
                        print(f"    Need ~{trades_needed} more trades for significance")

            # Time window analysis
            if s["settled"] >= 10:
                best_thresh = threshold_results[0]["threshold"] if threshold_results else 0.002
                time_results = self.analyze_time_window(asset, threshold=best_thresh)
                if time_results:
                    print(f"\n  Win Rate by Time Remaining (threshold={best_thresh*100:.2f}%):")
                    print(f"    {'Min Left':>8} {'Trades':>7} {'WR':>7}")
                    print("    " + "-" * 25)
                    for r in time_results:
                        if r["total_trades"] >= 3:
                            print(f"    {r['minutes_left']:>7}m {r['total_trades']:>7} {r['win_rate']*100:>6.1f}%")

        # Cross-asset comparison
        print(f"\n{'='*70}")
        print("  CROSS-ASSET COMPARISON")
        print(f"{'='*70}")

        vols = {}
        for asset in ALL_CONFIGS:
            vols[asset] = self.analyze_volatility_profile(asset)

        if all(v["samples"] > 0 for v in vols.values()):
            print(f"\n  {'':>6} {'Mean|PVR|':>10} {'Max|PVR|':>10} {'Std PVR':>10} {'Spread':>10} {'Volume':>10}")
            print("  " + "-" * 58)
            for asset, v in vols.items():
                spread_str = f"${v['avg_market_spread']:.2f}" if v.get('avg_market_spread') else "N/A"
                vol_str = f"{v['avg_volume']:.0f}" if v.get('avg_volume') else "N/A"
                print(
                    f"  {asset:>6} "
                    f"{v['mean_abs_pvr']*100:>9.3f}% "
                    f"{v['max_abs_pvr']*100:>9.3f}% "
                    f"{v['std_pvr']*100:>9.3f}% "
                    f"{spread_str:>10} "
                    f"{vol_str:>10}"
                )

        print(f"\n{'='*70}")
        print("  Note: Run for 2-3 days (~200 markets/asset) for reliable thresholds")
        print(f"{'='*70}")


def main():
    parser = argparse.ArgumentParser(
        description="Analyze multi-asset 15-minute market data"
    )
    parser.add_argument(
        "--db", type=str, default="data/multi_asset_15m.db",
        help="Database path"
    )
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        print("Run collect_multi_asset_15m.py first to gather data")
        return

    analyzer = MultiAssetAnalyzer(db_path=args.db)
    analyzer.print_full_report()
    analyzer.close()


if __name__ == "__main__":
    main()
