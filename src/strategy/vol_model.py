"""
Realized Volatility Model for KXBTC15M

Replaces fixed momentum threshold with probability-model-based edge detection.
Only trade when model_prob - market_price > min_edge.

Two probability estimation approaches:
1. Parametric: Normal CDF P(UP) = Phi(distance / (sigma * sqrt(tau)))
2. Empirical: Direct lookup from historical settlement data (preferred when n >= 20)

Usage:
    from src.strategy.vol_model import RealizedVolModel

    model = RealizedVolModel()
    model.calibrate("data/enhanced_markets.db")

    edge = model.calculate_edge(
        distance_frac=0.002,  # +0.20%
        minutes_left=8.0,
        market_ask=0.82,
        side="yes",
        session="US"
    )
    print(f"Edge: {edge.raw_edge:.1%}, EV: ${edge.net_ev:.3f}")
"""
import math
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


SETTLEMENT_FEE_RATE = 0.007


def _norm_cdf(x: float) -> float:
    """Cumulative normal distribution"""
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _norm_pdf(x: float) -> float:
    """Normal probability density function"""
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def wilson_ci(wins: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson score confidence interval for binomial proportion"""
    if n == 0:
        return 0.0, 0.0
    p = wins / n
    denom = 1 + z**2 / n
    center = (p + z**2 / (2 * n)) / denom
    spread = z * math.sqrt((p * (1 - p) + z**2 / (4 * n)) / n) / denom
    return max(0, center - spread), min(1, center + spread)


@dataclass
class EdgeEstimate:
    """Result of edge calculation for a potential trade"""
    model_prob: float        # Model's estimated probability of winning
    model_source: str        # "empirical" or "parametric" or "empirical+parametric"
    market_price: float      # What we'd pay (yes_ask or 1-yes_bid)
    raw_edge: float          # model_prob - market_price
    net_ev: float            # Expected value per $1 risked, after fees
    should_trade: bool       # Whether edge exceeds minimum threshold
    side: str                # "yes" or "no"
    distance_frac: float     # Spot distance from reference
    minutes_left: float      # Time remaining
    empirical_n: Optional[int] = None  # Sample size if empirical used


@dataclass
class CalibrationResult:
    """Results from MLE volatility calibration"""
    sigma_overall: float
    sigma_by_session: Dict[str, float]
    log_likelihood: float
    n_markets: int


class RealizedVolModel:
    """
    Realized volatility model for KXBTC15M probability estimation.

    Calibrates annualized volatility from historical settlement data,
    then estimates fair probability using Normal CDF or empirical lookup.
    """

    # Empirical table bucketing
    DISTANCE_BINS = [round(i * 0.001, 4) for i in range(-10, 11)]  # -1.0% to +1.0% in 0.1% steps
    TIME_BINS = [(2, 5), (5, 8), (8, 10), (10, 12)]

    # MLE grid search range
    SIGMA_MIN = 0.30
    SIGMA_MAX = 5.00
    SIGMA_STEP = 0.05

    # Minimum samples for empirical probability
    MIN_EMPIRICAL_N = 20

    def __init__(self):
        self.sigma_overall: float = 1.35  # Default from prior calibration
        self.sigma_by_session: Dict[str, float] = {
            "ASIA": 0.75,
            "EUROPE": 1.05,
            "US": 1.95,
        }
        self.empirical_table: Dict[Tuple[float, Tuple[int, int]], Tuple[float, int]] = {}
        self.calibrated: bool = False
        self.calibration_result: Optional[CalibrationResult] = None

    def calibrate(
        self,
        db_path: str,
        training_market_ids: Optional[List[int]] = None,
    ) -> CalibrationResult:
        """
        Calibrate volatility from historical snapshot data.

        Uses snapshot-level observations: given (price_vs_ref, minutes_left),
        did the market settle UP? Finds sigma that maximizes the likelihood
        of P(UP) = Phi(distance / (sigma * sqrt(remaining_time))).

        Args:
            db_path: Path to enhanced_markets.db
            training_market_ids: If provided, only use these markets for calibration.
                                 If None, use all settled markets.

        Returns:
            CalibrationResult with fitted parameters
        """
        conn = sqlite3.connect(db_path)
        c = conn.cursor()

        # Load snapshot-level observations (one per market, earliest in 2-12 min window)
        observations = self._load_calibration_observations(conn, training_market_ids)
        if not observations:
            conn.close()
            raise ValueError("No observations found for calibration")

        # MLE calibration: overall
        self.sigma_overall = self._mle_fit_sigma(observations)

        # MLE calibration: per-session
        self.sigma_by_session = {}
        for session in ["ASIA", "EUROPE", "US"]:
            session_obs = [o for o in observations if o[3] == session]
            if len(session_obs) >= 30:
                self.sigma_by_session[session] = self._mle_fit_sigma(session_obs)

        # Build empirical lookup table
        self._build_empirical_table(conn, training_market_ids)

        # Count unique markets
        n_markets = len(set(o[0] for o in observations))

        conn.close()

        self.calibrated = True
        self.calibration_result = CalibrationResult(
            sigma_overall=self.sigma_overall,
            sigma_by_session=dict(self.sigma_by_session),
            log_likelihood=self._compute_log_likelihood(observations, self.sigma_overall),
            n_markets=n_markets,
        )
        return self.calibration_result

    def _load_calibration_observations(
        self,
        conn: sqlite3.Connection,
        training_market_ids: Optional[List[int]] = None,
    ) -> List[Tuple]:
        """
        Load snapshot observations for MLE calibration.

        One observation per market: earliest snapshot in the 2-12 min entry window.
        Returns list of (market_id, price_vs_ref, minutes_left, session, settled_up).
        """
        c = conn.cursor()

        if training_market_ids:
            placeholders = ",".join("?" for _ in training_market_ids)
            c.execute(f"""
                SELECT s.market_id, s.price_vs_ref, s.minutes_left,
                       s.trading_session, m.settled_up
                FROM snapshots s
                JOIN markets m ON s.market_id = m.id
                WHERE m.settled = 1
                  AND m.id IN ({placeholders})
                  AND s.minutes_left >= 2 AND s.minutes_left <= 12
                  AND s.price_vs_ref IS NOT NULL
                ORDER BY s.market_id, s.minutes_left DESC
            """, training_market_ids)
        else:
            c.execute("""
                SELECT s.market_id, s.price_vs_ref, s.minutes_left,
                       s.trading_session, m.settled_up
                FROM snapshots s
                JOIN markets m ON s.market_id = m.id
                WHERE m.settled = 1
                  AND s.minutes_left >= 2 AND s.minutes_left <= 12
                  AND s.price_vs_ref IS NOT NULL
                ORDER BY s.market_id, s.minutes_left DESC
            """)

        # Take first (earliest = highest minutes_left due to DESC) snapshot per market
        seen = set()
        observations = []
        for market_id, pvr, minutes_left, session, settled_up in c.fetchall():
            if market_id in seen:
                continue
            seen.add(market_id)
            observations.append((market_id, pvr, minutes_left, session or "US", settled_up))

        return observations

    def _mle_fit_sigma(self, observations: List[Tuple]) -> float:
        """
        MLE grid search for best-fit annualized volatility.

        For each observation: P(UP) = Phi(price_vs_ref / (sigma * sqrt(minutes_left / 525600)))
        Maximize sum of log-likelihoods.
        """
        best_sigma = 1.0
        best_ll = float("-inf")

        steps = int((self.SIGMA_MAX - self.SIGMA_MIN) / self.SIGMA_STEP) + 1
        for i in range(steps):
            sigma = self.SIGMA_MIN + i * self.SIGMA_STEP
            ll = self._compute_log_likelihood(observations, sigma)

            if ll > best_ll:
                best_ll = ll
                best_sigma = sigma

        # Refine with finer grid around best
        fine_min = max(self.SIGMA_MIN, best_sigma - 0.05)
        fine_max = min(self.SIGMA_MAX, best_sigma + 0.05)
        for i in range(21):
            sigma = fine_min + i * (fine_max - fine_min) / 20
            ll = self._compute_log_likelihood(observations, sigma)
            if ll > best_ll:
                best_ll = ll
                best_sigma = sigma

        return round(best_sigma, 4)

    def _compute_log_likelihood(self, observations: List[Tuple], sigma: float) -> float:
        """
        Compute log-likelihood for a given sigma.

        observations: list of (market_id, price_vs_ref, minutes_left, session, settled_up)
        """
        ll = 0.0

        for _, pvr, minutes_left, _, settled_up in observations:
            if pvr is None:
                continue

            tau = minutes_left / 525600.0
            vol = sigma * math.sqrt(max(tau, 1e-15))

            if vol < 1e-10:
                continue

            d = pvr / vol
            p_up = _norm_cdf(d)

            # Clamp to avoid log(0)
            p_up = max(1e-10, min(1 - 1e-10, p_up))

            if settled_up:
                ll += math.log(p_up)
            else:
                ll += math.log(1 - p_up)

        return ll

    def _build_empirical_table(
        self,
        conn: sqlite3.Connection,
        training_market_ids: Optional[List[int]] = None,
    ):
        """
        Build empirical probability lookup table.

        For each (distance_bin, time_bin), compute the fraction of markets
        that settled UP. Uses one observation per market: the earliest
        qualifying snapshot in the entry window (2-12 min).
        """
        self.empirical_table = {}
        c = conn.cursor()

        # Get one snapshot per market: earliest in 2-12 min window
        if training_market_ids:
            placeholders = ",".join("?" for _ in training_market_ids)
            c.execute(f"""
                SELECT s.market_id, m.settled_up, s.price_vs_ref, s.minutes_left
                FROM snapshots s
                JOIN markets m ON s.market_id = m.id
                WHERE m.settled = 1
                  AND m.id IN ({placeholders})
                  AND s.minutes_left >= 2 AND s.minutes_left <= 12
                  AND s.price_vs_ref IS NOT NULL
                ORDER BY s.market_id, s.minutes_left DESC
            """, training_market_ids)
        else:
            c.execute("""
                SELECT s.market_id, m.settled_up, s.price_vs_ref, s.minutes_left
                FROM snapshots s
                JOIN markets m ON s.market_id = m.id
                WHERE m.settled = 1
                  AND s.minutes_left >= 2 AND s.minutes_left <= 12
                  AND s.price_vs_ref IS NOT NULL
                ORDER BY s.market_id, s.minutes_left DESC
            """)

        # Take first (earliest = highest minutes_left due to DESC) snapshot per market
        seen_markets = set()
        observations = []
        for market_id, settled_up, price_vs_ref, minutes_left in c.fetchall():
            if market_id in seen_markets:
                continue
            seen_markets.add(market_id)
            observations.append((settled_up, price_vs_ref, minutes_left))

        # Bucket observations
        buckets: Dict[Tuple[float, Tuple[int, int]], List[int]] = {}
        for settled_up, pvr, minutes_left in observations:
            dist_bin = self._distance_bin(pvr)
            time_bin = self._time_bin(minutes_left)
            if time_bin is None:
                continue

            key = (dist_bin, time_bin)
            if key not in buckets:
                buckets[key] = []
            buckets[key].append(int(settled_up))

        # Compute probabilities
        for key, outcomes in buckets.items():
            n = len(outcomes)
            if n >= self.MIN_EMPIRICAL_N:
                p_up = sum(outcomes) / n
                self.empirical_table[key] = (p_up, n)

    def _distance_bin(self, price_vs_ref: float) -> float:
        """Bin distance to nearest 0.1% increment"""
        return round(price_vs_ref * 1000) / 1000  # rounds to 0.001 = 0.1%

    def _time_bin(self, minutes_left: float) -> Optional[Tuple[int, int]]:
        """Map minutes_left to a time bin"""
        for lo, hi in self.TIME_BINS:
            if lo <= minutes_left < hi:
                return (lo, hi)
        return None

    def fair_probability(
        self,
        distance_frac: float,
        minutes_left: float,
        session: Optional[str] = None,
    ) -> Tuple[float, str]:
        """
        Parametric probability estimate using Normal CDF.

        P(UP) = Phi(distance / (sigma * sqrt(tau)))

        Args:
            distance_frac: Spot price vs reference as fraction (e.g., 0.002 = +0.20%)
            minutes_left: Minutes until settlement
            session: Trading session for per-session sigma

        Returns:
            (probability, source_description)
        """
        sigma = self.sigma_by_session.get(session, self.sigma_overall) if session else self.sigma_overall
        tau = minutes_left / 525600.0
        sqrt_tau = math.sqrt(max(tau, 1e-10))
        vol = sigma * sqrt_tau

        if vol < 1e-10:
            return (1.0 if distance_frac > 0 else 0.0), "parametric(degenerate)"

        d = distance_frac / vol
        p_up = _norm_cdf(d)

        source = f"parametric(sigma={sigma:.2f})"
        if session and session in self.sigma_by_session:
            source = f"parametric({session},sigma={sigma:.2f})"

        return p_up, source

    def empirical_probability(
        self,
        distance_frac: float,
        minutes_left: float,
    ) -> Optional[Tuple[float, int]]:
        """
        Empirical probability from historical settlement data.

        Returns None if insufficient data (n < MIN_EMPIRICAL_N).

        Args:
            distance_frac: Spot price vs reference as fraction
            minutes_left: Minutes until settlement

        Returns:
            (probability_of_up, sample_size) or None
        """
        dist_bin = self._distance_bin(distance_frac)
        time_bin = self._time_bin(minutes_left)
        if time_bin is None:
            return None

        return self.empirical_table.get((dist_bin, time_bin))

    def calculate_edge(
        self,
        distance_frac: float,
        minutes_left: float,
        market_ask: float,
        side: str,
        session: Optional[str] = None,
        max_price: float = 0.95,
        min_edge: float = 0.03,
    ) -> EdgeEstimate:
        """
        Calculate edge for a potential trade.

        Prefers empirical probability where available (n >= 20),
        falls back to parametric Normal CDF for sparse buckets.

        Args:
            distance_frac: Spot price vs reference as fraction
            minutes_left: Minutes until settlement
            market_ask: Current ask price (yes_ask for YES, 1-yes_bid for NO)
            side: "yes" or "no"
            session: Trading session
            max_price: Maximum entry price allowed
            min_edge: Minimum edge required to trade

        Returns:
            EdgeEstimate with all details
        """
        # Get probability estimates
        empirical = self.empirical_probability(distance_frac, minutes_left)
        parametric_prob, param_source = self.fair_probability(
            distance_frac, minutes_left, session
        )

        # Choose probability source
        if empirical is not None:
            p_up, emp_n = empirical
            model_prob = p_up
            model_source = f"empirical(n={emp_n})"
        else:
            model_prob = parametric_prob
            model_source = param_source
            emp_n = None

        # For NO side, we want P(DOWN) = 1 - P(UP)
        if side == "no":
            model_prob = 1.0 - model_prob

        # Edge calculation
        raw_edge = model_prob - market_ask

        # EV formula: model_prob * (1 - entry - fee_on_gross) - (1 - model_prob) * entry
        # fee_on_gross = SETTLEMENT_FEE_RATE * (1 - entry) ... fee on net payout
        # Actually: win payout = 1.0, cost = entry, fee = SETTLEMENT_FEE_RATE * 1.0
        # Net win = (1 - SETTLEMENT_FEE_RATE) - entry
        # Net loss = -entry
        net_ev = model_prob * (1.0 * (1 - SETTLEMENT_FEE_RATE) - market_ask) - (1.0 - model_prob) * market_ask

        # Should trade?
        should = (
            raw_edge >= min_edge
            and market_ask <= max_price
            and market_ask > 0.10  # Liquidity check
            and net_ev > 0
        )

        return EdgeEstimate(
            model_prob=model_prob,
            model_source=model_source,
            market_price=market_ask,
            raw_edge=raw_edge,
            net_ev=net_ev,
            should_trade=should,
            side=side,
            distance_frac=distance_frac,
            minutes_left=minutes_left,
            empirical_n=emp_n,
        )

    def should_trade(
        self,
        distance_frac: float,
        minutes_left: float,
        market_ask: float,
        side: str,
        session: Optional[str] = None,
        max_price: float = 0.95,
        min_edge: float = 0.03,
    ) -> Tuple[bool, EdgeEstimate]:
        """
        Convenience wrapper: should we take this trade?

        Returns:
            (should_trade, edge_estimate)
        """
        edge = self.calculate_edge(
            distance_frac=distance_frac,
            minutes_left=minutes_left,
            market_ask=market_ask,
            side=side,
            session=session,
            max_price=max_price,
            min_edge=min_edge,
        )
        return edge.should_trade, edge

    def get_empirical_table_summary(self) -> List[Dict]:
        """Return empirical table as list of dicts for reporting"""
        rows = []
        for (dist_bin, time_bin), (p_up, n) in sorted(self.empirical_table.items()):
            rows.append({
                "distance_pct": dist_bin * 100,
                "time_bin": f"{time_bin[0]}-{time_bin[1]}m",
                "p_up": p_up,
                "n": n,
            })
        return rows
