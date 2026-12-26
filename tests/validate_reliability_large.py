"""
Validate the proposed bootstrap reliability estimate (docs/noisy_voters_and_cycles.md
§5.1) on larger albums (n = 200 / 500 / 1000) under production pairing.

For each checkpoint (votes per item) it compares:
  - the current UI calculator
  - the bootstrap estimate (sparse BT fit, 10 refits, loose tolerance),
    with the proposed prior (1 virtual win + loss) and a weaker one (0.1)
  - real reliability of the displayed order (Elo/Glicko) and of the BT order

Run from the repo root:  python tests/validate_reliability_large.py
"""
from __future__ import annotations

import math
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from core.elo import Rating  # noqa: E402
from core.glicko2 import Glicko2Rating  # noqa: E402
from core.reliability_calculator import ReliabilityCalculator  # noqa: E402
from sim_pairing import PairingState, pick_production_pair  # noqa: E402
from simulate_noisy_voters import Item, make_bt, make_deterministic, make_mood  # noqa: E402

VPI_CHECKS = (2, 5, 10, 20, 30)
# (resampling scheme, prior strength). "param" re-draws every voted pair's
# outcomes from the fitted model; "poisson" re-weights the actual votes.
# "cv" picks the prior per album by held-out log-likelihood, then runs the
# parametric bootstrap with it.
ESTIMATORS = (("param", 1.0), ("param", 0.3), ("param", 0.1), ("poisson", 1.0),
              ("poisson", 0.3), ("cv", "cv"))
FIT_PRIORS = sorted({pr for sc, pr in ESTIMATORS if sc != "cv"}, reverse=True)
PRIORS = FIT_PRIORS + ["cv"]  # BT fits whose real reliability is reported
CV_PRIORS = (1.0, 0.3, 0.1, 0.03)
CV_HOLDOUTS = 3
CV_FRACTION = 0.1
BOOT_REPS = 10
BOOT_TOL = 1e-3
FIT_TOL = 1e-6
SEEDS = {200: [42, 123, 456, 508, 749, 862], 500: [42, 123, 456, 508, 749, 862],
         1000: [42, 123, 456, 508]}


# ---------------------------------------------------------------------------
# Sparse Bradley-Terry (Newman 2023 iteration) with a configurable prior
# ---------------------------------------------------------------------------

def aggregate(W_pairs: dict, n: int):
    keys = np.fromiter(W_pairs.keys(), dtype=np.int64, count=len(W_pairs))
    vals = np.array(list(W_pairs.values()), dtype=float)
    return keys // n, keys % n, vals[:, 0], vals[:, 1]


MAX_ITERS = 20000  # importers may lower this (weak priors on consistent data converge slowly)


def bt_fit(I, J, WI, WJ, n, prior, tol, p0=None, max_iters=None):
    p = np.ones(n) if p0 is None else p0.copy()
    change = np.zeros(n)
    for _ in range(max_iters or MAX_ITERS):
        s = p[I] + p[J]
        num = (np.bincount(I, WI * p[J] / s, n) + np.bincount(J, WJ * p[I] / s, n)
               + prior / (p + 1))
        den = (np.bincount(I, WJ / s, n) + np.bincount(J, WI / s, n) + prior / (p + 1))
        new = num / den
        new /= math.exp(np.log(new).mean())
        previous, change = change, np.log(new) - np.log(p)
        if change @ previous < 0:  # flipping between two answers; see core/bradley_terry.py
            change = change / 2
            new = p * np.exp(change)
        done = np.max(np.abs(change)) < tol
        p = new
        if done:
            break
    return np.log(p)


def bootstrap(I, J, WI, WJ, n, beta, prior, seed, scheme="param"):
    rng = np.random.default_rng(seed)
    p_win = 1 / (1 + np.exp(-(beta[I] - beta[J])))
    N = (WI + WJ).astype(int)
    x = rng.integers(0, n, 200_000)
    y = rng.integers(0, n, 200_000)
    m = x != y
    x, y = x[m], y[m]
    base = beta[x] > beta[y]
    vals = []
    for _ in range(BOOT_REPS):
        if scheme == "param":
            wi = rng.binomial(N, p_win).astype(float)
            wj = N - wi
        else:  # Poisson bootstrap of the observed votes
            wi = rng.poisson(WI).astype(float)
            wj = rng.poisson(WJ).astype(float)
            keep = (wi + wj) > 0
            b = bt_fit(I[keep], J[keep], wi[keep], wj[keep], n, prior, BOOT_TOL, p0=np.exp(beta))
            vals.append(np.mean(base == (b[x] > b[y])))
            continue
        b = bt_fit(I, J, wi, wj, n, prior, BOOT_TOL, p0=np.exp(beta))
        vals.append(np.mean(base == (b[x] > b[y])))
    return 100.0 * float(np.mean(vals))


def choose_prior(I, J, WI, WJ, n, seed):
    """Prior strength with the best held-out log-likelihood (votes thinned at random)."""
    rng = np.random.default_rng(seed)
    score = dict.fromkeys(CV_PRIORS, 0.0)
    for _ in range(CV_HOLDOUTS):
        hi = rng.binomial(WI.astype(int), CV_FRACTION).astype(float)
        hj = rng.binomial(WJ.astype(int), CV_FRACTION).astype(float)
        ti, tj = WI - hi, WJ - hj
        keep = (ti + tj) > 0
        test = (hi + hj) > 0
        for pr in CV_PRIORS:
            b = bt_fit(I[keep], J[keep], ti[keep], tj[keep], n, pr, 1e-4)
            d = b[I[test]] - b[J[test]]
            # log sigmoid, numerically stable
            score[pr] += float((-hi[test] * np.logaddexp(0, -d) - hj[test] * np.logaddexp(0, d)).sum())
    return max(score, key=score.get)


def concordance(ref_rank: np.ndarray, score: np.ndarray) -> float:
    """% of pairs ordered as in ref_rank (0 = best) by descending score."""
    better = ref_rank[:, None] < ref_rank[None, :]
    agree = better & (score[:, None] > score[None, :])
    return 100.0 * agree.sum() / better.sum()


# ---------------------------------------------------------------------------

def run(args):
    voter, ref_rank, method, seed = args
    n = voter.n
    rng = random.Random(seed)
    random.seed(seed)
    items = [Item(i) for i in range(n)]
    rng.shuffle(items)
    by_id = {it.id: it for it in items}
    state = PairingState()
    pairs: dict = {}
    is_glicko = method == "glicko"
    checks = {v * n for v in VPI_CHECKS}
    beta_prev = {pr: None for pr in PRIORS}
    chosen_priors = []
    rows = []

    for v in range(1, max(checks) + 1):
        if is_glicko:
            a, b = pick_production_pair(items, state, rating=lambda m: m.mu, phi=lambda m: m.phi)
        else:
            a, b = pick_production_pair(items, state, rating=lambda m: m.elo)
        w_id, l_id = voter.vote(a.id, b.id, rng)
        w, l = by_id[w_id], by_id[l_id]
        i, j = min(w_id, l_id), max(w_id, l_id)
        cell = pairs.setdefault(i * n + j, [0, 0])
        cell[0 if w_id == i else 1] += 1

        if is_glicko:
            upd = Glicko2Rating(w.mu, w.phi, w.sigma, l.mu, l.phi, l.sigma, 1.0, 0.0).get_new_ratings()
            w.mu, w.phi, w.sigma = upd["a"]["mu"], upd["a"]["phi"], upd["a"]["sigma"]
            l.mu, l.phi, l.sigma = upd["b"]["mu"], upd["b"]["phi"], upd["b"]["sigma"]
        else:
            rel = ReliabilityCalculator.calculate_reliability(n, v, "elo")
            new = Rating(w.elo, l.elo, Rating.WIN, Rating.LOST, 32 if rel < 85 else 16).get_new_ratings()
            w.elo, l.elo = new["a"], new["b"]
        w.vote_count += 1
        l.vote_count += 1

        if v in checks:
            if is_glicko:
                score = np.array([by_id[k].mu for k in range(n)])
                mean_phi = float(np.mean([it.phi for it in items]))
                calc = ReliabilityCalculator.calculate_reliability(n, v, "glicko2", mean_phi=mean_phi)
            else:
                score = np.array([by_id[k].elo for k in range(n)])
                calc = ReliabilityCalculator.calculate_reliability(n, v, "elo")
            I, J, WI, WJ = aggregate(pairs, n)
            row = {"vpi": v // n, "calc": calc, "real": concordance(ref_rank, score)}
            for pr in FIT_PRIORS:
                p0 = None if beta_prev[pr] is None else np.exp(beta_prev[pr])
                beta = bt_fit(I, J, WI, WJ, n, pr, FIT_TOL, p0=p0)
                beta_prev[pr] = beta
                row[f"bt_real_{pr}"] = concordance(ref_rank, beta)
                for scheme, epr in ESTIMATORS:
                    if epr == pr:
                        row[f"{scheme}_{pr}"] = bootstrap(I, J, WI, WJ, n, beta, pr, seed + v, scheme)
            chosen = choose_prior(I, J, WI, WJ, n, seed + v)
            chosen_priors.append(chosen)
            beta = bt_fit(I, J, WI, WJ, n, chosen, FIT_TOL)
            row["bt_real_cv"] = concordance(ref_rank, beta)
            row["cv_cv"] = bootstrap(I, J, WI, WJ, n, beta, chosen, seed + v, "param")
            row["cv_prior"] = chosen
            rows.append(row)
    return {"n": n, "voter": voter.name, "method": method, "seed": seed, "rows": rows}


def main():
    sizes = [int(x) for x in sys.argv[1:]] or list(SEEDS)
    voters = {}
    jobs = []
    for n in sizes:
        seeds = SEEDS[n]
        vs = [make_deterministic(n), make_bt(n, 3.0, "bt_low"), make_bt(n, 1.5, "bt_med"),
              make_bt(n, 0.75, "bt_high"), make_mood(n, 0.0, "mood_rho00")]
        for vt in vs:
            ref = np.empty(n, dtype=int)
            ref[vt.best_order] = np.arange(n)
            voters[(n, vt.name)] = vt
            for method in ("glicko", "elo_dyn"):
                for s in seeds:
                    jobs.append((vt, ref, method, s))

    with ProcessPoolExecutor() as ex:
        results = list(ex.map(run, jobs))

    def avg(n, vn, m, key):
        rs = [r for r in results if r["n"] == n and r["voter"] == vn and r["method"] == m]
        return np.mean([[row[key] for row in r["rows"]] for r in rs], axis=0)

    voter_names = ("deterministic", "bt_low", "bt_med", "bt_high", "mood_rho00")
    est_keys = [f"{sc}_{pr}" for sc, pr in ESTIMATORS]
    print("| n | Voter | Method | Votes/item | UI calc | " + " | ".join(est_keys)
          + " | Real (displayed) | " + " | ".join(f"Real (BT {pr})" for pr in PRIORS) + " |")
    print("|---" * (6 + len(est_keys) + len(PRIORS)) + "|")
    errors = []  # (n, voter, method, vpi, name, estimate - its reference)
    for n in sizes:
        for vn in voter_names:
            for m in ("glicko", "elo_dyn"):
                cols = {k: avg(n, vn, m, k) for k in
                        ["calc", "real"] + est_keys + [f"bt_real_{pr}" for pr in PRIORS]}
                for idx, vpi in enumerate(VPI_CHECKS):
                    print(f"| {n} | {vn} | {m} | {vpi} | {cols['calc'][idx]:.1f} | "
                          + " | ".join(f"{cols[k][idx]:.1f}" for k in est_keys)
                          + f" | {cols['real'][idx]:.1f} | "
                          + " | ".join(f"{cols[f'bt_real_{pr}'][idx]:.1f}" for pr in PRIORS) + " |")
                    errors.append((n, vn, m, vpi, "UI calc vs displayed",
                                   cols["calc"][idx] - cols["real"][idx]))
                    for sc, pr in ESTIMATORS:
                        errors.append((n, vn, m, vpi, f"{sc}_{pr} vs BT order",
                                       cols[f"{sc}_{pr}"][idx] - cols[f"bt_real_{pr}"][idx]))
                    errors.append((n, vn, m, vpi, "param_1.0 vs displayed",
                                   cols["param_1.0"][idx] - cols["real"][idx]))

    print("\nError summary (estimate − real): mean / max over / max under")
    names = ["UI calc vs displayed"] + [f"{sc}_{pr} vs BT order" for sc, pr in ESTIMATORS] \
        + ["param_1.0 vs displayed"]
    print("| n | Voters | " + " | ".join(names) + " |")
    print("|---" * (2 + len(names)) + "|")
    groups = {"consistent": ("deterministic",), "noisy (BT)": ("bt_low", "bt_med", "bt_high"),
              "mood": ("mood_rho00",)}
    for n in sizes:
        for g, members in groups.items():
            cells = []
            for name in names:
                arr = np.array([e[5] for e in errors if e[0] == n and e[1] in members and e[4] == name])
                cells.append(f"{arr.mean():+.1f} / {arr.max():+.1f} / {arr.min():+.1f}")
            print(f"| {n} | {g} | " + " | ".join(cells) + " |")
        for vn in voter_names:
            ch = [row["cv_prior"] for r in results if r["n"] == n and r["voter"] == vn for row in r["rows"]]
            print(f"|   | chosen prior, {vn}: " + ", ".join(
                f"{pr}: {ch.count(pr)}" for pr in CV_PRIORS) + " |")
        # settled-album check: consistent voter, 30 votes/item
        print(f"| {n} | consistent @30 vpi | " + " | ".join(
            f"{np.mean([e[5] for e in errors if e[0] == n and e[1] == 'deterministic' and e[3] == 30 and e[4] == name]):+.1f}"
            for name in names) + " |")


if __name__ == "__main__":
    main()
