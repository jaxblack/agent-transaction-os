# M0 Literature Audit, Theorem Boundaries, and Contract Feasibility Gate

**Audit date:** 2026-12-29  
**Project:** Agent Transaction OS — Paper 1 (*What Must an Agent Know Before Switching Tools? Certified Recovery after Partial Batch Execution*)

---

## 1. Search Protocol and Scope

We executed structured searches across arXiv (`cs.SE`, `cs.AI`, `cs.LG`, `cs.OS`, `cs.DC`), ScienceDirect / IEEE Xplore / ACM Digital Library, IETF HTTPAPI drafts, and vendor API references on **2026-12-29** using the following exact queries:

1. `"Strong planning under partial observability" Cimatti Roveri Bertoli Artificial Intelligence 2004 2006 conformant planning belief state`
2. `"Diagnosability of discrete-event systems" Sampath Sengupta Lafortune IEEE Transactions on Automatic Control 1995`
3. `"Decision Region Determination" Javdani Chen Karbasi Krause Bagnell OR Hyafil Rivest "optimal binary decision trees" test cover`
4. `"A theory of diagnosis from first principles" Reiter Artificial Intelligence 1987 minimal conflict sets`
5. `"Implementing Linearizability at Large Scale and Low Latency" RIFL Lee Ong SOSP 2015 duplicate suppression RPC`
6. `"Durable Functions: Semantics for Stateful Serverless" Burckhardt Gillum Justo Kallas McMahon Meiklejohn OOPSLA 2021`
7. `IETF "The Idempotency-Key HTTP Header Field" draft-ietf-httpapi-idempotency-key-header Stripe batch endpoint idempotency key scope`
8. `Resend "POST /emails/batch" "Idempotency-Key" OR AWS SQS FIFO "SendMessageBatch" "MessageDeduplicationId" deduplication scope queue`

---

## 2. Exact Relationship to Prior Agent Reliability & Transaction Papers

| Work & Version | What Is Already Established | Closest Result / Mechanism | Exact Delta & Boundary in This Paper |
|---|---|---|---|
| **Li (2026a)**, *Counterfactual Tool Ranking under Utility, Cost, and Privilege Constraints* (`arXiv:2609.22819v1`, Sep 2026) | Selects tools pre-execution under ACL authority, historical logging support, and expected utility-cost tradeoffs. | Disagreement-preserving policy comparison under support gaps; privilege-constrained action selection. | Pre-execution ranking assumes fresh task state. Here an external batch has *already partially committed*; feasibility is worst-case over observation-compatible histories $B$ before cost/privilege comparison, using online read evidence rather than offline propensity logs. |
| **Li (2026b)**, *Where Does Exactly-Once Live?* (`LIMBO`, `arXiv:2609.29095v1`, Sep 2026) | Benchmarks 9 models and 3 harnesses across 12 fault modes (lost acks, late commits, redelivery, partial batches). | **Proposition 1** (no verification-only policy is exactly-once under unbounded late commits); **Proposition 2** (same-key retry suffices *if* an interrupted batch under a key resumes where it stopped). | Explicitly relaxes Proposition 2's hypothesis: the original batch endpoint is unavailable, revoked, or decomposed into single-item / regrouped / fallback-endpoint calls where request-scoped keys do not transfer. Retains same-key batch resumption (`B4`) as the positive control. |
| **Li (2026c)**, *Checking Retry Transparency in Agent Tools* (`arXiv:2611.23307v1`, Nov 2026) | Tests single-tool retry-absorption obligations, bounded microstep interleavings, and observable completion boundaries (`admit`, `await`, `coalesce`, `UNKNOWN`). | Intent-aware microstep safety and explicit completion-boundary checks. | Consumes a verified completion/quiescence boundary as *input* (`closed=true` vs `UNKNOWN` when unclosed) and solves *cross-tool conditional synthesis* across heterogeneous `(U, G)` action catalogs over multi-item partial-commit belief sets. |
| **Chen et al. (2026)**, *Cordon: Semantic Transactions for Tool-Using LLM Agents* (`arXiv:2606.17573v1`, Jun 2026) | Task-scoped containment boundary with shadow local state and staged outbound effect outbox committed after flow validation. | Pre-commit outbound staging + lineage tracking. | Staging protects effects *before* they cross the external service boundary. Once a batch RPC crosses the boundary and times out mid-execution, external side effects are partially live; local outbox staging (`B3`) alone cannot prevent duplicate external execution upon cross-tool replanning. |
| **Xu et al. (2026)**, *CapLease: Beyond Single-Use Tokens* (`arXiv:2608.01710v1`, Aug 2026) | Prevents *semantic replay* (fresh token reissuance for one user confirmation) via monotonic durable Issue-Prepare-Commit authorization state + idempotent sink. | Durable authorization ledger preventing local re-admission. | Necessary for local admission safety (adopted in our `intents`/`attempts` CAS table and tested in `T07`/`B3`), but explicitly relies on an idempotent sink when retrying uncertain external calls; does not synthesize read-then-write recovery plans when sink idempotency breaks across tools. |
| **Xu (2026)**, *Idempotency Is Not Recovery* (`arXiv:2611.23353v2`, Nov 2026) | Fault-injection study (10 single-host fault classes, 7,513 trials per OS) separating duplicate suppression, reconciliation, and evidence sealing. | Empirical demonstration that disabling reconciliation leaves post-effect crashes ambiguous. | Moves from single-action reconciliation to *combinatorial partial-batch belief sets*, proving exact minimum worst-case observation bounds and emitting machine-checkable positive and bounded-impossibility (`UNSAT_BOUNDED`) certificates. |
| **Zhu et al. (2026)**, *ToolMaze: When Tools Fail* (`arXiv:2606.05806v1`, Jun 2026) & **Wang et al. (2025)**, *Hell or High Water* (`arXiv:2508.11027`) | Benchmarks dynamic replanning when tools fail explicitly/implicitly or become permanently unavailable. | Empirical finding that LLM replanning scales $3.66\times$ slower than happy-path execution. | Grades task output rather than per-prefix side-effect multiplicity; neither models partial side effects left behind by the failed tool nor certifies whether zero-duplicate recovery is information-theoretically possible. |

---

## 3. Classical Theory Audit and Honest Attribution

Per the M0 specification, we audit classical planning, diagnosis, decision-tree, and distributed-systems theory so that **no classical result is over-claimed as new**:

1. **Strong & Conformant Planning under Partial Observability** — *Cimatti, Roveri, & Bertoli (2004, AIJ 159:127–206)*; *Bertoli, Cimatti, Roveri, & Traverso (2006, AIJ 170:337–384)*; *Bonet & Geffner (2000, AIJ)*; *Palacios & Geffner (2009, JAIR)*.
   - **What already exists:** Conditional policy trees over finite belief states $B \subseteq \mathcal{S}$, OR-choice over actions, AND-branching over deterministic observations, and exact finite-horizon Bellman/minimax recursion $F(B, d)$ are direct instantiations of strong planning under partial observability (our baseline `B7`).
   - **What is genuinely domain-specific here:** General conformant/strong planning searches over $2^{2^{|E|}}$ belief sets because arbitrary transition functions couple worlds. Under K0's monotonic counter semantics ($U$: $+1$, $G$: $\max(1, c)$, prefix invariant $c_e \le 1$), **Theorem 1** proves that fixed write-plan feasibility and step transitions depend on $B$ *solely* through the interval pair $(L(B), H(B)) = (\bigcap_{w\in B} w, \bigcup_{w\in B} w)$, collapsing conformant state tracking from $\mathcal{O}(|B|\cdot|E|)$ per world-set (up to $2^{2^{|E|}}$ subsets) to at most $3^{|E|}$ global pairs—and at most $2^{|E \setminus L(B)|}$ reachable states from any fixed leaf $(L_0, H_0)$ because $(L_t, H_t) = (L_0 \cup S_t, H_0 \cup S_t)$! Meanwhile, observation branching retains full cross-world correlations in $B$ (e.g., $\binom{4}{2}=6$ cardinality constraints) before projecting each leaf to $(L, H)$.

2. **Overlapping Decision Regions, Minimal Conflict Sets, and Helly Counterexamples** — *Reiter (1987, AIJ 32:57–95)*; *Golovin, Krause, & Ray (2010, NeurIPS)*; *Javdani, Chen, Karbasi, Krause, Bagnell, & Srinivasa (2014, AISTATS / JMLR)*.
   - **What already exists:** Javdani et al. (2014) formulate *Decision Region Determination (DRD)* where each candidate decision $d \in \mathcal{D}$ succeeds on a subset $R_d \subseteq \mathcal{H}$ of hypotheses and regions overlap, noting that pairwise hypergraph edge cutting ($\text{EC}^2$, Golovin et al., 2010) suffices for *disjoint* regions but fails when regions overlap (non-Helly-2 families). Reiter (1987) defines minimal conflict sets via upward closure of inconsistency.
   - **What is genuinely domain-specific here:** (i) In DRD, $\mathcal{D}$ is a given flat action list optimized for *expected* Bayesian cost via greedy adaptive submodularity (which is approximate and incomplete under hard depth budgets, matching our `B6` heuristic baseline). In K0, candidate decisions at a leaf are *implicitly synthesized multi-step write sequences* $\pi \in \mathcal{A}^*$ subject to non-commutative $(U, G)$ ordering constraints ($G$-before-$U$ is unsafe while $U$-before-$G$ is safe when $e \notin H_0$), solved exactly under worst-case depth/cost budgets with `UNSAT_BOUNDED` certificates. (ii) Our 3-world mixed-protection construction (`T04`) concretely instantiates a non-Helly-2 family arising from **real mixed `(U, G)` tool contracts** rather than abstract set systems.

3. **Diagnosability & Optimal Decision Trees** — *Sampath et al. (1995, IEEE TAC)*; *Hyafil & Rivest (1976, IPL 5:15–17)*; *Kosaraju, Przytycka, & Borgstrom (1999, SIAM J. Comput.)*.
   - **Boundary:** Exact optimal decision tree construction is NP-hard in general (Hyafil & Rivest, 1976), motivating bounded-depth exact synthesis with explicit `UNKNOWN` resource caps (`T13`) rather than unbounded exponential claims. Unlike full state identification (unique diagnosis), mixed `(U, G)` recovery only requires partitioning $B$ until every leaf satisfies $(L(B_{\text{leaf}}), H(B_{\text{leaf}}))$ write-feasibility, which strictly saves queries (`T03`, `T04`, `Recovery v1` partial-protection cells).

4. **RPC Duplicate Suppression, Outbox, Durable Execution, and Sagas** — *Garcia-Molina & Salem (1987, SIGMOD)*; *Helland (2012, ACM Queue)*; *Lee et al. (2015, SOSP, RIFL)*; *Burckhardt et al. (2021, OOPSLA, Durable Functions)*; *IETF `draft-ietf-httpapi-idempotency-key-header-09`*.
   - **Boundary:** RIFL deduplicates retries of *the same RPC `(client_id, seq_no)`* at a single logical server; HTTP `Idempotency-Key` deduplicates retries of *the same HTTP request/endpoint*. Neither preserves deduplication when an agent decomposes a failed batch into single-item calls or switches endpoints unless deduplication keys are bound to **per-effect domain identities** shared across endpoints. Sagas compensate after duplicate execution; in K0, a refunded double charge or retracted second email still violates prefix multiplicity $\le 1$.

---

## 4. M0 Go/No-Go Gate: Public Contracts & Auditable Source Cases

To satisfy the M0 continuation gate (*at least two classes of cross-path instances backed by public contracts or auditable source code, plus clear characterization of when a strong baseline already suffices*), we document four audited contract classes:

1. **Class 1 — Request-Scoped HTTP `Idempotency-Key` on Batch vs. Single Endpoints (Resend API & IETF `draft-ietf-httpapi-idempotency-key-header-09` / SQLite Endpoint-Scoped Adapter):**
   - *Public contract:* Resend's `/emails/batch` specification (`https://resend.com/changelog/batch-idempotency-keys`) accepts a single HTTP `Idempotency-Key` header representing the whole batch request (up to 100 emails), distinct from single-email `POST /emails`. IETF `draft-ietf-httpapi-idempotency-key-header-09` §2 scopes key recognition to retries of the same HTTP request resource.
   - *Cross-path behavior:* If `/batch` is atomic and remains available, `B4` (same-key batch retry) succeeds with **0 reads**. If `/batch` executes items non-atomically and becomes unavailable, switching to single-item `POST /emails` yields **`U` (unprotected)** per recipient: zero reads is infeasible (`T02`), requiring per-item status queries (`T01`, $n-1$ worst-case reads when committed count $k$ is known, or $n$ reads otherwise).

2. **Class 2 — Queue- and Window-Scoped Per-Entry Deduplication (AWS SQS FIFO `SendMessageBatch` vs. `SendMessage` & Fallback Queue):**
   - *Public contract:* AWS SQS `SendMessageBatchRequestEntry` (`https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_SendMessageBatchRequestEntry.html`) deduplicates by `MessageDeduplicationId` across a **5-minute minimum interval scoped per FIFO queue**.
   - *When strong baseline `B4` wins:* Decomposing `SendMessageBatch` into `SendMessage` on **the same FIFO queue within 5 minutes** preserves per-item **`G` (guarded)** semantics — **0 reads suffice** (`T03`).
   - *When cross-path protection breaks:* Rerouting to a secondary/fallback FIFO queue (different queue scope) or recovering after the 5-minute window expires degrades every entry from `G` to **`U`**, and partial-window expiry across staggered retries produces **mixed `(U, G)`** protection.

3. **Class 3 — State-Idempotent Set Membership Coupled with Append-Only Notification/Audit Side Effects (Redis `SADD` + `RPUSH` / `fakeredis` v2.x & Official Redis Command Docs):**
   - *Public contract:* Redis `SADD key member [member ...]` (`https://redis.io/docs/latest/commands/sadd/`) adds members not already present (`G` on set membership). However, multi-command pipelined workflows or composite tools that pair `SADD` with `RPUSH notify_queue` (or email/webhook emission) only guard membership while unconditionally appending notifications (`U` on notification effect).
   - *Cross-path behavior:* Modeling only set state falsely classifies the fallback tool as `G` and emits duplicate notifications; modeling both `(membership:e, notify:e)` correctly forces read-before-write (`SISMEMBER`) or rejects unsafe blind retries.

4. **Class 4 — Independently Maintained Open-Source Binary (`git update-ref` on Git 2.56.1):**
   - *Auditable source / local binary:* Real `git.exe` (`2.56.1.windows.1`) subprocess execution (`contracts/probes/probe_git_external.py`).
   - *Black-box probe correction:* An initial hypothesis assumed `git update-ref -m "grant" <ref> <oid>` without `<old-oid>` would append duplicate reflog lines even for identical `<oid>`. Live probing falsified this: Git's `files-backend` short-circuits reflog appends when `old_oid == new_oid`, making content-addressed `hash-object` + `update-ref` genuinely **`G`** on both ref target and reflog (a natural `B4` positive control). Conversely, when a fallback tool wraps payloads in fresh `commit-tree` / annotated objects (distinct OID per call) without `<zero-oid>` CAS, `old_oid != new_oid` triggers overwrite and appends a duplicate reflog entry (**`U`**), whereas `<zero-oid>` CAS atomically rejects overwriting existing refs (**`G`** under idempotent exit-code handling).

**Gate verdict:** **PASSED.** Both positive controls (where `B4` wins with zero reads) and cross-path breakdown mechanisms (endpoint-scoped keys, queue/window boundaries, state-vs-notification coupling, split-transaction bugs) are grounded in public specifications and verified by executable local black-box probes (`contracts/probes/`).
