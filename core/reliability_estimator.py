"""
Estimate how accurate an album's Bradley-Terry ranking is, from its own votes.

Vote counts alone cannot tell a consistent voter from an erratic one. This
module measures consistency from pairs the voter answered more than once, and
uses it to choose how strongly votes should be trusted (the BT prior). It then
re-draws every vote from the fitted model several times and checks how much of
the order survives a refit (a parametric bootstrap).

Evidence and limits: docs/noisy_voters_and_cycles.md §5.1. Takes up to seconds
for very large albums, so run it off the UI thread.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple

import numpy as np

from core import bradley_terry
from core.reliability_calculator import ReliabilityCalculator

PRIORS = (1.0, 0.3, 0.1, 0.03)  # strongest (most cautious) first
MIN_REPEATS = 10                # below this, always use the strongest prior
CONFIDENCE_Z = 1.64             # one-sided 95% lower bound on the repeat rate
RESAMPLES = 10
RESAMPLE_TOLERANCE = 1e-3
MAX_ITERATIONS = 300            # weak priors converge slowly; stopping early errs towards caution
MAX_COMPARED_PAIRS = 200_000
TARGETS = (85, 94)              # see docs/reliability_thresholds.md


@dataclass(frozen=True)
class ReliabilityEstimate:
    reliability: float  # % of item pairs expected to be in the right order
    agreed: int         # repeated pairs answered as the first time
    repeats: int        # all repeated pairs
    votes: int          # votes the estimate is based on


def find_repeats(winners: Sequence[int], losers: Sequence[int]) -> Tuple[list, list, int]:
    """
    Find votes on pairs that were voted on before; votes must be oldest first.

    Each later vote is compared with the pair's first vote. A repeat directly
    after the same pair is ignored: older versions stored a double vote as two
    rows, which would look like a perfect repeat.

    Returns:
        (first items, second items, number answered as the first time)
    """
    first_winner = {}
    previous = None
    a, b, agreed = [], [], 0
    for winner, loser in zip(winners, losers):
        pair = (winner, loser) if winner < loser else (loser, winner)
        if pair not in first_winner:
            first_winner[pair] = winner
        elif pair != previous:
            a.append(winner)
            b.append(loser)
            agreed += first_winner[pair] == winner
        previous = pair
    return a, b, agreed


def _wilson_lower(successes: int, total: int, z: float = CONFIDENCE_Z) -> float:
    rate = successes / total
    centre = rate + z * z / (2 * total)
    margin = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total))
    return (centre - margin) / (1 + z * z / total)


def _win_probability(strength, a, b):
    return 1.0 / (1.0 + np.exp(strength[b] - strength[a]))


def estimate(winners: Sequence[int], losers: Sequence[int], n: int,
             weights: Optional[Sequence[float]] = None,
             min_repeats: int = MIN_REPEATS, seed: int = 0,
             cancelled: Callable[[], bool] = lambda: False) -> Optional[ReliabilityEstimate]:
    """
    Args:
        winners, losers: item indices (0..n-1) of each vote, oldest first
        n: number of items
        weights: vote weights (a double vote counts as two wins); default 1
        seed: fixed by default, so the same votes always give the same figure
        cancelled: checked between fits; returns None once it is true

    Returns:
        The estimate, or None if cancelled, without votes, or with fewer than two items
    """
    votes = len(winners)
    if n < 2 or votes == 0:
        return None
    repeat_a, repeat_b, agreed = find_repeats(winners, losers)
    winners = np.asarray(winners, dtype=np.int64)
    losers = np.asarray(losers, dtype=np.int64)
    weights = np.ones(votes) if weights is None else np.asarray(weights, dtype=float)

    # Use the most cautious prior that still explains how often the voter
    # repeats an answer; few repeats give a low bound, and so more caution.
    needed = _wilson_lower(agreed, len(repeat_a)) if len(repeat_a) >= min_repeats else 0.0
    strength = None
    for prior in PRIORS:
        if cancelled():
            return None
        strength = bradley_terry.fit(winners, losers, n, weights=weights, initial=strength,
                                     prior=prior, tol=1e-5, max_iterations=MAX_ITERATIONS)
        if needed == 0.0:
            break
        p = _win_probability(strength, repeat_a, repeat_b)
        if np.mean(p ** 2 + (1 - p) ** 2) >= needed:
            break

    rng = np.random.default_rng(seed)
    if n * (n - 1) // 2 <= MAX_COMPARED_PAIRS:
        x, y = np.triu_indices(n, 1)
    else:
        x = rng.integers(0, n, MAX_COMPARED_PAIRS)
        y = (x + rng.integers(1, n, MAX_COMPARED_PAIRS)) % n
    order = np.sign(strength[x] - strength[y])

    p_win = _win_probability(strength, winners, losers)
    kept = 0.0
    for _ in range(RESAMPLES):
        if cancelled():
            return None
        same = rng.random(votes) < p_win
        resampled = bradley_terry.fit(
            np.where(same, winners, losers), np.where(same, losers, winners), n,
            weights=weights, initial=strength, prior=prior,
            tol=RESAMPLE_TOLERANCE, max_iterations=MAX_ITERATIONS)
        # 1 = same order, 0 = reversed, 0.5 = tied (e.g. items without votes)
        kept += np.mean(order * np.sign(resampled[x] - resampled[y])) / 2 + 0.5
    return ReliabilityEstimate(float(100.0 * kept / RESAMPLES), int(agreed), len(repeat_a), votes)


def summarize(n: int, votes: int, rating_system: str,
              current: Optional[ReliabilityEstimate]) -> Tuple[float, Optional[int], int]:
    """
    What to show for an album: (reliability %, next target %, votes to it).

    The figure is the lower of the estimate and the vote-count curve, so
    neither can push it up on its own. The target is None once 94% is reached.
    """
    curve = ReliabilityCalculator.calculate_reliability(n, votes, rating_system)
    shown = min(curve, current.reliability) if current else curve
    target = next((t for t in TARGETS if shown < t), None)
    if target is None or n < 2:
        return shown, None, 0
    needed = ReliabilityCalculator.calculate_required_votes(n, target, rating_system)
    if current:
        # The remaining error shrinks roughly with the square root of the votes
        needed = max(needed, math.ceil(current.votes * ((100 - current.reliability) / (100 - target)) ** 2))
    return shown, target, max(0, needed - votes)
