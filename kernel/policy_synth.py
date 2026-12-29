"""Exact bounded conditional recovery synthesizer P (Spec §4.3, §5.3).

Implements:
- Exact minimax conditional read-tree DP F(B, d) with (L, H)-reduced leaf write synthesis.
- Full positive (EXECUTE / READ), negative (UNSAT_BOUNDED refutation DAG), and UNKNOWN certificates.
- Inclusion-minimal feasible read-permission enumeration and disclosed-object accounting.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from contracts import BeliefInstance

from .bitset import CompiledInstance, compile_instance
from .explain import build_unsat_explanation
from .write_search import (
    ResourceExhaustedError,
    SearchBudgetTracker,
    build_write_refutation_dag,
    solve_fixed_write_lh,
)


@dataclass(frozen=True)
class _NodeSolution:
    feasible: bool
    worst_read_cost: float = float("inf")
    worst_read_calls: int = 0
    worst_write_cost: float = float("inf")
    worst_write_steps: int = 0
    tie_key: Any = None
    policy: dict[str, Any] | None = None
    failed_query_witnesses: dict[str, tuple[str, tuple[int, ...]]] | None = None


def _compute_disclosed_worst(policy: dict[str, Any], cinst: CompiledInstance) -> int:
    q_map = {q.id: q for q in cinst.queries}

    def walk(node: dict[str, Any], mask: int) -> int:
        if node["kind"] == "plan":
            return mask.bit_count()
        q = q_map[node["query_id"]]
        nm = mask | q.exposes_mask
        return max(walk(child, nm) for child in node["branches"].values())

    return walk(policy, 0)


def synthesize(
    inst: BeliefInstance,
    *,
    certificate_ttl_sec: int = 3600,
    include_explanation: bool = True,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Synthesize an exact bounded recovery policy and machine-checkable certificate."""
    t_start = time.perf_counter()
    issued_now = now_utc or datetime.now(timezone.utc)
    expires_iso = (issued_now + timedelta(seconds=certificate_ttl_sec)).isoformat()

    def make_env(verdict: str, **extra: Any) -> dict[str, Any]:
        limits_obj: dict[str, Any] = {"reads": inst.read_limit, "writes": inst.write_limit}
        if inst.max_read_cost is not None:
            limits_obj["max_read_cost"] = inst.max_read_cost
        if inst.max_write_cost is not None:
            limits_obj["max_write_cost"] = inst.max_write_cost
        cert = {
            "schema": "atos.certificate.v1",
            "verdict": verdict,
            "instance_id": inst.id,
            "instance_digest": inst.raw_digest,
            "contract_version": inst.contract_version,
            "snapshot_id": inst.snapshot_id,
            "grant_id": inst.grant_id,
            "limits": limits_obj,
            "epoch": inst.epoch,
            "expires_at": expires_iso,
        }
        cert.update(extra)
        return cert

    # Pre-condition checks (§3.2, T08, T09)
    if inst.preexisting_violation:
        return make_env(
            "PREEXISTING_VIOLATION",
            reason="Observed history already contains duplicate execution (>1)",
        )
    if not inst.closed:
        return make_env(
            "UNKNOWN",
            reason="Prior attempt is not proven terminated/closed; K0 refuses unsafe execution",
        )
    if len(inst.worlds) == 0:
        return make_env(
            "INVALID_EVIDENCE",
            reason="Belief set B is empty (contradictory evidence)",
        )

    cinst = compile_instance(inst)
    deadline = time.monotonic() + inst.timeout_sec
    tracker = SearchBudgetTracker(
        deadline_monotonic=deadline,
        max_rss_bytes=int(inst.max_rss_mib * 1024 * 1024),
        max_nodes=inst.max_nodes,
    )

    write_memo: dict[tuple[int, int], tuple[float, tuple[str, ...]] | None] = {}
    dp_memo: dict[tuple[tuple[int, ...], int, Fraction | None], _NodeSolution] = {}

    def cached_write_solve(world_indices: tuple[int, ...]) -> tuple[float, tuple[str, ...]] | None:
        l_mask, h_mask = cinst.lh_bounds(world_indices)
        key = (l_mask, h_mask)
        if key not in write_memo:
            write_memo[key] = solve_fixed_write_lh(
                cinst,
                l_mask,
                h_mask,
                write_limit=inst.write_limit,
                max_write_cost=inst.max_write_cost,
                allowed_perms=inst.allowed_permissions,
                tracker=tracker,
            )
        return write_memo[key]

    def solve_node(
        world_indices: tuple[int, ...],
        d_rem: int,
        rc_rem: Fraction | None,
    ) -> _NodeSolution:
        key = (world_indices, d_rem, rc_rem)
        if key in dp_memo:
            return dp_memo[key]

        tracker.tick(1)

        # Base case 1: Check if a single fixed write plan covers all worlds in `world_indices`
        w_sol = cached_write_solve(world_indices)
        if w_sol is not None:
            w_cost, w_plan = w_sol
            sol = _NodeSolution(
                feasible=True,
                worst_read_cost=0.0,
                worst_read_calls=0,
                worst_write_cost=w_cost,
                worst_write_steps=len(w_plan),
                tie_key=("plan", w_plan),
                policy={"kind": "plan", "actions": list(w_plan)},
            )
            dp_memo[key] = sol
            return sol

        # Base case 2: No reads remaining -> infeasible
        if d_rem <= 0:
            sol = _NodeSolution(feasible=False, failed_query_witnesses={})
            dp_memo[key] = sol
            return sol

        best_sol: _NodeSolution | None = None
        best_rank: tuple[Fraction, Fraction, Any] | None = None
        failed_q_witnesses: dict[str, tuple[str, tuple[int, ...]]] = {}

        for q in cinst.queries:
            if inst.allowed_permissions is not None and q.permission is not None:
                if q.permission not in inst.allowed_permissions:
                    continue
            q_cost_f = Fraction(str(q.cost))
            if rc_rem is not None and q_cost_f > rc_rem:
                continue

            # Partition worlds by deterministic observation outcome
            partition: dict[str, list[int]] = {}
            for wi in world_indices:
                val = q.evaluate_mask(cinst.world_masks[wi], cinst.effect_names)
                partition.setdefault(val, []).append(wi)

            if len(partition) < 2:
                continue

            next_rc = (rc_rem - q_cost_f) if rc_rem is not None else None
            branch_policies: dict[str, dict[str, Any]] = {}
            branch_ties: list[tuple[str, Any]] = []
            max_sub_rc_f = Fraction(0)
            max_sub_calls = 0
            max_sub_wc_f = Fraction(0)
            max_sub_ws = 0
            failed_branch: tuple[str, tuple[int, ...]] | None = None

            for val in sorted(partition.keys()):
                sub_wi = tuple(partition[val])
                sub_sol = solve_node(sub_wi, d_rem - 1, next_rc)
                if not sub_sol.feasible:
                    failed_branch = (val, sub_wi)
                    break
                assert sub_sol.policy is not None
                branch_policies[val] = sub_sol.policy
                branch_ties.append((val, sub_sol.tie_key))
                max_sub_rc_f = max(max_sub_rc_f, Fraction(str(sub_sol.worst_read_cost)))
                max_sub_calls = max(max_sub_calls, sub_sol.worst_read_calls)
                max_sub_wc_f = max(max_sub_wc_f, Fraction(str(sub_sol.worst_write_cost)))
                max_sub_ws = max(max_sub_ws, sub_sol.worst_write_steps)

            if failed_branch is not None:
                failed_q_witnesses[q.id] = failed_branch
                continue

            cand_rc_f = q_cost_f + max_sub_rc_f
            cand_calls = 1 + max_sub_calls
            cand_tie = ("query", q.id, tuple(branch_ties))
            cand_rank = (cand_rc_f, max_sub_wc_f, cand_tie)

            if best_rank is None or cand_rank < best_rank:
                best_rank = cand_rank
                best_sol = _NodeSolution(
                    feasible=True,
                    worst_read_cost=float(cand_rc_f),
                    worst_read_calls=cand_calls,
                    worst_write_cost=float(max_sub_wc_f),
                    worst_write_steps=max_sub_ws,
                    tie_key=cand_tie,
                    policy={
                        "kind": "query",
                        "query_id": q.id,
                        "branches": branch_policies,
                    },
                )

        if best_sol is not None:
            dp_memo[key] = best_sol
            return best_sol

        sol_unsat = _NodeSolution(feasible=False, failed_query_witnesses=failed_q_witnesses)
        dp_memo[key] = sol_unsat
        return sol_unsat

    all_world_indices = tuple(range(len(inst.worlds)))
    init_rc_f = Fraction(str(inst.max_read_cost)) if inst.max_read_cost is not None else None
    try:
        root_sol = solve_node(all_world_indices, inst.read_limit, init_rc_f)

        if root_sol.feasible:
            assert root_sol.policy is not None
            verdict = "EXECUTE" if root_sol.policy["kind"] == "plan" else "READ"
            disclosed = _compute_disclosed_worst(root_sol.policy, cinst)
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0
            return make_env(
                verdict,
                policy=root_sol.policy,
                metrics={
                    "worst_read_cost": root_sol.worst_read_cost,
                    "worst_read_calls": root_sol.worst_read_calls,
                    "worst_disclosed_objects": disclosed,
                    "worst_write_cost": root_sol.worst_write_cost,
                    "worst_write_steps": root_sol.worst_write_steps,
                    "solver_nodes_expanded": tracker.nodes_expanded,
                    "world_ops_evaluated": tracker.world_ops,
                    "unique_lh_write_queries": len(write_memo),
                    "solve_time_ms": elapsed_ms,
                },
            )

        # Build UNSAT_BOUNDED refutation DAG
        dag_nodes: dict[str, Any] = {}
        dag_memo: dict[tuple[tuple[int, ...], int, Fraction | None], str] = {}
        dag_counter = 0

        def build_unsat_node(wi: tuple[int, ...], d_rem: int, rc_rem: Fraction | None) -> str:
            nonlocal dag_counter
            key = (wi, d_rem, rc_rem)
            if key in dag_memo:
                return dag_memo[key]

            nid = f"n{dag_counter}"
            dag_counter += 1
            dag_memo[key] = nid

            nsol = dp_memo[key]
            assert not nsol.feasible and nsol.failed_query_witnesses is not None

            w_ref = build_write_refutation_dag(
                cinst,
                wi,
                write_limit=inst.write_limit,
                max_write_cost=inst.max_write_cost,
                allowed_perms=inst.allowed_permissions,
                tracker=tracker,
            )
            q_ref_map: dict[str, Any] = {}
            q_lookup = {q.id: q for q in cinst.queries}
            for qid, (f_val, sub_wi) in sorted(nsol.failed_query_witnesses.items()):
                q_obj = q_lookup[qid]
                next_rc = (rc_rem - Fraction(str(q_obj.cost))) if rc_rem is not None else None
                child_nid = build_unsat_node(sub_wi, d_rem - 1, next_rc)
                q_ref_map[qid] = {
                    "failed_value": f_val,
                    "child_node": child_nid,
                }

            dag_nodes[nid] = {
                "worlds": [cinst.mask_to_world_list(cinst.world_masks[i]) for i in wi],
                "reads_remaining": d_rem,
                "write_refutation": w_ref,
                "query_refutations": q_ref_map,
            }
            return nid

        root_nid = build_unsat_node(all_world_indices, inst.read_limit, init_rc_f)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        explanation = (
            build_unsat_explanation(inst, cinst, synthesize) if include_explanation else None
        )
        out = make_env(
            "UNSAT_BOUNDED",
            unsat_dag={"root": root_nid, "nodes": dag_nodes},
            metrics={
                "worst_read_cost": None,
                "worst_read_calls": None,
                "worst_disclosed_objects": None,
                "worst_write_cost": None,
                "worst_write_steps": None,
                "solver_nodes_expanded": tracker.nodes_expanded,
                "world_ops_evaluated": tracker.world_ops,
                "unique_lh_write_queries": len(write_memo),
                "solve_time_ms": elapsed_ms,
            },
        )
        if explanation is not None:
            out["explanation"] = explanation
        return out

    except ResourceExhaustedError as exc:
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        return make_env(
            "UNKNOWN",
            reason=f"resource_exhausted: {exc}",
            metrics={
                "worst_read_cost": None,
                "worst_read_calls": None,
                "worst_disclosed_objects": None,
                "worst_write_cost": None,
                "worst_write_steps": None,
                "solver_nodes_expanded": tracker.nodes_expanded,
                "world_ops_evaluated": tracker.world_ops,
                "unique_lh_write_queries": len(write_memo),
                "solve_time_ms": elapsed_ms,
            },
        )


def enumerate_minimal_permission_sets(inst: BeliefInstance) -> list[dict[str, Any]]:
    """Enumerate inclusion-minimal subsets of query permissions that permit safe completion (§4.3)."""
    query_perms = sorted({q.permission for q in inst.queries if q.permission is not None})
    action_perms = frozenset(a.permission for a in inst.actions if a.permission is not None)
    if inst.allowed_permissions is not None:
        query_perms = [p for p in query_perms if p in inst.allowed_permissions]
        action_perms = action_perms & inst.allowed_permissions

    minimal_sets: list[frozenset[str]] = []
    results: list[dict[str, Any]] = []

    for r in range(len(query_perms) + 1):
        for combo in itertools.combinations(query_perms, r):
            q_sub = frozenset(combo)
            if any(prev.issubset(q_sub) for prev in minimal_sets):
                continue
            trial_inst = BeliefInstance(
                **{
                    **inst.__dict__,
                    "allowed_permissions": action_perms | q_sub,
                }
            )
            cert = synthesize(trial_inst, include_explanation=False)
            if cert["verdict"] in ("EXECUTE", "READ"):
                minimal_sets.append(q_sub)
                results.append(
                    {
                        "query_permissions": sorted(q_sub),
                        "verdict": cert["verdict"],
                        "worst_read_calls": cert["metrics"]["worst_read_calls"],
                        "worst_read_cost": cert["metrics"]["worst_read_cost"],
                        "worst_disclosed_objects": cert["metrics"]["worst_disclosed_objects"],
                    }
                )
    return results
