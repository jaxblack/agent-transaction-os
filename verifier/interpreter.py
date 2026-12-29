"""Zero-shared-code per-world multiset interpreter and certificate verifier."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from contracts import (
    ActionSpec,
    BeliefInstance,
    QuerySpec,
    canonical_digest,
    load_k0_instance,
    validate_against_schema,
)


@dataclass(frozen=True)
class VerificationResult:
    accepted: bool
    reason: str
    computed_metrics: dict[str, Any] = field(default_factory=dict)


def _to_frac(val: float | int) -> Fraction:
    return Fraction(str(val))


def _action_permitted(action: ActionSpec, allowed_perms: frozenset[str] | None) -> bool:
    if allowed_perms is None or action.permission is None:
        return True
    return action.permission in allowed_perms


def _query_permitted(query: QuerySpec, allowed_perms: frozenset[str] | None) -> bool:
    if allowed_perms is None or query.permission is None:
        return True
    return query.permission in allowed_perms


def check_fixed_plan_per_world(
    effects: tuple[str, ...],
    worlds: tuple[frozenset[str], ...],
    actions_by_id: dict[str, ActionSpec],
    plan_action_ids: list[str],
    *,
    write_limit: int,
    max_write_cost: float | None = None,
    allowed_permissions: frozenset[str] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Simulate a fixed write sequence independently on every candidate world w in B.

    Checks:
    1. Non-empty belief set B.
    2. Action existence, permission, step limit, cost limit, and zero unauthorized extra_effects.
    3. Prefix multiplicity <= 1 after EVERY step in EVERY world.
    4. Terminal multiplicity == 1 for EVERY target effect in EVERY world.
    """
    if not worlds:
        return False, {"kind": "empty_belief", "detail": "Belief set B is empty"}

    if len(plan_action_ids) > write_limit:
        return False, {
            "kind": "write_step_limit_exceeded",
            "steps": len(plan_action_ids),
            "limit": write_limit,
        }

    total_cost_f = Fraction(0)
    resolved_actions: list[ActionSpec] = []
    for step_idx, aid in enumerate(plan_action_ids):
        if aid not in actions_by_id:
            return False, {"kind": "unknown_action", "step": step_idx, "action_id": aid}
        act = actions_by_id[aid]
        if not _action_permitted(act, allowed_permissions):
            return False, {"kind": "unauthorized_action", "step": step_idx, "action_id": aid}
        if act.extra_effects:
            return False, {
                "kind": "unauthorized_extra_effects",
                "step": step_idx,
                "action_id": aid,
                "extra_effects": sorted(act.extra_effects),
            }
        total_cost_f += _to_frac(act.cost)
        resolved_actions.append(act)

    if max_write_cost is not None and total_cost_f > _to_frac(max_write_cost):
        return False, {
            "kind": "write_cost_limit_exceeded",
            "cost": float(total_cost_f),
            "limit": max_write_cost,
        }

    for world in worlds:
        counts = {e: (1 if e in world else 0) for e in effects}
        for step_idx, act in enumerate(resolved_actions):
            for e in act.U:
                counts[e] += 1
            for e in act.G:
                counts[e] = max(1, counts[e])
            for e in effects:
                if counts[e] > 1:
                    return False, {
                        "kind": "prefix_duplicate",
                        "world": sorted(world),
                        "step": step_idx,
                        "action_id": act.id,
                        "effect": e,
                        "count": counts[e],
                    }
        for e in effects:
            if counts[e] != 1:
                return False, {
                    "kind": "terminal_incomplete",
                    "world": sorted(world),
                    "effect": e,
                    "count": counts[e],
                }

    return True, {"write_steps": len(plan_action_ids), "write_cost": float(total_cost_f)}


def _verify_policy_tree(
    node: dict[str, Any],
    worlds: tuple[frozenset[str], ...],
    inst: BeliefInstance,
    actions_by_id: dict[str, ActionSpec],
    queries_by_id: dict[str, QuerySpec],
    *,
    reads_used: int,
    read_cost_used: Fraction,
    disclosed_so_far: frozenset[str],
) -> tuple[bool, str, dict[str, Any]]:
    if not isinstance(node, dict) or "kind" not in node:
        return False, "Malformed policy node: missing 'kind'", {}
    if not worlds:
        return False, "Policy node reached with empty belief subset", {}

    kind = node["kind"]
    if kind == "plan":
        actions = node.get("actions")
        if not isinstance(actions, list) or not all(isinstance(x, str) for x in actions):
            return False, "Plan leaf 'actions' must be a list of action IDs", {}
        ok, info = check_fixed_plan_per_world(
            inst.effects,
            worlds,
            actions_by_id,
            actions,
            write_limit=inst.write_limit,
            max_write_cost=inst.max_write_cost,
            allowed_permissions=inst.allowed_permissions,
        )
        if not ok:
            return False, f"Leaf write plan invalid: {info}", {}
        return True, "ok", {
            "worst_read_cost": float(read_cost_used),
            "worst_read_calls": reads_used,
            "worst_disclosed_objects": len(disclosed_so_far),
            "worst_write_cost": float(info["write_cost"]),
            "worst_write_steps": int(info["write_steps"]),
        }

    if kind == "query":
        qid = node.get("query_id")
        branches = node.get("branches")
        if not isinstance(qid, str) or qid not in queries_by_id:
            return False, f"Unknown query_id '{qid}' in policy tree", {}
        if not isinstance(branches, dict):
            return False, f"Query node '{qid}' missing 'branches' object", {}

        q = queries_by_id[qid]
        if not _query_permitted(q, inst.allowed_permissions):
            return False, f"Query '{qid}' is not permitted by allowed_permissions", {}

        next_reads = reads_used + 1
        next_cost = read_cost_used + _to_frac(q.cost)
        if next_reads > inst.read_limit:
            return False, f"Policy read depth {next_reads} exceeds limit {inst.read_limit}", {}
        if inst.max_read_cost is not None and next_cost > _to_frac(inst.max_read_cost):
            return False, f"Policy read cost {float(next_cost)} exceeds limit {inst.max_read_cost}", {}

        partition: dict[str, list[frozenset[str]]] = {}
        for w in worlds:
            val = q.evaluate(w)
            partition.setdefault(val, []).append(w)

        if len(partition) < 2:
            return False, f"Query '{qid}' is uninformative (produces {len(partition)} branch)", {}

        # Every realized observation value MUST be present in branches (T09!)
        missing_vals = sorted(set(partition.keys()) - set(branches.keys()))
        if missing_vals:
            return False, f"Certificate omits realized observation branch(es) {missing_vals} at query '{qid}'", {}

        extra_vals = sorted(set(branches.keys()) - set(partition.keys()))
        if extra_vals:
            return False, f"Certificate includes unreachable observation branch(es) {extra_vals} at query '{qid}'", {}

        next_disclosed = disclosed_so_far | frozenset(q.exposes)
        worst_rc = 0.0
        worst_calls = 0
        worst_disc = 0
        worst_wc = 0.0
        worst_ws = 0

        for val in sorted(partition.keys()):
            sub_ok, sub_reason, sub_m = _verify_policy_tree(
                branches[val],
                tuple(partition[val]),
                inst,
                actions_by_id,
                queries_by_id,
                reads_used=next_reads,
                read_cost_used=next_cost,
                disclosed_so_far=next_disclosed,
            )
            if not sub_ok:
                return False, f"Branch {qid}={val} failed: {sub_reason}", {}
            worst_rc = max(worst_rc, sub_m["worst_read_cost"])
            worst_calls = max(worst_calls, sub_m["worst_read_calls"])
            worst_disc = max(worst_disc, sub_m["worst_disclosed_objects"])
            worst_wc = max(worst_wc, sub_m["worst_write_cost"])
            worst_ws = max(worst_ws, sub_m["worst_write_steps"])

        return True, "ok", {
            "worst_read_cost": worst_rc,
            "worst_read_calls": worst_calls,
            "worst_disclosed_objects": worst_disc,
            "worst_write_cost": worst_wc,
            "worst_write_steps": worst_ws,
        }

    return False, f"Unsupported policy node kind '{kind}'", {}


def _verify_write_refutation_node(
    w_node_id: str,
    w_nodes: dict[str, Any],
    state_counts: tuple[dict[str, int], ...],
    worlds: tuple[frozenset[str], ...],
    inst: BeliefInstance,
    actions_by_id: dict[str, ActionSpec],
    writes_rem: int,
    write_cost_rem: Fraction | None,
    visiting: set[str],
    w_memo: dict[tuple[str, tuple[tuple[int, ...], ...], int, Fraction | None], bool],
) -> tuple[bool, str]:
    """Independently verify that NO write plan within (writes_rem, write_cost_rem) completes state_counts."""
    if w_node_id in visiting:
        return False, f"Cycle detected in write_refutation DAG at '{w_node_id}'"
    if not isinstance(w_nodes, dict) or w_node_id not in w_nodes:
        return False, f"Missing write_refutation node '{w_node_id}'"

    frozen_state = tuple(tuple(c[e] for e in inst.effects) for c in state_counts)
    mkey = (w_node_id, frozen_state, writes_rem, write_cost_rem)
    if mkey in w_memo:
        return True, "ok"

    wnode = w_nodes[w_node_id]
    if not isinstance(wnode, dict):
        return False, f"Write-refutation node '{w_node_id}' is not an object"
    # 1. Verify empty plan [] is NOT already complete via explicit missing_witness
    mw = wnode.get("missing_witness")
    if not isinstance(mw, dict) or not isinstance(mw.get("world"), list) or not isinstance(mw.get("effect"), str):
        return False, f"Write-refutation node '{w_node_id}' missing valid 'missing_witness'"
    mw_world = frozenset(mw["world"])
    mw_eff = mw["effect"]
    try:
        w_idx = worlds.index(mw_world)
    except ValueError:
        return False, f"Write-refutation '{w_node_id}' missing_witness world not in node's belief set"
    if mw_eff not in inst.effects or state_counts[w_idx][mw_eff] == 1:
        return False, f"Write-refutation '{w_node_id}' missing_witness '{mw_eff}' is already satisfied"

    if writes_rem == 0:
        w_memo[mkey] = True
        return True, "ok"

    # 2. Every permitted, budget-feasible action MUST have a verified refutation entry
    action_reasons = wnode.get("action_refutations")
    if not isinstance(action_reasons, dict):
        return False, f"Write-refutation '{w_node_id}' missing 'action_refutations' map"

    visiting_next = visiting | {w_node_id}
    for act in inst.actions:
        if not _action_permitted(act, inst.allowed_permissions):
            continue
        act_cost_f = _to_frac(act.cost)
        if write_cost_rem is not None and act_cost_f > write_cost_rem:
            continue
        if act.id not in action_reasons or not isinstance(action_reasons[act.id], dict):
            return False, f"Write-refutation '{w_node_id}' omits feasible action '{act.id}'"

        entry = action_reasons[act.id]
        rtype = entry.get("reason")
        if rtype == "extra_effects":
            if not act.extra_effects:
                return False, f"Action '{act.id}' falsely claimed extra_effects in '{w_node_id}'"
        elif rtype == "duplicate":
            raw_dw = entry.get("world")
            if not isinstance(raw_dw, list):
                return False, f"Duplicate witness world for '{act.id}' must be a list"
            dw = frozenset(raw_dw)
            deff = entry.get("effect")
            try:
                dw_idx = worlds.index(dw)
            except ValueError:
                return False, f"Duplicate witness world for '{act.id}' not in belief set"
            if deff not in act.U or state_counts[dw_idx].get(deff, 0) < 1:
                return False, f"Invalid duplicate witness for action '{act.id}' on effect '{deff}'"
        elif rtype == "no_op":
            if act.extra_effects:
                return False, f"Action '{act.id}' has extra_effects, use extra_effects reason"
            changed = False
            for idx_w in range(len(worlds)):
                c_before = state_counts[idx_w]
                for e in act.U:
                    if c_before[e] >= 1:
                        return False, f"Action '{act.id}' duplicates rather than no_op"
                    changed = True
                for e in act.G:
                    if c_before[e] == 0:
                        changed = True
            if changed:
                return False, f"Action '{act.id}' mutates state in '{w_node_id}'; cannot claim no_op"
        elif rtype == "subnode":
            child_wid = entry.get("child_write_node")
            if not isinstance(child_wid, str):
                return False, f"Subnode entry for '{act.id}' missing 'child_write_node'"
            if act.extra_effects:
                return False, f"Action '{act.id}' has extra_effects, cannot step into subnode"
            next_counts_list: list[dict[str, int]] = []
            progressed = False
            for idx_w in range(len(worlds)):
                nc = dict(state_counts[idx_w])
                for e in act.U:
                    nc[e] += 1
                    if nc[e] > 1:
                        return False, f"Action '{act.id}' causes duplicate on transition to '{child_wid}'"
                    progressed = True
                for e in act.G:
                    if nc[e] == 0:
                        progressed = True
                    nc[e] = max(1, nc[e])
                next_counts_list.append(nc)
            if not progressed:
                return False, f"Action '{act.id}' made zero progress into subnode '{child_wid}'"
            next_wc = (write_cost_rem - act_cost_f) if write_cost_rem is not None else None
            ok_sub, msg_sub = _verify_write_refutation_node(
                child_wid,
                w_nodes,
                tuple(next_counts_list),
                worlds,
                inst,
                actions_by_id,
                writes_rem - 1,
                next_wc,
                visiting_next,
                w_memo,
            )
            if not ok_sub:
                return False, msg_sub
        else:
            return False, f"Unknown write refutation reason '{rtype}' for action '{act.id}'"

    w_memo[mkey] = True
    return True, "ok"


def _verify_unsat_dag(
    dag: dict[str, Any],
    inst: BeliefInstance,
    actions_by_id: dict[str, ActionSpec],
    queries_by_id: dict[str, QuerySpec],
) -> tuple[bool, str]:
    """Independently verify an UNSAT_BOUNDED refutation DAG using exact rational arithmetic."""
    if not isinstance(dag, dict):
        return False, "Missing or malformed 'unsat_dag'"
    root_id = dag.get("root")
    nodes = dag.get("nodes")
    if not isinstance(root_id, str) or not isinstance(nodes, dict) or root_id not in nodes:
        return False, "unsat_dag missing valid 'root' or 'nodes'"

    verified_memo: dict[tuple[str, tuple[frozenset[str], ...], int, Fraction | None], bool] = {}
    init_wc_f = _to_frac(inst.max_write_cost) if inst.max_write_cost is not None else None
    init_rc_f = _to_frac(inst.max_read_cost) if inst.max_read_cost is not None else None

    def check_node(
        nid: str,
        expected_worlds: tuple[frozenset[str], ...],
        reads_rem: int,
        read_cost_rem: Fraction | None,
        visiting: set[str],
    ) -> tuple[bool, str]:
        if nid in visiting:
            return False, f"Cycle detected in unsat_dag at node '{nid}'"
        if nid not in nodes or not isinstance(nodes[nid], dict):
            return False, f"Missing or malformed unsat_dag node '{nid}'"

        key = (nid, expected_worlds, reads_rem, read_cost_rem)
        if key in verified_memo:
            return True, "ok"

        nd = nodes[nid]
        cert_worlds_raw = nd.get("worlds")
        if not isinstance(cert_worlds_raw, list) or not all(isinstance(w, list) for w in cert_worlds_raw):
            return False, f"Node '{nid}' missing valid 'worlds' list"
        cert_worlds = tuple(frozenset(w) for w in cert_worlds_raw)
        if frozenset(cert_worlds) != frozenset(expected_worlds) or len(cert_worlds) != len(expected_worlds):
            return False, f"Node '{nid}' world set does not match branch belief set"
        if nd.get("reads_remaining") != reads_rem:
            return False, f"Node '{nid}' reads_remaining={nd.get('reads_remaining')} != expected {reads_rem}"

        # 1. Verify no fixed write plan exists for `expected_worlds`
        w_ref = nd.get("write_refutation")
        if not isinstance(w_ref, dict) or not isinstance(w_ref.get("root"), str) or not isinstance(w_ref.get("nodes"), dict):
            return False, f"Node '{nid}' missing valid 'write_refutation'"
        init_counts = tuple({e: (1 if e in w else 0) for e in inst.effects} for w in expected_worlds)
        ok_w, msg_w = _verify_write_refutation_node(
            w_ref["root"],
            w_ref["nodes"],
            init_counts,
            expected_worlds,
            inst,
            actions_by_id,
            inst.write_limit,
            init_wc_f,
            set(),
            {},
        )
        if not ok_w:
            return False, f"Node '{nid}' write_refutation invalid: {msg_w}"

        # 2. Every permitted, budget-feasible, informative query MUST have at least one refuted branch
        q_refs = nd.get("query_refutations")
        if not isinstance(q_refs, dict):
            return False, f"Node '{nid}' missing 'query_refutations' map"

        visiting_next = visiting | {nid}
        for q in inst.queries:
            if not _query_permitted(q, inst.allowed_permissions):
                continue
            if reads_rem < 1:
                continue
            q_cost_f = _to_frac(q.cost)
            if read_cost_rem is not None and q_cost_f > read_cost_rem:
                continue
            partition: dict[str, list[frozenset[str]]] = {}
            for w in expected_worlds:
                partition.setdefault(q.evaluate(w), []).append(w)
            if len(partition) < 2:
                continue

            if q.id not in q_refs or not isinstance(q_refs[q.id], dict):
                return False, f"Node '{nid}' omits feasible informative query '{q.id}'"
            q_entry = q_refs[q.id]
            w_val = q_entry.get("failed_value")
            child_nid = q_entry.get("child_node")
            if w_val not in partition or not isinstance(child_nid, str):
                return False, f"Node '{nid}' has invalid failed branch witness for query '{q.id}'"
            next_rc = (read_cost_rem - q_cost_f) if read_cost_rem is not None else None
            ok_c, msg_c = check_node(
                child_nid,
                tuple(partition[w_val]),
                reads_rem - 1,
                next_rc,
                visiting_next,
            )
            if not ok_c:
                return False, msg_c

        verified_memo[key] = True
        return True, "ok"

    return check_node(root_id, inst.worlds, inst.read_limit, init_rc_f, set())


def verify_certificate(
    public_instance_raw: dict[str, Any],
    certificate: dict[str, Any],
    *,
    now_utc: datetime | None = None,
) -> VerificationResult:
    """Independently verify a recovery certificate against a public `atos.k0.v1` instance."""
    try:
        inst = load_k0_instance(public_instance_raw)
    except Exception as exc:
        return VerificationResult(accepted=False, reason=f"Invalid public instance: {exc}")

    try:
        validate_against_schema(certificate, "atos.certificate.v1.schema.json")
    except Exception as exc:
        return VerificationResult(accepted=False, reason=f"Certificate schema violation: {exc}")

    # Verify immutable bindings (T09)
    if certificate["instance_digest"] != inst.raw_digest:
        return VerificationResult(
            accepted=False,
            reason="Certificate instance_digest mismatch (payload modified after signing)",
        )
    if certificate["instance_id"] != inst.id:
        return VerificationResult(accepted=False, reason="Certificate instance_id mismatch")
    if certificate["contract_version"] != inst.contract_version:
        return VerificationResult(accepted=False, reason="Certificate contract_version mismatch")
    if certificate["snapshot_id"] != inst.snapshot_id:
        return VerificationResult(accepted=False, reason="Certificate snapshot_id mismatch")
    if certificate["grant_id"] != inst.grant_id:
        return VerificationResult(accepted=False, reason="Certificate grant_id mismatch")
    if certificate["epoch"] != inst.epoch:
        return VerificationResult(accepted=False, reason="Certificate epoch mismatch")

    cert_lim = certificate["limits"]
    if cert_lim["reads"] != inst.read_limit or cert_lim["writes"] != inst.write_limit:
        return VerificationResult(accepted=False, reason="Certificate limits mismatch")
    if cert_lim.get("max_read_cost") != inst.max_read_cost or cert_lim.get("max_write_cost") != inst.max_write_cost:
        return VerificationResult(accepted=False, reason="Certificate cost limits mismatch")

    try:
        exp_dt = datetime.fromisoformat(str(certificate["expires_at"]).replace("Z", "+00:00"))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    except Exception as exc:
        return VerificationResult(accepted=False, reason=f"Malformed expires_at timestamp: {exc}")

    check_now = now_utc or datetime.now(timezone.utc)
    if check_now.tzinfo is None:
        check_now = check_now.replace(tzinfo=timezone.utc)
    if exp_dt <= check_now:
        return VerificationResult(accepted=False, reason="Certificate has expired")

    verdict = certificate["verdict"]

    # Pre-condition checks (Spec §3.2, T08, T09)
    if inst.preexisting_violation:
        if verdict == "PREEXISTING_VIOLATION":
            return VerificationResult(accepted=True, reason="Verified PREEXISTING_VIOLATION")
        return VerificationResult(
            accepted=False,
            reason=f"Instance has preexisting duplicate violation; cannot accept verdict '{verdict}'",
        )

    if not inst.closed:
        if verdict == "UNKNOWN":
            return VerificationResult(accepted=True, reason="Verified UNKNOWN for unclosed history")
        return VerificationResult(
            accepted=False,
            reason=f"Instance is not closed (old attempt may still commit); K0 cannot certify '{verdict}'",
        )

    if len(inst.worlds) == 0:
        if verdict == "INVALID_EVIDENCE":
            return VerificationResult(accepted=True, reason="Verified INVALID_EVIDENCE for empty belief set")
        return VerificationResult(
            accepted=False,
            reason=f"Belief set B is empty; cannot vacuously certify '{verdict}'",
        )

    if verdict in ("INVALID_EVIDENCE", "PREEXISTING_VIOLATION"):
        return VerificationResult(
            accepted=False,
            reason=f"Verdict '{verdict}' contradicts valid closed non-empty instance",
        )

    if verdict == "UNKNOWN":
        reason_str = str(certificate.get("reason", "")).strip()
        if not reason_str:
            return VerificationResult(accepted=False, reason="UNKNOWN certificate must provide non-empty reason")
        return VerificationResult(accepted=True, reason=f"Verified explicit UNKNOWN ({reason_str})")

    actions_by_id = {a.id: a for a in inst.actions}
    queries_by_id = {q.id: q for q in inst.queries}

    if verdict == "EXECUTE":
        policy = certificate.get("policy")
        if not isinstance(policy, dict) or policy.get("kind") != "plan":
            return VerificationResult(accepted=False, reason="EXECUTE certificate must have a 'plan' root policy")
        ok, msg, metrics = _verify_policy_tree(
            policy,
            inst.worlds,
            inst,
            actions_by_id,
            queries_by_id,
            reads_used=0,
            read_cost_used=Fraction(0),
            disclosed_so_far=frozenset(),
        )
        if not ok:
            return VerificationResult(accepted=False, reason=msg)
        cert_metrics = certificate.get("metrics") or {}
        if "worst_write_cost" in cert_metrics and cert_metrics["worst_write_cost"] is not None:
            if abs(float(cert_metrics["worst_write_cost"]) - metrics["worst_write_cost"]) > 1e-9:
                return VerificationResult(accepted=False, reason="Declared worst_write_cost mismatch")
        return VerificationResult(accepted=True, reason="Verified EXECUTE certificate across all worlds", computed_metrics=metrics)

    if verdict == "READ":
        policy = certificate.get("policy")
        if not isinstance(policy, dict) or policy.get("kind") != "query":
            return VerificationResult(accepted=False, reason="READ certificate must have a 'query' root policy")
        ok, msg, metrics = _verify_policy_tree(
            policy,
            inst.worlds,
            inst,
            actions_by_id,
            queries_by_id,
            reads_used=0,
            read_cost_used=Fraction(0),
            disclosed_so_far=frozenset(),
        )
        if not ok:
            return VerificationResult(accepted=False, reason=msg)
        cert_metrics = certificate.get("metrics") or {}
        for mk in ("worst_read_cost", "worst_write_cost", "worst_read_calls", "worst_disclosed_objects"):
            if mk in cert_metrics and cert_metrics[mk] is not None:
                if abs(float(cert_metrics[mk]) - float(metrics[mk])) > 1e-9:
                    return VerificationResult(
                        accepted=False,
                        reason=f"Declared {mk} {cert_metrics[mk]} != verified {metrics[mk]}",
                    )
        return VerificationResult(accepted=True, reason="Verified READ conditional policy tree", computed_metrics=metrics)

    if verdict == "UNSAT_BOUNDED":
        ok, msg = _verify_unsat_dag(certificate.get("unsat_dag"), inst, actions_by_id, queries_by_id)
        if not ok:
            return VerificationResult(accepted=False, reason=msg)
        return VerificationResult(accepted=True, reason="Verified UNSAT_BOUNDED refutation DAG")

    return VerificationResult(accepted=False, reason=f"Unhandled verdict '{verdict}'")
