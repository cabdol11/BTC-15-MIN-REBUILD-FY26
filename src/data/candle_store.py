"""
Local storage for historical candle data
"""
import json
import os
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from pathlib import Path
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from config.settings import DATA_DIR, CANDLE_CACHE_DIR
from src.data.polygon_client import Candle, PolygonClient


class CandleStore:
    """Local storage manager for candle data"""

    def __init__(self, cache_dir: str = CANDLE_CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.polygon_client = PolygonClient()

    def _get_cache_path(self, ticker: str, timespan: str, date: datetime) -> Path:
        """Get cache file path for a specific date"""
        date_str = date.strftime("%Y-%m-%d")
        ticker_clean = ticker.replace(":", "_")
        return self.cache_dir / f"{ticker_clean}_{timespan}_{date_str}.json"

    def _save_candles(self, path: Path, candles: List[Candle]):
        """Save candles to cache file"""
        data = [c.to_dict() for c in candles]
        with open(path, "w") as f:
            json.dump(data, f)

    def _load_candles(self, path: Path) -> List[Candle]:
        """Load candles from cache file"""
        if not path.exists():
            return []
        with open(path, "r") as f:
            data = json.load(f)
        return [Candle.from_dict(d) for d in data]

    def get_candles(
        self,
        ticker: str,
        timespan: str,
        from_date: datetime,
        to_date: datetime,
        use_cache: bool = True
    ) -> List[Candle]:
        """
        Get candles for a date range, using cache when available

        Args:
            ticker: Crypto ticker (e.g., "X:BTCUSD")
            timespan: "minute" or "hour"
            from_date: Start datetime
            to_date: End datetime
            use_cache: Whether to use cached data

        Returns:
            List of Candle objects
        """
        all_candles = []
        current_date = from_date.replace(hour=0, minute=0, second=0, microsecond=0)
        end_date = to_date.replace(hour=0, minute=0, second=0, microsecond=0)

        while current_date <= end_date:
            cache_path = self._get_cache_path(ticker, timespan, current_date)

            if use_cache and cache_path.exists():
                # Load from cache
                candles = self._load_candles(cache_path)
            else:
                # Fetch from API
                day_start = current_date
                day_end = current_date + timedelta(days=1)

                candles = self.polygon_client.get_aggregates(
                    ticker=ticker,
                    multiplier=1,
                    timespan=timespan,
                    from_date=day_start,
                    to_date=day_end
                )

                # Only cache complete days (not today)
                if current_date.date() < datetime.now().date() and candles:
                    self._save_candles(cache_path, candles)

            # Filter to requested time range
            candles = [
                c for c in candles
                if from_date <= c.timestamp <= to_date
            ]
            all_candles.extend(candles)

            current_date += timedelta(days=1)

        # Sort by timestamp
        all_candles.sort(key=lambda c: c.timestamp)

        return all_candles

    def get_btc_minute_candles(
        self,
        from_date: datetime,
        to_date: datetime
    ) -> List[Candle]:
        """Get BTC/USD 1-minute candles"""
        return self.get_candles("X:BTCUSD", "minute", from_date, to_date)

    def get_btc_hourly_candles(
        self,
        from_date: datetime,
        to_date: datetime
    ) -> List[Candle]:
        """Get BTC/USD 1-hour candles"""
        return self.get_candles("X:BTCUSD", "hour", from_date, to_date)

    def preload_historical_data(
        self,
        ticker: str = "X:BTCUSD",
        days: int = 180,
        timespan: str = "minute"
    ):
        """
        Preload historical data into cache

        Args:
            ticker: Crypto ticker
            days: Number of days to load
            timespan: "minute" or "hour"
        """
        print(f"Preloading {days} days of {timespan} data for {ticker}")

        to_date = datetime.now()
        from_date = to_date - timedelta(days=days)

        # Process day by day to show progress and cache incrementally
        current_date = from_date.replace(hour=0, minute=0, second=0, microsecond=0)
        total_candles = 0

        while current_date < to_date:
            cache_path = self._get_cache_path(ticker, timespan, current_date)

            if cache_path.exists():
                candles = self._load_candles(cache_path)
                print(f"  {current_date.date()}: {len(candles)} candles (cached)")
            else:
                day_start = current_date
                day_end = min(current_date + timedelta(days=1), to_date)

                candles = self.polygon_client.get_aggregates(
                    ticker=ticker,
                    multiplier=1,
                    timespan=timespan,
                    from_date=day_start,
                    to_date=day_end
                )

                if candles and current_date.date() < datetime.now().date():
                    self._save_candles(cache_path, candles)

                print(f"  {current_date.date()}: {len(candles)} candles (fetched)")

            total_candles += len(candles)
            current_date += timedelta(days=1)

        print(f"\nTotal: {total_candles} candles loaded")

    def clear_cache(self, older_than_days: Optional[int] = None):
        """
        Clear cached data

        Args:
            older_than_days: If set, only clear files older than this many days
        """
        cutoff = None
        if older_than_days:
            cutoff = datetime.now() - timedelta(days=older_than_days)

        removed = 0
        for cache_file in self.cache_dir.glob("*.json"):
            if cutoff:
                # Parse date from filename
                try:
                    parts = cache_file.stem.split("_")
                    date_str = parts[-1]
                    file_date = datetime.strptime(date_str, "%Y-%m-%d")
                    if file_date >= cutoff:
                        continue
                except (ValueError, IndexError):
                    continue

            cache_file.unlink()
            removed += 1

        print(f"Removed {removed} cache files")

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get statistics about cached data"""
        stats = {
            "cache_dir": str(self.cache_dir),
            "total_files": 0,
            "total_size_mb": 0,
            "tickers": {},
            "date_range": {"earliest": None, "latest": None}
        }

        for cache_file in self.cache_dir.glob("*.json"):
            stats["total_files"] += 1
            stats["total_size_mb"] += cache_file.stat().st_size / (1024 * 1024)

            # Parse filename
            parts = cache_file.stem.split("_")
            if len(parts) >= 3:
                ticker = parts[0]
                date_str = parts[-1]

                if ticker not in stats["tickers"]:
                    stats["tickers"][ticker] = {"files": 0, "dates": []}
                stats["tickers"][ticker]["files"] += 1
                stats["tickers"][ticker]["dates"].append(date_str)

                # Track date range
                try:
                    file_date = datetime.strptime(date_str, "%Y-%m-%d")
                    if not stats["date_range"]["earliest"] or file_date < datetime.strptime(stats["date_range"]["earliest"], "%Y-%m-%d"):
                        stats["date_range"]["earliest"] = date_str
                    if not stats["date_range"]["latest"] or file_date > datetime.strptime(stats["date_range"]["latest"], "%Y-%m-%d"):
                        stats["date_range"]["latest"] = date_str
                except ValueError:
                    pass

        stats["total_size_mb"] = round(stats["total_size_mb"], 2)

        return stats


def main():
    """Test the candle store"""
    store = CandleStore()

    # Show cache stats
    print("Cache Statistics:")
    print("-" * 40)
    stats = store.get_cache_stats()
    print(f"Cache directory: {stats['cache_dir']}")
    print(f"Total files: {stats['total_files']}")
    print(f"Total size: {stats['total_size_mb']} MB")
    if stats['date_range']['earliest']:
        print(f"Date range: {stats['date_range']['earliest']} to {stats['date_range']['latest']}")

    # Test fetching recent data
    print("\nFetching recent BTC minute data...")
    to_date = datetime.now()
    from_date = to_date - timedelta(hours=2)

    candles = store.get_btc_minute_candles(from_date, to_date)
    print(f"Retrieved {len(candles)} candles")

    if candles:
        print(f"First: {candles[0].timestamp} - ${candles[0].close:,.2f}")
        print(f"Last: {candles[-1].timestamp} - ${candles[-1].close:,.2f}")


if __name__ == "__main__":
    main()
