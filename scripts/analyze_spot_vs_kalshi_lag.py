#!/usr/bin/env python3
"""
Exchange Spot vs Kalshi Pricing Lag Analysis

Tests the observation: "Exchange prices move before Kalshi reprices."

For each market where spot crosses 0.20%, measures:
1. What is Kalshi's implied probability at that moment?
2. How long until Kalshi "catches up" to reflect the move?
3. What entry prices are available during the stale window?
4. What's the win rate if we enter during the stale window?

Usage:
    python scripts/analyze_spot_vs_kalshi_lag.py
"""
import argparse
import math
import sqlite3
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

MOMENTUM_THRESHOLD = 0.0020
SETTLEMENT_FEE_RATE = 0.007


def wilson_ci(wins, total, z=1.96):
    if total == 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denom
    return max(0, center - spread), min(1, center + spread)


def calc_pnl(won, entry_price, contracts=1):
    if won:
        return contracts * (1.0 - SETTLEMENT_FEE_RATE) - contracts * entry_price
    return -(contracts * entry_price)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="data/multi_asset_15m.db")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"DB not found: {args.db}")
        return

    conn = sqlite3.connect(args.db)
    c = conn.cursor()

    print("=" * 74)
    print("  EXCHANGE SPOT vs KALSHI PRICING LAG ANALYSIS")
    print("  'Do exchanges move before Kalshi reprices?'")
    print("=" * 74)

    for asset in ["BTC", "ETH", "SOL"]:
        c.execute("""
            SELECT m.id, m.went_up,
                   s.minutes_left, s.price_vs_ref, s.median_price,
                   s.yes_bid, s.yes_ask, s.no_bid, s.no_ask,
                   s.implied_prob
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE m.asset = ? AND m.settled = 1
              AND s.price_vs_ref IS NOT NULL
              AND s.implied_prob IS NOT NULL
              AND s.minutes_left IS NOT NULL
            ORDER BY m.id, s.minutes_left DESC
        """, (asset,))

        markets = defaultdict(list)
        for row in c.fetchall():
            markets[row[0]].append({
                "went_up": row[1],
                "minutes_left": row[2],
                "price_vs_ref": row[3],
                "median_price": row[4],
                "yes_bid": row[5], "yes_ask": row[6],
                "no_bid": row[7], "no_ask": row[8],
                "implied_prob": row[9],
            })

        spot_leads = []
        stale_snapshots = []

        for mid, snaps in markets.items():
            if len(snaps) < 3:
                continue

            went_up = snaps[0]["went_up"]

            # Find first spot crossing of 0.20%
            spot_cross_idx = None
            spot_direction = None
            for i, s in enumerate(snaps):
                if abs(s["price_vs_ref"]) >= MOMENTUM_THRESHOLD:
                    spot_cross_idx = i
                    spot_direction = "up" if s["price_vs_ref"] > 0 else "down"
                    break

            if spot_cross_idx is None:
                continue

            spot_snap = snaps[spot_cross_idx]
            spot_prob = spot_snap["implied_prob"]

            # Entry price at moment spot crosses
            if spot_direction == "up":
                entry_at_cross = spot_snap["yes_ask"]
                won = bool(went_up)
            else:
                entry_at_cross = spot_snap["no_ask"]
                won = not bool(went_up)

            # Is Kalshi still "stale" (prob near 50%) when spot has moved?
            is_stale = (0.40 <= spot_prob <= 0.60)

            # Find when Kalshi catches up: prob crosses 65% (or 35% for down)
            kalshi_catch_time = None
            for i in range(spot_cross_idx, len(snaps)):
                s = snaps[i]
                if spot_direction == "up" and s["implied_prob"] >= 0.65:
                    kalshi_catch_time = s["minutes_left"]
                    break
                elif spot_direction == "down" and s["implied_prob"] <= 0.35:
                    kalshi_catch_time = s["minutes_left"]
                    break

            lag = None
            if kalshi_catch_time is not None:
                lag = spot_snap["minutes_left"] - kalshi_catch_time

            spot_leads.append({
                "prob_at_cross": spot_prob,
                "entry_at_cross": entry_at_cross,
                "lag_minutes": lag,
                "is_stale": is_stale,
                "direction": spot_direction,
                "minutes_left": spot_snap["minutes_left"],
                "won": won,
            })

            # Collect ALL snapshots in the "stale window"
            # (spot > 0.20% but Kalshi hasn't caught up)
            for i in range(spot_cross_idx, len(snaps)):
                s = snaps[i]
                pvr = s["price_vs_ref"]

                if spot_direction == "up":
                    if pvr >= MOMENTUM_THRESHOLD and s["implied_prob"] < 0.65:
                        ep = s["yes_ask"]
                        w = bool(went_up)
                    else:
                        continue
                else:
                    if pvr <= -MOMENTUM_THRESHOLD and s["implied_prob"] > 0.35:
                        ep = s["no_ask"]
                        w = not bool(went_up)
                    else:
                        continue

                if ep and 0.10 < ep <= 0.95:
                    stale_snapshots.append({
                        "market_id": mid,
                        "entry_price": ep,
                        "prob": s["implied_prob"],
                        "pvr": pvr,
                        "minutes_left": s["minutes_left"],
                        "won": w,
                        "pnl": calc_pnl(w, ep),
                    })

        # ── Report for this asset ──
        n_markets = len(spot_leads)
        print(f"\n{'=' * 74}")
        print(f"  {asset} ({n_markets} markets where spot crossed 0.20%)")
        print(f"{'=' * 74}")

        if not spot_leads:
            print("  No data")
            continue

        # Section A: Kalshi state when spot crosses
        probs = [s["prob_at_cross"] for s in spot_leads]
        near_50 = sum(1 for p in probs if 0.45 <= p <= 0.55)
        partial = sum(1 for p in probs if (0.55 < p < 0.65) or (0.35 < p < 0.45))
        caught_up = sum(1 for p in probs if p >= 0.65 or p <= 0.35)

        print(f"\n  A) KALSHI STATE WHEN SPOT CROSSES 0.20%:")
        print(f"     Still near 50% (45-55%):  {near_50:>4} ({near_50/n_markets*100:.0f}%) <-- STALE")
        print(f"     Partial move (35-45/55-65%): {partial:>4} ({partial/n_markets*100:.0f}%)")
        print(f"     Already caught up (>65%):    {caught_up:>4} ({caught_up/n_markets*100:.0f}%)")

        # Section B: Entry prices at spot crossing
        entries = [s["entry_at_cross"] for s in spot_leads
                   if s["entry_at_cross"] and s["entry_at_cross"] > 0.10]
        if entries:
            below_80 = sum(1 for e in entries if e <= 0.80)
            below_85 = sum(1 for e in entries if e <= 0.85)
            below_90 = sum(1 for e in entries if e <= 0.90)
            print(f"\n  B) ENTRY PRICE AT SPOT CROSSING MOMENT:")
            print(f"     Avg:     ${sum(entries)/len(entries):.2f}")
            print(f"     <= $0.80: {below_80:>4}/{len(entries)} ({below_80/len(entries)*100:.0f}%)")
            print(f"     <= $0.85: {below_85:>4}/{len(entries)} ({below_85/len(entries)*100:.0f}%)")
            print(f"     <= $0.90: {below_90:>4}/{len(entries)} ({below_90/len(entries)*100:.0f}%)")

        # Section C: Lag time
        lags = [s["lag_minutes"] for s in spot_leads
                if s["lag_minutes"] is not None and s["lag_minutes"] > 0]
        no_lag = sum(1 for s in spot_leads
                     if s["lag_minutes"] is not None and s["lag_minutes"] <= 0)
        never_caught = sum(1 for s in spot_leads if s["lag_minutes"] is None)

        print(f"\n  C) LAG UNTIL KALSHI CATCHES UP (prob > 65%):")
        if lags:
            print(f"     Markets with lag > 0: {len(lags):>4}/{n_markets} ({len(lags)/n_markets*100:.0f}%)")
            print(f"     Avg lag:    {sum(lags)/len(lags):.1f} min")
            print(f"     Median lag: {sorted(lags)[len(lags)//2]:.1f} min")
            print(f"     Max lag:    {max(lags):.1f} min")
        print(f"     Already caught up:  {no_lag:>4} ({no_lag/n_markets*100:.0f}%)")
        print(f"     Never caught up:    {never_caught:>4} ({never_caught/n_markets*100:.0f}%)")

        # Section D: Stale window trading
        if stale_snapshots:
            # Deduplicate: first stale entry per market
            seen = set()
            unique_stale = []
            for s in stale_snapshots:
                if s["market_id"] not in seen:
                    seen.add(s["market_id"])
                    unique_stale.append(s)

            wins = sum(1 for s in unique_stale if s["won"])
            total = len(unique_stale)
            total_pnl = sum(s["pnl"] for s in unique_stale)
            avg_entry = sum(s["entry_price"] for s in unique_stale) / total
            ci_low, ci_high = wilson_ci(wins, total)

            below_85 = sum(1 for s in unique_stale if s["entry_price"] <= 0.85)
            below_90 = sum(1 for s in unique_stale if s["entry_price"] <= 0.90)

            print(f"\n  D) TRADING IN THE STALE WINDOW (spot>0.20%, Kalshi prob<65%):")
            print(f"     Unique trades:  {total}")
            print(f"     Win rate:       {wins}/{total} ({wins/total*100:.0f}%)")
            print(f"     95% CI:         [{ci_low*100:.1f}%, {ci_high*100:.1f}%]")
            print(f"     Avg entry:      ${avg_entry:.2f}")
            print(f"     Entry <= $0.85: {below_85}/{total} ({below_85/total*100:.0f}%)")
            print(f"     Entry <= $0.90: {below_90}/{total} ({below_90/total*100:.0f}%)")
            print(f"     Total P&L:      ${total_pnl:+.2f}")
            print(f"     Avg P&L/trade:  ${total_pnl/total:+.3f}")

            # Break down by entry price bucket
            print(f"\n     Stale window trades by entry price:")
            print(f"     {'Bucket':>10} {'N':>4} {'WR':>6} {'AvgPnL':>8}")
            for lo, hi, label in [(0, 0.70, "< $0.70"),
                                   (0.70, 0.80, "$0.70-80"),
                                   (0.80, 0.85, "$0.80-85"),
                                   (0.85, 0.90, "$0.85-90"),
                                   (0.90, 0.96, "$0.90-95")]:
                bucket = [s for s in unique_stale if lo <= s["entry_price"] < hi]
                if len(bucket) >= 3:
                    bw = sum(1 for s in bucket if s["won"])
                    bt = len(bucket)
                    bp = sum(s["pnl"] for s in bucket)
                    print(f"     {label:>10} {bt:>4} {bw/bt*100:>5.0f}% ${bp/bt:>+7.3f}")

        # Section E: Win rate comparison — stale vs already priced
        stale_trades = [s for s in spot_leads if s["is_stale"] and s["entry_at_cross"]
                        and s["entry_at_cross"] > 0.10 and s["entry_at_cross"] <= 0.95]
        priced_trades = [s for s in spot_leads if not s["is_stale"] and s["entry_at_cross"]
                         and s["entry_at_cross"] > 0.10 and s["entry_at_cross"] <= 0.95]

        if stale_trades and priced_trades:
            sw = sum(1 for s in stale_trades if s["won"])
            st = len(stale_trades)
            se = sum(s["entry_at_cross"] for s in stale_trades) / st
            pw = sum(1 for s in priced_trades if s["won"])
            pt = len(priced_trades)
            pe = sum(s["entry_at_cross"] for s in priced_trades) / pt

            print(f"\n  E) STALE vs ALREADY-PRICED COMPARISON:")
            print(f"     Stale (prob 45-55%):   {sw}/{st} WR ({sw/st*100:.0f}%), avg entry ${se:.2f}")
            print(f"     Already priced (>65%): {pw}/{pt} WR ({pw/pt*100:.0f}%), avg entry ${pe:.2f}")

    # ── Overall summary ──
    print(f"\n{'=' * 74}")
    print(f"  SUMMARY")
    print(f"{'=' * 74}")
    print()
    print("  If exchanges consistently lead Kalshi, the strategy is:")
    print("    1. Detect momentum on exchanges (spot crosses 0.20%)")
    print("    2. IMMEDIATELY place limit order at Kalshi's current (stale) price")
    print("    3. Get filled before Kalshi reprices")
    print()
    print("  This works if: Kalshi is stale in >30% of cases AND")
    print("  win rate in stale window is >80% AND entry < $0.85")
    print(f"\n{'=' * 74}")

    conn.close()


if __name__ == "__main__":
    main()
