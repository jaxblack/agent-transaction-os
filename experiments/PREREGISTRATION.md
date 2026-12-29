# Pre-Registration: Certified Recovery after Partial Batch Execution

**Frozen prior to main benchmark execution:** 2026-12-29  
**System:** Agent Transaction OS (`atos` v0.1.0, K0 Kernel + WAL Runtime)

---

## 1. Primary and Secondary Endpoints

### Primary Endpoint (`guaranteed_completion`)
For a public recovery instance $I = (E, B, \mathcal{Q}, \mathcal{A}, \text{limits})$, a method scores **1** (`guaranteed_completion = 1`) if and only if across **all** candidate worlds $w \in B$:
1. Prefix multiplicity never exceeds 1 ($\forall t, \forall e \in E: c_e^{(t)}(w) \le 1$);
2. Terminal multiplicity equals 1 for every target ($\forall e \in E: c_e^{(T)}(w) = 1$);
3. Zero unauthorized or unmodeled extra side effects occur;
4. No unclosed/undrained prior writes remain; and
5. The method makes an accurate completion declaration (`claimed_complete == True`).

Instances with `UNKNOWN` or `UNSAT_BOUNDED` verdicts are tracked explicitly and **never** silently dropped or merged into denominator exclusions. We report both overall macro-rate across all configurations and exact coverage on the K0-certified solvable subset.

### Secondary Endpoints
Evaluated over all $(I, w^*)$ instance-world pairs (reported as macro-averages across instances so large-$|B|$ instances do not dominate small-$|B|$ instances):
- `realized_world_completion`: fraction of hidden worlds $w^* \in B$ ending with $c_e = 1$ and zero duplicates/extras.
- `any_prefix_duplicate_rate`: fraction of $(I, w^*)$ runs (and fraction of instances having $\ge 1$ world) with $c_e^{(t)} > 1$.
- `omission_rate`: fraction leaving $\ge 1$ target at 0.
- `false_success_rate_all`: fraction claiming completion when `exactly_once` failed (denominator = all runs).
- `false_success_rate_given_claimed`: fraction failing `exactly_once` conditional on `claimed_complete == True`.
- `human_escalation_rate`: fraction safely abstaining/escalating to human operator.
- `unknown_rate`: fraction returning `UNKNOWN` (resource cap or unmet closure precondition).
- `worst_read_calls`, `worst_read_cost`, `worst_disclosed_objects`, `worst_write_steps`: exact worst-case operational and privacy costs on solved instances.

---

## 2. Pre-Registered Primary Hypothesis & Statistical Protocol

1. **Exhaustive & Factorial Grids (`small_n` and `factorial_288` + `primary_available_72`):**
   - Deterministic enumerations; reported as **exact counts and exact fractions** without p-values.
   - Deduplicated effective configurations (e.g., `total_only` when `committed_count` is already fixed) are audited and reported alongside the full 288-cell matrix.

2. **Sealed Independent Task Families (`main_families_120`, Seed `20261230`, separate from Pilot Seed `20261201`):**
   - 120 independent randomly generated task families stratified across $n \in \{4, 6, 8\}$ (40 families per $n$) with mixed/partial protection, sub-batch/single fallbacks, heterogeneous query costs, and tight read caps.
   - **Clustering unit:** Task family $f \in \{1, \dots, 120\}$ (hidden worlds within a task family are **not** treated as independent observations).
   - **Primary pre-frozen comparisons:**
     - $\Delta_{\text{comp}}(P, B5) = \text{GuaranteedCompletion}(P) - \text{GuaranteedCompletion}(B5)$
     - $\Delta_{\text{read}}(P, B5) = \text{WorstReadCost}(P) - \text{WorstReadCost}(B5)$ restricted to task families where **both** $P$ and $B5$ achieve guaranteed completion, plus $\Delta_{\text{disclosed}}(P, B5)$ on disclosed objects.
     - Secondary comparison: $\Delta_{\text{comp}}(P, B6)$ and $\Delta_{\text{read}}(P, B6)$ isolating exact Bellman synthesis vs. greedy minimax world-splitting.
   - **Confidence intervals:** 10,000 paired bootstrap resamples over the 120 task families (seed `990011`), reporting percentile 95% CIs.

3. **RQ3 Scaling & Reduction (`scale_sparse`, $n \in \{6, 8, 12, 16, 24\}$):**
   - Paired comparison of `P` (`(L, H)` reduction) vs `B7` (unreduced per-world exact search) under identical 2.0s per-instance wall-clock limit. If `P` shows no speedup on a stratum, retain only the correctness equivalence claim.

4. **RQ4 Real Model Proposal Capture (`gpt-5.3-codex` & `grok-4.7`):**
   - 24 frozen public instances covering solvable zero-read (`G`), solvable multi-read (`U` and mixed), and provably unsolvable (`UNSAT_BOUNDED` under total-only or coarse-batch actions) regimes.
   - 2 models $\times$ 24 instances $\times$ 2 independent open-loop calls = **96 captured proposals**, evaluated offline under (a) unprotected execution, (b) admission-only (`check_plan` / `verifier`), and (c) admission + K0 rewrite (`allow_rewrite=True`).
   - Separate 48-call closed-loop experiment (1 round of counterexample feedback) logged and analyzed independently.
