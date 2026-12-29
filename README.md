# Agent Transaction OS (`atos` v0.1.0)

**Certified Recovery after Partial Batch Execution across Heterogeneous Agent Tools**

Companion code, independent certificate verifier, SQLite WAL runtime, process-isolated fault-injection fixtures, frozen benchmark manifests, captured frontier-LLM recovery proposals, and auto-reproducible LaTeX paper source for:

> **What Must an Agent Know Before Switching Tools? Certified Recovery after Partial Batch Execution**  
> Jiapeng Li (Microsoft), December 2026

---

## Core Question

Suppose an agent invokes `batch_send(users=[A, B, C, D])`, the call times out with a fenced receipt confirming that **2** recipients received the message (without naming which 2), and the primary batch endpoint becomes unavailable so the agent must switch to alternative tools:

| Fallback Contract & Observation Capability | Min. Worst-Case Queries | Guaranteed Safe Completion? |
|---|---|---|
| Aggregate total-count query only + non-idempotent singles (`U`) | Infeasible (`UNSAT_BOUNDED`) | No |
| Per-recipient status query + non-idempotent singles (`U`) | **3** | Yes (`READ`) |
| Full sent-list snapshot query + non-idempotent singles (`U`) | **1** (discloses all 4 objects) | Yes (`READ`) |
| Shared cross-tool per-item deduplication (`G`) | **0** | Yes (`EXECUTE`) |
| Old worker unfenced / late commits still in flight + `U` | Unclosed (`UNKNOWN`) | No (blocks safely) |

---

## Repository Architecture & Strict Module Isolation

| Directory | Responsibility | Enforced Prohibition |
|---|---|---|
| `schemas/` | Versioned JSON Schemas (`atos.k0.v1`, `atos.contract.v1`, `atos.certificate.v1`, `atos.proposal.v1`) | Unvalidated free-form dicts |
| `contracts/` | Authoritative intent identity, ordinal multiplicity expansion, black-box contract probes (`sqlite`, `fakeredis`+`sqs`, native `git`) | Inferring shared deduplication from natural-language descriptions |
| `verifier/` | Zero-shared-code per-world multiset interpreter & `UNSAT_BOUNDED` refutation DAG verifier | AST-tested ban on importing `kernel/`, `runtime/`, or `fixtures/` |
| `kernel/` | `(L, H)`-reduced write synthesis, Bellman conditional read synthesis `P`, unreduced `B7`, baselines `B0`–`B6`, minimal conflict sets | Reading hidden service truth or model scores |
| `runtime/` | 8-table SQLite WAL persistence, CAS `(version, epoch)` state machine, crash-boundary outbox freeze | Treating local socket send as external commit |
| `fixtures/` | Process-isolated HTTP service subprocess (`server_proc.py`) + post-drain read-only truth grader (`grader.py`) | Leaking hidden committed identities in error strings or request IDs |
| `experiments/` | Frozen benchmark protocol (`BENCHMARK_PROTOCOL.md`), 288-cell grid, 120 sealed task families, native `git` e2e case, `n=6..24` scaling, 7 violation classes, 291 live Copilot CLI calls | Dropping `UNKNOWN`, rejected, or failed runs |
| `paper/` | TMLR / arXiv LaTeX manuscript, `claims.csv`, `generated/` macros/tables/figures, `make_arxiv.py` | Hand-typing empirical numbers in `.tex` prose or tables |

---

## Quick Start & End-to-End Reproduction

Requires **Python 3.12+** (and `tectonic` if recompiling the PDF from LaTeX).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 1. Synthesize & independently verify the 3-world mixed-protection instance
.\.venv\Scripts\python.exe -m atos check --instance examples/three-way.json --out run/
.\.venv\Scripts\python.exe -m atos verify --instance examples/three-way.json --certificate run/cert.json

# 2. Run all 14 acceptance scenarios (T01-T14) + AST module isolation checks offline
.\.venv\Scripts\python.exe -m atos test --suite acceptance --offline

# 3. Reproduce all offline benchmarks + replay frozen RQ4 model proposals -> results/
.\.venv\Scripts\python.exe -m atos bench --manifest all --offline --out results/

# 4. Regenerate every LaTeX number macro, table, and PDF figure -> paper/generated/
.\.venv\Scripts\python.exe -m atos reproduce --from results/ --out paper/generated/

# 5. Compile `paper/main.pdf` and build `paper/arxiv_build/atos_arxiv_source.tar.gz`
.\.venv\Scripts\python.exe paper/make_arxiv.py
```
