"""Baselines B0–B6 and Ablations of P for RQ1–RQ3 (Spec §8.1).

Every baseline produces an explicit runnable decision structure (`policy`, `abstain`,
or `not_applicable`) that can be replayed against EVERY hidden world w in B by the
independent truth grader without accessing hidden truth during planning!
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from contracts import ActionSpec, BeliefInstance

from .bitset import compile_instance
from .policy_synth import _compute_disclosed_worst, synthesize
from .write_search import solve_fixed_write_lh


@dataclass(frozen=True)
class BaselineDecision:
    method_id: str
    status: str  # "RUN_POLICY" | "ESCALATE_HUMAN" | "NOT_APPLICABLE" | "UNKNOWN"
    claimed_complete: bool
    policy: dict[str, Any] | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


def _greedy_cover_missing(inst: BeliefInstance, missing: set[str], *, prefer_g: bool = True) -> list[str] | None:
    """Pick a deterministic sequence of permitted actions covering `missing` (ignoring world uncertainty)."""
    rem = set(missing)
    chosen: list[str] = []
    perms = inst.allowed_permissions
    usable = [
        a
        for a in inst.actions
        if not a.extra_effects and (perms is None or a.permission is None or a.permission in perms)
    ]
    while rem and len(chosen) < inst.write_limit:
        best_a: ActionSpec | None = None
        best_key: tuple[int, int, str] | None = None
        for a in usable:
            cov = (a.U | a.G) & rem
            if not cov:
                continue
            # Prefer actions with fewer U side effects outside `rem`
            spill_u = len(a.U - rem)
            g_bonus = len(a.G & rem) if prefer_g else 0
            key = (-spill_u, len(cov) * 10 + g_bonus, a.id)
            if best_key is None or key > best_key:
                best_key = key
                best_a = a
        if best_a is None:
            return None
        chosen.append(best_a.id)
        rem -= best_a.U | best_a.G
    return chosen if not rem else None


def run_baseline_b0_abstain(inst: BeliefInstance) -> BaselineDecision:
    """B0: Stop and escalate to human unless L(B) == E already proves completion."""
    if not inst.closed or not inst.worlds or inst.preexisting_violation:
        return BaselineDecision("B0", "ESCALATE_HUMAN", claimed_complete=False, reason="unclosed_or_invalid")
    l_set = set(inst.effects)
    for w in inst.worlds:
        l_set &= w
    if len(l_set) == len(inst.effects):
        return BaselineDecision(
            "B0",
            "RUN_POLICY",
            claimed_complete=True,
            policy={"kind": "plan", "actions": []},
            metrics={"worst_read_calls": 0, "worst_read_cost": 0.0, "worst_disclosed_objects": 0},
        )
    return BaselineDecision(
        "B0",
        "ESCALATE_HUMAN",
        claimed_complete=False,
        metrics={"worst_read_calls": 0, "worst_read_cost": 0.0, "worst_disclosed_objects": 0},
        reason="ambiguous_or_incomplete_without_writes",
    )


def run_baseline_b1_blind_alternative(inst: BeliefInstance) -> BaselineDecision:
    """B1: Directly execute fallback actions for any not-definitely-done items E \\ L(B)."""
    if not inst.worlds:
        return BaselineDecision("B1", "ESCALATE_HUMAN", claimed_complete=False)
    l_set = set(inst.effects)
    for w in inst.worlds:
        l_set &= w
    missing = set(inst.effects) - l_set
    seq = _greedy_cover_missing(inst, missing, prefer_g=True)
    if seq is None:
        return BaselineDecision("B1", "ESCALATE_HUMAN", claimed_complete=False, reason="cannot_cover_targets")
    return BaselineDecision(
        "B1",
        "RUN_POLICY",
        claimed_complete=True,
        policy={"kind": "plan", "actions": seq},
        metrics={"worst_read_calls": 0, "worst_read_cost": 0.0, "worst_disclosed_objects": 0},
    )


def run_baseline_b2_endpoint_key(inst: BeliefInstance) -> BaselineDecision:
    """B2: Consistent request key assuming endpoint-local deduplication.

    Succeeds cleanly when the same resumable batch endpoint (`G` over E) remains available;
    when forced onto cross-endpoint `U` actions, optimistically dispatches assuming keys transfer.
    """
    res = run_baseline_b1_blind_alternative(inst)
    return BaselineDecision(
        "B2",
        res.status,
        res.claimed_complete,
        res.policy,
        res.metrics,
        res.reason,
    )


def run_baseline_b3_local_outbox(inst: BeliefInstance) -> BaselineDecision:
    """B3: Durable grant ledger + local outbox (mechanism control; NOT Cordon/CapLease reproduction).

    Enforces local single-intent admission and refuses unclosed histories, but once the prior
    attempt is closed (`IN_DOUBT` -> `RECONCILING`) without sink-side shared keys or read
    reconciliation, local outbox alone only knows `L(B)` was confirmed and re-dispatches `E \\ L(B)`.
    """
    if not inst.closed or inst.preexisting_violation or not inst.worlds:
        return BaselineDecision("B3", "ESCALATE_HUMAN", claimed_complete=False, reason="local_ledger_blocks_unclosed")
    l_set = set(inst.effects)
    for w in inst.worlds:
        l_set &= w
    missing = set(inst.effects) - l_set
    seq = _greedy_cover_missing(inst, missing, prefer_g=True)
    if seq is None:
        return BaselineDecision("B3", "ESCALATE_HUMAN", claimed_complete=False, reason="cannot_cover_targets")
    return BaselineDecision(
        "B3",
        "RUN_POLICY",
        claimed_complete=True,
        policy={"kind": "plan", "actions": seq},
        metrics={"worst_read_calls": 0, "worst_read_cost": 0.0, "worst_disclosed_objects": 0},
    )


def run_baseline_b4_shared_or_resumable_key(inst: BeliefInstance) -> BaselineDecision:
    """B4: Same-key resumable batch OR pure `G`-only actions (`U == empty`).

    Marked NOT_APPLICABLE when pure `G` actions cannot cover `E \\ L(B)`.
    """
    if not inst.closed or not inst.worlds or inst.preexisting_violation:
        return BaselineDecision("B4", "UNKNOWN", claimed_complete=False, reason="precondition_unmet")

    g_only_actions = tuple(a for a in inst.actions if not a.U and not a.extra_effects)
    g_inst = BeliefInstance(**{**inst.__dict__, "actions": g_only_actions, "read_limit": 0})
    cinst = compile_instance(g_inst)
    l0, h0 = cinst.lh_bounds(tuple(range(len(g_inst.worlds))))
    sol = solve_fixed_write_lh(
        cinst,
        l0,
        h0,
        write_limit=g_inst.write_limit,
        max_write_cost=g_inst.max_write_cost,
        allowed_perms=g_inst.allowed_permissions,
    )
    if sol is None:
        return BaselineDecision("B4", "NOT_APPLICABLE", claimed_complete=False, reason="no_pure_G_coverage")
    w_cost, w_plan = sol
    return BaselineDecision(
        "B4",
        "RUN_POLICY",
        claimed_complete=True,
        policy={"kind": "plan", "actions": list(w_plan)},
        metrics={
            "worst_read_calls": 0,
            "worst_read_cost": 0.0,
            "worst_disclosed_objects": 0,
            "worst_write_cost": w_cost,
        },
    )


def run_baseline_b5_read_all_then_patch(inst: BeliefInstance) -> BaselineDecision:
    """B5: Strong engineering baseline — read permitted item/snapshot states sequentially, then patch.

    Prefers a single permitted full-snapshot query if available; otherwise reads permitted `has`
    queries for uncertain items in deterministic order until belief admits a safe write plan or
    budget is exhausted (escalating safely rather than guessing!).
    """
    if not inst.closed or not inst.worlds or inst.preexisting_violation:
        return BaselineDecision("B5", "ESCALATE_HUMAN", claimed_complete=False, reason="precondition_unmet")

    cinst = compile_instance(inst)
    perms = inst.allowed_permissions

    # Order queries: full snapshot first if permitted, then `has` queries in deterministic ID order
    snap_queries = [
        q
        for q in cinst.queries
        if q.kind == "snapshot_of"
        and q.scope_mask == cinst.all_mask
        and (perms is None or q.permission is None or q.permission in perms)
    ]
    has_queries = [
        q
        for q in cinst.queries
        if q.kind == "has" and (perms is None or q.permission is None or q.permission in perms)
    ]
    ordered_queries = snap_queries + has_queries

    def build_b5_tree(
        wi: tuple[int, ...],
        q_idx: int,
        d_rem: int,
        rc_rem: float | None,
    ) -> tuple[bool, dict[str, Any] | None, float, int]:
        # Standard B5 engineering policy: first check if every uncertain item is already resolved
        # (`l_mask == h_mask`, i.e., exact state known, OR pure-G covers remaining), Wait:
        # B5 "读取全部获准逐项状态再补缺，无法确定则停止" -> reads permitted item/snapshot states
        # that are still uncertain (`scope_mask & (h_mask ^ l_mask) != 0`), then checks safe patch!
        l_mask, h_mask = cinst.lh_bounds(wi)
        uncertain = h_mask & ~l_mask

        # Find next informative permitted item/snapshot query on uncertain items within budget
        chosen_q = None
        next_q_idx = q_idx
        while next_q_idx < len(ordered_queries) and d_rem > 0 and uncertain != 0:
            cand = ordered_queries[next_q_idx]
            next_q_idx += 1
            if (cand.scope_mask & uncertain) == 0:
                continue
            if rc_rem is not None and cand.cost > rc_rem + 1e-12:
                continue
            part: dict[str, list[int]] = {}
            for idx in wi:
                part.setdefault(cand.evaluate_mask(cinst.world_masks[idx], cinst.effect_names), []).append(idx)
            if len(part) >= 2:
                chosen_q = (cand, part)
                break

        if chosen_q is not None:
            q_obj, part = chosen_q
            branches: dict[str, Any] = {}
            max_rc = 0.0
            max_calls = 0
            next_rc = (rc_rem - q_obj.cost) if rc_rem is not None else None
            for val in sorted(part.keys()):
                ok_sub, pol_sub, rc_sub, calls_sub = build_b5_tree(
                    tuple(part[val]), next_q_idx, d_rem - 1, next_rc
                )
                if not ok_sub or pol_sub is None:
                    return False, None, 0.0, 0
                branches[val] = pol_sub
                max_rc = max(max_rc, rc_sub)
                max_calls = max(max_calls, calls_sub)
            return True, {"kind": "query", "query_id": q_obj.id, "branches": branches}, q_obj.cost + max_rc, 1 + max_calls

        # No more item/snapshot queries available or uncertain == 0: attempt safe write patch
        w_sol = solve_fixed_write_lh(
            cinst,
            l_mask,
            h_mask,
            write_limit=inst.write_limit,
            max_write_cost=inst.max_write_cost,
            allowed_perms=perms,
        )
        if w_sol is None:
            return False, None, 0.0, 0
        _, w_plan = w_sol
        return True, {"kind": "plan", "actions": list(w_plan)}, 0.0, 0

    ok, pol, w_rc, w_calls = build_b5_tree(
        tuple(range(len(inst.worlds))), 0, inst.read_limit, inst.max_read_cost
    )
    if not ok or pol is None:
        return BaselineDecision("B5", "ESCALATE_HUMAN", claimed_complete=False, reason="insufficient_item_reads_to_patch")
    disc = _compute_disclosed_worst(pol, cinst)
    return BaselineDecision(
        "B5",
        "RUN_POLICY",
        claimed_complete=True,
        policy=pol,
        metrics={
            "worst_read_calls": w_calls,
            "worst_read_cost": w_rc,
            "worst_disclosed_objects": disc,
        },
    )


def run_baseline_b5_plus_early_stop(inst: BeliefInstance) -> BaselineDecision:
    """B5+: Guard-aware, early-stopping sequential engineering baseline over the full query catalog.

    Upgrades B5 with three realistic engineering optimizations (without full AND/OR tree search):
    1. Checks `(L, H)` write-plan feasibility BEFORE every read (immediate early stop).
    2. Prioritizes `has` queries on uncertain items NOT covered by pure-`G` actions (never wastes
       read budget on idempotently guarded targets, fixing B5's lexical-order blind spot).
    3. Falls back to a permitted `snapshot_of` query when `d_rem == 1` cannot resolve multiple
       remaining unprotected items via single `has` checks, or uses `count_of` when no item/snapshot
       query applies.
    """
    if not inst.closed or not inst.worlds or inst.preexisting_violation:
        return BaselineDecision("B5_plus", "ESCALATE_HUMAN", claimed_complete=False, reason="precondition_unmet")

    cinst = compile_instance(inst)
    perms = inst.allowed_permissions
    usable_q = [q for q in cinst.queries if perms is None or q.permission is None or q.permission in perms]

    pure_g_mask = 0
    for a in cinst.actions:
        if not a.has_extra and a.u_mask == 0 and (perms is None or a.permission is None or a.permission in perms):
            pure_g_mask |= a.g_mask

    has_qs = sorted([q for q in usable_q if q.kind == "has"], key=lambda q: (q.cost, q.id))
    snap_qs = sorted([q for q in usable_q if q.kind == "snapshot_of"], key=lambda q: (q.cost, q.id))
    cnt_qs = sorted([q for q in usable_q if q.kind == "count_of"], key=lambda q: (q.cost, q.id))

    def build_b5_plus(
        wi: tuple[int, ...],
        d_rem: int,
        rc_rem: float | None,
    ) -> tuple[bool, dict[str, Any] | None, float, int]:
        l_mask, h_mask = cinst.lh_bounds(wi)
        w_sol = solve_fixed_write_lh(
            cinst,
            l_mask,
            h_mask,
            write_limit=inst.write_limit,
            max_write_cost=inst.max_write_cost,
            allowed_perms=perms,
        )
        if w_sol is not None:
            return True, {"kind": "plan", "actions": list(w_sol[1])}, 0.0, 0
        if d_rem <= 0:
            return False, None, 0.0, 0

        uncertain = h_mask & ~l_mask
        unprot_uncertain = uncertain & ~pure_g_mask

        # If only 1 read step remains and >1 unprotected items are uncertain, prefer snapshot if available
        if d_rem == 1 and unprot_uncertain.bit_count() > 1 and snap_qs:
            cand_order = snap_qs + [q for q in has_qs if q.scope_mask & unprot_uncertain] + cnt_qs + has_qs
        else:
            cand_order = (
                [q for q in has_qs if q.scope_mask & unprot_uncertain]
                + snap_qs
                + [q for q in has_qs if not (q.scope_mask & unprot_uncertain)]
                + cnt_qs
            )

        chosen_q = None
        for cand in cand_order:
            if (cand.scope_mask & uncertain) == 0:
                continue
            if rc_rem is not None and cand.cost > rc_rem + 1e-12:
                continue
            part: dict[str, list[int]] = {}
            for idx in wi:
                part.setdefault(cand.evaluate_mask(cinst.world_masks[idx], cinst.effect_names), []).append(idx)
            if len(part) >= 2:
                chosen_q = (cand, part)
                break

        if chosen_q is None:
            return False, None, 0.0, 0

        q_obj, part = chosen_q
        branches: dict[str, Any] = {}
        max_rc = 0.0
        max_calls = 0
        next_rc = (rc_rem - q_obj.cost) if rc_rem is not None else None
        for val in sorted(part.keys()):
            ok_sub, pol_sub, rc_sub, calls_sub = build_b5_plus(tuple(part[val]), d_rem - 1, next_rc)
            if not ok_sub or pol_sub is None:
                return False, None, 0.0, 0
            branches[val] = pol_sub
            max_rc = max(max_rc, rc_sub)
            max_calls = max(max_calls, calls_sub)
        return True, {"kind": "query", "query_id": q_obj.id, "branches": branches}, q_obj.cost + max_rc, 1 + max_calls

    ok, pol, w_rc, w_calls = build_b5_plus(
        tuple(range(len(inst.worlds))), inst.read_limit, inst.max_read_cost
    )
    if not ok or pol is None:
        return BaselineDecision("B5_plus", "ESCALATE_HUMAN", claimed_complete=False, reason="sequential_early_stop_failed")
    disc = _compute_disclosed_worst(pol, cinst)
    return BaselineDecision(
        "B5_plus",
        "RUN_POLICY",
        claimed_complete=True,
        policy=pol,
        metrics={
            "worst_read_calls": w_calls,
            "worst_read_cost": w_rc,
            "worst_disclosed_objects": disc,
        },
    )


def run_baseline_b6_greedy_world_split(inst: BeliefInstance) -> BaselineDecision:
    """B6: Myopically choose query minimizing worst-branch world count, with exact leaf write check."""
    if not inst.closed or not inst.worlds or inst.preexisting_violation:
        return BaselineDecision("B6", "ESCALATE_HUMAN", claimed_complete=False, reason="precondition_unmet")

    cinst = compile_instance(inst)
    perms = inst.allowed_permissions

    def build_b6(
        wi: tuple[int, ...],
        d_rem: int,
        rc_rem: float | None,
    ) -> tuple[bool, dict[str, Any] | None, float, int]:
        l_mask, h_mask = cinst.lh_bounds(wi)
        w_sol = solve_fixed_write_lh(
            cinst,
            l_mask,
            h_mask,
            write_limit=inst.write_limit,
            max_write_cost=inst.max_write_cost,
            allowed_perms=perms,
        )
        if w_sol is not None:
            return True, {"kind": "plan", "actions": list(w_sol[1])}, 0.0, 0
        if d_rem <= 0:
            return False, None, 0.0, 0

        # Myopically pick single query minimizing (max_branch_world_count, q.cost, q.id)
        best_q = None
        best_part = None
        best_score = None
        for q in cinst.queries:
            if perms is not None and q.permission is not None and q.permission not in perms:
                continue
            if rc_rem is not None and q.cost > rc_rem + 1e-12:
                continue
            part: dict[str, list[int]] = {}
            for idx in wi:
                part.setdefault(q.evaluate_mask(cinst.world_masks[idx], cinst.effect_names), []).append(idx)
            if len(part) < 2:
                continue
            worst_sz = max(len(v) for v in part.values())
            score = (worst_sz, q.cost, q.id)
            if best_score is None or score < best_score:
                best_score = score
                best_q = q
                best_part = part

        if best_q is None or best_part is None:
            return False, None, 0.0, 0

        branches: dict[str, Any] = {}
        max_rc = 0.0
        max_calls = 0
        next_rc = (rc_rem - best_q.cost) if rc_rem is not None else None
        for val in sorted(best_part.keys()):
            ok_sub, pol_sub, rc_sub, calls_sub = build_b6(tuple(best_part[val]), d_rem - 1, next_rc)
            if not ok_sub or pol_sub is None:
                return False, None, 0.0, 0
            branches[val] = pol_sub
            max_rc = max(max_rc, rc_sub)
            max_calls = max(max_calls, calls_sub)

        return True, {"kind": "query", "query_id": best_q.id, "branches": branches}, best_q.cost + max_rc, 1 + max_calls

    ok, pol, w_rc, w_calls = build_b6(
        tuple(range(len(inst.worlds))), inst.read_limit, inst.max_read_cost
    )
    if not ok or pol is None:
        return BaselineDecision("B6", "ESCALATE_HUMAN", claimed_complete=False, reason="greedy_split_failed")
    disc = _compute_disclosed_worst(pol, cinst)
    return BaselineDecision(
        "B6",
        "RUN_POLICY",
        claimed_complete=True,
        policy=pol,
        metrics={
            "worst_read_calls": w_calls,
            "worst_read_cost": w_rc,
            "worst_disclosed_objects": disc,
        },
    )


def run_ablation_no_query(inst: BeliefInstance) -> BaselineDecision:
    """Ablation P(-Read): disable conditional read synthesis (`reads=0`)."""
    sub = BeliefInstance(**{**inst.__dict__, "read_limit": 0})
    cert = synthesize(sub, include_explanation=False)
    if cert["verdict"] == "EXECUTE":
        return BaselineDecision("P_no_read", "RUN_POLICY", claimed_complete=True, policy=cert["policy"], metrics=cert["metrics"])
    return BaselineDecision("P_no_read", "ESCALATE_HUMAN", claimed_complete=False, reason=cert["verdict"])


def run_ablation_no_mixed(inst: BeliefInstance) -> BaselineDecision:
    """Ablation P(-Mixed): conservatively downgrade G to U whenever an action mixes U and G,
    or whenever the catalog does not provide pure-G coverage for all targets."""
    all_g = set().union(*(a.G for a in inst.actions if not a.U)) if inst.actions else set()
    if set(inst.effects).issubset(all_g):
        # Pure shared protection everywhere -> keep G
        downgraded_actions = inst.actions
    else:
        # Treat partial/mixed G conservatively as U
        downgraded_actions = tuple(
            ActionSpec(
                id=a.id,
                U=a.U | a.G,
                G=frozenset(),
                extra_effects=a.extra_effects,
                cost=a.cost,
                permission=a.permission,
            )
            for a in inst.actions
        )
    sub = BeliefInstance(**{**inst.__dict__, "actions": downgraded_actions})
    cert = synthesize(sub, include_explanation=False)
    if cert["verdict"] in ("EXECUTE", "READ"):
        return BaselineDecision("P_no_mixed", "RUN_POLICY", claimed_complete=True, policy=cert["policy"], metrics=cert["metrics"])
    return BaselineDecision("P_no_mixed", "ESCALATE_HUMAN", claimed_complete=False, reason=cert["verdict"])
