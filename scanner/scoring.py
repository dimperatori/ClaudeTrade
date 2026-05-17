"""
scanner/scoring.py — Phase 2: Scoring Engine (0–100 Points)

Scores each candidate on a 0–100 scale using five weighted categories.

Scoring breakdown:
    Volume strength:    25 pts  (RVOL, pre-market volume)
    Price setup:        20 pts  (gap quality, VWAP position, key levels)
    Catalyst quality:   20 pts  (news type)
    Risk/reward:        20 pts  (min 1.5:1, ideal 3:1+)
    Momentum:           15 pts  (EMA stack alignment, RSI zone)

Usage:
    from scanner.scoring import ScoringEngine
    engine = ScoringEngine()
    scored = engine.score_candidates(candidates)
"""

import logging
from typing import List, Dict
from dataclasses import dataclass, field

from config import cfg
from scanner.filters import StockCandidate

logger = logging.getLogger(__name__)

MAX_VOLUME_SCORE = 25
MAX_PRICE_SETUP_SCORE = 20
MAX_CATALYST_SCORE = 20
MAX_RISK_REWARD_SCORE = 20
MAX_MOMENTUM_SCORE = 15


@dataclass
class ScoredCandidate:
    """A candidate with component scores and total."""
    candidate: StockCandidate
    volume_score: float = 0.0
    price_setup_score: float = 0.0
    catalyst_score: float = 0.0
    risk_reward_score: float = 0.0
    momentum_score: float = 0.0
    total_score: float = 0.0
    entry_zone: tuple = (0.0, 0.0)
    stop_price: float = 0.0
    target_price: float = 0.0
    notes: List[str] = field(default_factory=list)


class ScoringEngine:
    """Scores day trading candidates on a 0–100 scale."""

    def __init__(self) -> None:
        """Initialize the scoring engine."""
        # TODO: Pre-load reference data (sector benchmarks, etc.)
        pass

    def score_candidates(self, candidates: List[StockCandidate]) -> List[ScoredCandidate]:
        """Score and rank candidates. Returns top cfg.watchlist_size above min score."""
        # TODO: Implement scoring pipeline
        logger.info(f"Scoring {len(candidates)} candidates...")
        pass

    def _score_volume(self, candidate: StockCandidate) -> float:
        """Score volume strength (0–25 pts): RVOL, pre-market volume."""
        # TODO: Implement volume scoring
        pass

    def _score_price_setup(self, candidate: StockCandidate) -> float:
        """Score price setup (0–20 pts): gap quality, VWAP position, key levels."""
        # TODO: Implement price setup scoring
        pass

    def _score_catalyst(self, candidate: StockCandidate) -> float:
        """Score catalyst quality (0–20 pts): news type and freshness."""
        # TODO: Implement catalyst scoring
        pass

    def _score_risk_reward(self, candidate: StockCandidate) -> float:
        """Score risk/reward (0–20 pts): min 1.5:1, ideal 3:1+."""
        # TODO: Implement risk/reward scoring
        pass

    def _score_momentum(self, candidate: StockCandidate) -> float:
        """Score momentum (0–15 pts): EMA stack alignment, RSI zone."""
        # TODO: Implement momentum scoring
        pass

    def _calculate_entry_stop_target(self, candidate: StockCandidate) -> Dict[str, float]:
        """Calculate entry zone, stop loss, and target. Returns dict."""
        # TODO: Implement entry/stop/target calculation
        pass
