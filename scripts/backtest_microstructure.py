#!/usr/bin/env python3
"""
Backtest: Order Book Imbalance (OBI) & Order Flow Imbalance (OFI)

Tests whether OBI and OFI signals predict short-term Kalshi crypto price moves,
and whether they fire early enough to get entries at $0.90 or below.

Data source: kalshi-market-agents market_agents.db (orderbooks, trades, snapshots)

Usage:
    python scripts/backtest_microstructure.py --agents-db ../kalshi-market-agents/data/market_agents.db
"""

import argparse
import math
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SETTLEMENT_FEE_RATE = 0.007  # 0.7% on winning payout
CRYPTO_PREFIXES = ("KXBTCD", "KXETHD", "KXSOLD", "KXBTC1", "KXETH1", "KXSOL1")
OBI_BUCKETS = [
    ("Strong NO", 0.0, 0.3),
    ("Lean NO", 0.3, 0.45),
    ("Neutral", 0.45, 0.55),
    ("Lean YES", 0.55, 0.7),
    ("Strong YES", 0.7, 1.01),
]
OFI_BUCKETS = [
    ("Strong NO", -1.01, -0.3),
    ("Lean NO", -0.3, -0.1),
    ("Neutral", -0.1, 0.1),
    ("Lean YES", 0.1, 0.3),
    ("Strong YES", 0.3, 1.01),
]


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------
def wilson_ci(wins: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson score confidence interval."""
    if n == 0:
        return (0.0, 1.0)
    p = wins / n
    denom = 1 + z**2 / n
    center = (p + z**2 / (2 * n)) / denom
    margin = (z / denom) * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))
    return (max(0, center - margin), min(1, center + margin))


def pearson_r(xs: List[float], ys: List[float]) -> Optional[float]:
    """Pearson correlation coefficient. Returns None if insufficient data."""
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs) / n)
    sy = math.sqrt(sum((y - my) ** 2 for y in ys) / n)
    if sx == 0 or sy == 0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / n
    return cov / (sx * sy)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class OBIObservation:
    """Single OBI signal + subsequent price move."""
    market_id: int
    ticker: str
    imbalance: float          # yes_qty / (yes_qty + no_qty), 0-1
    mid_price_now: float      # mid_price at signal time (dollars)
    mid_price_next: float     # mid_price at next observation
    yes_ask_now: float        # entry price at signal time (dollars)
    price_move: float         # mid_price_next - mid_price_now
    captured_at: str


@dataclass
class OFIObservation:
    """Single OFI signal + subsequent price move."""
    market_id: int
    ticker: str
    ofi: float                # normalized: (yes_vol - no_vol) / total_vol, -1 to +1
    yes_volume: int
    no_volume: int
    mid_price_now: float
    mid_price_next: float
    yes_ask_now: float
    price_move: float
    snap_time_start: str
    snap_time_end: str


# ---------------------------------------------------------------------------
# Data loader
# ---------------------------------------------------------------------------
class MicrostructureDataLoader:
    """Loads crypto orderbook, trade, and snapshot data from market_agents.db."""

    def __init__(self, db_path: str):
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")

    def close(self):
        self.conn.close()

    def _is_crypto(self, ticker: str) -> bool:
        return any(ticker.startswith(p) for p in CRYPTO_PREFIXES)

    def get_crypto_market_ids(self) -> List[int]:
        """Get all crypto market IDs."""
        like_clauses = " OR ".join(f"ticker LIKE '{p}%'" for p in CRYPTO_PREFIXES)
        rows = self.conn.execute(
            f"SELECT id FROM markets WHERE {like_clauses}"
        ).fetchall()
        return [r["id"] for r in rows]

    def get_market_ticker(self, market_id: int) -> str:
        row = self.conn.execute(
            "SELECT ticker FROM markets WHERE id = ?", (market_id,)
        ).fetchone()
        return row["ticker"] if row else ""

    def get_obi_eligible_markets(self) -> List[int]:
        """Markets with 2+ orderbook capture times."""
        like_clauses = " OR ".join(f"m.ticker LIKE '{p}%'" for p in CRYPTO_PREFIXES)
        rows = self.conn.execute(f"""
            SELECT o.market_id
            FROM orderbooks o
            JOIN markets m ON o.market_id = m.id
            WHERE ({like_clauses})
            GROUP BY o.market_id
            HAVING COUNT(DISTINCT o.captured_at) >= 2
        """).fetchall()
        return [r["market_id"] for r in rows]

    def get_orderbook_snapshots(self, market_id: int) -> List[dict]:
        """Get aggregated orderbook data per capture time.

        Returns list of dicts with: captured_at, yes_qty, no_qty
        """
        rows = self.conn.execute("""
            SELECT captured_at, side, SUM(quantity) as total_qty
            FROM orderbooks
            WHERE market_id = ?
            GROUP BY captured_at, side
            ORDER BY captured_at
        """, (market_id,)).fetchall()

        # Group by capture time
        by_time: dict[str, dict] = {}
        for r in rows:
            t = r["captured_at"]
            if t not in by_time:
                by_time[t] = {"captured_at": t, "yes_qty": 0, "no_qty": 0}
            if r["side"] == "yes":
                by_time[t]["yes_qty"] = r["total_qty"]
            elif r["side"] == "no":
                by_time[t]["no_qty"] = r["total_qty"]

        return sorted(by_time.values(), key=lambda x: x["captured_at"])

    def get_price_snapshots(self, market_id: int) -> List[dict]:
        """Get price snapshots sorted by time."""
        rows = self.conn.execute("""
            SELECT captured_at, yes_bid, yes_ask, mid_price, spread, volume
            FROM snapshots
            WHERE market_id = ?
            ORDER BY captured_at
        """, (market_id,)).fetchall()
        return [dict(r) for r in rows]

    def get_trades_between(
        self, market_id: int, start_time: str, end_time: str
    ) -> List[dict]:
        """Get trades in a time window."""
        rows = self.conn.execute("""
            SELECT trade_id, price, count, taker_side, created_time
            FROM trades
            WHERE market_id = ?
              AND created_time >= ?
              AND created_time < ?
            ORDER BY created_time
        """, (market_id, start_time, end_time)).fetchall()
        return [dict(r) for r in rows]

    def get_ofi_eligible_markets(self) -> List[int]:
        """Markets with 2+ snapshots AND trades."""
        like_clauses = " OR ".join(f"m.ticker LIKE '{p}%'" for p in CRYPTO_PREFIXES)
        rows = self.conn.execute(f"""
            SELECT s.market_id
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE ({like_clauses})
            GROUP BY s.market_id
            HAVING COUNT(DISTINCT s.captured_at) >= 2
              AND (SELECT COUNT(*) FROM trades t WHERE t.market_id = s.market_id) > 0
        """).fetchall()
        return [r["market_id"] for r in rows]

    def get_data_summary(self) -> dict:
        """Get summary stats for the report header."""
        like_clauses = " OR ".join(f"m.ticker LIKE '{p}%'" for p in CRYPTO_PREFIXES)
        like_clauses_m = " OR ".join(f"ticker LIKE '{p}%'" for p in CRYPTO_PREFIXES)

        crypto_markets = self.conn.execute(
            f"SELECT COUNT(*) FROM markets WHERE {like_clauses_m}"
        ).fetchone()[0]

        crypto_snapshots = self.conn.execute(f"""
            SELECT COUNT(*) FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE {like_clauses}
        """).fetchone()[0]

        crypto_orderbooks = self.conn.execute(f"""
            SELECT COUNT(*) FROM orderbooks o
            JOIN markets m ON o.market_id = m.id
            WHERE {like_clauses}
        """).fetchone()[0]

        crypto_trades = self.conn.execute(f"""
            SELECT COUNT(*) FROM trades t
            JOIN markets m ON t.market_id = m.id
            WHERE {like_clauses}
        """).fetchone()[0]

        date_range = self.conn.execute(f"""
            SELECT MIN(s.captured_at), MAX(s.captured_at)
            FROM snapshots s
            JOIN markets m ON s.market_id = m.id
            WHERE {like_clauses}
        """).fetchone()

        return {
            "crypto_markets": crypto_markets,
            "crypto_snapshots": crypto_snapshots,
            "crypto_orderbooks": crypto_orderbooks,
            "crypto_trades": crypto_trades,
            "date_min": (date_range[0] or "")[:10],
            "date_max": (date_range[1] or "")[:10],
        }


# ---------------------------------------------------------------------------
# Signal computers
# ---------------------------------------------------------------------------
class OBIComputer:
    """Compute Order Book Imbalance signals and pair with price moves."""

    def __init__(self, loader: MicrostructureDataLoader):
        self.loader = loader

    def compute_all(self) -> List[OBIObservation]:
        """Compute OBI observations across all eligible markets."""
        market_ids = self.loader.get_obi_eligible_markets()
        observations = []

        for mid in market_ids:
            ticker = self.loader.get_market_ticker(mid)
            ob_snaps = self.loader.get_orderbook_snapshots(mid)
            price_snaps = self.loader.get_price_snapshots(mid)

            if len(ob_snaps) < 2 or len(price_snaps) < 1:
                continue

            for i in range(len(ob_snaps) - 1):
                snap_now = ob_snaps[i]
                snap_next = ob_snaps[i + 1]

                total_now = snap_now["yes_qty"] + snap_now["no_qty"]
                total_next = snap_next["yes_qty"] + snap_next["no_qty"]
                if total_now == 0 or total_next == 0:
                    continue

                imbalance = snap_now["yes_qty"] / total_now

                # Find closest price snapshot to current and next orderbook times
                price_now = self._closest_price(price_snaps, snap_now["captured_at"])
                price_next = self._closest_price(price_snaps, snap_next["captured_at"])

                if price_now is None or price_next is None:
                    continue
                if price_now["mid_price"] is None or price_next["mid_price"] is None:
                    continue
                if price_now["mid_price"] <= 0 or price_next["mid_price"] <= 0:
                    continue

                yes_ask = price_now.get("yes_ask") or 0.0

                observations.append(OBIObservation(
                    market_id=mid,
                    ticker=ticker,
                    imbalance=imbalance,
                    mid_price_now=price_now["mid_price"],
                    mid_price_next=price_next["mid_price"],
                    yes_ask_now=yes_ask,
                    price_move=price_next["mid_price"] - price_now["mid_price"],
                    captured_at=snap_now["captured_at"],
                ))

        return observations

    def _closest_price(
        self, price_snaps: List[dict], target_time: str
    ) -> Optional[dict]:
        """Find price snapshot closest in time to target."""
        if not price_snaps:
            return None
        # Simple string comparison works for ISO timestamps
        best = None
        best_diff = float("inf")
        for ps in price_snaps:
            # Use string distance as proxy (ISO format sorts correctly)
            diff = abs(hash(ps["captured_at"]) - hash(target_time))
            # Actually just find min by string distance
            if best is None:
                best = ps
                best_diff = abs(
                    _iso_to_seconds(ps["captured_at"])
                    - _iso_to_seconds(target_time)
                )
            else:
                d = abs(
                    _iso_to_seconds(ps["captured_at"])
                    - _iso_to_seconds(target_time)
                )
                if d < best_diff:
                    best = ps
                    best_diff = d
        return best


class OFIComputer:
    """Compute Order Flow Imbalance signals and pair with price moves."""

    def __init__(self, loader: MicrostructureDataLoader):
        self.loader = loader

    def compute_all(self) -> List[OFIObservation]:
        """Compute OFI observations across all eligible markets."""
        market_ids = self.loader.get_ofi_eligible_markets()
        observations = []

        for mid in market_ids:
            ticker = self.loader.get_market_ticker(mid)
            price_snaps = self.loader.get_price_snapshots(mid)

            if len(price_snaps) < 2:
                continue

            for i in range(len(price_snaps) - 1):
                snap_now = price_snaps[i]
                snap_next = price_snaps[i + 1]

                if (snap_now["mid_price"] is None or snap_next["mid_price"] is None
                        or snap_now["mid_price"] <= 0 or snap_next["mid_price"] <= 0):
                    continue

                # Get trades between these two snapshots
                trades = self.loader.get_trades_between(
                    mid,
                    snap_now["captured_at"],
                    snap_next["captured_at"],
                )

                if not trades:
                    continue

                yes_vol = sum(
                    t["count"] for t in trades if t["taker_side"] == "yes"
                )
                no_vol = sum(
                    t["count"] for t in trades if t["taker_side"] == "no"
                )
                total_vol = yes_vol + no_vol
                if total_vol == 0:
                    continue

                ofi = (yes_vol - no_vol) / total_vol

                yes_ask = snap_now.get("yes_ask") or 0.0

                observations.append(OFIObservation(
                    market_id=mid,
                    ticker=ticker,
                    ofi=ofi,
                    yes_volume=yes_vol,
                    no_volume=no_vol,
                    mid_price_now=snap_now["mid_price"],
                    mid_price_next=snap_next["mid_price"],
                    yes_ask_now=yes_ask,
                    price_move=snap_next["mid_price"] - snap_now["mid_price"],
                    snap_time_start=snap_now["captured_at"],
                    snap_time_end=snap_next["captured_at"],
                ))

        return observations


# ---------------------------------------------------------------------------
# Signal analyzer
# ---------------------------------------------------------------------------
class SignalAnalyzer:
    """Bucket analysis with Wilson CI for directional accuracy."""

    @staticmethod
    def _bucket_analysis(
        observations, signal_field: str, buckets: list,
    ) -> List[dict]:
        """Generic bucket analysis for any signal type.

        For directional buckets: measures whether the predicted direction matches.
        For neutral bucket: reports N/A (no directional prediction expected).
        """
        results = []
        for label, lo, hi in buckets:
            bucket = [
                o for o in observations if lo <= getattr(o, signal_field) < hi
            ]
            n = len(bucket)
            if n == 0:
                results.append({
                    "label": label, "n": 0, "accuracy": None,
                    "ci_low": None, "ci_high": None,
                    "avg_move": None, "avg_ask": None,
                    "is_neutral": "Neutral" in label,
                })
                continue

            is_neutral = "Neutral" in label
            if is_neutral:
                # Neutral: no directional prediction, report move stats only
                correct = None
                accuracy = None
                ci_low, ci_high = None, None
            elif "NO" in label:
                # NO-leaning: correct if price goes down
                correct = sum(1 for o in bucket if o.price_move < 0)
                accuracy = correct / n
                ci_low, ci_high = wilson_ci(correct, n)
            else:
                # YES-leaning: correct if price goes up
                correct = sum(1 for o in bucket if o.price_move > 0)
                accuracy = correct / n
                ci_low, ci_high = wilson_ci(correct, n)

            avg_move = sum(o.price_move for o in bucket) / n
            avg_ask = sum(o.yes_ask_now for o in bucket) / n

            results.append({
                "label": label,
                "n": n,
                "accuracy": accuracy,
                "ci_low": ci_low,
                "ci_high": ci_high,
                "avg_move": avg_move,
                "avg_ask": avg_ask,
                "correct": correct,
                "is_neutral": is_neutral,
            })
        return results

    @staticmethod
    def analyze_obi(observations: List[OBIObservation]) -> List[dict]:
        return SignalAnalyzer._bucket_analysis(observations, "imbalance", OBI_BUCKETS)

    @staticmethod
    def analyze_ofi(observations: List[OFIObservation]) -> List[dict]:
        return SignalAnalyzer._bucket_analysis(observations, "ofi", OFI_BUCKETS)


# ---------------------------------------------------------------------------
# Out-of-sample validator
# ---------------------------------------------------------------------------
class OutOfSampleValidator:
    """Train/test split by market_id, grid search optimal threshold."""

    @staticmethod
    def _split_train_test(observations, train_frac: float = 0.7):
        """Split observations by market_id into train/test sets."""
        if len(observations) < 10:
            return None, None, {"verdict": "insufficient_data", "n": len(observations)}

        market_ids = sorted(set(o.market_id for o in observations))
        split_idx = int(len(market_ids) * train_frac)
        train_ids = set(market_ids[:split_idx])
        test_ids = set(market_ids[split_idx:])

        train = [o for o in observations if o.market_id in train_ids]
        test = [o for o in observations if o.market_id in test_ids]

        if len(train) < 5 or len(test) < 5:
            return None, None, {
                "verdict": "insufficient_data",
                "n_train": len(train),
                "n_test": len(test),
            }
        return train, test, None

    @staticmethod
    def _grid_search(
        train, test, signal_field: str, thresholds: list,
        direction: str,  # "above" or "below"
        move_direction: str,  # "up" or "down"
    ) -> dict:
        """Grid search for optimal threshold on train, validate on test.

        direction="above" means signal >= threshold fires.
        direction="below" means signal <= threshold fires.
        move_direction="up" means correct when price_move > 0.
        move_direction="down" means correct when price_move < 0.
        """
        best_thresh = thresholds[0]
        best_acc = 0.0

        for thresh in thresholds:
            if direction == "above":
                signals = [o for o in train if getattr(o, signal_field) >= thresh]
            else:
                signals = [o for o in train if getattr(o, signal_field) <= thresh]

            if len(signals) < 3:
                continue

            if move_direction == "up":
                correct = sum(1 for o in signals if o.price_move > 0)
            else:
                correct = sum(1 for o in signals if o.price_move < 0)

            acc = correct / len(signals)
            if acc > best_acc:
                best_acc = acc
                best_thresh = thresh

        # Apply to test
        if direction == "above":
            test_signals = [o for o in test if getattr(o, signal_field) >= best_thresh]
        else:
            test_signals = [o for o in test if getattr(o, signal_field) <= best_thresh]

        if len(test_signals) < 3:
            return {
                "verdict": "insufficient_test_signals",
                "best_thresh": best_thresh,
                "direction": direction,
                "move_direction": move_direction,
                "train_acc": best_acc,
                "n_test_signals": len(test_signals),
            }

        if move_direction == "up":
            test_correct = sum(1 for o in test_signals if o.price_move > 0)
        else:
            test_correct = sum(1 for o in test_signals if o.price_move < 0)

        test_acc = test_correct / len(test_signals)
        ci_low, ci_high = wilson_ci(test_correct, len(test_signals))

        return {
            "verdict": "validated",
            "best_thresh": best_thresh,
            "direction": direction,
            "move_direction": move_direction,
            "train_acc": best_acc,
            "train_n": len(train),
            "test_acc": test_acc,
            "test_n": len(test_signals),
            "test_ci": (ci_low, ci_high),
        }

    @staticmethod
    def validate_obi(
        observations: List[OBIObservation], train_frac: float = 0.7
    ) -> dict:
        """OOS validation for OBI signal (tests both direct and contrarian)."""
        train, test, err = OutOfSampleValidator._split_train_test(
            observations, train_frac
        )
        if err:
            return err

        # Test 1: High OBI -> price up (direct)
        direct = OutOfSampleValidator._grid_search(
            train, test, "imbalance",
            [0.55, 0.6, 0.65, 0.7, 0.75, 0.8],
            direction="above", move_direction="up",
        )

        # Test 2: High OBI -> price DOWN (contrarian at top)
        contrarian_hi = OutOfSampleValidator._grid_search(
            train, test, "imbalance",
            [0.55, 0.6, 0.65, 0.7, 0.75, 0.8],
            direction="above", move_direction="down",
        )

        # Test 3: Low OBI -> price UP (contrarian at bottom — NO depth -> UP)
        contrarian_lo = OutOfSampleValidator._grid_search(
            train, test, "imbalance",
            [0.05, 0.1, 0.15, 0.2, 0.25, 0.3],
            direction="below", move_direction="up",
        )

        # Return best validated result
        candidates = [
            (direct, "direct"),
            (contrarian_hi, "contrarian_high_OBI"),
            (contrarian_lo, "contrarian_low_OBI"),
        ]
        best_result = None
        best_acc = 0.0
        for cand, stype in candidates:
            if cand.get("verdict") == "validated":
                acc = cand.get("test_acc", 0)
                if acc > best_acc:
                    best_acc = acc
                    best_result = cand
                    best_result["signal_type"] = stype

        if best_result and best_acc > 0.5:
            return best_result

        # No good result — return the one with most test data
        all_results = [(c, s) for c, s in candidates if c.get("verdict") == "validated"]
        if all_results:
            all_results.sort(key=lambda x: x[0].get("test_n", 0), reverse=True)
            result = all_results[0][0]
            result["signal_type"] = all_results[0][1]
            return result

        # Nothing validated at all
        return direct

    @staticmethod
    def validate_ofi(
        observations: List[OFIObservation], train_frac: float = 0.7
    ) -> dict:
        """OOS validation for OFI signal (tests both direct and contrarian)."""
        train, test, err = OutOfSampleValidator._split_train_test(
            observations, train_frac
        )
        if err:
            return err

        # Direct: high OFI -> price up
        direct = OutOfSampleValidator._grid_search(
            train, test, "ofi",
            [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
            direction="above", move_direction="up",
        )

        # Contrarian: high OFI -> price down
        contrarian = OutOfSampleValidator._grid_search(
            train, test, "ofi",
            [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
            direction="above", move_direction="down",
        )

        d_acc = direct.get("test_acc", 0) if direct.get("verdict") == "validated" else 0
        c_acc = contrarian.get("test_acc", 0) if contrarian.get("verdict") == "validated" else 0

        if c_acc > d_acc and c_acc > 0.5:
            contrarian["signal_type"] = "contrarian"
            return contrarian
        elif d_acc > 0.5:
            direct["signal_type"] = "direct"
            return direct
        else:
            best = direct if direct.get("test_n", 0) >= contrarian.get("test_n", 0) else contrarian
            best["signal_type"] = "best_of_both"
            return best


# ---------------------------------------------------------------------------
# Combined analyzer
# ---------------------------------------------------------------------------
class CombinedAnalyzer:
    """IC, entry price assessment, combined signals."""

    @staticmethod
    def information_coefficient_obi(obs: List[OBIObservation]) -> Optional[float]:
        """Pearson r between OBI signal and price move magnitude."""
        if len(obs) < 3:
            return None
        xs = [o.imbalance for o in obs]
        ys = [o.price_move for o in obs]
        return pearson_r(xs, ys)

    @staticmethod
    def information_coefficient_ofi(obs: List[OFIObservation]) -> Optional[float]:
        """Pearson r between OFI signal and price move magnitude."""
        if len(obs) < 3:
            return None
        xs = [o.ofi for o in obs]
        ys = [o.price_move for o in obs]
        return pearson_r(xs, ys)

    @staticmethod
    def entry_price_assessment(
        observations, signal_field: str, threshold: float, direction: str = "above"
    ) -> dict:
        """When signal fires, what % of entries are at yes_ask <= $0.90?"""
        if direction == "above":
            signals = [o for o in observations if getattr(o, signal_field) >= threshold]
        else:
            signals = [o for o in observations if getattr(o, signal_field) <= threshold]

        if not signals:
            return {"n_signals": 0}

        asks = [o.yes_ask_now for o in signals]
        at_or_below_90 = sum(1 for a in asks if 0 < a <= 0.90)
        at_or_below_50 = sum(1 for a in asks if 0 < a <= 0.50)
        zero_ask = sum(1 for a in asks if a <= 0)

        return {
            "n_signals": len(signals),
            "avg_ask": sum(asks) / len(asks) if asks else 0,
            "pct_at_or_below_90": at_or_below_90 / len(signals) * 100,
            "pct_at_or_below_50": at_or_below_50 / len(signals) * 100,
            "pct_zero_ask": zero_ask / len(signals) * 100,
            "min_ask": min(asks),
            "max_ask": max(asks),
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _iso_to_seconds(iso_str: str) -> float:
    """Convert ISO timestamp to epoch-ish seconds for comparison.

    Handles both 'Z' and '+00:00' suffixes.
    """
    # Strip timezone info for simple comparison
    s = iso_str.replace("+00:00", "").replace("Z", "").replace("T", " ")
    # Parse: "2026-02-09 21:19:29.474542"
    parts = s.split(".")
    base = parts[0]
    try:
        # Parse date and time parts
        date_part, time_part = base.split(" ")
        y, m, d = map(int, date_part.split("-"))
        h, mi, sec = map(int, time_part.split(":"))
        # Rough seconds since epoch (just for ordering/distance)
        return (
            y * 365.25 * 86400
            + m * 30.44 * 86400
            + d * 86400
            + h * 3600
            + mi * 60
            + sec
            + (float("0." + parts[1]) if len(parts) > 1 else 0)
        )
    except (ValueError, IndexError):
        return 0.0


# ---------------------------------------------------------------------------
# Report printer
# ---------------------------------------------------------------------------
class ReportPrinter:
    """Formatted console output following existing report patterns."""

    @staticmethod
    def print_header(summary: dict, n_obi: int, n_ofi: int):
        print("=" * 78)
        print("  MICROSTRUCTURE BACKTEST: OBI & OFI SIGNALS")
        print("  'Do orderbook imbalance and order flow predict crypto price moves?'")
        print("=" * 78)
        print(f"\n  Data source: market_agents.db")
        print(f"  Date range:  {summary['date_min']} to {summary['date_max']}")
        print(f"  Crypto markets:    {summary['crypto_markets']:>10,}")
        print(f"  Crypto snapshots:  {summary['crypto_snapshots']:>10,}")
        print(f"  Crypto orderbooks: {summary['crypto_orderbooks']:>10,}")
        print(f"  Crypto trades:     {summary['crypto_trades']:>10,}")
        print(f"\n  OBI observations generated: {n_obi}")
        print(f"  OFI observations generated: {n_ofi}")

    @staticmethod
    def _print_signal_results(
        title: str, subtitle: str, bucket_results: List[dict],
        ic: Optional[float], oos: dict, signal_name: str,
    ):
        print(f"\n{'=' * 78}")
        print(f"  {title}")
        print(f"  '{subtitle}'")
        print(f"{'=' * 78}")

        print(f"\n  {'Bucket':<12} {'N':>5} {'Correct':>8} {'Accuracy':>9} {'95% CI':>16} {'Avg Move':>9} {'Avg Ask':>8}")
        print(f"  {'-' * 70}")

        for r in bucket_results:
            if r["n"] == 0:
                print(f"  {r['label']:<12} {'0':>5} {'---':>8} {'---':>9} {'---':>16} {'---':>9} {'---':>8}")
                continue

            if r.get("is_neutral"):
                print(
                    f"  {r['label']:<12} {r['n']:>5} {'N/A':>8} {'N/A':>9} {'N/A':>16} "
                    f"{r['avg_move']:>+9.4f} "
                    f"${r['avg_ask']:>6.2f}"
                )
                continue

            sig = " ***" if r["ci_low"] is not None and r["ci_low"] > 0.50 else ""
            ci_str = f"[{r['ci_low']:.1%}-{r['ci_high']:.1%}]"
            print(
                f"  {r['label']:<12} {r['n']:>5} {r.get('correct', 0):>8} "
                f"{r['accuracy']:>8.1%} {ci_str:>16} "
                f"{r['avg_move']:>+9.4f} "
                f"${r['avg_ask']:>6.2f}{sig}"
            )

        print(f"\n  Information Coefficient (Pearson r): ", end="")
        if ic is not None:
            print(f"{ic:+.4f}")
            if abs(ic) < 0.1:
                print("    -> Negligible correlation")
            elif abs(ic) < 0.3:
                print("    -> Weak correlation")
            elif abs(ic) < 0.5:
                print("    -> Moderate correlation")
            else:
                print("    -> Strong correlation")
        else:
            print("N/A (insufficient data)")

        print(f"\n  Out-of-Sample Validation:")
        if oos.get("verdict") == "validated":
            sig_type = oos.get("signal_type", "direct")
            if sig_type == "contrarian":
                print(f"    Signal type:    CONTRARIAN (high {signal_name} -> price DOWN)")
            else:
                print(f"    Signal type:    Direct (high {signal_name} -> price UP)")
            print(f"    Train accuracy: {oos['train_acc']:.1%} (n={oos['train_n']})")
            print(f"    Test accuracy:  {oos['test_acc']:.1%} (n={oos['test_n']})")
            ci = oos["test_ci"]
            print(f"    Test 95% CI:    [{ci[0]:.1%} - {ci[1]:.1%}]")
            dir_str = ">=" if oos.get("direction") == "above" else "<="
            print(f"    Best threshold: {signal_name} {dir_str} {oos['best_thresh']:.2f}")
            if ci[0] > 0.50:
                print("    -> SIGNIFICANT: CI excludes 50% ***")
            else:
                print("    -> Not significant: CI includes 50%")
        else:
            reason = oos.get("verdict", "unknown")
            print(f"    Verdict: {reason}")
            for k, v in oos.items():
                if k != "verdict":
                    print(f"    {k}: {v}")

    @staticmethod
    def print_obi_results(
        bucket_results: List[dict], ic: Optional[float], oos: dict
    ):
        ReportPrinter._print_signal_results(
            "BACKTEST 1: ORDER BOOK IMBALANCE (OBI)",
            "Does yes-side depth predict upward price moves?",
            bucket_results, ic, oos, "OBI",
        )

    @staticmethod
    def print_ofi_results(
        bucket_results: List[dict], ic: Optional[float], oos: dict
    ):
        ReportPrinter._print_signal_results(
            "BACKTEST 2: ORDER FLOW IMBALANCE (OFI)",
            "Does net YES taker flow predict upward price moves?",
            bucket_results, ic, oos, "OFI",
        )

    @staticmethod
    def print_entry_assessment(obi_entry: dict, ofi_entry: dict):
        print(f"\n{'=' * 78}")
        print("  ENTRY PRICE ASSESSMENT")
        print("  'Can we get in at $0.90 or below when signals fire?'")
        print(f"{'=' * 78}")

        for label, entry in [("OBI (>= 0.6)", obi_entry), ("OFI (>= 0.2)", ofi_entry)]:
            print(f"\n  {label}:")
            if entry["n_signals"] == 0:
                print("    No signals fired")
                continue
            print(f"    Signals fired:         {entry['n_signals']}")
            print(f"    Avg yes_ask:           ${entry['avg_ask']:.2f}")
            print(f"    Ask range:             ${entry['min_ask']:.2f} - ${entry['max_ask']:.2f}")
            print(f"    Entries <= $0.90:       {entry['pct_at_or_below_90']:.1f}%")
            print(f"    Entries <= $0.50:       {entry['pct_at_or_below_50']:.1f}%")
            if entry["pct_zero_ask"] > 0:
                print(f"    Zero/missing ask:      {entry['pct_zero_ask']:.1f}%")

    @staticmethod
    def print_verdict(
        obi_obs: List[OBIObservation],
        ofi_obs: List[OFIObservation],
        obi_buckets: List[dict],
        ofi_buckets: List[dict],
        obi_ic: Optional[float],
        ofi_ic: Optional[float],
        obi_oos: dict,
        ofi_oos: dict,
    ):
        print(f"\n{'=' * 78}")
        print("  FINAL VERDICT & RECOMMENDATION")
        print(f"{'=' * 78}")

        # Check if any signal has edge (skip neutral buckets)
        obi_has_edge = False
        ofi_has_edge = False

        for r in obi_buckets:
            if r["n"] > 0 and not r.get("is_neutral") and r["ci_low"] is not None and r["ci_low"] > 0.50:
                obi_has_edge = True

        for r in ofi_buckets:
            if r["n"] > 0 and not r.get("is_neutral") and r["ci_low"] is not None and r["ci_low"] > 0.50:
                ofi_has_edge = True

        # OOS validation
        obi_oos_sig = (
            obi_oos.get("verdict") == "validated"
            and obi_oos.get("test_ci", (0, 0))[0] > 0.50
        )
        ofi_oos_sig = (
            ofi_oos.get("verdict") == "validated"
            and ofi_oos.get("test_ci", (0, 0))[0] > 0.50
        )

        # IC strength
        obi_ic_useful = obi_ic is not None and abs(obi_ic) >= 0.15
        ofi_ic_useful = ofi_ic is not None and abs(ofi_ic) >= 0.15

        print(f"\n  Signal Summary:")
        print(f"  {'Signal':<8} {'N Obs':>6} {'Bucket Edge':>12} {'IC Useful':>10} {'OOS Valid':>10}")
        print(f"  {'-' * 50}")
        print(
            f"  {'OBI':<8} {len(obi_obs):>6} "
            f"{'YES' if obi_has_edge else 'NO':>12} "
            f"{'YES' if obi_ic_useful else 'NO':>10} "
            f"{'YES' if obi_oos_sig else 'NO':>10}"
        )
        print(
            f"  {'OFI':<8} {len(ofi_obs):>6} "
            f"{'YES' if ofi_has_edge else 'NO':>12} "
            f"{'YES' if ofi_ic_useful else 'NO':>10} "
            f"{'YES' if ofi_oos_sig else 'NO':>10}"
        )

        # Overall verdict
        any_edge = obi_has_edge or ofi_has_edge
        any_oos = obi_oos_sig or ofi_oos_sig
        min_data = len(obi_obs) >= 30 or len(ofi_obs) >= 30

        print()
        if any_edge and any_oos:
            print("  VERDICT: PROCEED -- statistically significant edge detected")
            print("  Recommend: Build live signal generator for the validated signal(s)")
        elif any_edge and not any_oos:
            print("  VERDICT: CAUTIOUS -- in-sample edge but OOS not validated")
            print("  Recommend: Collect more data (need 100+ observations per signal)")
        elif not min_data:
            print(f"  VERDICT: INSUFFICIENT DATA -- need more orderbook/trade observations")
            print(f"  OBI: {len(obi_obs)} obs (need 30+), OFI: {len(ofi_obs)} obs (need 30+)")
            print("  Recommend: Continue market_agents collection for 3-5 more days")
        else:
            print("  VERDICT: KILL -- no predictive signal found")
            print("  Neither OBI nor OFI predict short-term price direction")
            print("  Recommend: Abandon microstructure signals for Kalshi crypto")

        print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Backtest OBI & OFI microstructure signals on Kalshi crypto markets"
    )
    parser.add_argument(
        "--agents-db",
        type=str,
        default="../kalshi-market-agents/data/market_agents.db",
        help="Path to market_agents.db",
    )
    args = parser.parse_args()

    if not os.path.exists(args.agents_db):
        print(f"Database not found: {args.agents_db}")
        print("Provide path with --agents-db")
        return 1

    loader = MicrostructureDataLoader(args.agents_db)

    try:
        # Data summary
        summary = loader.get_data_summary()

        # Compute signals
        print("Computing OBI signals...", flush=True)
        obi_computer = OBIComputer(loader)
        obi_obs = obi_computer.compute_all()

        print("Computing OFI signals...", flush=True)
        ofi_computer = OFIComputer(loader)
        ofi_obs = ofi_computer.compute_all()

        # Analysis
        analyzer = SignalAnalyzer()
        obi_buckets = analyzer.analyze_obi(obi_obs)
        ofi_buckets = analyzer.analyze_ofi(ofi_obs)

        # Information coefficients
        combined = CombinedAnalyzer()
        obi_ic = combined.information_coefficient_obi(obi_obs)
        ofi_ic = combined.information_coefficient_ofi(ofi_obs)

        # Out-of-sample validation
        validator = OutOfSampleValidator()
        obi_oos = validator.validate_obi(obi_obs)
        ofi_oos = validator.validate_ofi(ofi_obs)

        # Entry price assessment
        obi_entry = combined.entry_price_assessment(
            obi_obs, "imbalance", 0.6, "above"
        )
        ofi_entry = combined.entry_price_assessment(
            ofi_obs, "ofi", 0.2, "above"
        )

        # Print report
        printer = ReportPrinter()
        printer.print_header(summary, len(obi_obs), len(ofi_obs))
        printer.print_obi_results(obi_buckets, obi_ic, obi_oos)
        printer.print_ofi_results(ofi_buckets, ofi_ic, ofi_oos)
        printer.print_entry_assessment(obi_entry, ofi_entry)
        printer.print_verdict(
            obi_obs, ofi_obs, obi_buckets, ofi_buckets,
            obi_ic, ofi_ic, obi_oos, ofi_oos,
        )

    finally:
        loader.close()

    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
