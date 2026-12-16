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
    - For avoid_rematches in (True, False):
          for max_diff in (100, 200, unlimited):
              nearest rating within max_diff (tie-break as above)
      i.e. the search widens the rating window *before* accepting a rematch.
"""
from __future__ import annotations

import random
from typing import Callable, Optional, Sequence, Set, Tuple, TypeVar

T = TypeVar("T")


class PairingState:
    """Per-simulation pairing memory: compared edges and the previous pair."""

    def __init__(self):
        self.seen: Set[Tuple[int, int]] = set()
        self.last: Tuple[int, ...] = ()

    @staticmethod
    def edge(a, b) -> Tuple[int, int]:
        return (min(a.id, b.id), max(a.id, b.id))

    def record(self, a, b) -> None:
        self.seen.add(self.edge(a, b))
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
        state: pairing memory (seen edges, previous pair)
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

    others = [m for m in medias if m is not a and m.id not in state.last]
    if not others:
        others = [m for m in medias if m is not a]

    a_rating = rating(a)
    b = None
    for avoid_rematches in (True, False):
        for max_diff in (100, 200, None):
            candidates = others
            if max_diff is not None:
                candidates = [m for m in candidates if abs(rating(m) - a_rating) <= max_diff]
            if avoid_rematches:
                candidates = [m for m in candidates if state.edge(a, m) not in state.seen]
            if candidates:
                b = min(candidates, key=lambda m: (abs(rating(m) - a_rating),) + tiebreak(m))
                break
        if b is not None:
            break

    state.record(a, b)
    return a, b
