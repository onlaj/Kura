"""
Bradley-Terry ranking from the full vote history.

Unlike Elo/Glicko, the fit does not depend on the order of the votes, so the
same history always gives the same ranking, and deleting votes needs no
replay. See docs/noisy_voters_and_cycles.md §5.2 for the evidence and §5.8
for the cost at large album sizes.

Model: P(i beats j) = p_i / (p_i + p_j). Each item gets PRIOR virtual wins and
losses against a virtual item of strength 1, which keeps unbeaten / winless
items finite and shrinks items with few votes towards the middle. Solved with
the Newman (2023, JMLR) iteration on the list of distinct voted pairs, so work
and memory grow with the number of pairs, not with n^2.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

import numpy as np

PRIOR = 1.0
TOLERANCE = 1e-6        # max change in log-strength between iterations
MAX_ITERATIONS = 5000   # orderings settle long before this
# Log-strength -> rating points on the Elo/Glicko logistic scale
# (P = 1 / (1 + 10^(-Δ/400)) = logistic(Δ · ln10 / 400)).
RATING_SCALE = 400.0 / math.log(10.0)
RATING_CENTER = 1200.0


def fit(winners: Sequence[int], losers: Sequence[int], n: int,
        weights: Optional[Sequence[float]] = None,
        initial: Optional[np.ndarray] = None,
        prior: float = PRIOR, tol: float = TOLERANCE,
        max_iterations: int = MAX_ITERATIONS) -> np.ndarray:
    """
    Fit log-strengths for items 0..n-1.

    Args:
        winners, losers: item indices of each vote
        n: number of items (items without votes get strength from the prior)
        weights: vote weights (a double vote counts as two wins); default 1
        initial: starting log-strengths (warm start), e.g. the previous fit
        prior: virtual wins and losses per item against a strength-1 item

    Returns:
        log-strengths with mean 0 (higher is better)
    """
    if n == 0:
        return np.zeros(0)
    winners = np.asarray(winners, dtype=np.int64)
    losers = np.asarray(losers, dtype=np.int64)
    w = np.ones(len(winners)) if weights is None else np.asarray(weights, dtype=float)

    p = np.ones(n) if initial is None else np.exp(np.asarray(initial, dtype=float) - np.mean(initial))
    if len(winners) == 0:
        return np.zeros(n)

    # Collapse votes into distinct pairs (i < j) with win totals for each side
    i = np.minimum(winners, losers)
    j = np.maximum(winners, losers)
    keys, inverse = np.unique(i * n + j, return_inverse=True)
    I, J = keys // n, keys % n
    WI = np.bincount(inverse, weights=w * (winners == i), minlength=len(keys))
    WJ = np.bincount(inverse, weights=w * (winners == j), minlength=len(keys))

    change = np.zeros(n)
    for _ in range(max_iterations):
        s = p[I] + p[J]
        num = (np.bincount(I, WI * p[J] / s, n) + np.bincount(J, WJ * p[I] / s, n)
               + prior / (p + 1.0))
        den = (np.bincount(I, WJ / s, n) + np.bincount(J, WI / s, n)
               + prior / (p + 1.0))
        new = num / den
        new /= math.exp(np.log(new).mean())
        previous, change = change, np.log(new) - np.log(p)
        if change @ previous < 0:
            # The step reversed direction. All items are updated at once, so
            # many consistent votes can make the iteration flip between two
            # wrong answers forever; meeting halfway makes it settle.
            change = change / 2
            new = p * np.exp(change)
        converged = np.max(np.abs(change)) < tol
        p = new
        if converged:
            break
    return np.log(p)


def to_rating(log_strength: np.ndarray) -> np.ndarray:
    """Log-strengths -> rating points centred on 1200 (Elo/Glicko scale)."""
    return RATING_CENTER + RATING_SCALE * np.asarray(log_strength, dtype=float)


def from_rating(rating: np.ndarray) -> np.ndarray:
    """Rating points -> log-strengths (inverse of to_rating), for warm starts."""
    return (np.asarray(rating, dtype=float) - RATING_CENTER) / RATING_SCALE
