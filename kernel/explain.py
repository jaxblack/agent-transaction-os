"""Verified capability-delta repair explanations for UNSAT_BOUNDED instances (Spec §5.3).

Rule: ONLY capability additions that are actually re-solved and proven feasible
may be marked as `verified_repair = True`.
"""

from __future__ import annotations

import copy
from typing import Any

from contracts import BeliefInstance, load_k0_instance

from .bitset import CompiledInstance
from .conflicts import extract_one_minimal_conflict


def build_unsat_explanation(
    inst: BeliefInstance,
    cinst: CompiledInstance,
    solve_fn,
) -> dict[str, Any]:
    """Generate human-readable conflict diagnosis and re-solved capability repairs."""
    all_wi = tuple(range(len(inst.worlds)))
    min_conflict_wi = extract_one_minimal_conflict(
        cinst,
        all_wi,
        write_limit=inst.write_limit,
        max_write_cost=inst.max_write_cost,
        allowed_perms=inst.allowed_permissions,
    )
    conflict_worlds = (
        [cinst.mask_to_world_list(cinst.world_masks[i]) for i in min_conflict_wi]
        if min_conflict_wi is not None
        else []
    )

    l_all, h_all = cinst.lh_bounds(all_wi)
    global_uncertain = cinst.mask_to_world_list(h_all & ~l_all)

    l_mask, h_mask = cinst.lh_bounds(min_conflict_wi or all_wi)
    uncertain_effects = cinst.mask_to_world_list(h_mask & ~l_mask)
    missing_effects = cinst.mask_to_world_list(cinst.all_mask & ~l_all)

    verified_repairs: list[dict[str, Any]] = []

    # Candidate 1: Increase read budget up to |E| using existing query catalog
    if inst.queries and inst.read_limit < len(inst.effects):
        raw_more_reads = _to_raw_dict(inst)
        raw_more_reads["limits"]["reads"] = len(inst.effects)
        raw_more_reads.pop("max_read_cost", None)
        trial_inst = load_k0_instance(raw_more_reads)
        cert_r = solve_fn(trial_inst, include_explanation=False)
        if cert_r["verdict"] in ("EXECUTE", "READ"):
            verified_repairs.append(
                {
                    "kind": "increase_read_budget",
                    "description": f"Increase read limit from {inst.read_limit} to {cert_r['metrics']['worst_read_calls']}",
                    "new_verdict": cert_r["verdict"],
                    "worst_read_calls": cert_r["metrics"]["worst_read_calls"],
                    "verified_by_resolver": True,
                }
            )

    # Candidate 2: Add per-item boolean `has` queries for globally uncertain effects
    existing_has = {q.scope_effects[0] for q in inst.queries if q.kind == "has"}
    missing_has = [e for e in global_uncertain if e not in existing_has]
    if missing_has:
        raw_add_q = _to_raw_dict(inst)
        for e in missing_has:
            raw_add_q["queries"].append({"id": f"repair_has_{e}", "has": e, "cost": 1.0})
        raw_add_q["limits"]["reads"] = max(inst.read_limit, len(inst.effects))
        trial_q = load_k0_instance(raw_add_q)
        cert_q = solve_fn(trial_q, include_explanation=False)
        if cert_q["verdict"] in ("EXECUTE", "READ"):
            verified_repairs.append(
                {
                    "kind": "add_item_status_queries",
                    "added_queries_for": missing_has,
                    "new_verdict": cert_q["verdict"],
                    "worst_read_calls": cert_q["metrics"]["worst_read_calls"],
                    "verified_by_resolver": True,
                }
            )

    # Candidate 3: Upgrade or add per-item shared-key guarded (`G`) single-item actions
    raw_add_g = _to_raw_dict(inst)
    for e in inst.effects:
        raw_add_g["actions"].append({"id": f"repair_guard_{e}", "U": [], "G": [e], "cost": 1.0})
    raw_add_g["limits"]["writes"] = max(inst.write_limit, len(inst.effects))
    trial_g = load_k0_instance(raw_add_g)
    cert_g = solve_fn(trial_g, include_explanation=False)
    if cert_g["verdict"] in ("EXECUTE", "READ"):
        verified_repairs.append(
            {
                "kind": "enable_cross_tool_per_item_idempotency",
                "effects": list(inst.effects),
                "new_verdict": cert_g["verdict"],
                "worst_read_calls": cert_g["metrics"]["worst_read_calls"],
                "verified_by_resolver": True,
            }
        )

    return {
        "minimal_conflict_worlds": conflict_worlds,
        "minimal_conflict_size": len(conflict_worlds),
        "uncertain_effects": uncertain_effects,
        "missing_effects": missing_effects,
        "verified_repairs": verified_repairs,
    }


def _to_raw_dict(inst: BeliefInstance) -> dict[str, Any]:
    queries_raw = []
    for q in inst.queries:
        qd: dict[str, Any] = {"id": q.id, "cost": q.cost}
        if q.permission is not None:
            qd["permission"] = q.permission
        if q.kind == "has":
            qd["has"] = q.scope_effects[0]
        elif q.kind == "count_of":
            qd["count_of"] = list(q.scope_effects)
        elif q.kind == "snapshot_of":
            qd["snapshot_of"] = list(q.scope_effects)
        queries_raw.append(qd)

    actions_raw = []
    for a in inst.actions:
        ad: dict[str, Any] = {"id": a.id, "U": sorted(a.U), "G": sorted(a.G), "cost": a.cost}
        if a.extra_effects:
            ad["extra_effects"] = sorted(a.extra_effects)
        if a.permission is not None:
            ad["permission"] = a.permission
        actions_raw.append(ad)

    limits_raw: dict[str, Any] = {"reads": inst.read_limit, "writes": inst.write_limit}
    if inst.max_read_cost is not None:
        limits_raw["max_read_cost"] = inst.max_read_cost
    if inst.max_write_cost is not None:
        limits_raw["max_write_cost"] = inst.max_write_cost

    out: dict[str, Any] = {
        "schema": "atos.k0.v1",
        "id": inst.id,
        "effects": list(inst.effects),
        "worlds": [sorted(w) for w in inst.worlds],
        "closed": inst.closed,
        "queries": queries_raw,
        "actions": actions_raw,
        "limits": limits_raw,
    }
    if inst.allowed_permissions is not None:
        out["allowed_permissions"] = sorted(inst.allowed_permissions)
    return copy.deepcopy(out)
