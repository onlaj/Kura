# Reliability Threshold Justification for ELO-Based Ranking System
**Version**: 4.0

---

## 1. Introduction
This document outlines the rationale for selecting critical reliability thresholds in the ranking system. The thresholds of **85%** (used to trigger the transition from coarse to fine adjustments via K-factor reduction) and **94%** (a practical “album is settled” target, past which each additional percent costs disproportionately many votes) are design conventions that the simulations below support but do not uniquely determine (see §3).

Version 4 re-measures convergence under the production pairing improvements (rating-nearby opponents + rematch avoidance; Glicko albums additionally prefer high-uncertainty items) and the recalibrated `ReliabilityCalculator` (system-aware Elo vs Glicko curves, optional mean-φ blending). Glicko-2 volatility (σ) is now solved with the Illinois algorithm from Glickman 2012 rather than left unchanged.

The simulation framework incorporates three methods—Dynamic ELO (with K-factor adaptation), Fixed ELO (K=16), and Glicko2. For the shared-outcome method comparison, all three are updated on the same vote sequence (objective ground-truth winner) using the production Elo pairing rule: least-voted primary, nearest-rated opponent within a widening window (±100, ±200, then any), rematch avoidance, and exclusion of the previous pair's items. The rating window is keyed on Dynamic-Elo ratings, which gives Dynamic ELO a modest advantage over Fixed ELO (quantified in §2). Production Glicko pairing (high-φ primary) is evaluated separately in §2.2. All simulations share one pairing implementation (`tests/sim_pairing.py`) that mirrors `Database.get_pair_for_voting`.

A key assumption of the current system is that there exists an objective ground-truth ordering of media items. However, when dealing with subjective evaluations, phenomena such as **Condorcet cycles** may occur—situations where comparisons yield intransitive results (e.g., A > B, B > C, yet C > A). While the current reliability calculation does not account for these cycles, they are acknowledged here.

---

## 2. Test Results Summary
The system was tested using synthetic datasets with objective ground-truth rankings. For each method, the vote count was recorded at which the "real" reliability first reached 80%, 85%, 90%, and 95% (averaged over 6 seeds, checked every 5 votes).

**Definitions and assumptions:**
- **Real reliability** is the percentage of all item pairs that the current ranking orders the same way as the ground truth (a pairwise-concordance measure; 50% equals a random order, 100% a perfect one).
- **Voters are perfectly consistent:** the objectively better item always wins. This makes every figure in this document a *best case*. Real, noisy or subjective voting converges more slowly and levels off below 100% (see §3.3).
- Only seed averages are reported; seed-to-seed spread is not shown.

### Case 1: `n=20` Media Items

| Method       | Votes for 80% | Votes for 85% | Votes for 90% | Votes for 95% |
|--------------|---------------|---------------|---------------|---------------|
| Dynamic ELO  | 22            | 38            | 52            | 92            |
| Fixed ELO    | 22            | 38            | 52            | 92            |
| Glicko2      | 23            | 31            | 42            | 67            |

![Reliability Comparison Graph](avg_reliability_comparison_n20_v4.png)

Compared with [v3.0](reliability_thresholds_v3.md) (legacy random pairing): Glicko2 reaches 90% in **42** votes vs **74**, and 95% in **67** vs **149**.

At n=20 the calculator-driven K switch (see §3.1) does not happen until vote 92, so Dynamic ELO runs at K=32 for the whole measured range. Even so, it is indistinguishable from Fixed ELO (K=16). With consistent voters and nearby pairing, the K value barely matters for small albums.

### Case 2: `n=50` Media Items

| Method       | Votes for 80% | Votes for 85% | Votes for 90% | Votes for 95% |
|--------------|---------------|---------------|---------------|---------------|
| Dynamic ELO  | 64            | 98            | 159           | 290           |
| Fixed ELO    | 64            | 98            | 159           | 829           |
| Glicko2      | 61            | 91            | 128           | 218           |

![Reliability Comparison Graph](avg_reliability_comparison_n50_v4.png)

Key observations for n=50:
- All methods still reach 80% rapidly (~61–64 votes)
- Glicko2 reaches 90% in **128** votes (v3: 252); Dynamic ELO in **159** (v3: 303)
- Dynamic and Fixed ELO are identical up to 90%. Above 90%, Dynamic ELO pulls well ahead (290 vs 829 votes to 95%). Roughly half of that gap is a pairing artifact: re-running with the rating window keyed on *Fixed*-Elo ratings gives 326 vs 592 votes. The rest comes from the larger rating spread built up during the K=32 phase, which ends at vote 229 (real reliability ≈ 92–93%)
- Glicko2 remains the fastest path to 95% (218 votes)
- **Elo accuracy is not monotonic.** The thresholds above record the *first* crossing, which hides a later regression visible in the graph. After ~350 votes, Dynamic ELO drops from ~96% to ~92.5% and Fixed ELO from ~92% to ~73% (around vote 500). Both recover only as the album approaches all 1225 possible pairs. Glicko2 rises steadily. The likely cause, not yet confirmed: once each item's nearby rivals have all been compared, rematch avoidance forces increasingly distant opponents, and path-dependent Elo ratings drift under that schedule. The same pairing runs in production, so mature Elo albums may lose accuracy as votes accumulate

Votes to **94%** real reliability: n=20: Dynamic ELO ≈ **81**, Fixed ELO ≈ **80**, Glicko2 ≈ **63**; n=50: Dynamic ELO ≈ **268**, Fixed ELO ≈ **823**, Glicko2 ≈ **198**.

---

### 2.1 Scaling Analysis

Testing across dataset sizes from 10 to 1000 items (`tests/test_glicko2.py`; 3 seeds; production Elo pairing keyed on Elo ratings and shared by both systems; reliability checked every max(5, min(50, n/4)) votes). **"ELO" in this table is Fixed ELO with K=32**, not Dynamic ELO:

| Media Items | ELO (K=32) 85% | Glicko2 85% | ELO (K=32) 93% | Glicko2 93% |
|-------------|----------------|-------------|----------------|-------------|
| 10          | 17             | 17          | 22             | 22          |
| 20          | 38             | 30          | 73             | 58          |
| 50          | 108            | 100         | 312            | 200         |
| 100         | 225            | 200         | 742            | 383         |
| 200         | 483            | 400         | 1850           | 833         |
| 500         | 1283           | 1083        | 4733           | 2200        |
| 1000        | 2600           | 2083        | 9550           | 4383        |

![Reliability Scaling Comparison Graph](reliability_scaling_comparison.png)

These numbers are not directly comparable with §2: the Elo variant differs (K=32 rather than Dynamic ELO), and there are fewer seeds and a coarser check interval.

#### Early Convergence (85% Threshold)
- At n=10 the two systems are tied; from n=20 upward Glicko2 is consistently ahead.
- At 1000 items, Glicko2 needs about **20%** fewer votes than Elo (2083 vs 2600).

#### High Reliability (93% Threshold)
- The gap widens: at 1000 items Glicko2 needs about **54%** fewer votes (4383 vs 9550).
- Absolute vote counts are well below v3 for both systems (v3 at n=1000: 13666 / 9533), because nearby pairing with rematch avoidance wastes fewer comparisons.

#### Scaling Patterns
- Above ~200 items, votes per item at 93% level off: about **4.4** for Glicko2 and about **9.5** for Elo (K=32), so total votes grow roughly linearly with album size.
- Glicko2’s advantage remains largest when targeting 93%+.

---

### 2.2 Pairing Efficiency (Legacy vs Production Smart Pairing)

Production Glicko albums pick the highest-φ (most uncertain) item first, excluding the previous pair's items, then the nearest-rated opponent within a widening window (±100, ±200, then any), avoiding previously compared edges whenever any opponent remains. Against legacy least-voted + random opponent pairing, this cuts votes to real reliability thresholds substantially (6 seeds, checked every 25 votes):

| n   | Threshold | Legacy Votes | Smart Votes | Savings |
|-----|-----------|--------------|-------------|---------|
| 20  | 85%       | 58           | 50          | 14%     |
| 20  | 90%       | 83           | 54          | 35%     |
| 20  | 94%       | 129          | 75          | 42%     |
| 50  | 85%       | 146          | 100         | 31%     |
| 50  | 90%       | 258          | 133         | 48%     |
| 50  | 94%       | 479          | 183         | 62%     |
| 100 | 85%       | 262          | 192         | 27%     |
| 100 | 90%       | 500          | 279         | 44%     |
| 100 | 94%       | 1125         | 400         | 64%     |

![Pairing Improvement Delta](pairing_improvement_delta.png)

**Real-life takeaway:** for a typical Glicko album, uncertainty-aware pairing with rematch avoidance saves roughly **15–65%** of votes, depending on album size and target reliability. Savings are smallest for small albums at 85% and largest for larger albums at 94%.

---

## 3. Threshold Justification

### 3.1 First Goal: 85% Reliability
The **85%** threshold remains the system behavior transition point:

- **Dynamic K-Factor Activation:**
  - K=32 while the *calculated* (UI) reliability is below 85% enables rapid coarse sorting
  - K=16 once the calculated reliability reaches 85% permits finer adjustments
- **UI milestone:** “Votes to 85%” is the first progress target shown while reliability is still low

**Calculated vs real reliability:**
The switch is driven by `ReliabilityCalculator` (Elo curve), not by real reliability, and the calculator is conservative. At n=50 it reaches 85% at vote 229, when real reliability is already ≈ 92–93% (Dynamic ELO reaches 85% real at ~98 votes and 90% at ~159). At n=20 the switch comes at vote 92, by which point real reliability is about 95%. In practice, K=32 covers almost the whole climb and K=16 only the final refinement.

**Status of the 85% choice:**
85% is a design convention, not a measured optimum. No alternative switch point (e.g. 70/80/90%, or a votes-per-item rule) has been simulated. The n=20 result in §2, where K=32 and K=16 perform identically, suggests the exact switch point matters little with consistent voters. Its value is more likely to show up under noisy voting, where a smaller K damps noise.

---

### 3.2 Second Goal: 94% Reliability
94% is used as the practical "album is settled" target:

- **For ELO Methods (n=50):**
  - Dynamic ELO crosses 94% at approximately **268** votes
  - Fixed ELO is much slower (~**823**). Part of this gap comes from the pairing window being keyed on Dynamic-Elo ratings (see §2), so it overstates the benefit of the dynamic K schedule
- **For Glicko2 (n=50):**
  - Shared-pairing Glicko reaches 94% at approximately **198** votes
  - Production high-φ pairing reaches 94% at ~**183** votes (see §2.2)

**What the data does and does not show:**
The last few percent are clearly expensive. At n=50, Glicko2 needs ~70 votes to go from 90% to 94% but ~20 more to reach 95%, and Elo needs far more. However, with perfectly consistent simulated voters every curve keeps rising towards 100%, so these simulations show no true plateau at 94%. With real voters, inconsistent or subjective votes set a ceiling below 100%, and that ceiling (not the 94% figure itself) is where extra votes stop helping. 94% is a reasonable stopping convention, but it has not been derived from a measured plateau.

---

## 3.3 Addressing Subjective Intransitivity and Condorcet Cycles
While the current reliability calculations assume an objective ground-truth ranking, real-world subjective evaluations may produce [Condorcet cycles](https://en.wikipedia.org/wiki/Condorcet_paradox), where preferences are intransitive (e.g., A > B, B > C, C > A). These cycles can distort the perceived reliability of the ranking system.

More generally, all simulations in §2 assume a voter who never contradicts the ground truth. Even without cycles, real voters are inconsistent on close pairs. That slows convergence and caps attainable real reliability below 100%, and it may narrow the gap between Glicko2 and Elo. Simulating noisy voters (e.g. a Bradley–Terry model, where the chance that the better item wins grows with the quality gap) is the most important missing experiment. **This experiment has now been run, together with Condorcet-cycle voters: see [noisy_voters_and_cycles.md](noisy_voters_and_cycles.md).** In short, the UI calculator overstates reliability by up to ~15 points under noise, and the cycle-correction ideas below are revisited there (§5.7).

**Potential future improvements to address this include:**

* **Intransitivity Detection:**
Track and quantify occurrences of cyclic comparisons. If cycles are frequent, the system could flag these instances and adjust the confidence in its global ranking accordingly.

* **Bayesian or Probabilistic Models:**
Incorporate uncertainty into the ranking process by using models such as [TrueSkill](https://en.wikipedia.org/wiki/TrueSkill). This could weight votes differently based on their consistency, thereby mitigating the impact of outlier cyclic comparisons.

* **Cycle Correction Techniques:**
Implement smoothing or penalty mechanisms for conflicting votes. By reducing the influence of a vote that creates a cycle, the system could enhance overall stability without altering the reliability calculation method.

---

## 4. Reliability Calculation Improvements
> **Update:** the app no longer shows this vote-count curve on its own. It shows the lower of the curve (without the φ blend) and an estimate made from the votes themselves, because the curve alone overstates reliability for inconsistent voters. See [noisy_voters_and_cycles.md §5.1](noisy_voters_and_cycles.md). The Dynamic-Elo K switch still uses the curve.

The UI reliability estimate is now **system-aware** and calibrated to the empirical vote densities above:

1. **Initial Phase:** Rapid early gains as coarse order appears
2. **Development Phase:** Mid-stage sorting as nearby comparisons refine ranks
3. **Refinement Phase:** Asymptotic approach to the ceiling

Additional v4 behaviors:
- **Elo albums** stretch effective votes-per-item (×0.70) so the same 85%/94% UI targets require denser history (~12 vpi for 94% at large n)
- **Glicko albums** use the faster curve (~8.3 vpi for 94%) and may blend mean residual RD (φ) for a small additional boost once uncertainty has collapsed
- **Required-votes** search uses the same parameters, so “Votes to 94%” matches the calibrated curve

Correlation with measured Glicko real reliability (n=50, averaged curves; Glicko calc includes live mean-φ blend):

| Votes | Old Calc (%) | Elo Calc (%) | Glicko Calc (%) | Actual Glicko (%) |
|-------|--------------|--------------|-----------------|-------------------|
| 40    | 59.9         | 62.2         | 67.4            | 75.6              |
| 110   | 70.8         | 75.0         | 81.5            | 88.0              |
| 290   | 83.0         | 87.7         | 92.1            | 96.2              |
| 510   | 88.6         | 92.9         | 95.8            | 98.9              |

The previous single curve needed ~20 votes/item to report 94%; the Glicko UI curve now reaches that target near ~8.3 votes/item (Elo ~12).

The UI curve remains **conservative** versus measured real reliability, at every album size:
- At n=50, Glicko real reliability hits 94% around ~183–198 votes under smart/shared pairing, while `calculate_required_votes` reports ~413 (~2×). Dynamic ELO reaches 94% real at ~268 votes vs a calculated 596.
- At large n, measured Glicko2 reaches 93% at ~4.4 votes/item (§2.1), about half the calculator's 8.3 votes/item for 94%. Elo (K=32) measures ~9.5 votes/item vs the calculator's ~12.
- The 85% milestone is also late: the Glicko calculator reports 85% at 160 votes for n=50, while real reliability gets there at ~91–100.

Progress text therefore understates how settled an album already is, rather than declaring “done” too early. Because the simulations assume consistent voters (§2), some of this margin is reasonable headroom for real, noisier voting.

Two implementation notes:
- `calculate_required_votes` assumes mean φ stays constant. For Glicko albums the displayed “votes to target” therefore drops faster than the vote count as φ falls.
- Its binary search returns as soon as it gets within 0.1 points of the target, so it can be slightly off the exact minimum (by up to ~0.5% of the answer, e.g. 2480 vs 2493 for n=299 at 94%).

---

## 5. Practical Implications

1. **85% Threshold:**
   - Remains the Dynamic-Elo K-factor transition (on the calculated scale) and first UI milestone. It is a convention; alternative switch points have not been tested
   - Glicko2 still reaches it earlier than Elo from n=20 upward

2. **94% Threshold:**
   - Remains a practical “done enough” target, where each additional percent costs disproportionately many votes
   - Production smart pairing cuts votes to 94% by ~40–65% vs legacy random pairing

3. **Prefer Glicko2 for new albums** when vote efficiency matters; treat UI “votes remaining” as a conservative upper bound on work left.

---

## 6. Conclusion
The 85% and 94% thresholds remain reasonable conventions. The 85% switch point is not empirically optimised, and the 94% figure is not a measured plateau. The v4 ranking/reliability work delivers measurable gains in simulation: fewer votes to each reliability milestone (especially under production Glicko pairing), a system-aware calculator that is much closer to empirical densities than the old ~20 vpi curve (while still roughly 2× conservative for Glicko), and correct Glicko volatility updates. Glicko2 continues to outperform Elo at high reliability, and the gap is largest when albums are large and the target is 93%+. All figures assume perfectly consistent voters; validating them under noisy voting is the main open item.

---

## Version History

### v4.0 (Current)
- Re-ran method comparison and scaling sims under nearby + rematch-aware pairing
- Documented production Glicko high-φ pairing gains (legacy vs smart delta graph)
- Recalibrated ReliabilityCalculator (Elo vs Glicko curves, optional mean-φ blend)
- Noted Glicko-2 Illinois σ solver fix
- Regenerated avg, scaling, and pairing-improvement graphs

### [v3.0](reliability_thresholds_v3.md)
- Improved reliability calculation methodology
- Added comprehensive comparison of convergence rates
- Updated threshold justifications based on new test data
- Enhanced empirical support for chosen thresholds
- Added detailed performance metrics for n=50 case

### [v2.1](reliability_thresholds_v2.1.md)
- Added discussion on subjective intransitivity and Condorcet cycles
- Mentioned potential future improvements for handling cyclic inconsistencies
- Maintained current reliability calculation while discussing practical implications for subjective data

### [v2.0](reliability_thresholds_v2.md)
- Added dynamic K-factor implementation details
- Incorporated smart pairing logic analysis
- Updated test results with 3-4% real reliability gains
- Refined practical implications for system tuning

### [v1.0](reliability_thresholds_v1.md)
- Initial threshold justification
- Baseline test results
- Basic combinatorial complexity analysis
