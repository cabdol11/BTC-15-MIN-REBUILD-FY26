#!/usr/bin/env python3
"""
Market Maker Pricing Gap Analysis

The core problem: by the time we detect 0.20% momentum, the Kalshi market
has already priced it in ($0.95+ ask). We need to understand:

1. PRICING GAP: At the moment spot crosses 0.20%, what is the ask price?
   Is there a window where spot has moved but Kalshi hasn't caught up?

2. PRICE TRAJECTORY: How fast does the ask price increase as momentum builds?
   At 0.10% momentum, what's the typical ask? At 0.15%? 0.20%?

3. SWEET SPOT: What momentum level gives us entry < $0.90 AND > 80% win rate?

4. LIMIT ORDER STRATEGY: If we place a resting limit at $0.85, at what
   momentum levels does it get filled? What's the win rate?

5. PRE-POSITIONING: Can we place orders BEFORE the signal triggers and
   get filled during the transition?

Usage:
    python scripts/analyze_pricing_gap.py
"""
import argparse
import math
import sqlite3
import os
import sys
from collections import defaultdict
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

SETTLEMENT_FEE_RATE = 0.007


def wilson_ci(wins: int, total: int, z: float = 1.96) -> Tuple[float, float]:
    if total == 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denom
    return max(0, center - spread), min(1, center + spread)


def calc_pnl(won: bool, entry_price: float) -> float:
    if won:
        return 1.0 * (1 - SETTLEMENT_FEE_RATE) - entry_price
    else:
        return -entry_price


def get_market_trajectories(conn, asset: str) -> Dict[int, List[Dict]]:
    c = conn.cursor()
    c.execute("""
        SELECT m.id, m.ticker, m.reference_price, m.went_up,
               s.minutes_left, s.price_vs_ref,
               s.yes_bid, s.yes_ask, s.no_bid, s.no_ask,
               s.implied_prob, s.volume, s.median_price
        FROM snapshots s
        JOIN markets m ON s.market_id = m.id
        WHERE m.asset = ? AND m.settled = 1
          AND s.price_vs_ref IS NOT NULL
          AND s.minutes_left IS NOT NULL
        ORDER BY m.id, s.minutes_left DESC
    """, (asset,))

    markets = defaultdict(list)
    for row in c.fetchall():
        markets[row[0]].append({
            "market_id": row[0], "ticker": row[1],
            "reference_price": row[2], "went_up": row[3],
            "minutes_left": row[4], "price_vs_ref": row[5],
            "yes_bid": row[6], "yes_ask": row[7],
            "no_bid": row[8], "no_ask": row[9],
            "implied_prob": row[10], "volume": row[11],
            "median_price": row[12],
        })
    return markets


def analyze_ask_vs_momentum(conn) -> Dict:
    """
    At each momentum level, what is the typical ask price?
    This reveals the market maker's pricing curve.
    """
    results = {}

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        # Collect (abs_momentum, ask_price) pairs
        momentum_bins = defaultdict(list)  # momentum_bucket -> [ask_prices]

        for mid, snapshots in markets.items():
            for s in snapshots:
                pvr = s["price_vs_ref"]
                abs_pvr = abs(pvr)

                if pvr > 0 and s["yes_ask"] and s["yes_ask"] > 0.10:
                    ask = s["yes_ask"]
                elif pvr < 0 and s["no_ask"] and s["no_ask"] > 0.10:
                    ask = s["no_ask"]
                else:
                    continue

                # Bucket by momentum level (0.02% increments)
                bucket = round(abs_pvr * 10000 / 2) * 2 / 10000  # Round to nearest 0.02%
                momentum_bins[bucket].append(ask)

        asset_results = {}
        for bucket in sorted(momentum_bins.keys()):
            prices = momentum_bins[bucket]
            if len(prices) < 5:
                continue
            prices.sort()
            asset_results[bucket] = {
                "count": len(prices),
                "avg": sum(prices) / len(prices),
                "p25": prices[len(prices) // 4],
                "median": prices[len(prices) // 2],
                "p75": prices[3 * len(prices) // 4],
                "pct_under_85": sum(1 for p in prices if p <= 0.85) / len(prices),
                "pct_under_90": sum(1 for p in prices if p <= 0.90) / len(prices),
            }

        results[asset] = asset_results

    return results


def analyze_at_threshold_crossing(conn) -> Dict:
    """
    At the EXACT moment spot crosses 0.20%, what is the ask price?
    This tells us if there's a gap we can exploit.
    """
    results = {}

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        crossing_prices = []

        for mid, snapshots in markets.items():
            if len(snapshots) < 3:
                continue

            went_up = snapshots[0]["went_up"]

            # Find first snapshot at or above 0.20% (snapshots ordered by minutes_left DESC = earliest first)
            prev_snap = None
            for s in snapshots:
                abs_pvr = abs(s["price_vs_ref"])
                if abs_pvr >= 0.0020:
                    pvr = s["price_vs_ref"]
                    if pvr > 0:
                        ask = s["yes_ask"]
                        won = bool(went_up)
                    else:
                        ask = s["no_ask"]
                        won = not bool(went_up)

                    if ask and ask > 0.10:
                        crossing_prices.append({
                            "market_id": mid,
                            "minutes_left": s["minutes_left"],
                            "momentum": abs_pvr,
                            "ask_at_crossing": ask,
                            "implied_prob": s["implied_prob"],
                            "won": won,
                            "pnl": calc_pnl(won, ask),
                            "prev_ask": prev_snap["yes_ask"] if prev_snap and pvr > 0 else
                                       (prev_snap["no_ask"] if prev_snap else None),
                            "prev_pvr": abs(prev_snap["price_vs_ref"]) if prev_snap else None,
                        })
                    break
                prev_snap = s

        if not crossing_prices:
            continue

        asks = [c["ask_at_crossing"] for c in crossing_prices]
        asks.sort()
        wins = sum(1 for c in crossing_prices if c["won"])
        total = len(crossing_prices)

        results[asset] = {
            "total": total,
            "win_rate": wins / total,
            "avg_ask": sum(asks) / len(asks),
            "median_ask": asks[len(asks) // 2],
            "p25_ask": asks[len(asks) // 4],
            "p75_ask": asks[3 * len(asks) // 4],
            "pct_under_85": sum(1 for a in asks if a <= 0.85) / len(asks),
            "pct_under_90": sum(1 for a in asks if a <= 0.90) / len(asks),
            "pct_under_95": sum(1 for a in asks if a <= 0.95) / len(asks),
            "entries": crossing_prices,
        }

    return results


def analyze_limit_order_strategy(conn) -> Dict:
    """
    Simulate resting limit orders at various price levels.

    If we place a limit buy at $X, it fills whenever the ask drops to $X.
    What's the win rate and P&L for limit orders at different prices?

    Also tests: place limit order when momentum > 0.10%, at $X.
    Does it fill before the market prices it in?
    """
    results = {}

    limit_prices = [0.75, 0.80, 0.82, 0.85, 0.87, 0.90]

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        asset_results = {}

        for limit_price in limit_prices:
            fills = []

            for mid, snapshots in markets.items():
                if len(snapshots) < 3:
                    continue

                went_up = snapshots[0]["went_up"]
                filled = False

                for s in snapshots:
                    pvr = s["price_vs_ref"]
                    abs_pvr = abs(pvr)

                    # Only consider entering if we have SOME directional signal
                    if abs_pvr < 0.0005:  # At least 0.05% momentum
                        continue

                    # Check if our limit order would fill
                    if pvr > 0 and s["yes_ask"] and s["yes_ask"] <= limit_price and s["yes_ask"] > 0.10:
                        won = bool(went_up)
                        pnl = calc_pnl(won, limit_price)
                        fills.append({
                            "market_id": mid,
                            "minutes_left": s["minutes_left"],
                            "momentum": abs_pvr,
                            "fill_price": limit_price,
                            "actual_ask": s["yes_ask"],
                            "won": won,
                            "pnl": pnl,
                            "direction": "yes",
                        })
                        filled = True
                        break
                    elif pvr < 0 and s["no_ask"] and s["no_ask"] <= limit_price and s["no_ask"] > 0.10:
                        won = not bool(went_up)
                        pnl = calc_pnl(won, limit_price)
                        fills.append({
                            "market_id": mid,
                            "minutes_left": s["minutes_left"],
                            "momentum": abs_pvr,
                            "fill_price": limit_price,
                            "actual_ask": s["no_ask"],
                            "won": won,
                            "pnl": pnl,
                            "direction": "no",
                        })
                        filled = True
                        break

            if len(fills) < 5:
                continue

            wins = sum(1 for f in fills if f["won"])
            total = len(fills)
            total_pnl = sum(f["pnl"] for f in fills)
            avg_momentum = sum(f["momentum"] for f in fills) / total
            avg_minutes = sum(f["minutes_left"] for f in fills) / total
            ci_low, ci_high = wilson_ci(wins, total)

            asset_results[limit_price] = {
                "fills": total,
                "wins": wins,
                "win_rate": wins / total,
                "ci_low": ci_low,
                "total_pnl": total_pnl,
                "avg_pnl": total_pnl / total,
                "avg_momentum_at_fill": avg_momentum,
                "avg_minutes_left": avg_minutes,
            }

        results[asset] = asset_results

    return results


def analyze_conditional_limit(conn) -> Dict:
    """
    More realistic: place limit order at $X ONLY when momentum crosses
    an early threshold. This combines the signal with price discipline.

    Strategy: When |pvr| crosses early_thresh, place limit at limit_price.
    It fills if ask <= limit_price at any subsequent snapshot in that market.
    """
    results = {}

    early_thresholds = [0.0008, 0.0010, 0.0012, 0.0015]
    limit_prices = [0.80, 0.82, 0.85, 0.87, 0.90]

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        combos = []

        for early_thresh in early_thresholds:
            for limit_price in limit_prices:
                fills = []

                for mid, snapshots in markets.items():
                    if len(snapshots) < 3:
                        continue

                    went_up = snapshots[0]["went_up"]
                    signal_triggered = False
                    signal_direction = None

                    for s in snapshots:
                        pvr = s["price_vs_ref"]
                        abs_pvr = abs(pvr)

                        # Phase 1: Wait for early signal
                        if not signal_triggered:
                            if abs_pvr >= early_thresh:
                                signal_triggered = True
                                signal_direction = "up" if pvr > 0 else "down"
                            continue

                        # Phase 2: Check if limit order fills
                        if signal_direction == "up" and s["yes_ask"] and s["yes_ask"] <= limit_price and s["yes_ask"] > 0.10:
                            won = bool(went_up)
                            fills.append({
                                "market_id": mid,
                                "minutes_left": s["minutes_left"],
                                "momentum": abs_pvr,
                                "won": won,
                                "pnl": calc_pnl(won, limit_price),
                            })
                            break
                        elif signal_direction == "down" and s["no_ask"] and s["no_ask"] <= limit_price and s["no_ask"] > 0.10:
                            won = not bool(went_up)
                            fills.append({
                                "market_id": mid,
                                "minutes_left": s["minutes_left"],
                                "momentum": abs_pvr,
                                "won": won,
                                "pnl": calc_pnl(won, limit_price),
                            })
                            break

                if len(fills) < 5:
                    continue

                wins = sum(1 for f in fills if f["won"])
                total = len(fills)
                total_pnl = sum(f["pnl"] for f in fills)
                ci_low, _ = wilson_ci(wins, total)

                combos.append({
                    "early_thresh": early_thresh,
                    "limit_price": limit_price,
                    "fills": total,
                    "wins": wins,
                    "win_rate": wins / total,
                    "ci_low": ci_low,
                    "avg_pnl": total_pnl / total,
                    "total_pnl": total_pnl,
                    "avg_momentum": sum(f["momentum"] for f in fills) / total,
                    "avg_minutes": sum(f["minutes_left"] for f in fills) / total,
                })

        results[asset] = combos

    return results


def print_report(conn):
    print("=" * 78)
    print("  MARKET MAKER PRICING GAP ANALYSIS")
    print("  'How do we consistently get entries at $0.90 or less?'")
    print("=" * 78)

    # === SECTION 1: Ask price vs momentum curve ===
    print(f"\n{'=' * 78}")
    print("  1. MARKET MAKER PRICING CURVE")
    print("  'At each momentum level, what does the market charge?'")
    print(f"{'=' * 78}")

    ask_data = analyze_ask_vs_momentum(conn)
    for asset, bins in ask_data.items():
        print(f"\n  {asset}:")
        print(f"  {'Momentum':>9} {'Count':>6} {'AvgAsk':>7} {'Median':>7} {'P25':>6} {'P75':>6} {'<$0.85':>7} {'<$0.90':>7}")
        print(f"  {'-' * 62}")
        for bucket in sorted(bins.keys()):
            if bucket > 0.006:
                break
            d = bins[bucket]
            print(
                f"  {bucket*100:>8.2f}% "
                f"{d['count']:>6} "
                f"${d['avg']:.2f} "
                f"${d['median']:.2f} "
                f"${d['p25']:.2f} "
                f"${d['p75']:.2f} "
                f"{d['pct_under_85']*100:>5.0f}% "
                f"{d['pct_under_90']*100:>5.0f}%"
            )

    # === SECTION 2: Ask at threshold crossing ===
    print(f"\n{'=' * 78}")
    print("  2. ASK PRICE AT THE MOMENT SPOT CROSSES 0.20%")
    print("  'Is there a gap between spot moving and market repricing?'")
    print(f"{'=' * 78}")

    crossing_data = analyze_at_threshold_crossing(conn)
    for asset, data in crossing_data.items():
        print(f"\n  {asset} ({data['total']} threshold crossings):")
        print(f"    Avg ask at crossing:    ${data['avg_ask']:.2f}")
        print(f"    Median ask at crossing: ${data['median_ask']:.2f}")
        print(f"    P25 / P75:             ${data['p25_ask']:.2f} / ${data['p75_ask']:.2f}")
        print(f"    Win rate:              {data['win_rate']*100:.0f}%")
        print(f"    Pct under $0.85:       {data['pct_under_85']*100:.0f}%")
        print(f"    Pct under $0.90:       {data['pct_under_90']*100:.0f}%")

        # Distribution by time
        early = [e for e in data["entries"] if e["minutes_left"] >= 7]
        mid = [e for e in data["entries"] if 3 <= e["minutes_left"] < 7]
        late = [e for e in data["entries"] if e["minutes_left"] < 3]

        print(f"\n    By timing of crossing:")
        for label, group in [("7+ min left", early), ("3-7 min left", mid), ("<3 min left", late)]:
            if not group:
                continue
            g_asks = [e["ask_at_crossing"] for e in group]
            g_wins = sum(1 for e in group if e["won"])
            print(f"      {label:>12}: {len(group)} crossings, "
                  f"avg ask ${sum(g_asks)/len(g_asks):.2f}, "
                  f"WR {g_wins/len(group)*100:.0f}%, "
                  f"<$0.90: {sum(1 for a in g_asks if a <= 0.90)/len(g_asks)*100:.0f}%")

    # === SECTION 3: Limit order simulation ===
    print(f"\n{'=' * 78}")
    print("  3. LIMIT ORDER STRATEGY")
    print("  'Place resting limit at $X. When does it fill? What WR?'")
    print(f"{'=' * 78}")

    limit_data = analyze_limit_order_strategy(conn)
    for asset, prices in limit_data.items():
        print(f"\n  {asset}:")
        print(f"  {'Limit':>7} {'Fills':>6} {'WinR':>6} {'AvgPnL':>8} {'TotPnL':>8} {'AvgMom':>7} {'AvgMin':>7} {'CI_low':>7}")
        print(f"  {'-' * 62}")
        for lp in sorted(prices.keys()):
            d = prices[lp]
            marker = " ***" if d["win_rate"] > 0.80 and d["avg_pnl"] > 0 else ""
            print(
                f"  ${lp:.2f} "
                f"{d['fills']:>6} "
                f"{d['win_rate']*100:>5.0f}% "
                f"${d['avg_pnl']:>+6.3f} "
                f"${d['total_pnl']:>+7.2f} "
                f"{d['avg_momentum_at_fill']*100:>5.2f}% "
                f"{d['avg_minutes_left']:>5.1f}m "
                f"{d['ci_low']*100:>5.0f}%"
                f"{marker}"
            )

    # === SECTION 4: Conditional limit orders ===
    print(f"\n{'=' * 78}")
    print("  4. CONDITIONAL LIMIT ORDERS")
    print("  'When momentum > X%, place limit at $Y. Best combo?'")
    print(f"{'=' * 78}")

    cond_data = analyze_conditional_limit(conn)
    for asset, combos in cond_data.items():
        if not combos:
            continue

        print(f"\n  {asset}:")
        print(f"  {'Signal':>7} {'Limit':>7} {'Fills':>6} {'WinR':>6} {'AvgPnL':>8} {'TotPnL':>8} {'CI_low':>7}")
        print(f"  {'-' * 56}")

        # Sort by total P&L, show best combos
        sorted_combos = sorted(combos, key=lambda x: x["avg_pnl"], reverse=True)
        shown = 0
        for c in sorted_combos:
            if c["fills"] >= 10:
                marker = " ***" if c["win_rate"] > 0.80 and c["ci_low"] > 0.50 and c["avg_pnl"] > 0 else ""
                print(
                    f"  {c['early_thresh']*100:>6.2f}% "
                    f"${c['limit_price']:.2f} "
                    f"{c['fills']:>6} "
                    f"{c['win_rate']*100:>5.0f}% "
                    f"${c['avg_pnl']:>+6.3f} "
                    f"${c['total_pnl']:>+7.2f} "
                    f"{c['ci_low']*100:>5.0f}%"
                    f"{marker}"
                )
                shown += 1
                if shown >= 15:
                    break

    # === VERDICT ===
    print(f"\n{'=' * 78}")
    print("  RECOMMENDED APPROACH")
    print(f"{'=' * 78}")
    print()
    print("  The goal: get entries at $0.90 or less consistently.")
    print("  Compare approaches by: fill rate, win rate, avg P&L, simplicity.")
    print()
    print("  Key questions answered by this data:")
    print("  - Is the market maker's pricing instantaneous or delayed?")
    print("  - What price discipline (limit order level) maximizes P&L?")
    print("  - What early signal + limit price combo is optimal?")
    print(f"\n{'=' * 78}")


def main():
    parser = argparse.ArgumentParser(description="Market maker pricing gap analysis")
    parser.add_argument("--db", type=str, default="data/multi_asset_15m.db")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        return

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    print_report(conn)
    conn.close()


if __name__ == "__main__":
    main()
