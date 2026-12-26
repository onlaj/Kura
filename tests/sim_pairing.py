"""
Simulation mirror of production pairing (Database.get_pair_for_voting).

Shared by the reliability simulations so they all measure the same pairing
that the app actually uses:

  Primary item
    - Elo:    least votes, random tie-break
    - Glicko: highest phi (RD), then least votes, random tie-break
    - Items from the previous pair are excluded.

  Opponent
    - Previous-pair items and the primary are excluded.
    - Someone new: for max_diff in (100, 200, unlimited), the nearest rating
      within max_diff (tie-break as above).
    - If the primary has nobody new to meet, Glicko albums switch to the
      least-voted primary. If that one has nobody new either, the nearest
      rating among opponents met at most MAX_EXTRA_MEETINGS times more often
      than the least-met one.
"""
from __future__ import annotations

import random
from collections import Counter
from typing import Callable, Optional, Sequence, Tuple, TypeVar

from db.database import MAX_EXTRA_MEETINGS

T = TypeVar("T")


class PairingState:
    """Per-simulation pairing memory: meetings per pair and the previous pair."""

    def __init__(self):
        self.met: Counter = Counter()
        self.last: Tuple[int, ...] = ()

    @staticmethod
    def edge(a, b) -> Tuple[int, int]:
        return (min(a.id, b.id), max(a.id, b.id))

    def record(self, a, b) -> None:
        self.met[self.edge(a, b)] += 1
        self.last = (a.id, b.id)


def pick_production_pair(
    medias: Sequence[T],
    state: PairingState,
    rating: Callable[[T], float],
    phi: Optional[Callable[[T], float]] = None,
) -> Tuple[T, T]:
    """
    Pick a pair the way production does and record it in ``state``.

    Args:
        medias: all items in the album
        state: pairing memory (meetings per pair, previous pair)
        rating: rating used for the nearby window (Elo rating or Glicko mu)
        phi: Glicko RD accessor; pass None for Elo albums
    """
    def tiebreak(m):
        if phi is None:
            return (m.vote_count, random.random())
        return (-phi(m), m.vote_count, random.random())

    # Primary: exclude previous pair when that leaves anything to choose from.
    pool = [m for m in medias if m.id not in state.last] or list(medias)
    a = min(pool, key=tiebreak)

    def opponents(first):
        return ([m for m in medias if m is not first and m.id not in state.last]
                or [m for m in medias if m is not first])

    def new_opponent(first):
        new = [m for m in opponents(first) if not state.met[state.edge(first, m)]]
        # The nearest within a window is the nearest overall, so no windows here
        return min(new, key=lambda m: (abs(rating(m) - rating(first)),) + tiebreak(m)) if new else None

    b = new_opponent(a)
    if b is None and phi is not None:
        a = min(pool, key=lambda m: (m.vote_count, random.random()))
        b = new_opponent(a)
    if b is None:
        others = opponents(a)
        limit = min(state.met[state.edge(a, m)] for m in others) + MAX_EXTRA_MEETINGS
        b = min((m for m in others if state.met[state.edge(a, m)] <= limit),
                key=lambda m: (abs(rating(m) - rating(a)), random.random()))

    state.record(a, b)
    return a, b
