"""
Validate core/reliability_estimator.py, the reliability shown in the app
(docs/noisy_voters_and_cycles.md §5.1), at small and medium album sizes.

Simulated voters vote under production pairing and probe rules. At each
checkpoint the estimate is compared with the real accuracy of the displayed
order (BT fit with the production prior).

Run from the repo root:  python tests/validate_reliability_estimator.py [n ...]
"""
from __future__ import annotations

import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from core import bradley_terry, reliability_estimator as est  # noqa: E402
from core.elo import Rating  # noqa: E402
from core.glicko2 import Glicko2Rating  # noqa: E402
from core.reliability_calculator import ReliabilityCalculator  # noqa: E402
from db.database import PROBE_MIN_GAP, PROBE_MIN_WINDOW, PROBE_RATE  # noqa: E402
from sim_pairing import PairingState, pick_production_pair  # noqa: E402
from simulate_noisy_voters import Item, make_bt, make_deterministic, make_mood  # noqa: E402
from validate_reliability_large import concordance  # noqa: E402

VPI_CHECKS = (2, 4, 6, 8, 12, 16, 20, 30)
MIN_REPEATS_TRIED = (10, 30)  # the app uses est.MIN_REPEATS
SEEDS = {20: range(100, 110), 50: range(100, 106), 200: range(3)}


def run(args):
    voter, ref_rank, method, seed = args
    n = voter.n
    rng = random.Random(seed)
    random.seed(seed)
    items = [Item(i) for i in range(n)]
    rng.shuffle(items)
    by_id = {it.id: it for it in items}
    state = PairingState()
    count, history, winners, losers, rows = {}, [], [], [], []
    is_glicko = method == "glicko"

    for v in range(1, max(VPI_CHECKS) * n + 1):
        candidates = []
        if rng.random() < PROBE_RATE:
            window = history[-max(PROBE_MIN_WINDOW, n):-PROBE_MIN_GAP]
            candidates = [k for k in window if count[k] == 1 and not set(k) & set(state.last)]
        if candidates:
            i, j = rng.choice(candidates)
            state.record(by_id[i], by_id[j])
        elif is_glicko:
            a, b = pick_production_pair(items, state, rating=lambda m: m.mu, phi=lambda m: m.phi)
            i, j = a.id, b.id
        else:
            a, b = pick_production_pair(items, state, rating=lambda m: m.elo)
            i, j = a.id, b.id
        w_id, l_id = voter.vote(i, j, rng)
        key = (min(i, j), max(i, j))
        count[key] = count.get(key, 0) + 1
        history.append(key)
        winners.append(w_id)
        losers.append(l_id)
        w, l = by_id[w_id], by_id[l_id]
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

        if v % n == 0 and v // n in VPI_CHECKS:
            row = {"vpi": v // n,
                   "calc": ReliabilityCalculator.calculate_reliability(n, v, "glicko2" if is_glicko else "elo"),
                   "real": concordance(ref_rank, bradley_terry.fit(winners, losers, n))}
            for m in MIN_REPEATS_TRIED:
                e = est.estimate(winners, losers, n, min_repeats=m)
                row[m] = e.reliability
                row["repeats"] = e.repeats
                if m == est.MIN_REPEATS:
                    row["shown"], row["target"], row["left"] = est.summarize(
                        n, v, "glicko2" if is_glicko else "elo", e)
            rows.append(row)
    return {"voter": voter.name, "method": method, "rows": rows}


GROUPS = {"consistent": ("deterministic",), "low noise": ("bt_low",),
          "noisy": ("bt_med", "bt_medhigh", "bt_high"), "mood": ("mood_rho00",)}


def main():
    for n in [int(x) for x in sys.argv[1:]] or list(SEEDS):
        voters = [make_deterministic(n), make_bt(n, 3.0, "bt_low"), make_bt(n, 1.5, "bt_med"),
                  make_bt(n, 1.0, "bt_medhigh"), make_bt(n, 0.75, "bt_high"), make_mood(n, 0.0, "mood_rho00")]
        jobs = []
        for vt in voters:
            ref = np.empty(n, dtype=int)
            ref[vt.best_order] = np.arange(n)
            jobs += [(vt, ref, m, s) for m in ("glicko", "elo_dyn") for s in SEEDS[n]]
        with ProcessPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 2)) as ex:
            results = list(ex.map(run, jobs))

        print(f"\nn = {n}, {len(SEEDS[n])} seeds; shown = min(vote curve, estimate); "
              "error = shown - real of displayed order")
        print("| Voter | Votes/item | Repeats | Real | Curve | "
              + " | ".join(f"Error, min repeats {m}" for m in MIN_REPEATS_TRIED) + " |")
        for g, names in GROUPS.items():
            rs = [r for r in results if r["voter"] in names]
            for k, vpi in enumerate(VPI_CHECKS):
                rows = [r["rows"][k] for r in rs]
                cells = []
                for key in MIN_REPEATS_TRIED:
                    err = np.array([min(x["calc"], x[key]) - x["real"] for x in rows])
                    cells.append(f"{err.mean():+.1f} (p95 {np.percentile(err, 95):+.1f})")
                print(f"| {g} | {vpi} | {np.mean([x['repeats'] for x in rows]):.0f} | "
                      f"{np.mean([x['real'] for x in rows]):.1f} | {np.mean([x['calc'] for x in rows]):.1f} | "
                      + " | ".join(cells) + " |")

        print("\nVotes-to-target projection / votes actually needed until the shown figure got there")
        print("| Voter | Target | Cases | Median ratio | 10th-90th percentile |")
        for g, names in GROUPS.items():
            for target in est.TARGETS:
                ratios = []
                for r in (r for r in results if r["voter"] in names):
                    reached = next((x["vpi"] for x in r["rows"] if x["shown"] >= target), None)
                    ratios += [(x["vpi"] + x["left"] / n) / reached for x in r["rows"]
                               if reached and x["vpi"] < reached and x["target"] == target]
                if ratios:
                    lo, mid, hi = np.percentile(ratios, (10, 50, 90))
                    print(f"| {g} | {target}% | {len(ratios)} | {mid:.2f} | {lo:.2f}-{hi:.2f} |")


if __name__ == "__main__":
    main()
