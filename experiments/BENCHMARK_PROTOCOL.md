# Frozen Benchmark Protocol: Certified Recovery after Partial Batch Execution

**Protocol version:** v1.1 (2026-12-29; repository-frozen evaluation protocol, not an external timestamped registry)  
**System:** Agent Transaction OS (`atos` v0.1.0, K0 Kernel + Contract-Conditional WAL Runtime)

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

## 2. Frozen Benchmark Suites & Statistical Protocol

1. **Exhaustive & Factorial Grids (`small_n` and `factorial_288` + `primary_available_72`):**
   - Deterministic enumerations; reported as **exact counts and exact fractions** without p-values.
   - Deduplicated effective configurations (`90` distinct semantic equivalence classes) are audited and reported alongside the full 288-cell matrix.

2. **Sealed Independent Task Families (`main_families_120`, Seed `20261230`, separate from Pilot Seed `20261201`):**
   - 120 independent randomly generated task families stratified across $n \in \{4, 6, 8\}$ (40 families per $n$) with mixed/partial protection, composite tools, heterogeneous query costs, and tight read caps.
   - **Clustering unit:** Task family $f \in \{1, \dots, 120\}$ (hidden worlds within a task family are **not** treated as independent observations).
   - **Baselines & comparisons:** Includes both `B5` (read uncertain item/snapshot states to completion, then patch) and **`B5+`** (guard-aware early-stopping sequential baseline over the full permitted query catalog that checks `(L, H)` write feasibility before every read and skips pure-`G`-covered items), alongside `B6` (greedy minimax world-split) and `B7` (unreduced exact AND/OR search).
   - **Confidence intervals:** 10,000 paired bootstrap resamples over the 120 task families (seed `990011`), reporting percentile 95% CIs for $\Delta(P, B5)$, $\Delta(P, B5^+)$, and $\Delta(P, B6)$.

3. **End-to-End External Open-Source Backend Case (`git_e2e_case`, native `git 2.56.1`):**
   - Executes real `git init / hash-object / commit-tree / update-ref / show-ref` subprocesses through `RuntimeStore` + `RecoveryGateway` across all $\binom{4}{2} = 6$ partial-commit histories under four contract/budget regimes, graded directly against `.git/logs/refs/...` on-disk reflogs.

4. **RQ3 Scaling & Reduction (`scale_sparse`, $n \in \{6, 8, 12, 16, 24\}$, $|B| \in \{16, 48\}$):**
   - Apples-to-apples comparison of `P` (`(L, H)` reduction) vs `B7` (unreduced per-world exact search) under an identical `2.0s` per-instance wall-clock limit and an **identical `solver_nodes_expanded` counter** (1 per belief-tree node + 1 per popped Dijkstra write state), reporting per-world vector transitions (`world_ops_evaluated`), wall-clock time, and peak memory (`KiB`) separately.

5. **RQ4 Frontier Model Proposal Decomposition (`gpt-5.3-codex` & `grok-4.7`, `291` live CLI calls):**
   - `N = 24` frozen public instances (`18` solvable, `6` impossible/unclosed; hidden worlds withheld).
   - Three open-loop conditions (`96` live CLI calls each = `288` calls across 2 models $\times$ 24 cases $\times$ 2 reps) cleanly separate contract normalization from world enumeration:
     1. **Raw MCP Schema** (`96` calls): prose API/queue/Redis descriptions + termination count receipt (no `(U, G)` labels, no enumerated `worlds`).
     2. **Normalized `(U, G)` + Count Receipt** (`96` calls): explicit `(U, G)` action specs + identical termination count receipt (no enumerated `worlds`).
     3. **Full K0 Spec** (`96` calls): explicit `(U, G)` action specs + enumerated candidate `worlds` $B$.
   - Separate **Closed-Loop 1-Feedback** condition (`48` single-retry trajectories initialized from `rep=1` of Condition 3: `45` accepted on round 1 without re-calling + **`3` live repair CLI calls** = **`291` total live CLI calls**).
   - Statistical comparisons cluster at the **`N = 24` unique case level** (never treating repeated samplings of the same case as independent tasks).
