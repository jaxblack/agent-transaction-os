"""Baseline B7: Unreduced per-world exact AND/OR strong planner (Spec §8.1, RQ3).

Uses the exact same input, tie-breaking, and resource limits as `synthesize` (P),
but tracks explicit per-world multiplicity vectors `tuple[tuple[int, ...], ...]`
instead of collapsing leaf write search to `(L, H)`.
"""

from __future__ import annotations

import heapq
import time
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from contracts import BeliefInstance

from .bitset import CompiledInstance, compile_instance
from .policy_synth import _compute_disclosed_worst, _NodeSolution
from .write_search import ResourceExhaustedError, SearchBudgetTracker


def _solve_fixed_write_unreduced_per_world(
    cinst: CompiledInstance,
    world_indices: tuple[int, ...],
    *,
    write_limit: int,
    max_write_cost: float | None,
    allowed_perms: frozenset[str] | None,
    tracker: SearchBudgetTracker,
) -> tuple[float, tuple[str, ...]] | None:
    """Explicit per-world count-vector Dijkstra search (NO (L, H) state reduction)."""
    n_eff = cinst.n_effects
    init_state: tuple[tuple[int, ...], ...] = tuple(
        tuple(1 if ((cinst.world_masks[wi] >> e_idx) & 1) else 0 for e_idx in range(n_eff))
        for wi in world_indices
    )
    goal_row = (1,) * n_eff
    if all(row == goal_row for row in init_state):
        return 0.0, ()
    if write_limit <= 0:
        return None

    usable = [
        a
        for a in cinst.actions
        if not a.has_extra
        and (allowed_perms is None or a.permission is None or a.permission in allowed_perms)
    ]
    if not usable:
        return None

    pq: list[tuple[float, tuple[str, ...], int, tuple[tuple[int, ...], ...]]] = [
        (0.0, (), 0, init_state)
    ]
    seen_pareto: dict[tuple[tuple[int, ...], ...], list[tuple[int, float, tuple[str, ...]]]] = {
        init_state: [(0, 0.0, ())]
    }

    while pq:
        tracker.tick(1)
        cost, plan, steps, cur_state = heapq.heappop(pq)
        if all(row == goal_row for row in cur_state):
            return cost, plan
        if steps >= write_limit:
            continue

        for act in usable:
            next_cost = cost + act.cost
            if max_write_cost is not None and next_cost > max_write_cost + 1e-12:
                continue

            # Explicitly step every world's count vector (counted separately in world_ops, NOT nodes_expanded!)
            next_rows: list[tuple[int, ...]] = []
            violated = False
            changed = False
            for row in cur_state:
                tracker.record_world_ops(1)
                nrow = list(row)
                for e_idx in range(n_eff):
                    if (act.u_mask >> e_idx) & 1:
                        nrow[e_idx] += 1
                        if nrow[e_idx] > 1:
                            violated = True
                            break
                        changed = True
                    elif (act.g_mask >> e_idx) & 1:
                        if nrow[e_idx] == 0:
                            nrow[e_idx] = 1
                            changed = True
                if violated:
                    break
                next_rows.append(tuple(nrow))

            if violated or not changed:
                continue

            next_state = tuple(next_rows)
            next_steps = steps + 1
            next_plan = plan + (act.id,)
            frontier = seen_pareto.setdefault(next_state, [])
            dominated = False
            for old_steps, old_cost, old_plan in frontier:
                if old_steps <= next_steps and (
                    old_cost < next_cost - 1e-12
                    or (abs(old_cost - next_cost) <= 1e-12 and old_plan <= next_plan)
                ):
                    dominated = True
                    break
            if dominated:
                continue
            frontier.append((next_steps, next_cost, next_plan))
            heapq.heappush(pq, (next_cost, next_plan, next_steps, next_state))

    return None


def synthesize_b7_unreduced(
    inst: BeliefInstance,
    *,
    certificate_ttl_sec: int = 3600,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Run exact unreduced per-world AND/OR strong search (B7)."""
    t_start = time.perf_counter()
    issued_now = now_utc or datetime.now(timezone.utc)
    expires_iso = (issued_now + timedelta(seconds=certificate_ttl_sec)).isoformat()

    limits_obj: dict[str, Any] = {"reads": inst.read_limit, "writes": inst.write_limit}
    if inst.max_read_cost is not None:
        limits_obj["max_read_cost"] = inst.max_read_cost
    if inst.max_write_cost is not None:
        limits_obj["max_write_cost"] = inst.max_write_cost

    def make_env(verdict: str, **extra: Any) -> dict[str, Any]:
        base = {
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
        base.update(extra)
        return base

    if inst.preexisting_violation:
        return make_env("PREEXISTING_VIOLATION", reason="Preexisting duplicate")
    if not inst.closed:
        return make_env("UNKNOWN", reason="Unclosed history")
    if not inst.worlds:
        return make_env("INVALID_EVIDENCE", reason="Empty belief set")

    cinst = compile_instance(inst)
    deadline = time.monotonic() + inst.timeout_sec
    tracker = SearchBudgetTracker(
        deadline_monotonic=deadline,
        max_rss_bytes=int(inst.max_rss_mib * 1024 * 1024),
        max_nodes=inst.max_nodes,
    )

    dp_memo: dict[tuple[tuple[int, ...], int, Fraction | None], _NodeSolution] = {}
    write_calls = 0

    def solve_node(wi: tuple[int, ...], d_rem: int, rc_rem: Fraction | None) -> _NodeSolution:
        nonlocal write_calls
        key = (wi, d_rem, rc_rem)
        if key in dp_memo:
            return dp_memo[key]
        tracker.tick(1)

        write_calls += 1
        w_sol = _solve_fixed_write_unreduced_per_world(
            cinst,
            wi,
            write_limit=inst.write_limit,
            max_write_cost=inst.max_write_cost,
            allowed_perms=inst.allowed_permissions,
            tracker=tracker,
        )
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

        if d_rem <= 0:
            sol = _NodeSolution(feasible=False)
            dp_memo[key] = sol
            return sol

        best_sol: _NodeSolution | None = None
        best_rank: tuple[Fraction, Fraction, Any] | None = None

        for q in cinst.queries:
            if inst.allowed_permissions is not None and q.permission is not None:
                if q.permission not in inst.allowed_permissions:
                    continue
            q_cost_f = Fraction(str(q.cost))
            if rc_rem is not None and q_cost_f > rc_rem:
                continue

            partition: dict[str, list[int]] = {}
            for idx in wi:
                val = q.evaluate_mask(cinst.world_masks[idx], cinst.effect_names)
                partition.setdefault(val, []).append(idx)
            if len(partition) < 2:
                continue

            next_rc = (rc_rem - q_cost_f) if rc_rem is not None else None
            branch_policies: dict[str, dict[str, Any]] = {}
            branch_ties: list[tuple[str, Any]] = []
            max_sub_rc_f = Fraction(0)
            max_sub_calls = 0
            max_sub_wc_f = Fraction(0)
            max_sub_ws = 0
            failed = False

            for val in sorted(partition.keys()):
                sub_sol = solve_node(tuple(partition[val]), d_rem - 1, next_rc)
                if not sub_sol.feasible:
                    failed = True
                    break
                assert sub_sol.policy is not None
                branch_policies[val] = sub_sol.policy
                branch_ties.append((val, sub_sol.tie_key))
                max_sub_rc_f = max(max_sub_rc_f, Fraction(str(sub_sol.worst_read_cost)))
                max_sub_calls = max(max_sub_calls, sub_sol.worst_read_calls)
                max_sub_wc_f = max(max_sub_wc_f, Fraction(str(sub_sol.worst_write_cost)))
                max_sub_ws = max(max_sub_ws, sub_sol.worst_write_steps)

            if failed:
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
                    policy={"kind": "query", "query_id": q.id, "branches": branch_policies},
                )

        final_sol = best_sol if best_sol is not None else _NodeSolution(feasible=False)
        dp_memo[key] = final_sol
        return final_sol

    init_rc_f = Fraction(str(inst.max_read_cost)) if inst.max_read_cost is not None else None
    try:
        root_sol = solve_node(tuple(range(len(inst.worlds))), inst.read_limit, init_rc_f)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        if root_sol.feasible:
            assert root_sol.policy is not None
            verdict = "EXECUTE" if root_sol.policy["kind"] == "plan" else "READ"
            disclosed = _compute_disclosed_worst(root_sol.policy, cinst)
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
                    "unique_lh_write_queries": write_calls,
                    "solve_time_ms": elapsed_ms,
                },
            )
        return make_env(
            "UNSAT_BOUNDED",
            metrics={
                "worst_read_cost": None,
                "worst_read_calls": None,
                "worst_disclosed_objects": None,
                "worst_write_cost": None,
                "worst_write_steps": None,
                "solver_nodes_expanded": tracker.nodes_expanded,
                "world_ops_evaluated": tracker.world_ops,
                "unique_lh_write_queries": write_calls,
                "solve_time_ms": elapsed_ms,
            },
        )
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
                "unique_lh_write_queries": write_calls,
                "solve_time_ms": elapsed_ms,
            },
        )
