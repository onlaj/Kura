"""
Cost of the countermeasures proposed in docs/noisy_voters_and_cycles.md at
large album sizes (hundreds to thousands of items, tens of thousands of votes).

Measures, on synthetic vote histories shaped like production pairing
(rating-nearby opponents) and, for contrast, uniformly random pairs:

  - sparse Bradley-Terry fit (Zermelo/MM vs Newman 2023 iteration),
    cold start and warm start after new votes
  - parametric bootstrap reliability (20 resamples)
  - loading votes from SQLite and writing scores back
  - the existing Glicko-2 full replay (_recalculate_glicko2 equivalent),
    as a reference for what users already wait for

Run from the repo root:  python tests/benchmark_fix_costs.py
"""
from __future__ import annotations

import math
import os
import sqlite3
import sys
import time
import tracemalloc

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.glicko2 import Glicko2Rating  # noqa: E402

TOL = 1e-6        # max |Δ log-strength| between iterations
MAX_ITERS = 20000
PRIOR = 1.0       # virtual win + loss against a strength-1 item


# ---------------------------------------------------------------------------
# Synthetic vote histories
# ---------------------------------------------------------------------------

def make_votes(n: int, n_votes: int, pairing: str, seed: int = 0):
    """
    Returns winner/loser index arrays. 'local' mimics production: after one
    warm-up round of random pairs, opponents are rank-neighbours (within ~1%
    of the album, at least 3 places), which yields a long, thin comparison
    graph -- the slow case for iterative BT solvers.
    """
    rng = np.random.default_rng(seed)
    from statistics import NormalDist
    nd = NormalDist()
    theta = 1.5 * np.array([nd.inv_cdf(1 - (i + 0.5) / n) for i in range(n)])
    a = rng.integers(0, n, n_votes)
    if pairing == "random":
        b = rng.integers(0, n - 1, n_votes)
        b[b >= a] += 1
    else:
        width = max(3, n // 100)
        off = rng.integers(1, width + 1, n_votes) * rng.choice([-1, 1], n_votes)
        b = np.clip(a + off, 0, n - 1)
        b[b == a] = np.where(a[b == a] == 0, 1, a[b == a] - 1)
        warm = min(n, n_votes)
        rb = rng.integers(0, n - 1, warm)
        rb[rb >= a[:warm]] += 1
        b[:warm] = rb
    p = 1 / (1 + np.exp(-(theta[a] - theta[b])))
    a_wins = rng.random(n_votes) < p
    return np.where(a_wins, a, b), np.where(a_wins, b, a)


def aggregate(winners, losers, n):
    """Collapse votes into distinct pairs: (i, j, wins_i, wins_j), i < j."""
    i = np.minimum(winners, losers)
    j = np.maximum(winners, losers)
    key = i.astype(np.int64) * n + j
    uniq, inv = np.unique(key, return_inverse=True)
    wi = np.bincount(inv, weights=(winners == i), minlength=len(uniq))
    wj = np.bincount(inv, weights=(winners == j), minlength=len(uniq))
    return (uniq // n).astype(np.int64), (uniq % n).astype(np.int64), wi, wj


# ---------------------------------------------------------------------------
# Sparse BT solvers (O(distinct pairs) memory and work per iteration)
# ---------------------------------------------------------------------------

def bt_zermelo(I, J, WI, WJ, n, p0=None):
    p = np.ones(n) if p0 is None else p0.copy()
    wins = np.bincount(I, WI, n) + np.bincount(J, WJ, n) + PRIOR
    N = WI + WJ
    for it in range(1, MAX_ITERS + 1):
        t = N / (p[I] + p[J])
        denom = np.bincount(I, t, n) + np.bincount(J, t, n) + 2 * PRIOR / (p + 1)
        new = wins / denom
        new /= math.exp(np.log(new).mean())
        if np.max(np.abs(np.log(new) - np.log(p))) < TOL:
            return np.log(new), it
        p = new
    return np.log(p), MAX_ITERS


def bt_newman(I, J, WI, WJ, n, p0=None):
    """Newman (2023, JMLR) iteration: same fixed point, much faster."""
    p = np.ones(n) if p0 is None else p0.copy()
    change = np.zeros(n)
    for it in range(1, MAX_ITERS + 1):
        s = p[I] + p[J]
        num = (np.bincount(I, WI * p[J] / s, n) + np.bincount(J, WJ * p[I] / s, n)
               + PRIOR * 1.0 / (p + 1))
        den = (np.bincount(I, WJ / s, n) + np.bincount(J, WI / s, n)
               + PRIOR / (p + 1))
        new = num / den
        new /= math.exp(np.log(new).mean())
        previous, change = change, np.log(new) - np.log(p)
        if change @ previous < 0:  # flipping between two answers; see core/bradley_terry.py
            change = change / 2
            new = p * np.exp(change)
        if np.max(np.abs(change)) < TOL:
            return np.log(new), it
        p = new
    return np.log(p), MAX_ITERS


def sampled_concordance(beta_a, beta_b, rng, pairs=200_000):
    n = len(beta_a)
    x = rng.integers(0, n, pairs)
    y = rng.integers(0, n, pairs)
    m = x != y
    x, y = x[m], y[m]
    return 100.0 * np.mean((beta_a[x] > beta_a[y]) == (beta_b[x] > beta_b[y]))


def bootstrap(I, J, WI, WJ, n, beta, reps=20, seed=0):
    rng = np.random.default_rng(seed)
    p_win = 1 / (1 + np.exp(-(beta[I] - beta[J])))
    N = (WI + WJ).astype(int)
    p0 = np.exp(beta)
    vals, iters = [], []
    for _ in range(reps):
        wi = rng.binomial(N, p_win).astype(float)
        b, it = bt_newman(I, J, wi, N - wi, n, p0=p0)
        iters.append(it)
        vals.append(sampled_concordance(beta, b, rng))
    return float(np.mean(vals)), int(np.mean(iters))


# ---------------------------------------------------------------------------
# Reference: existing full Glicko-2 replay
# ---------------------------------------------------------------------------

def glicko_replay_seconds_per_vote(sample=3000):
    rng = np.random.default_rng(1)
    mu = np.full(500, 1200.0)
    phi = np.full(500, 350.0)
    sig = np.full(500, 0.06)
    t = time.perf_counter()
    for _ in range(sample):
        w, l = rng.choice(500, 2, replace=False)
        r = Glicko2Rating(mu[w], phi[w], sig[w], mu[l], phi[l], sig[l], 1.0, 0.0).get_new_ratings()
        mu[w], phi[w], sig[w] = r["a"]["mu"], r["a"]["phi"], r["a"]["sigma"]
        mu[l], phi[l], sig[l] = r["b"]["mu"], r["b"]["phi"], r["b"]["sigma"]
    return (time.perf_counter() - t) / sample


# ---------------------------------------------------------------------------
# SQLite I/O
# ---------------------------------------------------------------------------

def sqlite_io(winners, losers, n):
    conn = sqlite3.connect(":memory:")
    c = conn.cursor()
    c.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, album_id INT, bt_score REAL)")
    c.execute("CREATE TABLE votes (id INTEGER PRIMARY KEY, winner_id INT, loser_id INT, "
              "album_id INT, weight INT DEFAULT 1)")
    c.execute("CREATE INDEX idx_votes_album ON votes (album_id)")
    c.executemany("INSERT INTO media (id, album_id) VALUES (?, 1)", [(i,) for i in range(n)])
    c.executemany("INSERT INTO votes (winner_id, loser_id, album_id) VALUES (?, ?, 1)",
                  zip(winners.tolist(), losers.tolist()))
    conn.commit()
    t = time.perf_counter()
    rows = c.execute("SELECT winner_id, loser_id, weight FROM votes WHERE album_id = 1").fetchall()
    arr = np.array(rows, dtype=np.int64)
    t_load = time.perf_counter() - t
    scores = np.random.default_rng(0).standard_normal(n)
    t = time.perf_counter()
    c.execute("BEGIN")
    c.executemany("UPDATE media SET bt_score = ? WHERE id = ?", zip(scores.tolist(), range(n)))
    c.execute("COMMIT")
    t_write = time.perf_counter() - t
    conn.close()
    return t_load, t_write, len(arr)


# ---------------------------------------------------------------------------

def ms(s):
    return f"{s * 1000:.0f} ms" if s < 10 else f"{s:.0f} s"


def main():
    sizes = [(200, 2_000), (200, 6_000), (1000, 10_000), (1000, 30_000),
             (5000, 50_000), (5000, 150_000)]
    g_per_vote = glicko_replay_seconds_per_vote()
    print(f"Glicko-2 replay: {g_per_vote * 1e6:.0f} µs per vote\n")

    print("| Items | Votes | Pairing | Distinct pairs | Zermelo cold | Newman cold | "
          "Newman warm (+1 vote) | Newman warm (+100 votes) | Bootstrap ×20 | "
          "SQLite load + write | Glicko replay (today) | Peak memory |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for n, v in sizes:
        for pairing in ("local", "random"):
            w, l = make_votes(n, v, pairing)
            I, J, WI, WJ = aggregate(w, l, n)

            tracemalloc.start()
            t = time.perf_counter()
            bz, itz = bt_zermelo(I, J, WI, WJ, n)
            tz = time.perf_counter() - t
            t = time.perf_counter()
            bn, itn = bt_newman(I, J, WI, WJ, n)
            tn = time.perf_counter() - t
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            agree = sampled_concordance(bz, bn, np.random.default_rng(0))

            # warm start: fit without the last k votes, then add them
            warm = {}
            for k in (1, 100):
                I0, J0, WI0, WJ0 = aggregate(w[:-k], l[:-k], n)
                b0, _ = bt_newman(I0, J0, WI0, WJ0, n)
                t = time.perf_counter()
                _, itw = bt_newman(I, J, WI, WJ, n, p0=np.exp(b0))
                warm[k] = (time.perf_counter() - t, itw)

            t = time.perf_counter()
            est, itb = bootstrap(I, J, WI, WJ, n, bn)
            tb = time.perf_counter() - t

            t_load, t_write, _ = sqlite_io(w, l, n)

            print(f"| {n} | {v:,} | {pairing} | {len(I):,} | {ms(tz)} ({itz} it) | "
                  f"{ms(tn)} ({itn} it) | {ms(warm[1][0])} ({warm[1][1]} it) | "
                  f"{ms(warm[100][0])} ({warm[100][1]} it) | {ms(tb)} (~{itb} it each) | "
                  f"{ms(t_load)} + {ms(t_write)} | {ms(g_per_vote * v)} | "
                  f"{peak / 1e6:.1f} MB |")
            assert agree > 99.9, f"solvers disagree: {agree:.2f}%"


if __name__ == "__main__":
    main()
