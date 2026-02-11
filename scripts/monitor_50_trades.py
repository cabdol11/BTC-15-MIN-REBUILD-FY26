#!/usr/bin/env python3
"""Monitor paper trader until 50 trades reached."""
import sqlite3
import time
from datetime import datetime

DB_PATH = "data/paper_trades_15m.db"
TARGET = 50
CHECK_INTERVAL = 300  # 5 minutes

def check_progress():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # Overall stats
    c.execute("""
        SELECT COUNT(*),
               SUM(CASE WHEN result='WIN' THEN 1 ELSE 0 END),
               COALESCE(SUM(pnl), 0)
        FROM trades WHERE settled=1
    """)
    total, wins, pnl = c.fetchone()

    # 0.20%+ signals
    c.execute("""
        SELECT COUNT(*),
               SUM(CASE WHEN result='WIN' THEN 1 ELSE 0 END)
        FROM trades WHERE settled=1 AND ABS(price_vs_ref) >= 0.002
    """)
    strong_total, strong_wins = c.fetchone()

    conn.close()

    return {
        'total': total,
        'wins': wins,
        'pnl': pnl,
        'strong_total': strong_total or 0,
        'strong_wins': strong_wins or 0
    }

def main():
    print("Monitoring 15-min paper trader for 50 trade milestone...")
    print(f"Checking every {CHECK_INTERVAL} seconds\n")

    while True:
        stats = check_progress()
        now = datetime.now().strftime('%H:%M:%S')

        wr = (stats['wins'] / stats['total'] * 100) if stats['total'] > 0 else 0
        strong_wr = (stats['strong_wins'] / stats['strong_total'] * 100) if stats['strong_total'] > 0 else 0

        print(f"[{now}] {stats['total']}/{TARGET} trades | "
              f"{stats['wins']} wins ({wr:.1f}%) | "
              f"${stats['pnl']:.2f} P&L | "
              f"0.20%+: {stats['strong_total']} ({strong_wr:.0f}%)")

        if stats['total'] >= TARGET:
            print("\n" + "=" * 50)
            print("  50 TRADE MILESTONE REACHED!")
            print("=" * 50)
            print(f"Total Trades: {stats['total']}")
            print(f"Win Rate: {wr:.1f}% ({stats['wins']}/{stats['total']})")
            print(f"Total P&L: ${stats['pnl']:.2f}")
            print(f"0.20%+ Signals: {stats['strong_total']} trades, {strong_wr:.1f}% WR")
            print("=" * 50)
            break

        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    main()
