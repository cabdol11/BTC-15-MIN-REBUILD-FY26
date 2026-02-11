#!/usr/bin/env python3
"""
Early Signal Detection Analysis

Investigates 4 approaches to detect momentum threshold crossings BEFORE they happen,
enabling earlier entries at cheaper prices.

1. Momentum Velocity — does rate of change predict threshold crossing?
2. Exchange Lead-Lag — does one exchange move before the median?
3. Cross-Asset Lead-Lag — does one asset predict another's movement?
4. Kalshi Implied Probability — does market pricing lead spot momentum?

Usage:
    python scripts/analyze_early_signals.py
    python scripts/analyze_early_signals.py --db data/multi_asset_15m.db
"""
import argparse
import math
import sqlite3
import os
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

MOMENTUM_THRESHOLD = 0.0020  # 0.20%


def wilson_ci(wins: int, total: int, z: float = 1.96) -> Tuple[float, float]:
    if total == 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denom
    return max(0, center - spread), min(1, center + spread)


def get_market_trajectories(conn, asset: str) -> Dict[int, List[Dict]]:
    """Get all snapshots grouped by market, ordered by time (earliest first)."""
    c = conn.cursor()
    c.execute("""
        SELECT m.id, m.ticker, m.reference_price, m.went_up,
               s.minutes_left, s.price_vs_ref, s.median_price,
               s.coinbase_price, s.kraken_price, s.bitstamp_price, s.gemini_price,
               s.yes_bid, s.yes_ask, s.no_bid, s.no_ask,
               s.implied_prob, s.spread, s.volume, s.timestamp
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
            "market_id": row[0],
            "ticker": row[1],
            "reference_price": row[2],
            "went_up": row[3],
            "minutes_left": row[4],
            "price_vs_ref": row[5],
            "median_price": row[6],
            "coinbase_price": row[7],
            "kraken_price": row[8],
            "bitstamp_price": row[9],
            "gemini_price": row[10],
            "yes_bid": row[11],
            "yes_ask": row[12],
            "no_bid": row[13],
            "no_ask": row[14],
            "implied_prob": row[15],
            "spread": row[16],
            "volume": row[17],
            "timestamp": row[18],
        })

    return markets


# =============================================================================
# ANALYSIS 1: MOMENTUM VELOCITY
# =============================================================================

def analyze_momentum_velocity(conn) -> Dict:
    """
    For markets that eventually crossed 0.20%, what did momentum look like
    at earlier snapshots? Can we predict threshold crossing from velocity?

    Key question: If momentum is at X% with velocity V%/min at time T,
    what's the probability it crosses 0.20%?
    """
    results = {}

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        # For each market, find:
        # 1. Whether it eventually crossed 0.20% threshold
        # 2. The momentum trajectory leading up to it
        predictions = []

        for mid, snapshots in markets.items():
            if len(snapshots) < 3:
                continue

            # Did this market ever cross the threshold?
            max_abs_pvr = max(abs(s["price_vs_ref"]) for s in snapshots)
            crossed = max_abs_pvr >= MOMENTUM_THRESHOLD

            # For each consecutive pair of snapshots, calculate velocity
            for i in range(1, len(snapshots)):
                prev = snapshots[i - 1]
                curr = snapshots[i]

                dt = prev["minutes_left"] - curr["minutes_left"]
                if dt <= 0:
                    continue

                pvr_prev = prev["price_vs_ref"]
                pvr_curr = curr["price_vs_ref"]
                abs_pvr = abs(pvr_curr)
                velocity = (pvr_curr - pvr_prev) / dt  # %/min (signed)
                abs_velocity = abs(velocity)

                # Did it cross the threshold AFTER this snapshot?
                future_crossed = any(
                    abs(s["price_vs_ref"]) >= MOMENTUM_THRESHOLD
                    for s in snapshots[i:]
                )

                # What was the actual settlement direction?
                went_up = snapshots[0]["went_up"]

                # Would a predicted entry have been correct?
                if pvr_curr > 0:
                    predicted_direction = "up"
                    would_win = bool(went_up)
                elif pvr_curr < 0:
                    predicted_direction = "down"
                    would_win = not bool(went_up)
                else:
                    continue

                predictions.append({
                    "market_id": mid,
                    "minutes_left": curr["minutes_left"],
                    "abs_pvr": abs_pvr,
                    "velocity": velocity,
                    "abs_velocity": abs_velocity,
                    "future_crossed": future_crossed,
                    "would_win": would_win,
                    "yes_ask": curr["yes_ask"],
                    "no_ask": curr["no_ask"],
                    "entry_price": curr["yes_ask"] if pvr_curr > 0 else curr["no_ask"],
                })

        # Analyze: at various momentum levels, does velocity predict crossing?
        velocity_buckets = []

        # Test early entry at lower thresholds with velocity filter
        for early_thresh in [0.0008, 0.0010, 0.0012, 0.0015]:
            for min_velocity in [0.00005, 0.0001, 0.00015, 0.0002]:
                # Filter: momentum at early_thresh AND velocity >= min_velocity
                filtered = [
                    p for p in predictions
                    if p["abs_pvr"] >= early_thresh
                    and p["abs_pvr"] < MOMENTUM_THRESHOLD  # Haven't crossed yet
                    and p["abs_velocity"] >= min_velocity
                    and p["minutes_left"] >= 3  # Still enough time
                    and p["entry_price"] and p["entry_price"] > 0.10
                    and p["entry_price"] <= 0.95
                ]

                if len(filtered) < 5:
                    continue

                # Deduplicate: first signal per market
                seen = set()
                unique = []
                for p in filtered:
                    if p["market_id"] not in seen:
                        seen.add(p["market_id"])
                        unique.append(p)

                if len(unique) < 5:
                    continue

                crosses = sum(1 for p in unique if p["future_crossed"])
                wins = sum(1 for p in unique if p["would_win"])
                total = len(unique)
                avg_entry = sum(p["entry_price"] for p in unique) / total
                cross_rate = crosses / total
                win_rate = wins / total

                velocity_buckets.append({
                    "early_thresh": early_thresh,
                    "min_velocity": min_velocity,
                    "total": total,
                    "cross_rate": cross_rate,
                    "win_rate": win_rate,
                    "avg_entry": avg_entry,
                    "ci_low": wilson_ci(wins, total)[0],
                })

        results[asset] = velocity_buckets

    return results


# =============================================================================
# ANALYSIS 2: EXCHANGE LEAD-LAG
# =============================================================================

def analyze_exchange_leadlag(conn) -> Dict:
    """
    Does one exchange consistently move before the median?

    For each snapshot where median eventually crossed 0.20%,
    check if individual exchanges crossed first.
    """
    results = {}

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        exchange_leads = {"coinbase": 0, "kraken": 0, "bitstamp": 0, "gemini": 0}
        exchange_total = {"coinbase": 0, "kraken": 0, "bitstamp": 0, "gemini": 0}
        lead_times = {"coinbase": [], "kraken": [], "bitstamp": [], "gemini": []}

        for mid, snapshots in markets.items():
            if len(snapshots) < 3:
                continue

            ref_price = snapshots[0]["reference_price"]
            if not ref_price or ref_price <= 0:
                continue

            # Find when median first crosses threshold
            median_cross_time = None
            median_cross_direction = None
            for s in snapshots:
                pvr = s["price_vs_ref"]
                if pvr and abs(pvr) >= MOMENTUM_THRESHOLD:
                    median_cross_time = s["minutes_left"]
                    median_cross_direction = "up" if pvr > 0 else "down"
                    break

            if median_cross_time is None:
                continue

            # For each exchange, find when IT first crossed the threshold
            for exch in ["coinbase", "kraken", "bitstamp", "gemini"]:
                exch_cross_time = None
                for s in snapshots:
                    price = s[f"{exch}_price"]
                    if price and price > 0 and ref_price > 0:
                        exch_pvr = (price - ref_price) / ref_price
                        if abs(exch_pvr) >= MOMENTUM_THRESHOLD:
                            if (median_cross_direction == "up" and exch_pvr > 0) or \
                               (median_cross_direction == "down" and exch_pvr < 0):
                                exch_cross_time = s["minutes_left"]
                                break

                if exch_cross_time is None:
                    continue

                exchange_total[exch] += 1
                lead = exch_cross_time - median_cross_time  # positive = exchange was earlier
                lead_times[exch].append(lead)
                if lead > 0:
                    exchange_leads[exch] += 1

        asset_results = {}
        for exch in ["coinbase", "kraken", "bitstamp", "gemini"]:
            total = exchange_total[exch]
            if total < 5:
                continue
            leads = lead_times[exch]
            avg_lead = sum(leads) / len(leads) if leads else 0
            pct_leading = exchange_leads[exch] / total if total > 0 else 0
            asset_results[exch] = {
                "total": total,
                "times_leading": exchange_leads[exch],
                "pct_leading": pct_leading,
                "avg_lead_minutes": avg_lead,
                "max_lead": max(leads) if leads else 0,
                "median_lead": sorted(leads)[len(leads) // 2] if leads else 0,
            }

        results[asset] = asset_results

    return results


# =============================================================================
# ANALYSIS 3: CROSS-ASSET LEAD-LAG
# =============================================================================

def analyze_cross_asset_leadlag(conn) -> Dict:
    """
    If ETH crosses 0.20% first, does BTC follow? And vice versa.

    For concurrent 15-minute windows, compare when each asset first
    crosses the threshold.
    """
    c = conn.cursor()

    # Get first threshold crossing time for each market, keyed by event time
    asset_crossings = defaultdict(dict)  # event_time -> {asset: minutes_left_at_crossing}

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        for mid, snapshots in markets.items():
            if not snapshots:
                continue

            # Extract event time from ticker (e.g., KXBTC15M-26FEB080000-B69085)
            ticker = snapshots[0]["ticker"]
            # Get the time portion — shared across assets for same window
            parts = ticker.split("-")
            if len(parts) >= 2:
                event_time = parts[1]  # e.g., 26FEB080000
            else:
                continue

            # Find first threshold crossing
            for s in snapshots:
                if abs(s["price_vs_ref"]) >= MOMENTUM_THRESHOLD:
                    asset_crossings[event_time][asset] = {
                        "minutes_left": s["minutes_left"],
                        "direction": "up" if s["price_vs_ref"] > 0 else "down",
                        "went_up": s["went_up"],
                    }
                    break

    # Analyze pairwise lead-lag
    pairs = [("BTC", "ETH"), ("BTC", "SOL"), ("ETH", "SOL")]
    pair_results = {}

    for a1, a2 in pairs:
        a1_leads = 0
        a2_leads = 0
        same_time = 0
        a1_predicts_a2 = 0  # a1 crosses, then a2 crosses same direction
        a1_predicts_a2_total = 0
        lead_times_a1 = []
        total = 0

        for event_time, crossings in asset_crossings.items():
            if a1 not in crossings or a2 not in crossings:
                continue

            total += 1
            t1 = crossings[a1]["minutes_left"]
            t2 = crossings[a2]["minutes_left"]
            d1 = crossings[a1]["direction"]
            d2 = crossings[a2]["direction"]

            lead = t1 - t2  # positive = a1 crossed first

            if lead > 0.5:  # a1 led by > 30 seconds
                a1_leads += 1
                lead_times_a1.append(lead)
                # Did a1 predict a2's direction?
                a1_predicts_a2_total += 1
                if d1 == d2:
                    a1_predicts_a2 += 1
            elif lead < -0.5:  # a2 led
                a2_leads += 1
            else:
                same_time += 1

        if total < 5:
            continue

        pair_results[f"{a1}-{a2}"] = {
            "total": total,
            "a1_leads": a1_leads,
            "a2_leads": a2_leads,
            "same_time": same_time,
            "a1_leads_pct": a1_leads / total,
            "a2_leads_pct": a2_leads / total,
            "avg_lead_when_a1_first": sum(lead_times_a1) / len(lead_times_a1) if lead_times_a1 else 0,
            "a1_predicts_a2_direction": a1_predicts_a2 / a1_predicts_a2_total if a1_predicts_a2_total > 0 else 0,
            "a1_predicts_a2_n": a1_predicts_a2_total,
        }

    return pair_results


# =============================================================================
# ANALYSIS 4: KALSHI IMPLIED PROBABILITY LEAD
# =============================================================================

def analyze_kalshi_prob_lead(conn) -> Dict:
    """
    Does Kalshi's implied probability (market maker pricing) move
    BEFORE our spot-based momentum signal crosses the threshold?

    If YES price starts climbing while spot is still at +0.10%,
    market makers may already know it's heading to +0.20%.
    """
    results = {}

    for asset in ["BTC", "ETH", "SOL"]:
        markets = get_market_trajectories(conn, asset)
        if not markets:
            continue

        # For markets that eventually crossed 0.20%, compare:
        # - When spot first crossed the threshold
        # - When implied_prob first showed strong directional bias (>60% or <40%)
        prob_thresholds = [0.55, 0.58, 0.60, 0.62, 0.65]
        prob_leads = {pt: [] for pt in prob_thresholds}
        prob_wins = {pt: {"wins": 0, "total": 0, "entry_prices": []} for pt in prob_thresholds}

        for mid, snapshots in markets.items():
            if len(snapshots) < 3:
                continue

            went_up = snapshots[0]["went_up"]

            # Find when spot first crosses momentum threshold
            spot_cross_time = None
            spot_direction = None
            for s in snapshots:
                if abs(s["price_vs_ref"]) >= MOMENTUM_THRESHOLD:
                    spot_cross_time = s["minutes_left"]
                    spot_direction = "up" if s["price_vs_ref"] > 0 else "down"
                    break

            # For each prob threshold, find when implied_prob first signals
            for pt in prob_thresholds:
                prob_cross_time = None
                prob_direction = None
                entry_price = None

                for s in snapshots:
                    ip = s["implied_prob"]
                    if ip is None:
                        continue

                    if ip >= (0.5 + (pt - 0.5)):  # e.g., >=0.60 for pt=0.60
                        prob_cross_time = s["minutes_left"]
                        prob_direction = "up"
                        entry_price = s["yes_ask"]
                        break
                    elif ip <= (0.5 - (pt - 0.5)):  # e.g., <=0.40 for pt=0.60
                        prob_cross_time = s["minutes_left"]
                        prob_direction = "down"
                        entry_price = s["no_ask"]
                        break

                if prob_cross_time is None:
                    continue

                # Calculate lead time vs spot crossing
                if spot_cross_time is not None:
                    lead = prob_cross_time - spot_cross_time
                    prob_leads[pt].append(lead)

                # Would trading on prob signal alone be profitable?
                if entry_price and entry_price > 0.10 and entry_price <= 0.95:
                    if prob_direction == "up":
                        won = bool(went_up)
                    else:
                        won = not bool(went_up)

                    prob_wins[pt]["total"] += 1
                    if won:
                        prob_wins[pt]["wins"] += 1
                    prob_wins[pt]["entry_prices"].append(entry_price)

        asset_results = {}
        for pt in prob_thresholds:
            leads = prob_leads[pt]
            pw = prob_wins[pt]
            if pw["total"] < 5:
                continue

            avg_lead = sum(leads) / len(leads) if leads else 0
            pct_leading = sum(1 for l in leads if l > 0) / len(leads) if leads else 0
            wr = pw["wins"] / pw["total"]
            avg_entry = sum(pw["entry_prices"]) / len(pw["entry_prices"]) if pw["entry_prices"] else 0
            ci_low, ci_high = wilson_ci(pw["wins"], pw["total"])

            asset_results[pt] = {
                "total_signals": pw["total"],
                "wins": pw["wins"],
                "win_rate": wr,
                "ci_low": ci_low,
                "avg_entry_price": avg_entry,
                "avg_lead_vs_spot": avg_lead,
                "pct_leading_spot": pct_leading,
                "n_with_spot_cross": len(leads),
            }

        results[asset] = asset_results

    return results


# =============================================================================
# REPORT
# =============================================================================

def print_report(conn):
    print("=" * 78)
    print("  EARLY SIGNAL DETECTION ANALYSIS")
    print("  'How can we predict the 0.20% threshold crossing before it happens?'")
    print("=" * 78)

    # ─── ANALYSIS 1: MOMENTUM VELOCITY ───
    print(f"\n{'=' * 78}")
    print("  1. MOMENTUM VELOCITY")
    print("  'If momentum is X% and accelerating at V%/min, will it cross 0.20%?'")
    print(f"{'=' * 78}")

    velocity_results = analyze_momentum_velocity(conn)
    for asset, buckets in velocity_results.items():
        if not buckets:
            print(f"\n  {asset}: Insufficient data")
            continue

        print(f"\n  {asset}:")
        print(f"  {'EarlyTh':>7} {'MinVel':>8} {'Trades':>6} {'CrossR':>7} {'WinR':>6} {'AvgEntry':>8} {'CI_low':>7}")
        print(f"  {'-' * 52}")

        # Sort by win rate descending, show top entries
        sorted_b = sorted(buckets, key=lambda x: x["win_rate"], reverse=True)
        shown = 0
        for b in sorted_b:
            if b["total"] >= 8:
                marker = " ***" if b["win_rate"] > 0.85 and b["ci_low"] > 0.50 else ""
                print(
                    f"  {b['early_thresh']*100:>6.2f}% "
                    f"{b['min_velocity']*100:>7.3f}% "
                    f"{b['total']:>6} "
                    f"{b['cross_rate']*100:>5.0f}% "
                    f"{b['win_rate']*100:>5.0f}% "
                    f"${b['avg_entry']:>6.2f} "
                    f"{b['ci_low']*100:>5.0f}%"
                    f"{marker}"
                )
                shown += 1
                if shown >= 12:
                    break

    # ─── ANALYSIS 2: EXCHANGE LEAD-LAG ───
    print(f"\n{'=' * 78}")
    print("  2. EXCHANGE LEAD-LAG")
    print("  'Does one exchange consistently move before the median?'")
    print(f"{'=' * 78}")

    exch_results = analyze_exchange_leadlag(conn)
    for asset, exchanges in exch_results.items():
        print(f"\n  {asset}:")
        print(f"  {'Exchange':>10} {'Markets':>8} {'Leads':>6} {'PctLead':>8} {'AvgLead':>8} {'MaxLead':>8}")
        print(f"  {'-' * 52}")

        for exch, data in sorted(exchanges.items(), key=lambda x: x[1]["pct_leading"], reverse=True):
            marker = " <-- LEADER" if data["pct_leading"] > 0.40 else ""
            print(
                f"  {exch:>10} "
                f"{data['total']:>8} "
                f"{data['times_leading']:>6} "
                f"{data['pct_leading']*100:>6.0f}% "
                f"{data['avg_lead_minutes']:>6.1f}m "
                f"{data['max_lead']:>6.1f}m"
                f"{marker}"
            )

    # ─── ANALYSIS 3: CROSS-ASSET LEAD-LAG ───
    print(f"\n{'=' * 78}")
    print("  3. CROSS-ASSET LEAD-LAG")
    print("  'If ETH crosses 0.20% first, does BTC follow?'")
    print(f"{'=' * 78}")

    cross_results = analyze_cross_asset_leadlag(conn)
    for pair, data in cross_results.items():
        a1, a2 = pair.split("-")
        print(f"\n  {pair} ({data['total']} concurrent windows):")
        print(f"    {a1} leads: {data['a1_leads']}/{data['total']} ({data['a1_leads_pct']*100:.0f}%)")
        print(f"    {a2} leads: {data['a2_leads']}/{data['total']} ({data['a2_leads_pct']*100:.0f}%)")
        print(f"    Same time:  {data['same_time']}/{data['total']}")

        if data["a1_leads"] > 0:
            print(f"    When {a1} leads: avg lead = {data['avg_lead_when_a1_first']:.1f} min")
        if data["a1_predicts_a2_n"] > 0:
            print(f"    {a1} predicts {a2} direction: {data['a1_predicts_a2_direction']*100:.0f}% ({data['a1_predicts_a2_n']} cases)")

    # ─── ANALYSIS 4: KALSHI IMPLIED PROBABILITY ───
    print(f"\n{'=' * 78}")
    print("  4. KALSHI IMPLIED PROBABILITY AS EARLY SIGNAL")
    print("  'Does Kalshi pricing signal the move before spot crosses 0.20%?'")
    print(f"{'=' * 78}")

    prob_results = analyze_kalshi_prob_lead(conn)
    for asset, thresholds in prob_results.items():
        if not thresholds:
            print(f"\n  {asset}: Insufficient data")
            continue

        print(f"\n  {asset}:")
        print(f"  {'ProbTh':>7} {'Signals':>8} {'WinR':>6} {'CI_low':>7} {'AvgEntry':>8} {'AvgLead':>8} {'PctLead':>8}")
        print(f"  {'-' * 56}")

        for pt in sorted(thresholds.keys()):
            data = thresholds[pt]
            marker = " ***" if data["win_rate"] > 0.80 and data["avg_lead_vs_spot"] > 0 else ""
            print(
                f"  {pt*100:>6.0f}% "
                f"{data['total_signals']:>8} "
                f"{data['win_rate']*100:>5.0f}% "
                f"{data['ci_low']*100:>5.0f}% "
                f"${data['avg_entry_price']:>6.2f} "
                f"{data['avg_lead_vs_spot']:>6.1f}m "
                f"{data['pct_leading_spot']*100:>6.0f}%"
                f"{marker}"
            )

    # ─── SUMMARY ───
    print(f"\n{'=' * 78}")
    print("  ACTIONABLE SUMMARY")
    print(f"{'=' * 78}")
    print()
    print("  Look for approaches where:")
    print("    1. Win rate > 80% (profitable after fees)")
    print("    2. Avg entry price < $0.85 (enough margin)")
    print("    3. Lead time > 0 (actually earlier than current signal)")
    print("    4. Sample size > 15 (not noise)")
    print()
    print("  Any approach meeting all 4 criteria is a candidate for")
    print("  replacing or augmenting the current 0.20% threshold trigger.")
    print(f"\n{'=' * 78}")


def main():
    parser = argparse.ArgumentParser(description="Early signal detection analysis")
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
