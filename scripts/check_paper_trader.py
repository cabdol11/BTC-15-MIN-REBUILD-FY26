#!/usr/bin/env python3
"""
Check paper trader status — reads from paper_trades_hourly.db.

Usage:
    python scripts/check_paper_trader.py              # summary stats
    python scripts/check_paper_trader.py --trades 20  # show last N trades
    python scripts/check_paper_trader.py --sessions   # show all sessions
"""
import argparse
import math
import sqlite3
import os
import sys

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "paper_trades_hourly.db")


def wilson_ci(wins, n, confidence=0.95):
    if n == 0:
        return (0.0, 1.0)
    z = 1.96 if confidence == 0.95 else 1.645
    p_hat = wins / n
    denom = 1 + z**2 / n
    center = (p_hat + z**2 / (2 * n)) / denom
    margin = (z / denom) * math.sqrt(p_hat * (1 - p_hat) / n + z**2 / (4 * n**2))
    return (max(0, center - margin), min(1, center + margin))


def show_summary(conn):
    c = conn.execute("""
        SELECT
            COUNT(*) as total,
            SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins,
            SUM(CASE WHEN won = 0 THEN 1 ELSE 0 END) as losses,
            SUM(net_pnl) as net_pnl,
            SUM(fee) as fees,
            AVG(entry_price) as avg_entry,
            AVG(distance_pct) as avg_dist,
            AVG(minutes_left_at_entry) as avg_min_left,
            COUNT(DISTINCT session_id) as sessions
        FROM paper_trades WHERE settled = 1
    """)
    row = c.fetchone()
    if not row or row[0] == 0:
        print("No settled trades yet.")
        return

    total, wins, losses, net_pnl, fees = row[0], row[1] or 0, row[2] or 0, row[3] or 0, row[4] or 0
    avg_entry, avg_dist, avg_min, sessions = row[5], row[6], row[7], row[8]

    wr = wins / total if total > 0 else 0
    ci_lo, ci_hi = wilson_ci(wins, total)

    # Check for open (unsettled) trades
    open_count = conn.execute("SELECT COUNT(*) FROM paper_trades WHERE settled = 0").fetchone()[0]

    print("=" * 60)
    print("  PAPER TRADER — ALL-TIME STATS")
    print("=" * 60)
    print(f"  Sessions:        {sessions}")
    print(f"  Settled trades:  {total}")
    print(f"  Open trades:     {open_count}")
    print(f"  Wins:            {wins}")
    print(f"  Losses:          {losses}")
    print(f"  Win rate:        {wr:.1%}  [{ci_lo:.1%}, {ci_hi:.1%}] 95% CI")
    print()
    print(f"  Net P&L:         ${net_pnl:+.2f}")
    print(f"  Fees paid:       ${fees:.2f}")
    print(f"  Avg P&L/trade:   ${net_pnl / total:+.2f}")
    print()
    if avg_entry:
        print(f"  Avg entry price: ${avg_entry:.2f}")
    if avg_dist:
        print(f"  Avg distance:    {avg_dist * 100:.3f}%")
    if avg_min:
        print(f"  Avg entry time:  {avg_min:.0f}m before settlement")

    # Win streaks
    c2 = conn.execute("""
        SELECT won FROM paper_trades WHERE settled = 1 ORDER BY entry_time
    """)
    outcomes = [r[0] for r in c2.fetchall()]
    max_win_streak = max_loss_streak = cur_win = cur_loss = 0
    for o in outcomes:
        if o:
            cur_win += 1
            cur_loss = 0
            max_win_streak = max(max_win_streak, cur_win)
        else:
            cur_loss += 1
            cur_win = 0
            max_loss_streak = max(max_loss_streak, cur_loss)

    print()
    print(f"  Max win streak:  {max_win_streak}")
    print(f"  Max loss streak: {max_loss_streak}")

    if total < 50:
        print()
        print(f"  NOTE: Only {total} trades. Need 50+ for statistical significance.")
        print(f"        At ~15 trades/day, {50 - total} more needed (~{(50 - total) / 15:.1f} days).")
    print("=" * 60)


def show_trades(conn, n):
    print(f"\n  Last {n} trades:")
    print(f"  {'Time':<20} {'Strike':<10} {'Entry':<7} {'Qty':<5} {'Dist%':<7} {'Result':<6} {'Net P&L':<10}")
    print(f"  {'-'*20} {'-'*10} {'-'*7} {'-'*5} {'-'*7} {'-'*6} {'-'*10}")

    rows = conn.execute("""
        SELECT entry_time, strike_price, entry_price, contracts,
               distance_pct, won, net_pnl, settled
        FROM paper_trades ORDER BY entry_time DESC LIMIT ?
    """, (n,)).fetchall()

    for row in reversed(rows):
        entry_time, strike, entry, contracts, dist, won, net_pnl, settled = row
        t = entry_time[:19] if entry_time else "?"
        result = "WIN" if won else "LOSS" if settled else "OPEN"
        pnl_str = f"${net_pnl:+.2f}" if settled else "..."
        print(f"  {t:<20} ${strike:>8,.0f} ${entry:>5.2f} {contracts:>4} {dist*100:>6.3f} {result:<6} {pnl_str:>10}")
    print()


def show_sessions(conn):
    print(f"\n  Sessions:")
    print(f"  {'ID':<14} {'Start':<20} {'Trades':<8} {'W/L':<8} {'Net P&L':<10} {'Capital':<10}")
    print(f"  {'-'*14} {'-'*20} {'-'*8} {'-'*8} {'-'*10} {'-'*10}")

    rows = conn.execute("""
        SELECT id, start_time, total_trades, wins, losses, net_pnl, final_capital
        FROM sessions ORDER BY start_time
    """).fetchall()

    for row in rows:
        sid, start, trades, wins, losses, pnl, cap = row
        t = start[:19] if start else "?"
        wl = f"{wins or 0}/{losses or 0}"
        pnl_str = f"${pnl:+.2f}" if pnl else "$0.00"
        cap_str = f"${cap:,.0f}" if cap else "?"
        print(f"  {sid:<14} {t:<20} {trades or 0:<8} {wl:<8} {pnl_str:<10} {cap_str:<10}")
    print()


def main():
    parser = argparse.ArgumentParser(description="Check paper trader status")
    parser.add_argument("--trades", type=int, default=0, metavar="N",
                        help="Show last N trades")
    parser.add_argument("--sessions", action="store_true",
                        help="Show all sessions")
    parser.add_argument("--db", default=DB_PATH, help="Database path")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"No database found at {args.db}")
        sys.exit(1)

    conn = sqlite3.connect(args.db)

    show_summary(conn)

    if args.trades > 0:
        show_trades(conn, args.trades)

    if args.sessions:
        show_sessions(conn)

    if args.trades == 0 and not args.sessions:
        # Show last 5 trades by default
        show_trades(conn, 5)

    conn.close()


if __name__ == "__main__":
    main()
