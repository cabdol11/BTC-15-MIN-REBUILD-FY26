#!/usr/bin/env python3
"""Watch for live trades and alert when one executes."""
import sqlite3
import time
from datetime import datetime

DB_PATH = "data/live_trades_15m.db"
CHECK_INTERVAL = 30

def get_trade_count():
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM trades")
        count = c.fetchone()[0]
        conn.close()
        return count
    except:
        return 0

def get_latest_trade():
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            SELECT ticker, strategy, side, contracts, entry_price,
                   price_vs_ref, settled, result, pnl
            FROM trades ORDER BY id DESC LIMIT 1
        """)
        row = c.fetchone()
        conn.close()
        return row
    except:
        return None

def main():
    print("Watching for live trades...")
    last_count = get_trade_count()
    print(f"Current trade count: {last_count}")

    while True:
        count = get_trade_count()

        if count > last_count:
            print("\n" + "=" * 50)
            print("NEW TRADE DETECTED!")
            print("=" * 50)

            trade = get_latest_trade()
            if trade:
                ticker, strategy, side, contracts, entry, pct, settled, result, pnl = trade
                print(f"Ticker: {ticker}")
                print(f"Strategy: {strategy}")
                print(f"Position: {contracts} {side.upper()} @ ${entry:.2f}")
                print(f"Signal: {pct*100:+.2f}%")
                if settled:
                    print(f"Result: {result} ${pnl:+.2f}")

            last_count = count

        now = datetime.now().strftime('%H:%M:%S')
        print(f"[{now}] Trades: {count}", end='\r')
        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    main()
