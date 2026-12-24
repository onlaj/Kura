"""
Noisy-voter and Condorcet-cycle simulations for docs/noisy_voters_and_cycles.md.

Every earlier reliability simulation assumed a perfectly consistent voter (the
objectively better item always wins). This script relaxes that assumption:

  Voters (all defined by a pairwise win-probability matrix P[i, j]):
    - deterministic   : the better item always wins (baseline from v4 docs)
    - bt_low/med/high : Bradley-Terry noise, P(i beats j) = logistic(θi - θj),
                        θ = normal quantiles scaled by a spread parameter
    - cyc_tight_*     : consistent voter with planted 3-cycles among
                        rank-adjacent items (A>B>C but C beats A)
    - cyc_wide        : planted 3-cycles spanning wider rank gaps
    - mood_rho*       : "mood" voter judging by one of 3 criteria at random;
                        majority preferences contain genuine Condorcet cycles

  Rating methods (each run with its own production pairing, as in the app):
    - elo_dyn   : production Dynamic Elo (K 32 -> 16 at calculated 85%)
    - elo_k16 / elo_k32 : fixed K
    - elo_decay : proposed per-item decaying K
    - glicko    : production Glicko-2 (tau = 1.0, high-phi primary pairing)
    - glicko_t03: Glicko-2 with tau = 0.3
    - "+bt"     : offline Bradley-Terry MLE refit on the same vote history

Run from the repo root:  python tests/simulate_noisy_voters.py
Writes PNGs into docs/ and prints all tables used by the doc.
"""
from __future__ import annotations

import math
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from core.elo import Rating  # noqa: E402
from core.glicko2 import Glicko2Rating  # noqa: E402
from core.reliability_calculator import ReliabilityCalculator  # noqa: E402
from sim_pairing import PairingState, pick_production_pair  # noqa: E402

DOCS_DIR = os.path.join(os.path.dirname(__file__), "..", "docs")
SEEDS = [42, 123, 456, 508, 749, 862, 911, 1337]
CHECK_EVERY = 25
BOOT_AT = (250, 500, 1000, 1500)
BOOT_REPS = 20
_erf = np.vectorize(math.erf)


def norm_cdf(x: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + _erf(x / math.sqrt(2.0)))


# ---------------------------------------------------------------------------
# Voters
# ---------------------------------------------------------------------------

def normal_quantiles(n: int) -> np.ndarray:
    """Deterministic standard-normal quantiles, best item first (index 0)."""
    from statistics import NormalDist
    nd = NormalDist()
    return np.array([nd.inv_cdf(1 - (i + 0.5) / n) for i in range(n)])


class Voter:
    """P[i, j] = probability that item i beats item j. Item 0 is 'best'."""

    def __init__(self, name: str, P: np.ndarray, truth: Optional[np.ndarray] = None,
                 cycle_items: Optional[set] = None, excluded_pairs: Optional[set] = None):
        self.name = name
        self.P = P
        self.n = P.shape[0]
        # truth: reference rank of each item (0 = best) when a linear truth exists
        self.truth = truth
        self.cycle_items = cycle_items or set()
        # pairs with no meaningful truth (inside a planted cycle)
        self.excluded_pairs = excluded_pairs or set()
        self.best_order = self._best_order()
        self.best_agreement = self.predictive_agreement(self.best_order)

    def vote(self, a: int, b: int, rng: random.Random) -> Tuple[int, int]:
        return (a, b) if rng.random() < self.P[a, b] else (b, a)

    # -- metrics -----------------------------------------------------------
    def predictive_agreement(self, order: np.ndarray) -> float:
        """Expected % of fresh votes (uniform random pair) the order predicts."""
        pos = np.empty(self.n, dtype=int)
        pos[order] = np.arange(self.n)
        above = pos[:, None] < pos[None, :]
        return 100.0 * float((self.P * above).sum()) / (self.n * (self.n - 1) / 2)

    def _best_order(self) -> np.ndarray:
        """Order maximising predictive agreement (exact when a truth exists)."""
        if self.truth is not None and not self.excluded_pairs:
            return np.argsort(self.truth)
        start = np.argsort(self.truth) if self.truth is not None else \
            np.argsort(-self.P.sum(axis=1))
        return local_search_order(self.P, list(start))


def local_search_order(P: np.ndarray, order: List[int]) -> np.ndarray:
    """Insertion local search maximising sum_{a before b} P[a, b]."""
    improved = True
    while improved:
        improved = False
        for x in list(order):
            rest = [y for y in order if y != x]
            r = np.array(rest)
            before = np.concatenate(([0.0], np.cumsum(P[r, x])))          # y above x
            after = np.concatenate((np.cumsum(P[x, r][::-1])[::-1], [0.0]))  # x above y
            contrib = before + after
            cur = order.index(x)  # reinserting here restores the current order
            best = int(np.argmax(contrib))
            if contrib[best] > contrib[cur] + 1e-12:
                rest.insert(best, x)
                order = rest
                improved = True
    return np.array(order)


def make_deterministic(n: int) -> Voter:
    idx = np.arange(n)
    P = (idx[:, None] < idx[None, :]).astype(float)
    return Voter("deterministic", P, truth=idx.copy())


def make_bt(n: int, spread: float, name: str) -> Voter:
    theta = spread * normal_quantiles(n)
    P = 1.0 / (1.0 + np.exp(-(theta[:, None] - theta[None, :])))
    np.fill_diagonal(P, 0.0)
    return Voter(name, P, truth=np.arange(n))


def make_planted_cycles(n: int, gap: int, fraction: float, name: str, seed: int = 7) -> Voter:
    """Consistent voter, except chosen triples (A>B>C by truth) have C beat A."""
    idx = np.arange(n)
    P = (idx[:, None] < idx[None, :]).astype(float)
    triples = []
    block = 3 * gap
    for start in range(0, n - block + 1, block):
        for j in range(gap):
            triples.append((start + j, start + j + gap, start + j + 2 * gap))
    rng = random.Random(seed)
    rng.shuffle(triples)
    chosen = triples[: int(round(fraction * len(triples)))]
    cycle_items, excluded = set(), set()
    for a, b, c in chosen:
        P[c, a], P[a, c] = 1.0, 0.0
        cycle_items.update((a, b, c))
        for x, y in ((a, b), (b, c), (a, c)):
            excluded.add((x, y))
    v = Voter(name, P, truth=idx.copy(), cycle_items=cycle_items, excluded_pairs=excluded)
    v.n_cycles = len(chosen)
    return v


def make_mood(n: int, rho: float, name: str, seed: int = 11) -> Voter:
    """Each vote judges by one of 3 criteria (uniformly at random)."""
    rng = np.random.default_rng(seed)
    g = rng.standard_normal(n)
    attrs = rho * g[:, None] + math.sqrt(1 - rho ** 2) * rng.standard_normal((n, 3))
    # relabel so item 0 has the highest general quality g
    order = np.argsort(-g)
    attrs, g = attrs[order], g[order]
    better = (attrs[:, None, :] > attrs[None, :, :]).sum(axis=2)
    P = better / 3.0
    np.fill_diagonal(P, 0.0)
    return Voter(name, P, truth=None)


def cyclic_triads(P: np.ndarray) -> Tuple[int, float]:
    """Cyclic triads of the majority tournament (Kendall & Babington Smith)."""
    n = P.shape[0]
    s = (P > 0.5).sum(axis=1)
    total = n * (n - 1) * (n - 2) // 6
    c = total - int(sum(k * (k - 1) // 2 for k in s))
    return c, 100.0 * c / total


# ---------------------------------------------------------------------------
# Offline Bradley-Terry MLE (Hunter 2004 MM, weak prior)
# ---------------------------------------------------------------------------

def fit_bt(W: np.ndarray, prior: float = 1.0, iters: int = 300) -> Tuple[np.ndarray, np.ndarray]:
    """
    W[i, j] = times i beat j. Prior: each item gets `prior` virtual wins and
    losses against a virtual item of strength 1. Returns (log-strength, var).
    """
    n = W.shape[0]
    N = W + W.T
    wins = W.sum(axis=1) + prior
    p = np.ones(n)
    for _ in range(iters):
        denom = (N / (p[:, None] + p[None, :])).sum(axis=1) + 2 * prior / (p + 1.0)
        p_new = wins / denom
        p_new /= math.exp(np.log(p_new).mean())
        if np.max(np.abs(p_new - p)) < 1e-9:
            p = p_new
            break
        p = p_new
    pp = p[:, None] * p[None, :] / (p[:, None] + p[None, :]) ** 2
    info = (N * pp).sum(axis=1) + 2 * prior * p / (p + 1.0) ** 2
    return np.log(p), 1.0 / info


def bootstrap_concordance(W: np.ndarray, beta: np.ndarray, reps: int, seed: int) -> float:
    """
    Parametric bootstrap: resample every observed pair's outcomes from the
    fitted BT model, refit, and measure how often pairs keep their order.
    """
    rng = np.random.default_rng(seed)
    n = len(beta)
    N = W + W.T
    iu = np.triu_indices(n, 1)
    p = 1.0 / (1.0 + np.exp(-(beta[:, None] - beta[None, :])))
    base = beta[:, None] > beta[None, :]
    vals = []
    for _ in range(reps):
        wins = rng.binomial(N[iu].astype(int), p[iu])
        Wb = np.zeros((n, n))
        Wb[iu] = wins
        Wb[iu[1], iu[0]] = N[iu] - wins
        b, _ = fit_bt(Wb, iters=150)
        same = base == (b[:, None] > b[None, :])
        vals.append(same[iu].mean())
    return 100.0 * float(np.mean(vals))


def estimated_concordance(mean: np.ndarray, var: np.ndarray) -> float:
    """Model-based estimate of % pairs ordered correctly (posterior overlap)."""
    d = np.abs(mean[:, None] - mean[None, :])
    s = np.sqrt(var[:, None] + var[None, :])
    iu = np.triu_indices(len(mean), 1)
    return 100.0 * float(norm_cdf(d[iu] / s[iu]).mean())


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

class Item:
    __slots__ = ("id", "elo", "mu", "phi", "sigma", "vote_count")

    def __init__(self, i: int):
        self.id = i
        self.elo = 1000.0
        self.mu = 1200.0
        self.phi = 350.0
        self.sigma = 0.06
        self.vote_count = 0


class GlickoTau03(Glicko2Rating):
    TAU = 0.3


class NoRematchMemory(PairingState):
    """Pairing that still excludes the previous pair but never avoids rematches."""

    def record(self, a, b) -> None:
        self.last = (a.id, b.id)


def concordance_ref(ref: np.ndarray, order: np.ndarray) -> float:
    """% of pairs whose order matches a reference ranking (ref[i] = rank)."""
    n = len(ref)
    pos = np.empty(n, dtype=int)
    pos[order] = np.arange(n)
    better = ref[:, None] < ref[None, :]
    return 100.0 * (better & (pos[:, None] < pos[None, :])).sum() / better.sum()


def concordance(voter: Voter, order: np.ndarray) -> float:
    """% of truth pairs ordered correctly (pairs inside planted cycles excluded)."""
    n = voter.n
    pos = np.empty(n, dtype=int)
    pos[order] = np.arange(n)
    t = voter.truth
    better = t[:, None] < t[None, :]
    correct = better & (pos[:, None] < pos[None, :])
    if voter.excluded_pairs:
        mask = np.ones((n, n), dtype=bool)
        for x, y in voter.excluded_pairs:
            mask[x, y] = mask[y, x] = False
        return 100.0 * correct[mask].sum() / better[mask].sum()
    return 100.0 * correct.sum() / better.sum()


def run(args) -> dict:
    voter, method, n_votes, seed, rematch_avoid = args
    rng = random.Random(seed)
    random.seed(seed)  # sim_pairing uses the global RNG for tie-breaks
    n = voter.n
    items = [Item(i) for i in range(n)]
    rng.shuffle(items)
    by_id = {it.id: it for it in items}
    state = PairingState() if rematch_avoid else NoRematchMemory()
    W = np.zeros((n, n))
    glicko_cls = GlickoTau03 if method == "glicko_t03" else Glicko2Rating
    is_glicko = method.startswith("glicko")

    curve = {k: [] for k in ("votes", "real", "pred", "bt_real", "bt_pred",
                             "calc", "calc_nophi", "est", "bt_est", "ranks",
                             "boot", "ref_real", "bt_ref_real")}

    for v in range(1, n_votes + 1):
        if is_glicko:
            a, b = pick_production_pair(items, state, rating=lambda m: m.mu, phi=lambda m: m.phi)
        else:
            a, b = pick_production_pair(items, state, rating=lambda m: m.elo)
        w_id, l_id = voter.vote(a.id, b.id, rng)
        w, l = by_id[w_id], by_id[l_id]
        W[w_id, l_id] += 1

        if is_glicko:
            upd = glicko_cls(w.mu, w.phi, w.sigma, l.mu, l.phi, l.sigma, 1.0, 0.0).get_new_ratings()
            w.mu, w.phi, w.sigma = upd["a"]["mu"], upd["a"]["phi"], upd["a"]["sigma"]
            l.mu, l.phi, l.sigma = upd["b"]["mu"], upd["b"]["phi"], upd["b"]["sigma"]
        elif method == "elo_decay":
            e_w = 1 / (1 + 10 ** ((l.elo - w.elo) / 400))
            k_w = max(6.0, 32.0 / (1 + w.vote_count / 10))
            k_l = max(6.0, 32.0 / (1 + l.vote_count / 10))
            w.elo += k_w * (1 - e_w)
            l.elo -= k_l * (1 - e_w)
        else:
            if method == "elo_dyn":
                rel = ReliabilityCalculator.calculate_reliability(n, v, "elo")
                k = 32 if rel < 85 else 16
            else:
                k = 16 if method == "elo_k16" else 32
            new = Rating(w.elo, l.elo, Rating.WIN, Rating.LOST, k).get_new_ratings()
            w.elo, l.elo = new["a"], new["b"]
        w.vote_count += 1
        l.vote_count += 1

        if v % CHECK_EVERY == 0:
            if is_glicko:
                score = np.array([by_id[i].mu for i in range(n)])
                phis = np.array([by_id[i].phi for i in range(n)])
                curve["calc"].append(ReliabilityCalculator.calculate_reliability(
                    n, v, "glicko2", mean_phi=float(phis.mean())))
                curve["est"].append(estimated_concordance(score, phis ** 2))
                curve["calc_nophi"].append(ReliabilityCalculator.calculate_reliability(n, v, "glicko2"))
            else:
                score = np.array([by_id[i].elo for i in range(n)])
                curve["calc"].append(ReliabilityCalculator.calculate_reliability(n, v, "elo"))
            order = np.argsort(-score)
            beta, var = fit_bt(W)
            bt_order = np.argsort(-beta)
            curve["votes"].append(v)
            curve["pred"].append(voter.predictive_agreement(order))
            curve["bt_pred"].append(voter.predictive_agreement(bt_order))
            curve["bt_est"].append(estimated_concordance(beta, var))
            if voter.truth is not None:
                curve["real"].append(concordance(voter, order))
                curve["bt_real"].append(concordance(voter, bt_order))
            else:
                ref = np.empty(n, dtype=int)
                ref[voter.best_order] = np.arange(n)
                curve["ref_real"].append(concordance_ref(ref, order))
                curve["bt_ref_real"].append(concordance_ref(ref, bt_order))
            if v in BOOT_AT and voter.name.startswith(("det", "bt", "mood")) and rematch_avoid:
                curve["boot"].append(bootstrap_concordance(W, beta, BOOT_REPS, seed + v))
            pos = np.empty(n, dtype=int)
            pos[order] = np.arange(n)
            curve["ranks"].append(pos)

    final = {
        "mean_phi": float(np.mean([it.phi for it in items])) if is_glicko else None,
        "mean_sigma": float(np.mean([it.sigma for it in items])) if is_glicko else None,
        "W": W,
    }
    return {"voter": voter.name, "method": method, "seed": seed,
            "rematch_avoid": rematch_avoid, "curve": curve, "final": final}


# ---------------------------------------------------------------------------
# Analysis helpers
# ---------------------------------------------------------------------------

def mean_curve(runs: List[dict], key: str) -> np.ndarray:
    return np.mean([r["curve"][key] for r in runs], axis=0)


def first_cross(votes: List[int], series: np.ndarray, t: float) -> Optional[int]:
    for v, x in zip(votes, series):
        if x >= t:
            return v
    return None


def value_at(votes: List[int], series: np.ndarray, v: int) -> float:
    return float(series[votes.index(v)])


def churn(runs: List[dict], items: Optional[set] = None, tail: int = 20) -> float:
    """Mean |rank change| per item between checks over the last `tail` checks."""
    vals = []
    for r in runs:
        ranks = r["curve"]["ranks"][-tail - 1:]
        for prev, cur in zip(ranks, ranks[1:]):
            d = np.abs(cur - prev)
            if items is not None:
                sel = np.array(sorted(items))
                d = d[sel]
            vals.append(d.mean())
    return float(np.mean(vals))


def observed_cycle_stats(runs: List[dict], voter: Voter) -> Tuple[float, float, float]:
    """
    From the vote history: % of fully-observed triangles that are cyclic, the
    mean probability that a repeat vote confirms an edge inside a cyclic
    triangle, and the same for all observed edges.
    """
    pct, confirm_cyc, confirm_all = [], [], []
    n = voter.n
    for r in runs:
        W = r["final"]["W"]
        net = W - W.T
        D = net > 0  # D[i, j]: i beat j on balance
        obs = (W + W.T) > 0
        decided = obs & (net != 0)
        cyc = tri = 0
        cyc_edges = set()
        for i in range(n):
            for j in range(i + 1, n):
                if not decided[i, j]:
                    continue
                for k in range(j + 1, n):
                    if not (decided[i, k] and decided[j, k]):
                        continue
                    tri += 1
                    if (D[i, j] and D[j, k] and D[k, i]) or (D[j, i] and D[k, j] and D[i, k]):
                        cyc += 1
                        for x, y in ((i, j), (j, k), (i, k)):
                            cyc_edges.add((x, y) if D[x, y] else (y, x))
        pct.append(100.0 * cyc / tri if tri else 0.0)
        if cyc_edges:
            confirm_cyc.append(np.mean([voter.P[x, y] for x, y in cyc_edges]))
        all_edges = [(i, j) for i in range(n) for j in range(n) if D[i, j]]
        confirm_all.append(np.mean([voter.P[x, y] for x, y in all_edges]))
    return (float(np.mean(pct)),
            100.0 * float(np.mean(confirm_cyc)) if confirm_cyc else float("nan"),
            100.0 * float(np.mean(confirm_all)))


def fmt(x, nd=1):
    if x is None:
        return "—"
    if isinstance(x, float) and math.isnan(x):
        return "—"
    return f"{x:.{nd}f}" if isinstance(x, float) else str(x)


# ---------------------------------------------------------------------------
# Plotting (static PNGs; reference palette slots in fixed order)
# ---------------------------------------------------------------------------

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT = "#191919"
TEXT2 = "#666666"
GRID = "#e6e6e6"


def _style(ax, title, xlabel, ylabel):
    ax.set_title(title, color=TEXT, fontsize=11, loc="left")
    ax.set_xlabel(xlabel, color=TEXT2)
    ax.set_ylabel(ylabel, color=TEXT2)
    ax.grid(True, color=GRID, linewidth=0.8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=TEXT2)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    n = 50
    n_votes = 1500  # 30 votes per item; 1225 distinct pairs exist

    voters = {
        "deterministic": make_deterministic(n),
        "bt_low": make_bt(n, 3.0, "bt_low"),
        "bt_med": make_bt(n, 1.5, "bt_med"),
        "bt_high": make_bt(n, 0.75, "bt_high"),
        "cyc_tight_50": make_planted_cycles(n, 1, 0.5, "cyc_tight_50"),
        "cyc_tight_100": make_planted_cycles(n, 1, 1.0, "cyc_tight_100"),
        "cyc_wide": make_planted_cycles(n, 4, 1.0, "cyc_wide"),
        "mood_rho90": make_mood(n, 0.9, "mood_rho90"),
        "mood_rho60": make_mood(n, 0.6, "mood_rho60"),
        "mood_rho00": make_mood(n, 0.0, "mood_rho00"),
    }

    print("=== Voter models (n=50) ===")
    print("| Voter | Agreement with best order (all pairs) | Adjacent-pair agreement | Cyclic triads in majority tournament |")
    print("|---|---|---|---|")
    for name, vt in voters.items():
        o = vt.best_order
        adj = np.mean([vt.P[o[i], o[i + 1]] for i in range(n - 1)]) * 100
        c, cp = cyclic_triads(vt.P)
        print(f"| {name} | {vt.best_agreement:.1f}% | {adj:.1f}% | {c} ({cp:.1f}%) |")

    noise_methods = ["elo_dyn", "elo_k16", "elo_k32", "elo_decay", "glicko", "glicko_t03"]
    cycle_methods = ["elo_dyn", "glicko"]
    jobs = []
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high"):
        for m in noise_methods:
            for s in SEEDS:
                jobs.append((voters[vn], m, n_votes, s, True))
    for vn in ("cyc_tight_50", "cyc_tight_100", "cyc_wide", "mood_rho90", "mood_rho60", "mood_rho00"):
        for m in cycle_methods:
            for s in SEEDS:
                jobs.append((voters[vn], m, n_votes, s, True))
    # Rematch avoidance on/off under noise
    for vn in ("deterministic", "bt_med"):
        for m in ("elo_dyn", "glicko"):
            for s in SEEDS:
                jobs.append((voters[vn], m, n_votes, s, False))

    with ProcessPoolExecutor() as ex:
        results = list(ex.map(run, jobs, chunksize=2))

    def sel(vn, m, avoid=True):
        return [r for r in results if r["voter"] == vn and r["method"] == m
                and r["rematch_avoid"] == avoid]

    votes = results[0]["curve"]["votes"]
    marks = [250, 500, 1000, 1500]

    # ---- Table A: real reliability under noise ----------------------------
    print("\n=== A. Real reliability (% pairs vs latent truth) at vote counts, n=50 ===")
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high"):
        print(f"\n#### {vn}")
        print("| Method | @250 | @500 | @1000 | @1500 | Peak | Votes to 85% | Votes to 90% | Votes to 94% |")
        print("|---|---|---|---|---|---|---|---|---|")
        for m in noise_methods:
            rs = sel(vn, m)
            c = mean_curve(rs, "real")
            row = [fmt(value_at(votes, c, x)) for x in marks]
            print(f"| {m} | " + " | ".join(row) + f" | {c.max():.1f} | "
                  f"{fmt(first_cross(votes, c, 85))} | {fmt(first_cross(votes, c, 90))} | "
                  f"{fmt(first_cross(votes, c, 94))} |")
        for m in ("elo_dyn", "glicko"):
            c = mean_curve(sel(vn, m), "bt_real")
            row = [fmt(value_at(votes, c, x)) for x in marks]
            print(f"| {m}+bt | " + " | ".join(row) + f" | {c.max():.1f} | "
                  f"{fmt(first_cross(votes, c, 85))} | {fmt(first_cross(votes, c, 90))} | "
                  f"{fmt(first_cross(votes, c, 94))} |")

    # seed spread for key cells
    print("\n=== A2. Seed spread (min–max real reliability @1500) ===")
    for vn in ("bt_med", "bt_high"):
        for m in ("elo_dyn", "elo_decay", "glicko", "glicko_t03"):
            vals = [r["curve"]["real"][-1] for r in sel(vn, m)]
            print(f"{vn} {m}: {min(vals):.1f}–{max(vals):.1f} (mean {np.mean(vals):.1f})")
        for m in ("elo_dyn", "glicko"):
            vals = [r["curve"]["bt_real"][-1] for r in sel(vn, m)]
            print(f"{vn} {m}+bt: {min(vals):.1f}–{max(vals):.1f} (mean {np.mean(vals):.1f})")

    # ---- Table B: calculator vs real vs estimators ------------------------
    print("\n=== B. UI calculator vs real vs model-based estimates ===")
    print("| Voter | Method | Votes | UI calc | Real | Glicko φ-estimate | BT-estimate | BT real |")
    print("|---|---|---|---|---|---|---|---|")
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high"):
        for m in ("elo_dyn", "glicko"):
            rs = sel(vn, m)
            for x in (250, 500, 1500):
                calc = value_at(votes, mean_curve(rs, "calc"), x)
                real = value_at(votes, mean_curve(rs, "real"), x)
                est = value_at(votes, mean_curve(rs, "est"), x) if m == "glicko" else None
                bte = value_at(votes, mean_curve(rs, "bt_est"), x)
                btr = value_at(votes, mean_curve(rs, "bt_real"), x)
                print(f"| {vn} | {m} | {x} | {calc:.1f} | {real:.1f} | {fmt(est)} | {bte:.1f} | {btr:.1f} |")

    print("\n=== B2. Glicko final mean φ and σ ===")
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high", "cyc_tight_100", "mood_rho00"):
        for m in ("glicko", "glicko_t03") if vn.startswith(("det", "bt")) else ("glicko",):
            rs = sel(vn, m)
            print(f"{vn} {m}: mean φ={np.mean([r['final']['mean_phi'] for r in rs]):.1f}, "
                  f"mean σ={np.mean([r['final']['mean_sigma'] for r in rs]):.4f}")

    print("\n=== B3. Bootstrap stability estimate vs real (reference = truth, or best order for mood) ===")
    print("| Voter | Method | Votes | UI calc | Glicko calc without φ blend | Bootstrap estimate | Real (system order) | Real (BT order) |")
    print("|---|---|---|---|---|---|---|---|")
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high", "mood_rho60", "mood_rho00"):
        for m in ("elo_dyn", "glicko"):
            rs = sel(vn, m)
            boot = np.mean([r["curve"]["boot"] for r in rs], axis=0)
            rk, bk = ("real", "bt_real") if voters[vn].truth is not None else ("ref_real", "bt_ref_real")
            for i, x in enumerate(BOOT_AT):
                calc = value_at(votes, mean_curve(rs, "calc"), x)
                nophi = value_at(votes, mean_curve(rs, "calc_nophi"), x) if m == "glicko" else None
                print(f"| {vn} | {m} | {x} | {calc:.1f} | {fmt(nophi)} | {boot[i]:.1f} | "
                      f"{value_at(votes, mean_curve(rs, rk), x):.1f} | {value_at(votes, mean_curve(rs, bk), x):.1f} |")

    # ---- Table C: rank churn ----------------------------------------------
    print("\n=== C. Late rank churn (mean |Δrank| per item per 25 votes, last 500 votes) ===")
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high"):
        print(f"{vn}: " + ", ".join(f"{m}={churn(sel(vn, m)):.2f}" for m in noise_methods))

    # ---- Table D: rematch avoidance ----------------------------------------
    print("\n=== D. Rematch avoidance on/off ===")
    print("| Voter | Method | Avoid rematches | @500 | @1000 | @1500 | +bt @1500 | Distinct pairs @1500 |")
    print("|---|---|---|---|---|---|---|---|")
    for vn in ("deterministic", "bt_med"):
        for m in ("elo_dyn", "glicko"):
            for avoid in (True, False):
                rs = sel(vn, m, avoid)
                c = mean_curve(rs, "real")
                btc = mean_curve(rs, "bt_real")
                distinct = np.mean([((r["final"]["W"] + r["final"]["W"].T) > 0).sum() / 2 for r in rs])
                print(f"| {vn} | {m} | {'yes' if avoid else 'no'} | "
                      + " | ".join(fmt(value_at(votes, c, x)) for x in (500, 1000, 1500))
                      + f" | {btc[-1]:.1f} | {distinct:.0f} |")

    # ---- Table E: planted cycles --------------------------------------------
    print("\n=== E. Planted cycles ===")
    print("| Voter | Cycles | Method | Clean-pair reliability @500 | @1500 | Preferences satisfied @1500 / best | Churn: cycle items | Churn: other items |")
    print("|---|---|---|---|---|---|---|---|")
    for vn in ("deterministic", "cyc_tight_50", "cyc_tight_100", "cyc_wide"):
        vt = voters[vn]
        for m in ("elo_dyn", "glicko"):
            rs = sel(vn, m)
            c = mean_curve(rs, "real")
            p = mean_curve(rs, "pred")
            ci = vt.cycle_items
            others = set(range(n)) - ci
            ch_c = churn(rs, ci) if ci else None
            ch_o = churn(rs, others)
            print(f"| {vn} | {getattr(vt, 'n_cycles', 0)} | {m} | {value_at(votes, c, 500):.1f} | {c[-1]:.1f} | "
                  f"{p[-1]:.2f} / {vt.best_agreement:.2f} | {fmt(ch_c, 2)} | {ch_o:.2f} |")
            c2 = mean_curve(rs, "bt_real")
            p2 = mean_curve(rs, "bt_pred")
            print(f"| {vn} | {getattr(vt, 'n_cycles', 0)} | {m}+bt | {value_at(votes, c2, 500):.1f} | {c2[-1]:.1f} | "
                  f"{p2[-1]:.2f} / {vt.best_agreement:.2f} | — | — |")

    # ---- Table F: mood voter (genuine Condorcet cycles) ---------------------
    print("\n=== F. Mood voter (majority cycles) ===")
    print("| Voter | Cyclic triads | Best achievable agreement | Method | Agreement @250 | @500 | @1500 | Gap to best @1500 | Churn |")
    print("|---|---|---|---|---|---|---|---|---|")
    for vn in ("mood_rho90", "mood_rho60", "mood_rho00"):
        vt = voters[vn]
        _, cp = cyclic_triads(vt.P)
        for m in ("elo_dyn", "glicko"):
            for key, label in (("pred", m), ("bt_pred", m + "+bt")):
                rs = sel(vn, m)
                p = mean_curve(rs, key)
                ch = f"{churn(rs):.2f}" if key == "pred" else "—"
                print(f"| {vn} | {cp:.1f}% | {vt.best_agreement:.2f}% | {label} | "
                      f"{value_at(votes, p, 250):.2f} | {value_at(votes, p, 500):.2f} | {p[-1]:.2f} | "
                      f"{vt.best_agreement - p[-1]:.2f} | {ch} |")
        # UI calculator vs a self-measured agreement ceiling
        rs = sel(vn, "glicko")
        print(f"|   | UI calc @1500 (glicko): {mean_curve(rs, 'calc')[-1]:.1f}% ; "
              f"BT-estimate: {mean_curve(rs, 'bt_est')[-1]:.1f}% |")

    # ---- Table G: observed cycles in vote history ---------------------------
    print("\n=== G. Cycles observed in the vote history (glicko runs, 1500 votes) ===")
    print("| Voter | True cyclic triads | Observed cyclic triangles | P(repeat confirms) cyclic-triangle edges | P(repeat confirms) all edges |")
    print("|---|---|---|---|---|")
    for vn in ("deterministic", "bt_low", "bt_med", "bt_high", "cyc_tight_100", "cyc_wide", "mood_rho60", "mood_rho00"):
        vt = voters[vn]
        _, cp = cyclic_triads(vt.P)
        pc, conf_c, conf_a = observed_cycle_stats(sel(vn, "glicko"), vt)
        print(f"| {vn} | {cp:.1f}% | {pc:.1f}% | {fmt(conf_c)}% | {conf_a:.1f}% |")

    # ---- Graphs --------------------------------------------------------------
    os.makedirs(DOCS_DIR, exist_ok=True)

    # 1. Convergence under noise: one panel per voter
    fig, axes = plt.subplots(1, 4, figsize=(16, 4.2), sharey=True)
    plot_methods = [("elo_dyn", "Dynamic Elo"), ("elo_decay", "Elo, decaying K"),
                    ("glicko", "Glicko-2 (τ=1.0)"), ("glicko_t03", "Glicko-2 (τ=0.3)")]
    titles = {"deterministic": "Consistent voter", "bt_low": "Low noise (BT spread 3.0)",
              "bt_med": "Medium noise (BT spread 1.5)", "bt_high": "High noise (BT spread 0.75)"}
    for ax, vn in zip(axes, ("deterministic", "bt_low", "bt_med", "bt_high")):
        for (m, label), col in zip(plot_methods, SERIES):
            ax.plot(votes, mean_curve(sel(vn, m), "real"), color=col, linewidth=2, label=label)
        ax.plot(votes, mean_curve(sel(vn, "glicko"), "bt_real"), color=SERIES[4], linewidth=2,
                linestyle="--", label="BT refit (Glicko history)")
        _style(ax, titles[vn], "Votes (n=50)", "Real reliability (%)" if vn == "deterministic" else "")
        ax.set_ylim(50, 100)
    axes[0].legend(frameon=False, fontsize=8, loc="lower right")
    fig.suptitle("Simulated: real reliability vs votes under Bradley–Terry noise (8 seeds)",
                 color=TEXT, x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(os.path.join(DOCS_DIR, "noisy_convergence_n50.png"), dpi=120)
    plt.close(fig)

    # 2. Calculator vs real vs estimate (Glicko)
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.2), sharey=True)
    for ax, vn in zip(axes, ("bt_low", "bt_med", "bt_high")):
        rs = sel(vn, "glicko")
        ax.plot(votes, mean_curve(rs, "calc"), color=SERIES[0], linewidth=2, label="UI calculator (current)")
        ax.plot(votes, mean_curve(rs, "real"), color=SERIES[1], linewidth=2, label="Real (Glicko order)")
        ax.plot(votes, mean_curve(rs, "est"), color=SERIES[2], linewidth=2, linestyle="--",
                label="Glicko φ-based estimate")
        ax.plot(BOOT_AT, np.mean([r["curve"]["boot"] for r in rs], axis=0), color=SERIES[6],
                linewidth=0, marker="o", markersize=8, label="Bootstrap estimate (proposed)")
        _style(ax, titles[vn], "Votes (n=50)", "Reliability (%)" if vn == "bt_low" else "")
        ax.set_ylim(50, 100)
    axes[0].legend(frameon=False, fontsize=8, loc="lower right")
    fig.suptitle("Simulated: what the UI reports vs actual accuracy (Glicko-2 albums, 8 seeds)",
                 color=TEXT, x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(os.path.join(DOCS_DIR, "noisy_calculator_vs_real.png"), dpi=120)
    plt.close(fig)

    # 3. Mood voter: agreement vs best achievable
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.2))
    for ax, vn in zip(axes, ("mood_rho90", "mood_rho60", "mood_rho00")):
        vt = voters[vn]
        _, cp = cyclic_triads(vt.P)
        ax.plot(votes, mean_curve(sel(vn, "elo_dyn"), "pred"), color=SERIES[0], linewidth=2, label="Dynamic Elo")
        ax.plot(votes, mean_curve(sel(vn, "glicko"), "pred"), color=SERIES[2], linewidth=2, label="Glicko-2")
        ax.plot(votes, mean_curve(sel(vn, "glicko"), "bt_pred"), color=SERIES[4], linewidth=2,
                linestyle="--", label="BT refit")
        ax.axhline(vt.best_agreement, color=TEXT2, linewidth=1, linestyle=":")
        ax.text(120, vt.best_agreement - 0.3, "best possible order", color=TEXT2,
                fontsize=8, ha="left", va="top")
        rho = {"mood_rho90": "0.9", "mood_rho60": "0.6", "mood_rho00": "0.0"}[vn]
        _style(ax, f"Criteria correlation ρ={rho} — {cp:.1f}% cyclic triads",
               "Votes (n=50)", "Predicted share of votes (%)" if vn == "mood_rho90" else "")
    axes[0].legend(frameon=False, fontsize=8, loc="lower right")
    fig.suptitle("Simulated: 'mood' voter with genuine Condorcet cycles (8 seeds)",
                 color=TEXT, x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(os.path.join(DOCS_DIR, "condorcet_mood_voter.png"), dpi=120)
    plt.close(fig)

    print("\nGraphs written to docs/.")


if __name__ == "__main__":
    main()
