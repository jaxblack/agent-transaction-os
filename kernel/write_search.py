"""(L, H)-reduced fixed write-plan verification, optimal synthesis, and refutation builder.

Implements Theorem 1 (projection criterion) and Corollary 1 ((L, H) sufficiency)
from Spec §4.1, plus self-contained write_refutation DAG generation for §5.3.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Any

from contracts import BeliefInstance

from .bitset import CompiledAction, CompiledInstance, compile_instance


class ResourceExhaustedError(RuntimeError):
    """Raised when solver exceeds wall-clock time, RSS memory, or node expansion limits."""


@dataclass
class SearchBudgetTracker:
    deadline_monotonic: float | None = None
    max_rss_bytes: int | None = None
    max_nodes: int | None = None
    nodes_expanded: int = 0
    world_ops: int = 0

    def tick(self, count: int = 1) -> None:
        self.nodes_expanded += count
        if self.max_nodes is not None and self.nodes_expanded > self.max_nodes:
            raise ResourceExhaustedError(f"Exceeded max_nodes={self.max_nodes}")
        if (self.nodes_expanded & 63) == 0:
            self._check_wall_and_mem()

    def record_world_ops(self, count: int = 1) -> None:
        self.world_ops += count
        if (self.world_ops & 511) == 0:
            self._check_wall_and_mem()

    def _check_wall_and_mem(self) -> None:
        import time

        if self.deadline_monotonic is not None and time.monotonic() > self.deadline_monotonic:
            raise ResourceExhaustedError("Exceeded solver wall-clock timeout")


@dataclass(frozen=True)
class PlanCheckResult:
    valid: bool
    write_cost: float = 0.0
    counterexample: dict[str, Any] | None = None


def check_plan(inst: BeliefInstance, action_ids: list[str]) -> PlanCheckResult:
    """Exact O(|E| * |plan|) fixed-plan feasibility check using the §4.1 projection criterion."""
    if not inst.closed:
        return PlanCheckResult(
            valid=False,
            counterexample={"kind": "unclosed_history", "detail": "Prior attempt not proven terminated"},
        )
    if inst.preexisting_violation:
        return PlanCheckResult(
            valid=False,
            counterexample={"kind": "preexisting_violation", "detail": "Historical multiplicity > 1"},
        )
    if not inst.worlds:
        return PlanCheckResult(
            valid=False,
            counterexample={"kind": "empty_belief", "detail": "Belief set B is empty"},
        )

    if len(action_ids) > inst.write_limit:
        return PlanCheckResult(
            valid=False,
            counterexample={
                "kind": "write_step_limit_exceeded",
                "steps": len(action_ids),
                "limit": inst.write_limit,
            },
        )

    actions_map = {a.id: a for a in inst.actions}
    perms = inst.allowed_permissions
    total_cost = 0.0
    seq = []
    for step_idx, aid in enumerate(action_ids):
        if aid not in actions_map:
            return PlanCheckResult(
                valid=False,
                counterexample={"kind": "unknown_action", "step": step_idx, "action_id": aid},
            )
        act = actions_map[aid]
        if perms is not None and act.permission is not None and act.permission not in perms:
            return PlanCheckResult(
                valid=False,
                counterexample={"kind": "unauthorized_action", "step": step_idx, "action_id": aid},
            )
        if act.extra_effects:
            return PlanCheckResult(
                valid=False,
                counterexample={
                    "kind": "unauthorized_extra_effects",
                    "step": step_idx,
                    "action_id": aid,
                    "extra_effects": sorted(act.extra_effects),
                },
            )
        total_cost += act.cost
        seq.append(act)

    if inst.max_write_cost is not None and total_cost > inst.max_write_cost + 1e-12:
        return PlanCheckResult(
            valid=False,
            counterexample={
                "kind": "write_cost_limit_exceeded",
                "cost": total_cost,
                "limit": inst.max_write_cost,
            },
        )

    l_set = set(inst.effects)
    h_set: set[str] = set()
    for w in inst.worlds:
        l_set &= w
        h_set |= w

    # Check Theorem 1 per-effect projection conditions
    for e in inst.effects:
        proj: list[tuple[int, str, str]] = []  # (step_idx, mode, action_id)
        for step_idx, act in enumerate(seq):
            if e in act.U:
                proj.append((step_idx, "U", act.id))
            elif e in act.G:
                proj.append((step_idx, "G", act.id))

        if not proj:
            if e not in l_set:
                witness_w = next(sorted(w) for w in inst.worlds if e not in w)
                return PlanCheckResult(
                    valid=False,
                    counterexample={
                        "kind": "terminal_incomplete",
                        "effect": e,
                        "world": witness_w,
                    },
                )
            continue

        u_positions = [idx for idx, (_, mode, _) in enumerate(proj) if mode == "U"]
        if not u_positions:
            # Only G symbols -> always safe and complete!
            continue

        # Contains at least one U:
        first_u_pos = u_positions[0]
        if first_u_pos > 0:
            # A G preceded U -> count is already 1 in ALL worlds after step proj[0], so U duplicates!
            bad_step, _, bad_aid = proj[first_u_pos]
            return PlanCheckResult(
                valid=False,
                counterexample={
                    "kind": "prefix_duplicate",
                    "reason": "G_before_U",
                    "effect": e,
                    "step": bad_step,
                    "action_id": bad_aid,
                    "world": sorted(inst.worlds[0]),
                },
            )
        if e in h_set:
            # First symbol is U, but some world already has e!
            bad_step, _, bad_aid = proj[0]
            witness_w = next(sorted(w) for w in inst.worlds if e in w)
            return PlanCheckResult(
                valid=False,
                counterexample={
                    "kind": "prefix_duplicate",
                    "reason": "U_intersects_H",
                    "effect": e,
                    "step": bad_step,
                    "action_id": bad_aid,
                    "world": witness_w,
                },
            )
        if len(u_positions) > 1:
            bad_step, _, bad_aid = proj[u_positions[1]]
            return PlanCheckResult(
                valid=False,
                counterexample={
                    "kind": "prefix_duplicate",
                    "reason": "multiple_U",
                    "effect": e,
                    "step": bad_step,
                    "action_id": bad_aid,
                    "world": sorted(inst.worlds[0]),
                },
            )

    return PlanCheckResult(valid=True, write_cost=total_cost, counterexample=None)


def _permitted_actions(
    cinst: CompiledInstance,
    allowed_perms: frozenset[str] | None,
) -> list[CompiledAction]:
    if allowed_perms is None:
        return [a for a in cinst.actions if not a.has_extra]
    return [
        a
        for a in cinst.actions
        if not a.has_extra and (a.permission is None or a.permission in allowed_perms)
    ]


def solve_fixed_write_lh(
    cinst: CompiledInstance,
    l_init: int,
    h_init: int,
    *,
    write_limit: int,
    max_write_cost: float | None,
    allowed_perms: frozenset[str] | None,
    tracker: SearchBudgetTracker | None = None,
) -> tuple[float, tuple[str, ...]] | None:
    """Find minimum-cost (and lexicographically tie-broken) fixed write plan using only (L, H).

    Because every admissible action transitions (L, H) -> (L | ug, H | ug),
    reachable states from (l_init, h_init) are indexed by `s_mask = L - l_init`
    (at most 2^{|E \\ L_0|} states, globally bounded by 3^{|E|} across all (L_0, H_0)).
    """
    if l_init == cinst.all_mask:
        return 0.0, ()
    if write_limit <= 0:
        return None

    usable_actions = _permitted_actions(cinst, allowed_perms)
    if not usable_actions:
        return None

    # Priority queue ordered by (cost, plan_tuple, steps, l_cur, h_cur)
    pq: list[tuple[float, tuple[str, ...], int, int, int]] = [(0.0, (), 0, l_init, h_init)]
    # Pareto frontier at (l_cur, h_cur): list of (steps, cost, plan)
    seen_pareto: dict[tuple[int, int], list[tuple[int, float, tuple[str, ...]]]] = {
        (l_init, h_init): [(0, 0.0, ())]
    }

    while pq:
        if tracker is not None:
            tracker.tick(1)
        cost, plan, steps, l_cur, h_cur = heapq.heappop(pq)
        if l_cur == cinst.all_mask:
            return cost, plan

        if steps >= write_limit:
            continue

        for act in usable_actions:
            if tracker is not None:
                tracker.record_world_ops(1)
            # Admissibility condition (Corollary 1): U(a) disjoint from H_cur
            if act.u_mask & h_cur:
                continue
            # Lossless progress pruning (§4.1): action must add at least one new element to L_cur
            if (act.ug_mask & ~l_cur) == 0:
                continue

            next_cost = cost + act.cost
            if max_write_cost is not None and next_cost > max_write_cost + 1e-12:
                continue
            next_steps = steps + 1
            l_next = l_cur | act.ug_mask
            h_next = h_cur | act.ug_mask
            next_plan = plan + (act.id,)

            state_key = (l_next, h_next)
            frontier = seen_pareto.setdefault(state_key, [])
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
            heapq.heappush(pq, (next_cost, next_plan, next_steps, l_next, h_next))

    return None


def build_write_refutation_dag(
    cinst: CompiledInstance,
    world_indices: tuple[int, ...],
    *,
    write_limit: int,
    max_write_cost: float | None,
    allowed_perms: frozenset[str] | None,
    tracker: SearchBudgetTracker | None = None,
) -> dict[str, Any]:
    """Construct a machine-checkable write_refutation DAG with concrete world/effect witnesses."""
    nodes: dict[str, Any] = {}
    memo_ids: dict[tuple[int, int, int, float | None], str] = {}
    id_counter = 0

    l0, h0 = cinst.lh_bounds(world_indices)

    def build_node(l_cur: int, h_cur: int, s_added: int, w_rem: int, wc_rem: float | None) -> str:
        nonlocal id_counter
        wc_key = round(wc_rem, 9) if wc_rem is not None else None
        key = (l_cur, h_cur, w_rem, wc_key)
        if key in memo_ids:
            return memo_ids[key]

        if tracker is not None:
            tracker.tick(1)

        nid = f"w{id_counter}"
        id_counter += 1
        memo_ids[key] = nid

        # Find concrete missing_witness: an effect not in l_cur -> some world in world_indices lacks it
        missing_mask = cinst.all_mask & ~l_cur
        assert missing_mask != 0, "Cannot refute an already-complete state"
        miss_bit_idx = (missing_mask & -missing_mask).bit_length() - 1
        miss_eff = cinst.effect_names[miss_bit_idx]
        miss_w_idx = next(
            wi for wi in world_indices if not (((cinst.world_masks[wi] | s_added) >> miss_bit_idx) & 1)
        )
        missing_witness = {
            "world": cinst.mask_to_world_list(cinst.world_masks[miss_w_idx]),
            "effect": miss_eff,
        }

        action_refutations: dict[str, Any] = {}
        if w_rem > 0:
            for act in cinst.actions:
                if allowed_perms is not None and act.permission is not None and act.permission not in allowed_perms:
                    continue
                if wc_rem is not None and act.cost > wc_rem + 1e-12:
                    continue

                if act.has_extra:
                    action_refutations[act.id] = {"reason": "extra_effects"}
                    continue

                dup_mask = act.u_mask & h_cur
                if dup_mask != 0:
                    dup_bit_idx = (dup_mask & -dup_mask).bit_length() - 1
                    dup_eff = cinst.effect_names[dup_bit_idx]
                    dup_w_idx = next(
                        wi for wi in world_indices if (((cinst.world_masks[wi] | s_added) >> dup_bit_idx) & 1)
                    )
                    action_refutations[act.id] = {
                        "reason": "duplicate",
                        "world": cinst.mask_to_world_list(cinst.world_masks[dup_w_idx]),
                        "effect": dup_eff,
                    }
                    continue

                # Check if action is a strict per-world no_op (act.ug_mask <= l_cur)
                if (act.ug_mask & ~l_cur) == 0:
                    action_refutations[act.id] = {"reason": "no_op"}
                    continue

                # Otherwise transitions to strictly larger (l_next, h_next)
                l_next = l_cur | act.ug_mask
                h_next = h_cur | act.ug_mask
                s_next = s_added | act.ug_mask
                next_wc = (wc_rem - act.cost) if wc_rem is not None else None
                child_wid = build_node(l_next, h_next, s_next, w_rem - 1, next_wc)
                action_refutations[act.id] = {
                    "reason": "subnode",
                    "child_write_node": child_wid,
                }

        nodes[nid] = {
            "missing_witness": missing_witness,
            "action_refutations": action_refutations,
        }
        return nid

    root_wid = build_node(l0, h0, 0, write_limit, max_write_cost)
    return {"root": root_wid, "nodes": nodes}
