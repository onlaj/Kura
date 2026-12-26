# Noisy Voters and Condorcet Cycles: Simulation Findings and Countermeasures
**Version**: 1.0 · companion to [reliability_thresholds.md](reliability_thresholds.md) (v4.0)

---

## 1. Why this document exists

Every figure in [reliability_thresholds.md](reliability_thresholds.md) assumes a perfectly consistent voter: the objectively better item always wins. Its §3.3 calls simulating noisy voters "the most important missing experiment". This document runs that experiment, adds two kinds of intransitive (Condorcet-cycle) voters, and proposes countermeasures. Each countermeasure has been simulated too, unless it is marked *untested*.

**Main result, in one paragraph.** Noise does not break the ranking algorithms, but it breaks the reliability figure the app reports. Under realistic noise, real accuracy levels off at 89–97% after 30 votes per item. Meanwhile the UI calculator, which looks only at the vote count, reports 98–99% no matter how the votes went. In the worst case it overstates accuracy by about 15 points. Once votes are noisy, the choice of rating system matters little: Elo, Glicko-2 and an offline Bradley–Terry fit end within about 1 point of each other. Planted Condorcet cycles stay local and barely affect the rest of the ranking. Genuine majority cycles behave like extra noise. Most cycles found in a vote history come from noise rather than true intransitivity, and only repeat comparisons can tell the two apart.

---

## 2. Setup

Script: [`tests/simulate_noisy_voters.py`](../tests/simulate_noisy_voters.py). Runtime is about 20 s on 8 cores, and it regenerates every table and graph below.

- **Album:** n = 50 items, 1,500 votes (30 votes per item; 1,225 distinct pairs exist). Accuracy checked every 25 votes; 8 seeds; seed averages unless noted.
- **Pairing:** each method runs with its own production pairing via `tests/sim_pairing.py` (Elo: least-voted primary; Glicko: highest-φ primary; nearest-rated opponent in a widening ±100/±200/any window; rematch avoidance; previous-pair exclusion). Unlike the shared-outcome comparison in v4, each method sees its own vote sequence, as it would in the app.

### 2.1 Voter models

Every voter is a matrix `P[i, j]` = probability that item *i* beats item *j*.

| Voter | Model | Agreement of best possible order with a random vote | Adjacent-rank agreement | Cyclic triads in majority preferences |
|---|---|---|---|---|
| Consistent (v4 baseline) | better item always wins | 100.0% | 100.0% | 0 |
| **BT low noise** | Bradley–Terry, latent θ = 3.0 × normal quantiles | 88.5% | 56.9% | 0 |
| **BT medium noise** | same, spread 1.5 | 79.2% | 53.5% | 0 |
| **BT high noise** | same, spread 0.75 | 68.6% | 51.8% | 0 |
| Planted cycles, tight 50% | consistent, but in 8 triples of rank-adjacent items A>B>C, C beats A | 99.3% | 100% | 8 (0.04%) |
| Planted cycles, tight 100% | same, 16 triples (48 of 50 items involved) | 98.7% | 100% | 16 (0.08%) |
| Planted cycles, wide | 16 triples spanning ranks k, k+4, k+8 | 98.7% | 100% | 112 (0.6%) |
| **Mood voter ρ=0.9** | each vote judged on one of 3 criteria at random; criteria correlate ρ with overall quality | 89.0% | 71.4% | 115 (0.6%) |
| **Mood voter ρ=0.6** | same | 79.1% | 67.3% | 424 (2.2%) |
| **Mood voter ρ=0.0** | independent criteria | 72.5% | 69.4% | 780 (4.0%) |

Bradley–Terry voters have a true linear order but mistakes on close pairs: with normally distributed quality, neighbouring items are close to coin flips even at low noise. Planted cycles have no noise, only intransitivity. Mood voters are the classic Condorcet paradox: each vote is decided by one criterion, so majority preferences are intransitive *and* individual votes are noisy (a pair is won 1/3, 2/3 or 3/3 of the time). A random tournament has 25% cyclic triads; mood voters level off around 4–5% even with independent criteria.

### 2.2 Methods

| Key | Description |
|---|---|
| Dynamic Elo | production: K=32 until the *calculated* Elo reliability reaches 85%, then K=16 |
| Elo K=16 / K=32 | fixed K |
| Elo decaying K | **proposed** (§5.3): per item, K = max(6, 32 / (1 + votes/10)) |
| Glicko-2 | production (τ = 1.0) |
| Glicko-2 τ=0.3 | lower volatility constant |
| + BT refit | **proposed** (§5.2): offline Bradley–Terry maximum-likelihood fit on the same vote history (MM algorithm, 1 virtual win + 1 virtual loss per item as prior) |

### 2.3 Metrics

- **Real reliability:** % of item pairs ordered as in the ground truth (the v4 metric). For planted cycles, pairs inside a cycle triple have no correct order and are excluded ("clean-pair reliability"). Mood voters have no ground truth, so reliability is measured against the best achievable order, found by local search.
- **Predicted share of votes:** expected % of future votes (random pair) that the ranking predicts correctly. This is meaningful for every voter, including cyclic ones. Its maximum is set by the voter, not the algorithm.
- **Rank churn:** mean |rank change| per item between checks (25 votes apart), over the last 500 votes. This is how much the ranking still moves in front of the user.

---

## 3. Findings: noisy voters

### 3.1 Noise caps accuracy and multiplies the votes needed

Real reliability (%), n=50:

| Voter | Method | @250 | @500 | @1000 | @1500 | Votes to 85% | Votes to 90% | Votes to 94% |
|---|---|---|---|---|---|---|---|---|
| Consistent | Dynamic Elo | 93.6 | 93.1 | 99.2 | 99.4 | 150 | 200 | 275 |
| Consistent | Glicko-2 | 96.9 | 98.6 | 99.0 | 99.3 | 100 | 125 | 175 |
| BT low | Dynamic Elo | 88.2 | 92.3 | 95.5 | 96.6 | 175 | 300 | 800 |
| BT low | Glicko-2 | 91.1 | 94.0 | 95.7 | 96.8 | 125 | 225 | 500 |
| BT medium | Dynamic Elo | 84.0 | 88.5 | 92.1 | 93.7 | 300 | 675 | — |
| BT medium | Glicko-2 | 86.4 | 89.2 | 92.0 | 94.3 | 200 | 600 | 1500 |
| BT high | Dynamic Elo | 77.1 | 81.8 | 87.4 | 88.8 | 700 | — | — |
| BT high | Glicko-2 | 75.8 | 80.3 | 85.2 | 89.2 | 1000 | — | — |

("—" = not reached within 1,500 votes.) Seed spread at 1,500 votes is about ±1 point for medium noise (Glicko 93.5–94.8) and ±2 for high noise (86.5–90.5).

![Convergence under noise](noisy_convergence_n50.png)

- The 94% "album is settled" target needs **~3× the votes at low noise** (500 vs 175 for Glicko) and **~9× at medium noise** (≈1,500, i.e. 30 votes per item). At high noise it is out of reach within 30 votes per item.
- Curves keep rising slowly rather than plateauing: with enough repeat votes the true order is recoverable in principle. In practice the ceiling is the number of votes a user will cast.

### 3.2 The UI reliability figure ignores noise *(most serious problem)*

`ReliabilityCalculator` is a function of votes per item (plus mean φ for Glicko), so it reports the same number for a consistent and a coin-flipping voter.

| Voter | Votes | UI shows (Glicko) | Real (Glicko) | Overstatement | UI shows (Elo) | Real (Dynamic Elo) | Overstatement |
|---|---|---|---|---|---|---|---|
| Consistent | 500 | 95.7 | 98.6 | −2.9 | 92.7 | 93.1 | −0.4 |
| BT low | 500 | 95.7 | 94.0 | +1.7 | 92.7 | 92.3 | +0.4 |
| BT medium | 500 | 95.7 | 89.2 | +6.5 | 92.7 | 88.5 | +4.2 |
| BT high | 500 | 95.7 | 80.3 | **+15.4** | 92.7 | 81.8 | **+10.9** |
| BT medium | 1500 | 99.3 | 94.3 | +5.0 | 98.3 | 93.7 | +4.6 |
| BT high | 1500 | 99.3 | 89.2 | **+10.1** | 98.3 | 88.8 | **+9.5** |
| Mood ρ=0.0 | 1000 | 98.4 | 83.7* | **+14.7** | 96.9 | 85.8* | +11.1 |

\* measured against the best achievable order.

![Calculator vs real](noisy_calculator_vs_real.png)

The v4 document called the calculator "conservative". That holds only for consistent and low-noise voters. Two side effects follow:
- **"Votes to 94%" is too low under noise.** At medium noise the UI reports 94% at about 413 votes (Glicko) or 596 (Elo). The real figure is ≈1,500, or never for Dynamic Elo.
- **The Dynamic-Elo K switch fires too early.** It triggers at calculated 85% (vote 229 for n=50). Under high noise, real reliability at that point is only ~77%.

The **mean-φ blend** makes this slightly worse, though only by 0.1–1 point. Final mean φ is *lower* for noisier voters (84 consistent → 68.5 high noise). Noisy outcomes keep ratings close together, and Glicko treats games between close-rated items as more informative. So the blend reads noise as "more settled".

### 3.3 The choice of method matters much less under noise

- **Elo and Glicko converge on the same accuracy.** At 1,500 votes, Glicko-2's lead over Dynamic Elo is 0.2 points (low noise), 0.6 (medium) and 0.4 (high), all inside the seed spread. Glicko still gets there faster at low and medium noise (85% at 200 vs 300 votes at medium noise). At high noise Glicko is slower to 85% (1,000 vs 700). The v4 claim that "Glicko2 is the fastest path to 94%" holds for consistent and low-noise voters only.
- **K damping matters under noise.** This answers the open question in v4 §3.1. At high noise, fixed K=32 ends at 86.7% against 89.0% for K=16, and churns the most (1.42 vs 1.13). Dynamic Elo ends close to K=16 (88.8%). Lowering K over time is therefore justified, though the trigger point should not come from the noise-blind calculator (§3.2).
- **Glicko-2 volatility does nothing here.** Mean σ stays at 0.0600 ± 0.0001 for every voter, and τ = 0.3 vs 1.0 changes accuracy by < 1 point in no consistent direction. With one game per rating period and σ = 0.06, Glicko-2 behaves like Glicko-1. Tuning τ will not help with noise.
- **The offline BT refit gains little under noise:** +0.0–0.6 points at 1,500 votes. When votes are noisy, accuracy is limited by the data, not by the estimator. The refit's value is elsewhere (§3.6, §4.1, §5.2).

### 3.4 Rank churn: rankings keep moving in front of the user

Mean |rank change| per item per 25 votes, over the last 500 votes:

| Voter | Dynamic Elo | Elo K=16 | Elo K=32 | **Elo decaying K** | Glicko-2 | Glicko-2 τ=0.3 |
|---|---|---|---|---|---|---|
| Consistent | 0.25 | 0.28 | 0.45 | **0.04** | 0.16 | 0.17 |
| BT low | 0.48 | 0.55 | 0.64 | **0.32** | 0.36 | 0.38 |
| BT medium | 0.67 | 0.70 | 0.88 | **0.39** | 0.55 | 0.58 |
| BT high | 0.96 | 1.13 | 1.42 | **0.54** | 0.93 | 0.88 |

Late in a long session, with noisy votes, a typical item still moves about one place every 25 votes under production Elo or Glicko. Items move without getting more accurate, which looks to the user like instability.

### 3.5 Rematch avoidance is neither the problem nor the fix

| Voter | Method | Avoid rematches | Real @500 | @1000 | @1500 | BT refit @1500 | Distinct pairs voted |
|---|---|---|---|---|---|---|---|
| Consistent | Dynamic Elo | yes / no | 93.1 / 96.8 | 99.2 / 97.4 | 99.4 / 97.8 | 100.0 / 99.9 | 1225 / 360 |
| Consistent | Glicko-2 | yes / no | 98.6 / 98.8 | 99.0 / 98.4 | 99.3 / 97.8 | 100.0 / 98.8 | 1076 / 284 |
| BT medium | Dynamic Elo | yes / no | 88.5 / 89.1 | 92.1 / 91.7 | 93.7 / 92.0 | 94.2 / 95.3 | 1225 / 543 |
| BT medium | Glicko-2 | yes / no | 89.2 / 89.1 | 92.0 / 92.9 | 94.3 / 94.6 | 94.3 / 94.7 | 1223 / 428 |

Under noise, the differences (≤ 1.7 points) are mostly within seed spread. Without rematch avoidance, the nearest-rated pairing keeps re-asking the same neighbours: only 30–45% of the pairs get voted on. With the BT refit that hardly hurts, because repeated neighbour votes are exactly what resolves close pairs. Rematch avoidance remains the right default for consistent voters (+1.6 points for Dynamic Elo at 1,500). It does not need changing; a small, deliberate share of repeats is a different matter (§5.5).

### 3.6 Elo accuracy dips mid-run with consistent voters

The non-monotonic Elo curve documented in v4 reappears: with consistent voters, Dynamic Elo drops from 93.6% (250 votes) to 93.1% (500), with a visible trough near 500–600 votes, before recovering. The BT refit on the *same* votes reaches 99.4% at 500. The information is in the vote history; Elo's path-dependent updates lose it. Under noise the dip disappears into the general noise.

---

## 4. Findings: Condorcet cycles

### 4.1 Planted cycles stay local

| Voter | Method | Clean-pair reliability @500 | @1500 | Preferences satisfied / best possible @1500 | Churn: cycle items | Churn: other items |
|---|---|---|---|---|---|---|
| Consistent | Dynamic Elo | 93.1 | 99.4 | 99.39 / 100.00 | — | 0.25 |
| Tight, 8 cycles | Dynamic Elo | 94.1 | 99.7 | 98.74 / 99.35 | 0.43 | 0.17 |
| Tight, 8 cycles | Glicko-2 | 99.2 | 99.3 | 98.37 / 99.35 | 0.22 | 0.21 |
| Tight, 16 cycles | Dynamic Elo | 95.5 | 100.0 | 98.20 / 98.69 | 0.37 | 0.09 |
| Tight, 16 cycles | Glicko-2 | 99.4 | 99.8 | 98.01 / 98.69 | 0.22 | 0.05 |
| Tight, 16 cycles | Glicko-2 + BT refit | 99.5 | 100.0 | 98.17 / 98.69 | — | — |
| Wide, 16 cycles | Dynamic Elo | 94.6 | 99.4 | 98.13 / 98.69 | 0.36 | 0.08 |
| Wide, 16 cycles | Dynamic Elo + BT refit | 99.2 | 100.0 | **98.68 / 98.69** | — | — |
| Wide, 16 cycles | Glicko-2 | 98.3 | 98.7 | 97.34 / 98.69 | 0.25 | 0.08 |

- **Cycles do not spread.** Even with 48 of 50 items in a cycle, order among all other pairs stays at 98.7–100%. A cycle only makes its own three items unorderable, which is unavoidable: any order breaks at least one preference per cycle.
- **Cycle members churn 2.5–4.5× more than other items** under Elo (0.36–0.43 vs 0.08–0.17). The ranking keeps rotating them, which the user sees as items swapping places for no reason.
- **The BT refit finds the best possible order almost exactly** (98.68 of a possible 98.69 for wide cycles). Glicko-2 alone leaves 1.35 points on the table there.

### 4.2 Genuine majority cycles behave like noise

![Mood voter](condorcet_mood_voter.png)

| Voter | Cyclic triads | Best possible predicted share | Dynamic Elo @1500 | Glicko-2 @1500 | Glicko-2 + BT @1500 | Gap to best | Churn (Elo / Glicko) |
|---|---|---|---|---|---|---|---|
| Mood ρ=0.9 | 0.6% | 89.01% | 87.92 | 87.85 | 87.90 | ~1.1 | 0.47 / 0.36 |
| Mood ρ=0.6 | 2.2% | 79.10% | 77.07 | 76.90 | 76.94 | ~2.1 | 0.69 / 0.61 |
| Mood ρ=0.0 | 4.0% | 72.52% | 70.05 | 70.00 | 70.15 | ~2.5 | 0.90 / 0.81 |

- All three methods get within about 1–2.5 points of the best achievable order, and none clearly beats the others.
- The real cost is that the ceiling itself is low. With independent criteria, *no* order predicts more than 72.5% of votes, yet the UI reports 99.3% "reliability" (§3.2).
- Mood voters churn about as much as medium-to-high BT noise.

### 4.3 Most cycles in a vote history come from noise

Fraction of fully observed triangles (all three pairs voted on) that are cyclic after 1,500 Glicko votes, and how often a repeat vote would confirm an edge:

| Voter | True cyclic triads | Observed cyclic triangles | Repeat confirms an edge in a cyclic triangle | Repeat confirms any edge |
|---|---|---|---|---|
| Consistent | 0.0% | 0.0% | — | 100.0% |
| BT low | **0.0%** | **3.4%** | 70.6% | 84.2% |
| BT medium | **0.0%** | **9.9%** | 68.0% | 71.8% |
| BT high | **0.0%** | **17.9%** | 59.6% | 59.9% |
| Planted, tight 16 | 0.1% | 0.1% | **100.0%** | 100.0% |
| Planted, wide | 0.6% | 0.8% | **100.0%** | 100.0% |
| Mood ρ=0.6 | 2.2% | 10.6% | 72.5% | 75.4% |
| Mood ρ=0.0 | 4.0% | 16.2% | 67.3% | 67.8% |

- Perfectly transitive noisy voters produce *more* observed cycles (up to 18%) than voters with planted cycles (≤ 0.8%). The cycle-detection idea in v4 §3.3 would mostly measure noise.
- **A repeat comparison tells them apart.** Edges in genuine (planted) cycles are confirmed 100% of the time; edges in noise cycles only 60–70%.
- The share of repeats that come out the same ("Repeat confirms any edge") directly measures voter consistency: 84% / 72% / 60% for low / medium / high noise. This number is cheap to measure in the app (§5.5).

---

## 5. Proposed countermeasures

Ordered by impact relative to effort. "Evidence" points to the section above that supports each one.

### 5.1 Make reliability data-driven: a bootstrap estimate *(implemented)*

**Status: implemented** in `core/reliability_estimator.py`, run in the background by `core/reliability_worker.py`. The Voting and Albums tabs show `min(vote-count curve, estimate)`, the approximate number of votes to the next target, and how often repeated pairs got the same answer. The curve no longer includes the mean-φ blend. See "As shipped" at the end of this section for the final settings and their accuracy.

**Problem:** §3.2. The UI overstates accuracy by up to 15 points under noise, the "votes to 94%" target is too low, and the Elo K switch fires too early.

**Proposal:** estimate reliability from the votes themselves with a **parametric bootstrap of a Bradley–Terry fit**:
1. Fit BT on the album's vote history (§5.2).
2. 20 times: re-draw the outcome of every pair that was voted on from the fitted win probabilities, refit, and measure how many pairs keep their order.
3. Report the average. Show `min(vote-count curve, bootstrap estimate)` so that neither estimate can push the displayed value up on its own.

| Voter | Method | Votes | UI today | Bootstrap estimate | Real |
|---|---|---|---|---|---|
| Consistent | Glicko-2 | 500 | 95.7 | 84.6 | 98.6 |
| BT low | Glicko-2 | 500 | 95.7 | 85.3 | 94.0 |
| BT medium | Glicko-2 | 500 | 95.7 | 85.1 | 89.2 |
| BT medium | Glicko-2 | 1500 | 99.3 | 93.4 | 94.3 |
| BT high | Glicko-2 | 500 | 95.7 | 84.1 | 80.3 |
| BT high | Glicko-2 | 1500 | 99.3 | 88.7 | 89.2 |
| BT high | Dynamic Elo | 1500 | 98.3 | 89.8 | 88.8 |
| Mood ρ=0.0 | Glicko-2 | 1000 | 98.4 | 87.9 | 83.7* |

At n=50, across all noisy and mood rows, the bootstrap estimate is never more than **4.2 points** too high; the current calculator is up to **15.4** too high. With consistent or low-noise voters it is *conservative* (up to 17 points low early on), so it errs on the safe side.

**Cost:** 10–20 BT refits per refresh. That is about 0.1 s at 1,000 items / 10,000 votes and up to about 1 s at 5,000 items / 150,000 votes with a loose tolerance. Run it in a background worker every few dozen votes, never on the vote path (§5.8).

**Rejected alternatives (also tested):** a Glicko φ-based estimate, Φ(|Δμ| / √(φᵢ² + φⱼ²)) averaged over pairs, reads ~88% at 250 votes whatever the noise level, because φ depends on the number of games, not on how consistent they were. A BT standard-error estimate is better, but still 6–9 points high early on under high noise. Of the three, the bootstrap tracks real reliability best under noise, but see the validation below.

**Validation at 200–1,000 items** ([`tests/validate_reliability_large.py`](../tests/validate_reliability_large.py); production pairing; 6/6/4 seeds; checkpoints at 2–30 votes per item; error = estimate − real reliability of the BT order). Errors were nearly identical at 200, 500 and 1,000 items, so album size is not the issue. The estimator variants below were compared at n=200:

| Estimator | Consistent voter: mean / at 30 votes per item | Noisy (BT): mean / worst over | Mood: mean / worst over |
|---|---|---|---|
| Current UI calculator (vs displayed order) | −0.5 / +3.8 | +7.6 / **+17.6** | +13.6 / **+17.9** |
| Parametric bootstrap, prior 1 (proposed above) | −11.7 / **−7.9** (Glicko −13.5) | −3.1 / +3.1 | +2.8 / +4.1 |
| Parametric bootstrap, prior 0.3 | −3.2 / −2.6 | +3.3 / +12.3 | +8.8 / +11.6 |
| Parametric bootstrap, prior 0.1 | −1.2 / −0.8 | +5.0 / +16.8 | +10.5 / +15.6 |
| Poisson (vote-resampling) bootstrap, prior 1 | −4.5 / −3.1 | +2.3 / +12.9 | +7.9 / +11.8 |
| Prior chosen per album by held-out likelihood | −3.3 / −0.7 | +1.4 / +13.2 | +6.1 / +11.5 |

**Re-run at n=200 after the fixes in §5.2 and §5.9:** no fixed-prior or cross-validated variant became both safe and accurate (weaker priors still read 12–19 points high under noise, prior 1 still 10 points low on average for consistent voters). One finding below changed: with prior 1, a consistent voter's album no longer levels off around 85%. It was 2.4 points low at 30 votes per item instead of 7.9. The plateau came mostly from Glicko-2 pairing getting stuck. The table above is the original run.

What this means:
- **The n=50 conclusion holds for safety but not for usefulness.** Prior 1 stays safe at every size (never more than 4.9 points too high). But for a consistent voter on a Glicko album it levels off around 85% while the real figure is 98%, so a well-sorted album would never reach a 94% target.
- **No variant is both safe and accurate.** Each weaker prior or alternative resampling that fixes the consistent case reads 11–17 points too high under noise. Cross-validating the prior per album also fails: under high noise it still chose a weak prior about half the time.
- **Why:** with most pairs voted on once, a consistent voter's history and a noisy voter's history look alike locally. The prior strength amounts to an assumption about voter noise, and the vote history alone cannot pin that down reliably.
- **The estimate is about the BT order.** Measured against the current Elo order it reads up to 16 points too high early on (Elo's order is much worse than BT's at first: 54% vs 69% at 2 votes per item). So 5.1 must ship together with 5.2, not before it.

**Calibrating the prior with repeat probes** ([`tests/simulate_probe_calibration.py`](../tests/simulate_probe_calibration.py); n=200; 6 seeds; both rating systems; each run repeated without probes to measure their cost):

1. About 5% of votes re-ask an earlier pair, chosen by the rule the app uses (§5.5): voted on once so far, from the last n votes but not the newest 20. Those pairs are close in rating, which is where voters are inconsistent. The answer counts as a normal vote.
2. For each candidate prior (1, 0.3, 0.1, 0.03), the BT fit predicts how often the probed pairs should repeat their first answer: the mean of p² + (1 − p)².
3. Use the **strongest** prior whose prediction reaches the one-sided 95% lower confidence bound (Wilson) of the observed repeat rate. Sampling noise from few probes therefore pushes towards caution. Below 30 probes, use prior 1.
4. Run the parametric bootstrap with that prior. Nothing here is fitted to the simulated voters.

| Voters | Fixed prior 1, no probes: mean / worst over / at 30 votes per item | Probe-calibrated: mean / worst over / at 30 votes per item | Accuracy change caused by the probes |
|---|---|---|---|
| Consistent | −10.1 / −2.3 / −2.4 | −3.0 / +0.5 / **−0.4** | +0.4 mean, −1.5 worst |
| Noisy (BT spreads 3.0 / 1.5 / 1.0 / 0.75) | −2.6 / +3.7 / −0.6 | −1.7 / +3.8 / −0.5 | −0.3 mean, −1.8 worst |
| Mood (genuine cycles) | +2.8 / +3.9 / +3.2 | +4.3 / **+8.1** / +5.3 | +0.1 mean, −1.7 worst |

This table was re-measured after the solver and pairing fixes described in §5.2 and §5.9.

- **The consistent-voter problem is solved** once about 30 probes exist (≈ 3 votes per item at 5%): a well-sorted Glicko album now reads 98.9–99.6% against 99.3–100% real at 10–30 votes per item. With the fixed prior 1 it reads 84–92% at 10–20.
- **Safety is kept under noise**, including at a noise level (spread 1.0) used in no earlier experiment: never more than 3.8 points high.
- **The mood voter reads up to 8.1 points high.** Its pairs are won either always or 2 times in 3, which BT cannot represent, so late in the run the calibration picks a weak prior. That is worse than the fixed prior (+3.9) but far better than today's calculator (+13.6 mean, +17.9 worst).
- **Probes cost little accuracy:** under half a point on average for every kind of voter, and 1.8 points at worst.
- **The first version of this test** used a simpler rule: exactly every 20th vote, with no 20-vote gap, and pairs could be probed repeatedly. The results were similar (worst over: noisy +3.7, mood +6.4), so the estimate does not depend on these details.
- **One choice was made after seeing results:** the first run also offered prior 3.0. It added no safety (worst +3.0 vs +3.1) but made noisy albums read up to 8 points low, so it was dropped. The held-out spread-1.0 voter was kept in the re-run to check this did not overfit.

**Revised recommendation:**
1. Ship 5.2 (BT ranking) first.
2. Add repeat probes (5.5) at 1 in 20 votes, drawn from recent pairs.
3. Show the probe-calibrated bootstrap as the reliability figure. Use prior 1 until 30 probes exist, and keep `min(vote-count curve, estimate)` as a guard.
4. Do not promise "94% = done" to voters whose measured repeat rate is low. Show the measured consistency instead (§5.5).

**Not yet tested:** real users may *remember* a recent pair and repeat their answer from memory. That would inflate the measured consistency, and with it the estimate. The app therefore never re-asks one of the newest 20 votes. Whether that gap is long enough is unknown; a longer one would give less informative (more distant) pairs. Check this with real usage data before trusting the calibrated figure fully.

**As shipped** ([`tests/validate_reliability_estimator.py`](../tests/validate_reliability_estimator.py) runs the app's own estimator; both rating systems; 10 / 6 / 3 seeds at n = 20 / 50 / 200). Error = shown figure − real accuracy of the displayed ranking, as the range of averages over 2–30 votes per item:

| Voters | n = 20 | n = 50 | n = 200 | Highest 95th percentile |
|---|---|---|---|---|
| Consistent | −20.5 to −1.2 | −16.0 to −1.2 | −10.8 to −1.1 | −0.8 |
| Low noise (BT 3.0) | −15.8 to −1.9 | −12.5 to −0.7 | −7.8 to −2.2 | +0.5 |
| Noisy (BT 1.5 / 1.0 / 0.75) | −6.1 to −0.3 | −1.5 to −0.2 | −0.1 to +0.5 | +8.6 (2 votes per item); ≤ +4.8 from 12 votes per item |
| Mood (genuine cycles) | −1.7 to +3.6 | +0.5 to +3.7 | +2.7 to +5.1 | **+10.3** (n=20, 6 votes per item) |

- **It is pessimistic early on for consistent voters.** At 4 votes per item it reads 8–18 points low. It cannot tell a consistent voter from a lucky one until some repeats exist.
- **It still reads high for voters with genuine cycles**, on average by up to 5 points.
- **10 repeats are enough to start calibrating, not 30.** At 5% probes, 30 repeats take about 600 votes whatever the album size, so small albums stayed uncalibrated for most of their life. Starting at 10 made consistent voters read up to 6 points less pessimistic at n=50, and changed noisy voters by less than half a point. Mood voters read up to half a point higher early on. The confidence bound already handles small counts.
- **All repeated pairs count as repeats**, not only probes. Small albums run out of new pairs.
- **Refitting the resamples with the displayed ranking's prior (1) was tried and rejected.** It was marginally safer at n = 20–50, but a perfectly consistent voter on a 200-item Glicko album then stuck at 93% (real: 98%). This was tested before the fixes in §5.2 and §5.9.
- **Fits stop after 300 iterations** instead of 3,000. On a consistent and a low-noise 200-item run the estimates changed by at most 0.03 points.
- **"Votes to target" is a rough guide.** It assumes the error shrinks with the square root of the votes. In groups with enough cases, the median projection was 0.69–1.33 times the votes actually needed, but in the worst of them one projection in ten was at least 2.7 times too high.

Related changes:
- **Drop the mean-φ blend** (§3.2; done in the app). It moves the estimate the wrong way under noise. The effect is small, but it carries no information about voter consistency.
- **Drive the Dynamic-Elo K switch from the data**, e.g. from the bootstrap estimate, or replace it with §5.3.

### 5.2 Rank by an offline Bradley–Terry refit *(high priority; tested)*

**Problem:** Elo's mid-run accuracy dip (§3.6), order dependence, cycles handled sub-optimally (§4.1), and the need for a fitted model for §5.1.

**Proposal:** keep Elo or Glicko for live pairing, but compute the *displayed* ranking with a BT maximum-likelihood fit over the full vote history: the MM algorithm (Hunter 2004) plus a weak prior so that unbeaten items stay finite. The existing `votes` table already holds everything needed, and double votes (weight 2) can count as two wins.

**Evidence:**
- Consistent voters, 500 votes: 99.4% (refit) vs 93.1% (Dynamic Elo).
- Wide planted cycles: 98.68 of 98.69 possible, vs 97.34 for Glicko-2.
- Never meaningfully worse than the live rating in any scenario.

Under noise the gain is small (+0–0.6 points), so present this as robustness and order independence rather than extra accuracy.

**Status: implemented** in `core/bradley_terry.py` and `Database.refresh_bt_scores`. The Ranking tab sorts by and shows the BT score (1200 + 173.72 × log-strength); Elo/Glicko still choose the pairs. Scores are refitted when the ranking is loaded, only if the album's votes or items changed, and on the UI thread rather than in a background worker. Measured time to load a ranking page, including reading votes and writing scores:

| Items / votes | First load | Nothing changed | After 1 new vote | After 100 new votes |
|---|---|---|---|---|
| 200 / 6,000 | 12 ms | 0.4 ms | 8 ms | 10 ms |
| 1,000 / 30,000 | 76 ms | 1.4 ms | 35 ms | 56 ms |
| 5,000 / 150,000 | 575 ms | 6.6 ms | 185 ms | 247 ms |

**Solver bug, fixed.** The first version updated all items at once without damping. With many consistent votes it could flip between two wrong answers forever and stop wherever the iteration limit caught it. At n=8 with every pair answered 9 times by a perfectly consistent voter, 2 of 28 pairs were in the wrong order; small albums with many votes were affected most. The step is now halved whenever it reverses direction. Checked against an independent exact (Newton) solution for 3–1,000 items, up to 100 votes per item and priors 1, 0.3 and 0.03: at least 99.99% of pairs are in the same order. Scores stored by the old version are redone automatically (`BT_FIT_VERSION`).

**Cost (solver only, from the benchmark):** one fit per ranking refresh: a cold fit takes ≤ 0.5 s at 5,000 items / 150,000 votes, about 5× faster than today's `_recalculate_glicko2` replay. A warm re-fit after new votes takes ≤ 0.13 s (§5.8). It also makes album export/import, recalculation and vote deletion trivially consistent, because the ranking becomes a pure function of the vote history.

### 5.3 Elo: replace the global K switch with per-item decaying K *(medium priority; tested)*

**Proposal:** K for each item = max(6, 32 / (1 + votes_item / 10)). New items move fast and settled items move little. No dependence on the reliability calculator.

**Evidence:** best or near-best accuracy at every noise level (n=50 @1500: 100.0 / 97.0 / 94.5 / 89.4% vs Dynamic Elo 99.4 / 96.6 / 93.7 / 88.8%). It also roughly halves late rank churn (0.54 vs 0.96 at high noise; 0.04 vs 0.25 with consistent voters).

**Caveats:** only one parameter set was tried, and it was not tuned on held-out runs. A decaying K adapts slowly if a user's taste *changes* over time; that scenario was not simulated. A floor of 6 keeps some responsiveness.

### 5.4 Show uncertainty as tiers, not false precision *(medium priority; partly tested)*

**Problem:** rank churn (§3.4), cycle members swapping places (§4.1), and near-equal items that no number of votes can order with confidence (adjacent-rank agreement 52–57% under BT noise).

**Proposal:** group items whose relative order is not resolved into **tiers** shown as ties. Two items share a tier when their BT confidence intervals overlap, or when they swap in more than a set share of bootstrap resamples. Keep the ordering *within* a tier stable (by first appearance or by name) so the display stops reshuffling. Items in one planted cycle would end up in the same tier.

**Status:** the inputs (BT variances, bootstrap orders) are computed and validated in §5.1. The tiering rule itself and its effect on perceived churn are untested.

### 5.5 Consistency probes: a small share of deliberate repeats *(implemented; 5.1 depends on it)*

**Status: implemented** in `Database._get_probe_pair`. Each served pair has a 5% chance of being a repeat, drawn from pairs voted on exactly once within the last max(50, n) votes, excluding the newest 20 votes and the items just shown. Left and right are shuffled. The answer is an ordinary vote, so no schema change was needed. `Database.get_vote_consistency` derives the repeat rate from the history; it ignores double votes that older versions stored as two rows. The app shows the rate once there are 10 repeats. Preferring cycle-closing pairs was not implemented.

**Problem:** the app cannot tell a careless voter from a careful one, or noise cycles from real ones (§4.3).

**Proposal:** about 1 in 20 votes, show a pair voted on earlier, preferring edges that close a cyclic triangle. Use the results to:
- **Measure voter consistency** (the share of repeats answered the same way), and report it next to reliability. It also sets a realistic target: at ~70% consistency, tell the user that 94% will take very many votes instead of promising it.
- **Separate noise cycles from real ones:** cycle edges confirmed on repeat are real; edges that flip were noise.
- Feed the BT fit, which uses repeated pairs naturally.

**Evidence:** §4.3 shows the probe separates the two cleanly (100% vs 60–70% confirmation). A 5% share of probes costs at most about 1 point of accuracy on average, and its repeat rate is enough to calibrate the reliability estimate (§5.1, "Calibrating the prior with repeat probes"). Preferring cycle-closing pairs was not simulated.

### 5.6 Let users say "too close to call" *(low priority; untested)*

Under BT noise, adjacent items are near coin flips (52–57% agreement), so forced choices on them add noise. A **tie / skip** answer, recorded as a draw (score 0.5, supported by both `Rating` and `Glicko2Rating`; BT handles it as half a win each), would turn those coin flips into honest "equal" signals. The existing double vote is the counterpart at the confident end. Not simulated: it depends on how real users would use the option.

### 5.7 Not recommended

- **Tuning Glicko-2 τ:** σ does not respond in this setup (§3.3).
- **Removing rematch avoidance wholesale:** no clear gain under noise, and a loss for consistent voters (§3.5).
- **Counting cycles in the raw vote graph as an "intransitivity score":** it mostly measures noise (§4.3). Use probes (§5.5) instead.
- **Penalising or discarding votes that create cycles** (the v4 §3.3 "cycle correction" idea). Most such votes are noise in a transitive preference, and down-weighting them biases the fit. The BT fit already weighs conflicting evidence correctly.

### 5.8 Performance at large album sizes

Measured with [`tests/benchmark_fix_costs.py`](../tests/benchmark_fix_costs.py) (single core, numpy, synthetic medium-noise votes). Pairs were either rank neighbours, which mimics production and is the slow case for the solver, or uniformly random. The BT solver works on a sparse list of distinct voted pairs, so memory and work per iteration grow with the number of pairs, not with n². The dense n×n code in the simulation script is for n=50 only.

| Items | Votes | BT fit, cold | BT re-fit after 1 / 100 new votes | Bootstrap (10 refits, loose tolerance) | Bootstrap (20 refits, tight) | Load votes + write scores (SQLite) | Today's Glicko-2 replay | Peak memory |
|---|---|---|---|---|---|---|---|---|
| 200 | 6,000 | 3–15 ms | 1–3 ms | — | 80–150 ms | 4 ms | 108 ms | < 0.3 MB |
| 1,000 | 10,000 | 5–16 ms | 2–7 ms | — | 145–260 ms | 7 ms | 181 ms | 0.4 MB |
| 1,000 | 30,000 | 12–97 ms | 5–26 ms | 180 ms | 240–875 ms | 20 ms | 542 ms | 1.2 MB |
| 5,000 | 50,000 | 24–82 ms | 15–32 ms | 245 ms | 0.6–1.3 s | 38 ms | 0.9 s | 1.7 MB |
| 5,000 | 150,000 | 55–458 ms | 25–132 ms | 0.7–1.1 s | 1.0–7.2 s | 105 ms | 2.7 s | 4.9 MB |

Ranges span random → neighbour pairing; neighbour pairing is the upper end. The Newman (2023) iteration was used. On neighbour-paired data the classic Zermelo/MM iteration takes about the same time; on random pairs it is 5–20× slower.

Cost per countermeasure:

| Countermeasure | Cost on each vote | Periodic cost | Verdict |
|---|---|---|---|
| 5.1 Bootstrap reliability | none, runs in the background | measured, noisy / consistent voter: 0.05 / 0.2 s (200 items / 6,000 votes), 0.4 / 1.7 s (1,000 / 30,000), 2.3 / 10 s (5,000 / 150,000) | Implemented. While voting, recomputed every 10 votes or 2% of votes, whichever is larger; also when the Voting or Albums tab is opened after a change. The longest pause measured on the UI thread was 39 ms. In large albums, weak priors for consistent voters converge slowly, hence the higher cost |
| 5.2 BT ranking | none, if run in the background | warm re-fit ≤ 0.13 s; cold ≤ 0.5 s | Keep per-album pair counts in memory (no reload per vote); write scores to an indexed `media` column so ranking-tab sorting and paging stay in SQL. A cold fit on album open is faster than the recalculation users already wait for after deleting a vote |
| 5.3 Per-item decaying K | slightly *less* than today | none | Uses the item's `votes` column instead of counting album media and votes on every vote |
| 5.4 Tiers | none | O(n × refits), negligible on top of the bootstrap | Derived from the bootstrap resamples; store a tier id per item |
| 5.5 Consistency probes | on ~5% of pairs: 0.2 ms (200 items / 6,000 votes), 0.7 ms (1,000 / 30,000), 4 ms (5,000 / 150,000), measured | reading the repeat rate: 3 / 15 / 82 ms | Implemented. Do not read the repeat rate on every vote |
| 5.6 Tie answer | none | none | Needs a draw flag in `votes` (schema migration) |

**Rule of thumb:** nothing here needs to touch the vote path. Elo/Glicko pairing and updates stay exactly as they are. Everything new runs in a debounced background job whose worst case is about 10 s at 5,000 items / 150,000 votes and under 2 s up to 1,000 items / 30,000 votes.

**Deleting items or votes** ([`tests/benchmark_delete_cost.py`](../tests/benchmark_delete_cost.py), real `Database` class, on-disk SQLite, one mid-ranked item deleted):

| Case | Before the fix: replay of every album | Now: replay of the item's album only | Proposed: SQL delete + BT warm re-fit + write scores |
|---|---|---|---|
| Glicko, 1,000 items / 30,000 votes | 0.27 s | 0.27 s | 30 ms |
| Elo, 1,000 items / 30,000 votes | 0.20 s | 0.10 s | 31 ms |
| Glicko, 5,000 items / 50,000 votes | 0.50 s | 0.50 s | 48 ms |
| Glicko, 5,000 items / 150,000 votes | 1.42 s | 1.42 s | 175 ms |
| Elo, 5,000 items / 150,000 votes | 1.15 s | 0.36 s | 171 ms |
| Small album (100 / 1,000) next to a 5,000 / 150,000 album | **1.43 s** | 0.01 s | 3 ms |

- **Elo and Glicko have to replay the history after a deletion; BT does not.** Elo/Glicko ratings depend on vote order, so removing votes means replaying everything that came after them. A BT fit depends only on the vote counts per pair: drop the deleted item's pairs, warm-start from the previous strengths, and it converges in 30–100 iterations.
- **Fixed independently of these proposals:**
  - Deleting media or votes now replays only the affected albums. Before, `_recalculate_ratings()` replayed every album, so deleting from a small album cost as much as replaying the largest one.
  - The Elo replay counts votes in memory instead of running one `UPDATE` per vote, which makes it about 2–3× faster.
  - Single deletes from the Ranking and Voting tabs run on a worker thread behind a modal busy dialog. They no longer freeze the app during the replay.
  - The Glicko replay itself is unchanged; replacing it is what the BT approach is for.
- **Keeping pairing ratings in sync without a replay** *(untested)*: once BT drives the displayed ranking, set each item's Elo/Glicko rating from its BT score instead of replaying. Both systems use the same logistic scale, so rating = 1200 + 173.72 × β. Glicko φ could be taken from the BT variance in the same way (capped at 350). This turns every deletion into the "proposed" column above, but its effect on pairing has not been simulated.
- **The decaying-K rule (§5.3) still needs a replay** if Elo stays the displayed ranking; the cost is the same as the current Elo replay (middle column). Bootstrap and tiers only need to be marked stale and recomputed in the background.

**Caveat:** the large synthetic albums used for timing showed the bootstrap reading 2–9 points low. The validation in §5.1 confirms that the prior-1 bootstrap is pessimistic for consistent voters at every album size, and that no fixed-prior variant is both safe and accurate without a voter-consistency measurement.

### 5.9 Pairing once items have met everyone *(implemented)*

**Problem:** when the chosen item had no new opponent, the app always asked about its nearest neighbour again. In a consistent voter's 20-item Glicko album the same pair came up about 95 times in 600 votes. In 200-item Glicko albums the most uncertain item could keep its turn although it had nobody new to meet, one pair came up about 500 times in 6,000 votes, and accuracy stopped at 97.6%.

**Change** (`Database.get_pair_for_voting`):
- If the most uncertain item has nobody new to meet, the least-voted item takes its turn.
- If that one has nobody new either, it meets its nearest neighbour again, unless they already met more than 5 times more often than the item and its least-met opponent (`MAX_EXTRA_MEETINGS`).

Real accuracy, average over 12–30 votes per item, before → after (both with the fixed solver), and the most meetings of one pair:

| n | Rating | Consistent | Low noise | Noisy (BT 1.0) | Mood | Most meetings |
|---|---|---|---|---|---|---|
| 8 | Glicko-2 | 100 → 100 | 99.1 → 99.2 | 94.4 → 93.9 | 92.2 → 90.2 | 75 → 12 |
| 8 | Elo | 100 → 100 | 99.6 → 99.3 | 94.9 → 93.9 | 93.6 → 90.0 | 41 → 12 |
| 20 | Glicko-2 | 100 → 100 | 97.3 → 97.5 | 91.2 → 91.1 | 87.3 → 87.5 | 94 → 7 |
| 20 | Elo | 100 → 100 | 97.7 → 97.4 | 91.1 → 91.2 | 87.8 → 87.6 | 35 → 7 |
| 50 | Glicko-2 | 99.6 → 99.9 | 95.5 → 95.8 | 89.4 → 90.3 | 85.2 → 85.7 | 138 → 7 |
| 200 | Glicko-2 | 97.6 → 99.3 | 95.4 → 95.8 | 88.6 → 88.9 | 83.9 → 84.0 | 517 → 2 |

(150 / 60 / 10 seeds at n = 8 / 20 / 50, 3 at n = 200. Elo at 50 and 200 items hardly changes.)

- **Repeating close pairs is useful** for inconsistent voters, so a rule that spreads repeats evenly over all pairs was rejected: with the old solver it cost them 1–3 points at n = 8–20.
- **The limit has a price in tiny albums:** at n=8, noisy voters lose up to 1 point and mood voters 2–4 points, compared with unlimited repeats. It was accepted because being asked the same question dozens of times is worse.

---

## 6. Implications for the v4 thresholds

- **85% (K switch):** keep the idea of lowering K, which is justified under noise (§3.3), but take the trigger from the data or replace the switch with per-item decay (§5.3).
- **94% ("settled"):** a reasonable target for consistent voters only. Under medium noise it takes about 30 votes per item, and at high noise it is not reachable in practice. Pair it with the measured consistency (§5.5) and a data-driven estimate (§5.1), or define "settled" as *the bootstrap estimate stopped rising / the tiers stopped changing* rather than a fixed percentage.
- **"Prefer Glicko2 for new albums":** still sensible for consistent voters. Under noise the advantage largely disappears, so it is no longer a strong recommendation.

---

## 7. Limitations

- The main experiments use n=50 and 8 seeds. The reliability-estimate validation (§5.1) repeats the key comparisons at n = 200 / 500 / 1,000, with nearly identical errors at all three sizes. Votes-to-threshold numbers (§3.1) have not been re-measured at larger sizes.
- Item quality is normally distributed. Real albums with clear tiers (a few favourites, many fillers) would converge faster on the tiers and slower within them.
- Simulated voters are stationary. Changing taste over time, fatigue, and position bias (left vs right) are not modelled, and they would add their own noise.
- Voter noise levels are chosen to span a range. They are not measured from real users; §5.5 would provide that measurement.
- Decaying-K parameters and the bootstrap size (20) were fixed in advance, not optimised.

## 8. Reproducing

```bash
python tests/simulate_noisy_voters.py   # prints every table, writes the three PNGs into docs/
python tests/benchmark_fix_costs.py     # cost of the countermeasures at 200–5,000 items (§5.8)
python tests/benchmark_delete_cost.py   # deleting an item: full replay vs BT re-fit (§5.8)
python tests/validate_reliability_large.py 200 500 1000   # reliability estimators at larger sizes (§5.1); n=200 alone takes ~10 min on 8 cores
python tests/simulate_probe_calibration.py 200 --grid 1,0.3,0.1,0.03   # repeat-probe calibration (§5.1)
python tests/validate_reliability_estimator.py          # the estimator as shipped (§5.1); under a minute on 8 cores
```
