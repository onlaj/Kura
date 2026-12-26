"""
Can repeat probes calibrate the bootstrap reliability estimate?
(docs/noisy_voters_and_cycles.md §5.1 / §5.5)

About 5% of votes re-ask an earlier pair, chosen by the same rule as
Database._get_probe_pair: a pair voted on once, from the last max(50, n) votes
but not the newest 20 (which a real voter may still remember).
The probe answer is an ordinary vote. The observed repeat-agreement rate then
picks the BT prior strength: for each candidate prior, the fitted model
predicts how often the probed pairs should repeat their first answer,
mean(p^2 + (1-p)^2). The strongest (most conservative) prior whose prediction
reaches a one-sided lower confidence bound of the observed rate is used for
the fit and the parametric bootstrap, so sampling noise in a small number of
probes errs towards caution. No parameter is fitted to the simulated voters.
Below MIN_PROBES probes the safe prior (1.0) is used.

Compares, at n=200 under production pairing:
  - UI calculator, bootstrap with fixed prior 1, probe-calibrated bootstrap
  - real reliability of the BT order with and without probes (probe cost)

Run from the repo root:  python tests/simulate_probe_calibration.py [n] [--grid 1,0.3,0.1,0.03]
"""
from __future__ import annotations

import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

import math

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from core.elo import Rating  # noqa: E402
from core.glicko2 import Glicko2Rating  # noqa: E402
from core.reliability_calculator import ReliabilityCalculator  # noqa: E402
from db.database import PROBE_MIN_GAP, PROBE_MIN_WINDOW, PROBE_RATE  # noqa: E402
from sim_pairing import PairingState, pick_production_pair  # noqa: E402
from simulate_noisy_voters import Item, make_bt, make_deterministic, make_mood  # noqa: E402
import validate_reliability_large as vrl  # noqa: E402
from validate_reliability_large import aggregate, bootstrap, bt_fit, concordance  # noqa: E402

vrl.MAX_ITERS = 3000  # orderings settle long before this; caps weak-prior fits on consistent data

VPI_CHECKS = (2, 5, 10, 20, 30)
MIN_PROBES = 30
PRIOR_GRID = (3.0, 1.0, 0.3, 0.1, 0.03)  # strongest (most conservative) first
CONFIDENCE_Z = 1.64                        # one-sided 95% lower bound
SAFE_PRIOR = 1.0
FIT_TOL = 1e-6
SEEDS = [42, 123, 456, 508, 749, 862]


def wilson_lower(successes: int, total: int, z: float = CONFIDENCE_Z) -> float:
    if total == 0:
        return 0.0
    phat = successes / total
    denom = 1 + z * z / total
    centre = phat + z * z / (2 * total)
    margin = z * math.sqrt(phat * (1 - phat) / total + z * z / (4 * total * total))
    return (centre - margin) / denom


def calibrated_prior(I, J, WI, WJ, n, probes, p0s, grid=PRIOR_GRID):
    """
    probes: list of (i, j, first_winner_is_i, repeat_winner_is_i).
    Returns (chosen prior, observed agreement, fitted betas per prior).
    """
    agreed = sum(a == b for _, _, a, b in probes)
    observed = agreed / len(probes)
    target = wilson_lower(agreed, len(probes))
    pi = np.array([p[0] for p in probes])
    pj = np.array([p[1] for p in probes])
    betas, chosen = {}, None
    for pr in grid:  # strongest first
        beta = bt_fit(I, J, WI, WJ, n, pr, FIT_TOL, p0=p0s.get(pr))
        betas[pr] = beta
        p = 1 / (1 + np.exp(-(beta[pi] - beta[pj])))
        predicted = float(np.mean(p ** 2 + (1 - p) ** 2))
        if chosen is None and predicted >= target:
            chosen = pr
    return (chosen if chosen is not None else grid[-1]), observed, betas


def run(args):
    voter, ref_rank, method, seed, probing, grid = args
    n = voter.n
    rng = random.Random(seed)
    random.seed(seed)
    items = [Item(i) for i in range(n)]
    rng.shuffle(items)
    by_id = {it.id: it for it in items}
    state = PairingState()
    pairs: dict = {}
    first: dict = {}        # pair key -> first winner was the lower id
    history: list = []      # pair keys in vote order (for recent-pair probes)
    probes: list = []
    is_glicko = method == "glicko"
    checks = {v * n for v in VPI_CHECKS}
    p0s: dict = {}
    rows = []

    for v in range(1, max(checks) + 1):
        candidates = []
        if probing and rng.random() < PROBE_RATE:
            window = history[-max(PROBE_MIN_WINDOW, n):-PROBE_MIN_GAP]
            candidates = [k for k in window if sum(pairs[k]) == 1
                          and k // n not in state.last and k % n not in state.last]
        probe = bool(candidates)
        if probe:
            key = rng.choice(candidates)
            i, j = key // n, key % n
            a, b = by_id[i], by_id[j]
            state.record(by_id[i], by_id[j])
        elif is_glicko:
            a, b = pick_production_pair(items, state, rating=lambda m: m.mu, phi=lambda m: m.phi)
        else:
            a, b = pick_production_pair(items, state, rating=lambda m: m.elo)

        w_id, l_id = voter.vote(a.id, b.id, rng)
        w, l = by_id[w_id], by_id[l_id]
        i, j = min(w_id, l_id), max(w_id, l_id)
        key = i * n + j
        low_won = w_id == i
        if probe:
            probes.append((i, j, first[key], low_won))
        else:
            first.setdefault(key, low_won)
        history.append(key)
        cell = pairs.setdefault(key, [0, 0])
        cell[0 if low_won else 1] += 1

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
                mean_phi = float(np.mean([it.phi for it in items]))
                calc = ReliabilityCalculator.calculate_reliability(n, v, "glicko2", mean_phi=mean_phi)
            else:
                calc = ReliabilityCalculator.calculate_reliability(n, v, "elo")
            I, J, WI, WJ = aggregate(pairs, n)
            row = {"vpi": v // n, "calc": calc, "probes": len(probes)}
            beta1 = bt_fit(I, J, WI, WJ, n, SAFE_PRIOR, FIT_TOL, p0=p0s.get(SAFE_PRIOR))
            row["bt_real_fixed"] = concordance(ref_rank, beta1)
            row["boot_fixed"] = bootstrap(I, J, WI, WJ, n, beta1, SAFE_PRIOR, seed + v)
            if probing and len(probes) >= MIN_PROBES:
                prior, agree, betas = calibrated_prior(I, J, WI, WJ, n, probes, p0s, grid)
                p0s.update({pr: np.exp(b) for pr, b in betas.items()})
                beta = betas[prior]
            else:
                prior, agree, beta = SAFE_PRIOR, float("nan"), beta1
                p0s[SAFE_PRIOR] = np.exp(beta1)
            row.update(prior=prior, agree=agree,
                       bt_real_cal=concordance(ref_rank, beta),
                       boot_cal=bootstrap(I, J, WI, WJ, n, beta, prior, seed + v))
            rows.append(row)
    return {"voter": voter.name, "method": method, "seed": seed, "probing": probing, "rows": rows}


def main():
    args = sys.argv[1:]
    grid = PRIOR_GRID
    if "--grid" in args:
        k = args.index("--grid")
        grid = tuple(sorted((float(x) for x in args[k + 1].split(",")), reverse=True))
        del args[k:k + 2]
    n = int(args[0]) if args else 200
    voters = [make_deterministic(n), make_bt(n, 3.0, "bt_low"), make_bt(n, 1.5, "bt_med"),
              make_bt(n, 1.0, "bt_medhigh"),  # not used in any earlier experiment
              make_bt(n, 0.75, "bt_high"), make_mood(n, 0.0, "mood_rho00")]
    jobs = []
    for vt in voters:
        ref = np.empty(n, dtype=int)
        ref[vt.best_order] = np.arange(n)
        for method in ("glicko", "elo_dyn"):
            for s in SEEDS:
                for probing in (True, False):
                    jobs.append((vt, ref, method, s, probing, grid))
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(run, jobs))

    def sel(vn, m, probing):
        return [r for r in results if r["voter"] == vn and r["method"] == m and r["probing"] == probing]

    def avg(rs, key):
        if key == "agree":  # NaN until MIN_PROBES probes exist
            vals = np.array([[row[key] for row in r["rows"]] for r in rs], dtype=float)
            return np.array([np.nanmean(c) if np.isfinite(c).any() else np.nan for c in vals.T])
        return np.nanmean([[row[key] for row in r["rows"]] for r in rs], axis=0)

    print(f"n = {n}, probes = {PROBE_RATE:.0%} of votes, {len(SEEDS)} seeds, prior grid {grid}\n")
    print("| Voter | Method | Votes/item | Probes | Repeat agreement | Chosen prior (mean) | UI calc | "
          "Bootstrap, prior 1 | Bootstrap, probe-calibrated | Real BT (calibrated, with probes) | "
          "Real BT (prior 1, no probes) |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    err = []
    for vt in voters:
        for m in ("glicko", "elo_dyn"):
            on, off = sel(vt.name, m, True), sel(vt.name, m, False)
            c = {k: avg(on, k) for k in ("probes", "agree", "prior", "calc", "boot_fixed",
                                          "boot_cal", "bt_real_cal", "bt_real_fixed")}
            base = avg(off, "bt_real_fixed")
            base_boot = avg(off, "boot_fixed")
            for idx, vpi in enumerate(VPI_CHECKS):
                print(f"| {vt.name} | {m} | {vpi} | {c['probes'][idx]:.0f} | {c['agree'][idx] * 100:.1f}% | "
                      f"{c['prior'][idx]:.2f} | {c['calc'][idx]:.1f} | {base_boot[idx]:.1f} | "
                      f"{c['boot_cal'][idx]:.1f} | {c['bt_real_cal'][idx]:.1f} | {base[idx]:.1f} |")
                err.append((vt.name, m, vpi,
                            base_boot[idx] - base[idx],                      # today's proposal
                            c["boot_cal"][idx] - c["bt_real_cal"][idx],      # calibrated
                            c["bt_real_cal"][idx] - base[idx]))              # probe cost/benefit

    print("\nError summary (estimate − real): mean / worst over / worst under; probe effect on BT accuracy: mean / min")
    print("| Voters | Bootstrap prior 1 (no probes) | Probe-calibrated bootstrap | "
          "@30 votes/item: prior 1 / calibrated | Accuracy change from probes |")
    print("|---|---|---|---|---|")
    groups = {"consistent": ("deterministic",),
              "noisy (BT, incl. held-out spread 1.0)": ("bt_low", "bt_med", "bt_medhigh", "bt_high"),
              "mood": ("mood_rho00",)}
    for g, members in groups.items():
        sub = [e for e in err if e[0] in members]
        cells = []
        for k in (3, 4):
            arr = np.array([e[k] for e in sub])
            cells.append(f"{arr.mean():+.1f} / {arr.max():+.1f} / {arr.min():+.1f}")
        late = [e for e in sub if e[2] == 30]
        late_cell = f"{np.mean([e[3] for e in late]):+.1f} / {np.mean([e[4] for e in late]):+.1f}"
        cost = np.array([e[5] for e in sub])
        print(f"| {g} | " + " | ".join(cells) + f" | {late_cell} | {cost.mean():+.1f} / {cost.min():+.1f} |")


if __name__ == "__main__":
    main()
