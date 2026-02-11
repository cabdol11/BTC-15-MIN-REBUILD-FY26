#!/usr/bin/env python3
"""
Cross-Asset Early Trigger Backtest

Tests the hypothesis: "If Asset A crosses 0.20% first, enter Asset B early
(before B crosses 0.20% itself) to get cheaper entry prices."

The early signal analysis showed:
- SOL leads BTC 39% of the time (avg 2.8 min lead)
- ETH leads BTC 32% of the time (avg 3.2 min lead)
- When one leads, it predicts the other's direction 80-91%

This backtest simulates actual trades:
1. For each 15-minute window, reconstruct the timeline across all 3 assets
2. When Asset A crosses 0.20%, check if Asset B has momentum > early_threshold
3. If yes, enter Asset B at its CURRENT yes_ask/no_ask (before B crosses 0.20%)
4. Compare P&L vs waiting for B's own 0.20% crossing

Usage:
    python scripts/backtest_cross_asset_trigger.py
"""
import argparse
import math
import sqlite3
import os
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

SETTLEMENT_FEE_RATE = 0.007
MOMENTUM_THRESHOLD = 0.0020  # Standard threshold
MAX_ENTRY_PRICE = 0.95


def wilson_ci(wins: int, total: int, z: float = 1.96) -> Tuple[float, float]:
    if total == 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denom
    return max(0, center - spread), min(1, center + spread)


def calc_pnl(won: bool, entry_price: float, contracts: int = 1) -> float:
    if won:
        gross = contracts * 1.0
        fee = gross * SETTLEMENT_FEE_RATE
        return gross - fee - (contracts * entry_price)
    else:
        return -(contracts * entry_price)


def load_concurrent_windows(conn) -> Dict[str, Dict[str, List[Dict]]]:
    """
    Load all snapshots grouped by concurrent 15-minute window.

    Returns: {event_time: {asset: [snapshots sorted by minutes_left DESC]}}
    """
    c = conn.cursor()

    windows = defaultdict(lambda: defaultdict(list))

    for asset in ["BTC", "ETH", "SOL"]:
        c.execute("""
            SELECT m.id, m.ticker, m.event_ticker, m.reference_price, m.went_up,
                   s.minutes_left, s.price_vs_ref, s.median_price,
                   s.yes_bid, s.yes_ask, s.no_bid, s.no_ask,
                   s.implied_prob, s.volume, s.timestamp
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.asset = ? AND m.settled = 1
              AND s.price_vs_ref IS NOT NULL
              AND s.minutes_left IS NOT NULL
            ORDER BY m.id, s.minutes_left DESC
        """, (asset,))

        current_market_id = None
        current_snapshots = []

        for row in c.fetchall():
            market_id = row[0]

            snap = {
                "market_id": market_id,
                "ticker": row[1],
                "event_ticker": row[2],
                "reference_price": row[3],
                "went_up": row[4],
                "minutes_left": row[5],
                "price_vs_ref": row[6],
                "median_price": row[7],
                "yes_bid": row[8],
                "yes_ask": row[9],
                "no_bid": row[10],
                "no_ask": row[11],
                "implied_prob": row[12],
                "volume": row[13],
                "timestamp": row[14],
                "asset": asset,
            }

            if market_id != current_market_id:
                if current_snapshots:
                    # Key by the time portion of the event_ticker
                    et = current_snapshots[0]["event_ticker"]
                    # Event tickers: KXBTC15M-26FEB080000, KXETH15M-26FEB080000
                    # Extract time: 26FEB080000
                    time_key = et.split("-")[1] if "-" in et else et
                    windows[time_key][asset] = current_snapshots

                current_market_id = market_id
                current_snapshots = [snap]
            else:
                current_snapshots.append(snap)

        # Don't forget the last market
        if current_snapshots:
            et = current_snapshots[0]["event_ticker"]
            time_key = et.split("-")[1] if "-" in et else et
            windows[time_key][asset] = current_snapshots

    return dict(windows)


def find_threshold_crossing(snapshots: List[Dict], threshold: float) -> Optional[Dict]:
    """Find the first snapshot where |price_vs_ref| >= threshold."""
    for s in snapshots:
        if abs(s["price_vs_ref"]) >= threshold:
            return s
    return None


def find_snapshot_at_time(snapshots: List[Dict], target_minutes: float, tolerance: float = 1.0) -> Optional[Dict]:
    """Find the snapshot closest to target_minutes remaining."""
    best = None
    best_diff = float("inf")
    for s in snapshots:
        diff = abs(s["minutes_left"] - target_minutes)
        if diff < best_diff and diff <= tolerance:
            best_diff = diff
            best = s
    return best


def backtest_cross_asset_trigger(conn, early_threshold: float = 0.0008) -> Dict:
    """
    Core backtest: when Asset A crosses 0.20%, enter Asset B if B > early_threshold.

    For each concurrent window:
    1. Find which asset crosses 0.20% first
    2. At that moment, check other assets' momentum
    3. If other asset > early_threshold, simulate entry at current ask price
    4. Compare vs baseline (waiting for each asset's own 0.20% crossing)
    """
    windows = load_concurrent_windows(conn)

    # Results containers
    cross_trigger_trades = []  # Early entries triggered by another asset
    baseline_trades = []       # Standard 0.20% threshold entries
    missed_by_baseline = []    # Windows where cross-trigger entered but baseline didn't

    for time_key, assets in windows.items():
        if len(assets) < 2:
            continue

        # Find first threshold crossing across all assets
        crossings = {}
        for asset, snaps in assets.items():
            cross = find_threshold_crossing(snaps, MOMENTUM_THRESHOLD)
            if cross:
                crossings[asset] = cross

        if not crossings:
            continue

        # Sort by minutes_left DESC (earliest crossing = most minutes remaining)
        sorted_crossings = sorted(crossings.items(), key=lambda x: x[1]["minutes_left"], reverse=True)
        leader_asset, leader_snap = sorted_crossings[0]
        leader_time = leader_snap["minutes_left"]
        leader_direction = "up" if leader_snap["price_vs_ref"] > 0 else "down"

        # For each OTHER asset, try cross-asset entry
        for target_asset, target_snaps in assets.items():
            if target_asset == leader_asset:
                continue

            went_up = target_snaps[0]["went_up"]

            # Find target asset's snapshot at the time the leader crossed
            target_at_leader_time = find_snapshot_at_time(target_snaps, leader_time)
            if not target_at_leader_time:
                continue

            target_pvr = target_at_leader_time["price_vs_ref"]
            target_abs_pvr = abs(target_pvr)

            # CROSS-ASSET TRIGGER: enter target if it shows ANY momentum in same direction
            if target_abs_pvr >= early_threshold:
                target_direction = "up" if target_pvr > 0 else "down"

                # Only enter if target is moving same direction as leader
                if target_direction == leader_direction:
                    if target_direction == "up":
                        entry_price = target_at_leader_time["yes_ask"]
                        won = bool(went_up)
                    else:
                        entry_price = target_at_leader_time["no_ask"]
                        won = not bool(went_up)

                    if entry_price and entry_price > 0.10 and entry_price <= MAX_ENTRY_PRICE:
                        pnl = calc_pnl(won, entry_price)
                        cross_trigger_trades.append({
                            "time_key": time_key,
                            "leader": leader_asset,
                            "target": target_asset,
                            "leader_pvr": leader_snap["price_vs_ref"],
                            "target_pvr": target_pvr,
                            "direction": target_direction,
                            "entry_price": entry_price,
                            "minutes_left": target_at_leader_time["minutes_left"],
                            "won": won,
                            "pnl": pnl,
                            "implied_prob": target_at_leader_time["implied_prob"],
                        })

            # BASELINE: standard 0.20% threshold on target asset alone
            baseline_cross = find_threshold_crossing(target_snaps, MOMENTUM_THRESHOLD)
            if baseline_cross:
                if baseline_cross["price_vs_ref"] > 0:
                    b_entry = baseline_cross["yes_ask"]
                    b_won = bool(went_up)
                else:
                    b_entry = baseline_cross["no_ask"]
                    b_won = not bool(went_up)

                if b_entry and b_entry > 0.10 and b_entry <= MAX_ENTRY_PRICE:
                    b_pnl = calc_pnl(b_won, b_entry)
                    baseline_trades.append({
                        "time_key": time_key,
                        "target": target_asset,
                        "entry_price": b_entry,
                        "minutes_left": baseline_cross["minutes_left"],
                        "won": b_won,
                        "pnl": b_pnl,
                    })

    return {
        "cross_trigger": cross_trigger_trades,
        "baseline": baseline_trades,
    }


def print_backtest_report(conn):
    print("=" * 78)
    print("  CROSS-ASSET EARLY TRIGGER BACKTEST")
    print("  'Enter Asset B early when Asset A crosses 0.20% first'")
    print("=" * 78)

    # Test multiple early thresholds
    early_thresholds = [0.0005, 0.0008, 0.0010, 0.0012, 0.0015]

    all_results = {}
    for et in early_thresholds:
        all_results[et] = backtest_cross_asset_trigger(conn, early_threshold=et)

    # === SECTION 1: Overview comparison ===
    print(f"\n  STRATEGY COMPARISON BY EARLY THRESHOLD")
    print(f"  (Cross-trigger = enter B when A crosses 0.20% and B > early_thresh)")
    print()
    print(f"  {'EarlyTh':>8} {'Trades':>7} {'WinR':>6} {'AvgEntry':>9} {'AvgPnL':>8} {'TotPnL':>8} {'CI_low':>7}")
    print(f"  {'-' * 56}")

    for et in early_thresholds:
        trades = all_results[et]["cross_trigger"]
        if not trades:
            continue

        # Deduplicate: one entry per target asset per window
        seen = set()
        unique = []
        for t in trades:
            key = (t["time_key"], t["target"])
            if key not in seen:
                seen.add(key)
                unique.append(t)

        wins = sum(1 for t in unique if t["won"])
        total = len(unique)
        total_pnl = sum(t["pnl"] for t in unique)
        avg_entry = sum(t["entry_price"] for t in unique) / total
        avg_pnl = total_pnl / total
        ci_low, ci_high = wilson_ci(wins, total)

        marker = " ***" if ci_low > 0.50 and avg_pnl > 0 else ""
        print(
            f"  {et*100:>7.2f}% "
            f"{total:>7} "
            f"{wins/total*100:>5.0f}% "
            f"${avg_entry:>7.2f} "
            f"${avg_pnl:>+7.3f} "
            f"${total_pnl:>+7.2f} "
            f"{ci_low*100:>5.0f}%"
            f"{marker}"
        )

    # Baseline
    baseline = all_results[early_thresholds[0]]["baseline"]  # Same regardless of early_thresh
    if baseline:
        seen = set()
        unique_b = []
        for t in baseline:
            key = (t["time_key"], t["target"])
            if key not in seen:
                seen.add(key)
                unique_b.append(t)

        b_wins = sum(1 for t in unique_b if t["won"])
        b_total = len(unique_b)
        b_pnl = sum(t["pnl"] for t in unique_b)
        b_avg_entry = sum(t["entry_price"] for t in unique_b) / b_total
        b_avg_pnl = b_pnl / b_total
        b_ci_low, _ = wilson_ci(b_wins, b_total)

        print(f"  {'-' * 56}")
        print(
            f"  {'BASE':>8} "
            f"{b_total:>7} "
            f"{b_wins/b_total*100:>5.0f}% "
            f"${b_avg_entry:>7.2f} "
            f"${b_avg_pnl:>+7.3f} "
            f"${b_pnl:>+7.2f} "
            f"{b_ci_low*100:>5.0f}%"
        )

    # === SECTION 2: Per-asset breakdown ===
    # Use the middle threshold for detailed analysis
    mid_thresh = 0.0010
    result = all_results[mid_thresh]

    print(f"\n{'=' * 78}")
    print(f"  PER-ASSET DETAIL (early threshold = {mid_thresh*100:.2f}%)")
    print(f"{'=' * 78}")

    # Cross-trigger by target asset
    ct_trades = result["cross_trigger"]
    bl_trades = result["baseline"]

    for target in ["BTC", "ETH", "SOL"]:
        # Cross-trigger trades for this target
        ct = [t for t in ct_trades if t["target"] == target]
        # Deduplicate
        seen = set()
        ct_unique = []
        for t in ct:
            if t["time_key"] not in seen:
                seen.add(t["time_key"])
                ct_unique.append(t)

        # Baseline trades for this target
        bl = [t for t in bl_trades if t["target"] == target]
        seen = set()
        bl_unique = []
        for t in bl:
            if t["time_key"] not in seen:
                seen.add(t["time_key"])
                bl_unique.append(t)

        print(f"\n  {target} as target:")

        if ct_unique:
            ct_wins = sum(1 for t in ct_unique if t["won"])
            ct_total = len(ct_unique)
            ct_pnl = sum(t["pnl"] for t in ct_unique)
            ct_avg_entry = sum(t["entry_price"] for t in ct_unique) / ct_total
            ct_ci_low, ct_ci_high = wilson_ci(ct_wins, ct_total)

            print(f"    Cross-trigger: {ct_wins}/{ct_total} ({ct_wins/ct_total*100:.0f}% WR), "
                  f"avg entry ${ct_avg_entry:.2f}, P&L ${ct_pnl:+.2f}, "
                  f"CI [{ct_ci_low*100:.0f}%, {ct_ci_high*100:.0f}%]")

            # Which leader triggered most entries?
            leader_counts = defaultdict(int)
            for t in ct_unique:
                leader_counts[t["leader"]] += 1
            leaders_str = ", ".join(f"{k}={v}" for k, v in sorted(leader_counts.items(), key=lambda x: -x[1]))
            print(f"    Triggered by: {leaders_str}")
        else:
            print(f"    Cross-trigger: No trades")

        if bl_unique:
            bl_wins = sum(1 for t in bl_unique if t["won"])
            bl_total = len(bl_unique)
            bl_pnl_total = sum(t["pnl"] for t in bl_unique)
            bl_avg_entry = sum(t["entry_price"] for t in bl_unique) / bl_total
            print(f"    Baseline:      {bl_wins}/{bl_total} ({bl_wins/bl_total*100:.0f}% WR), "
                  f"avg entry ${bl_avg_entry:.2f}, P&L ${bl_pnl_total:+.2f}")

    # === SECTION 3: Entry price comparison ===
    print(f"\n{'=' * 78}")
    print(f"  ENTRY PRICE COMPARISON")
    print(f"  (The whole point: does cross-trigger get CHEAPER entries?)")
    print(f"{'=' * 78}")

    for et in early_thresholds:
        trades = all_results[et]["cross_trigger"]
        if not trades:
            continue

        seen = set()
        unique = []
        for t in trades:
            key = (t["time_key"], t["target"])
            if key not in seen:
                seen.add(key)
                unique.append(t)

        # Find trades that exist in BOTH cross-trigger and baseline for direct comparison
        baseline_map = {}
        for t in all_results[et]["baseline"]:
            key = (t["time_key"], t["target"])
            if key not in baseline_map:
                baseline_map[key] = t

        paired = []
        for t in unique:
            key = (t["time_key"], t["target"])
            if key in baseline_map:
                paired.append({
                    "ct_entry": t["entry_price"],
                    "bl_entry": baseline_map[key]["entry_price"],
                    "ct_minutes": t["minutes_left"],
                    "bl_minutes": baseline_map[key]["minutes_left"],
                    "savings": baseline_map[key]["entry_price"] - t["entry_price"],
                    "ct_won": t["won"],
                    "bl_won": baseline_map[key]["won"],
                })

        if paired:
            avg_savings = sum(p["savings"] for p in paired) / len(paired)
            avg_time_gain = sum(p["ct_minutes"] - p["bl_minutes"] for p in paired) / len(paired)
            cheaper_count = sum(1 for p in paired if p["savings"] > 0)
            print(f"\n  Early threshold {et*100:.2f}% ({len(paired)} paired trades):")
            print(f"    Avg entry savings: ${avg_savings:+.3f}/contract")
            print(f"    Cheaper entry: {cheaper_count}/{len(paired)} ({cheaper_count/len(paired)*100:.0f}%)")
            print(f"    Avg time gained: {avg_time_gain:+.1f} minutes earlier")
            print(f"    Cross-trigger avg entry: ${sum(p['ct_entry'] for p in paired)/len(paired):.2f}")
            print(f"    Baseline avg entry:      ${sum(p['bl_entry'] for p in paired)/len(paired):.2f}")

    # === SECTION 4: Unique trades (cross-trigger found, baseline missed) ===
    print(f"\n{'=' * 78}")
    print(f"  UNIQUE CROSS-TRIGGER TRADES")
    print(f"  (Entered via cross-asset signal where target never crossed 0.20% itself)")
    print(f"{'=' * 78}")

    for et in [0.0008, 0.0010, 0.0012]:
        trades = all_results[et]["cross_trigger"]
        baseline_keys = set()
        for t in all_results[et]["baseline"]:
            baseline_keys.add((t["time_key"], t["target"]))

        seen = set()
        unique_only = []
        for t in trades:
            key = (t["time_key"], t["target"])
            if key not in seen and key not in baseline_keys:
                seen.add(key)
                unique_only.append(t)

        if unique_only:
            u_wins = sum(1 for t in unique_only if t["won"])
            u_total = len(unique_only)
            u_pnl = sum(t["pnl"] for t in unique_only)
            u_avg_entry = sum(t["entry_price"] for t in unique_only) / u_total
            print(f"\n  Early threshold {et*100:.2f}%: {u_total} unique trades")
            print(f"    Win rate: {u_wins}/{u_total} ({u_wins/u_total*100:.0f}%)")
            print(f"    Avg entry: ${u_avg_entry:.2f}")
            print(f"    Total P&L: ${u_pnl:+.2f}")
            print(f"    These are EXTRA trades the baseline would have missed entirely.")

    # === SECTION 5: Combined strategy P&L ===
    print(f"\n{'=' * 78}")
    print(f"  COMBINED STRATEGY: Cross-Trigger + Baseline")
    print(f"  (Use cross-trigger when available, fall back to baseline)")
    print(f"{'=' * 78}")

    for et in early_thresholds:
        ct_trades = all_results[et]["cross_trigger"]
        bl_trades = all_results[et]["baseline"]

        # Build combined: prefer cross-trigger, fall back to baseline
        combined = {}
        for t in bl_trades:
            key = (t["time_key"], t["target"])
            if key not in combined:
                combined[key] = {"entry_price": t["entry_price"], "won": t["won"], "pnl": t["pnl"], "source": "baseline"}

        for t in ct_trades:
            key = (t["time_key"], t["target"])
            if key not in combined or t["entry_price"] < combined[key]["entry_price"]:
                combined[key] = {"entry_price": t["entry_price"], "won": t["won"], "pnl": t["pnl"], "source": "cross"}

        if not combined:
            continue

        c_list = list(combined.values())
        c_wins = sum(1 for t in c_list if t["won"])
        c_total = len(c_list)
        c_pnl = sum(t["pnl"] for t in c_list)
        c_avg_entry = sum(t["entry_price"] for t in c_list) / c_total
        c_from_cross = sum(1 for t in c_list if t["source"] == "cross")
        ci_low, _ = wilson_ci(c_wins, c_total)

        # Baseline-only totals for comparison
        bl_only = {}
        for t in bl_trades:
            key = (t["time_key"], t["target"])
            if key not in bl_only:
                bl_only[key] = t
        bl_list = list(bl_only.values())
        bl_wins = sum(1 for t in bl_list if t["won"])
        bl_total = len(bl_list)
        bl_pnl = sum(t["pnl"] for t in bl_list)

        improvement = c_pnl - bl_pnl

        print(f"\n  Early threshold {et*100:.2f}%:")
        print(f"    Combined:  {c_wins}/{c_total} ({c_wins/c_total*100:.0f}% WR), "
              f"avg ${c_avg_entry:.2f}, P&L ${c_pnl:+.2f} "
              f"[{c_from_cross} from cross-trigger]")
        print(f"    Baseline:  {bl_wins}/{bl_total} ({bl_wins/bl_total*100:.0f}% WR), "
              f"P&L ${bl_pnl:+.2f}")
        print(f"    Delta:     ${improvement:+.2f} "
              f"({'BETTER' if improvement > 0 else 'WORSE'})")

    # === FINAL VERDICT ===
    print(f"\n{'=' * 78}")
    print(f"  VERDICT")
    print(f"{'=' * 78}")
    print()
    print("  The cross-asset trigger is valuable if it provides:")
    print("    1. Cheaper entry prices (lower avg entry)")
    print("    2. Comparable or better win rates")
    print("    3. Extra trades the baseline would have missed")
    print("    4. Positive total P&L improvement")
    print()
    print("  If ALL four conditions are met, integrate into the paper trader.")
    print(f"\n{'=' * 78}")


def main():
    parser = argparse.ArgumentParser(description="Cross-asset early trigger backtest")
    parser.add_argument("--db", type=str, default="data/multi_asset_15m.db")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Database not found: {args.db}")
        return

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    print_backtest_report(conn)
    conn.close()


if __name__ == "__main__":
    main()
