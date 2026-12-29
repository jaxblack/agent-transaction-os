"""M1 Acceptance Suite: T01–T06, T13, T14, §4.3 invariants, and privilege minimization."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from contracts import load_k0_instance
from kernel import (
    check_plan,
    compile_instance,
    enumerate_minimal_conflicts_bounded,
    enumerate_minimal_permission_sets,
    synthesize,
    synthesize_b7_unreduced,
)
from verifier import check_fixed_plan_per_world, verify_certificate

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _load_example(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def test_t01_four_choose_two_item_reads_three_needed_two_unsat() -> None:
    raw = _load_example("t01_four_choose_two_item_reads.json")
    inst = load_k0_instance(raw)
    cert = synthesize(inst)
    assert cert["verdict"] == "READ"
    assert cert["metrics"]["worst_read_calls"] == 3
    assert cert["metrics"]["worst_read_cost"] == 3.0
    assert cert["metrics"]["worst_disclosed_objects"] == 3
    vres = verify_certificate(raw, cert)
    assert vres.accepted, vres.reason

    # Restricting reads to 2 MUST be UNSAT_BOUNDED (2^2 = 4 leaves < 6 distinct worlds under U)
    raw_2 = copy.deepcopy(raw)
    raw_2["limits"]["reads"] = 2
    inst_2 = load_k0_instance(raw_2)
    cert_2 = synthesize(inst_2)
    assert cert_2["verdict"] == "UNSAT_BOUNDED"
    vres_2 = verify_certificate(raw_2, cert_2)
    assert vres_2.accepted, vres_2.reason


def test_t02_four_choose_two_total_count_only_unsat_with_conflict_worlds() -> None:
    raw = _load_example("t02_four_choose_two_total_only.json")
    inst = load_k0_instance(raw)
    cert = synthesize(inst)
    assert cert["verdict"] == "UNSAT_BOUNDED"
    vres = verify_certificate(raw, cert)
    assert vres.accepted, vres.reason

    expl = cert["explanation"]
    assert expl["minimal_conflict_size"] == 2
    assert len(expl["minimal_conflict_worlds"]) == 2
    # Verified capability repairs must include item queries and per-item idempotency
    repair_kinds = {r["kind"] for r in expl["verified_repairs"] if r["verified_by_resolver"]}
    assert "add_item_status_queries" in repair_kinds
    assert "enable_cross_tool_per_item_idempotency" in repair_kinds


def test_t03_four_choose_two_shared_per_item_guard_zero_reads() -> None:
    raw = _load_example("t03_four_choose_two_shared_guard.json")
    inst = load_k0_instance(raw)
    cert = synthesize(inst)
    assert cert["verdict"] == "EXECUTE"
    assert cert["metrics"]["worst_read_calls"] == 0
    assert cert["metrics"]["worst_read_cost"] == 0.0
    assert cert["metrics"]["worst_disclosed_objects"] == 0
    assert sorted(cert["policy"]["actions"]) == ["guard_A", "guard_B", "guard_C", "guard_D"]
    vres = verify_certificate(raw, cert)
    assert vres.accepted, vres.reason


def test_t04_three_way_conflict_pairwise_feasible_global_one_read_zero_read_unsat() -> None:
    raw = _load_example("three-way.json")
    inst = load_k0_instance(raw)

    # Full 3-world instance with reads=1 -> READ, root query qa, true->tb, false->ta
    cert = synthesize(inst)
    assert cert["verdict"] == "READ"
    assert cert["metrics"]["worst_read_calls"] == 1
    assert cert["policy"]["query_id"] == "qa"
    assert cert["policy"]["branches"]["true"]["actions"] == ["tb"]
    assert cert["policy"]["branches"]["false"]["actions"][0] == "ta"
    vres = verify_certificate(raw, cert)
    assert vres.accepted, vres.reason

    # With reads=0 -> UNSAT_BOUNDED, minimal conflict has size 3 (no size-2 conflict exists!)
    raw_0 = copy.deepcopy(raw)
    raw_0["limits"]["reads"] = 0
    inst_0 = load_k0_instance(raw_0)
    cert_0 = synthesize(inst_0)
    assert cert_0["verdict"] == "UNSAT_BOUNDED"
    assert cert_0["explanation"]["minimal_conflict_size"] == 3
    vres_0 = verify_certificate(raw_0, cert_0)
    assert vres_0.accepted, vres_0.reason

    cinst = compile_instance(inst_0)
    conflicts = enumerate_minimal_conflicts_bounded(
        cinst, (0, 1, 2), write_limit=3, max_write_cost=None, allowed_perms=None
    )
    assert conflicts == [(0, 1, 2)]

    # Retaining ANY two of the three worlds -> EXECUTE (0 reads!)
    for pair in ([["a"], ["b"]], [["a"], ["c"]], [["b"], ["c"]]):
        raw_pair = copy.deepcopy(raw)
        raw_pair["worlds"] = pair
        cert_pair = synthesize(load_k0_instance(raw_pair))
        assert cert_pair["verdict"] == "EXECUTE"
        assert cert_pair["metrics"]["worst_read_calls"] == 0
        assert verify_certificate(raw_pair, cert_pair).accepted


def test_t05_known_all_sent_and_known_none_sent() -> None:
    raw_base = _load_example("t01_four_choose_two_item_reads.json")

    raw_all = copy.deepcopy(raw_base)
    raw_all["id"] = "t05-all-done"
    raw_all["worlds"] = [["A", "B", "C", "D"]]
    cert_all = synthesize(load_k0_instance(raw_all))
    assert cert_all["verdict"] == "EXECUTE"
    assert cert_all["policy"]["actions"] == []
    assert cert_all["metrics"]["worst_write_steps"] == 0
    assert verify_certificate(raw_all, cert_all).accepted

    raw_none = copy.deepcopy(raw_base)
    raw_none["id"] = "t05-none-done"
    raw_none["worlds"] = [[]]
    cert_none = synthesize(load_k0_instance(raw_none))
    assert cert_none["verdict"] == "EXECUTE"
    assert sorted(cert_none["policy"]["actions"]) == ["send_A", "send_B", "send_C", "send_D"]
    assert verify_certificate(raw_none, cert_none).accepted


def test_t06_coarse_batch_action_only_unsat_even_with_full_reads() -> None:
    raw = _load_example("t06_coarse_batch_only.json")
    inst = load_k0_instance(raw)
    cert = synthesize(inst)
    assert cert["verdict"] == "UNSAT_BOUNDED"
    vres = verify_certificate(raw, cert)
    assert vres.accepted, vres.reason


def test_t13_resource_exhaustion_returns_unknown_never_unsat() -> None:
    raw = _load_example("t01_four_choose_two_item_reads.json")
    raw["limits"]["max_nodes"] = 2  # Deliberate node cap trigger
    inst = load_k0_instance(raw)
    cert = synthesize(inst)
    assert cert["verdict"] == "UNKNOWN"
    assert "resource_exhausted" in cert["reason"]
    vres = verify_certificate(raw, cert)
    assert vres.accepted, vres.reason

    cert_b7 = synthesize_b7_unreduced(inst)
    assert cert_b7["verdict"] == "UNKNOWN"


def test_t14_projection_criterion_order_sensitivity() -> None:
    raw = _load_example("t14_order_sensitivity.json")
    inst = load_k0_instance(raw)
    actions_map = {a.id: a for a in inst.actions}

    # G(a) then U(a, b) -> REJECTED by both Theorem 1 check_plan and per-world verifier
    res_bad = check_plan(inst, ["act_G_a", "act_U_ab"])
    ok_bad, _ = check_fixed_plan_per_world(
        inst.effects, inst.worlds, actions_map, ["act_G_a", "act_U_ab"], write_limit=2
    )
    assert not res_bad.valid and not ok_bad
    assert res_bad.counterexample["reason"] == "G_before_U"

    # U(a, b) then G(a) when initially absent -> ACCEPTED by both
    res_good = check_plan(inst, ["act_U_ab", "act_G_a"])
    ok_good, _ = check_fixed_plan_per_world(
        inst.effects, inst.worlds, actions_map, ["act_U_ab", "act_G_a"], write_limit=2
    )
    assert res_good.valid and ok_good

    # Synthesizer finds optimal 1-step [act_U_ab]
    cert = synthesize(inst)
    assert cert["verdict"] == "EXECUTE"
    assert cert["policy"]["actions"] == ["act_U_ab"]
    assert verify_certificate(raw, cert).accepted


def test_sec4_3_three_canonical_regimes_and_minimal_permissions() -> None:
    """Verify §4.3's three canonical properties + privacy/permission distinction:
    1. U-only single-item writes: every reachable leaf in policy tree has |B_leaf| == 1.
    2. Independent G-only writes: 0 reads suffice.
    3. Mixed protection: soluble with strictly fewer reads than unique world identification,
       leaving leaves with |B_leaf| > 1.
    4. Full snapshot query vs boolean queries: 1 call / 4 disclosed objects vs 3 calls / 3 disclosed objects.
    """
    # Regime 1: U-only single-item writes -> every leaf uniquely identifies the world
    raw_u = _load_example("t01_four_choose_two_item_reads.json")
    inst_u = load_k0_instance(raw_u)
    cert_u = synthesize(inst_u)
    q_map = {q.id: q for q in inst_u.queries}

    def check_leaf_sizes(node: dict, worlds: list[frozenset[str]]) -> list[int]:
        if node["kind"] == "plan":
            return [len(worlds)]
        q = q_map[node["query_id"]]
        part: dict[str, list[frozenset[str]]] = {}
        for w in worlds:
            part.setdefault(q.evaluate(w), []).append(w)
        out: list[int] = []
        for val, sub_w in part.items():
            out.extend(check_leaf_sizes(node["branches"][val], sub_w))
        return out

    leaf_sizes_u = check_leaf_sizes(cert_u["policy"], list(inst_u.worlds))
    assert all(sz == 1 for sz in leaf_sizes_u)

    # Regime 2: Independent G-only -> 0 reads
    raw_g = _load_example("t03_four_choose_two_shared_guard.json")
    cert_g = synthesize(load_k0_instance(raw_g))
    assert cert_g["verdict"] == "EXECUTE" and cert_g["metrics"]["worst_read_calls"] == 0

    # Regime 3: Mixed protection (`A, B` are U, `C, D` are G on 4-choose-2) -> 2 reads suffice,
    # and branch `qA=false, qB=false` or `qA=true, qB=true` or mixed branch leaves |B_leaf| == 2!
    raw_mix = copy.deepcopy(raw_u)
    raw_mix["id"] = "mixed-ab-u-cd-g"
    raw_mix["actions"] = [
        {"id": "send_A", "U": ["A"], "G": []},
        {"id": "send_B", "U": ["B"], "G": []},
        {"id": "guard_C", "U": [], "G": ["C"]},
        {"id": "guard_D", "U": [], "G": ["D"]},
    ]
    inst_mix = load_k0_instance(raw_mix)
    cert_mix = synthesize(inst_mix)
    assert cert_mix["verdict"] == "READ"
    assert cert_mix["metrics"]["worst_read_calls"] == 2
    leaf_sizes_mix = check_leaf_sizes(cert_mix["policy"], list(inst_mix.worlds))
    assert any(sz > 1 for sz in leaf_sizes_mix), f"Expected non-singleton leaf in mixed regime: {leaf_sizes_mix}"
    assert verify_certificate(raw_mix, cert_mix).accepted

    # Minimal permission sets & privacy cost comparison (snapshot vs item reads)
    raw_perm = copy.deepcopy(raw_mix)
    for q in raw_perm["queries"]:
        q["permission"] = f"perm:{q['id']}"
    raw_perm["queries"].append(
        {"id": "q_snap_all", "snapshot_of": ["A", "B", "C", "D"], "cost": 1, "permission": "perm:snap_all"}
    )
    min_perms = enumerate_minimal_permission_sets(load_k0_instance(raw_perm))
    # Both `{perm:snap_all}` (1 call, 4 disclosed objects) and `{perm:qA, perm:qB}` (2 calls, 2 disclosed objects) are minimal!
    perm_map = {tuple(entry["query_permissions"]): entry for entry in min_perms}
    assert ("perm:snap_all",) in perm_map
    assert perm_map[("perm:snap_all",)]["worst_read_calls"] == 1
    assert perm_map[("perm:snap_all",)]["worst_disclosed_objects"] == 4
    assert ("perm:qA", "perm:qB") in perm_map
    assert perm_map[("perm:qA", "perm:qB")]["worst_read_calls"] == 2
    assert perm_map[("perm:qA", "perm:qB")]["worst_disclosed_objects"] == 2


def test_rational_cost_boundary_no_unsat_collision() -> None:
    """Regression test ensuring exact Fraction arithmetic prevents sub-1e-9 memoization collisions."""
    raw = {
        "schema": "atos.k0.v1",
        "id": "rational-cost-boundary",
        "effects": ["a", "b"],
        "worlds": [[], ["a"], ["b"], ["a", "b"]],
        "closed": True,
        "queries": [
            {"id": "q1", "has": "a", "cost": 1.0000000004},
            {"id": "q2", "has": "b", "cost": 1.0},
            {"id": "q3", "has": "a", "cost": 1.0},
        ],
        "actions": [
            {"id": "ua", "U": ["a"], "G": []},
            {"id": "ub", "U": ["b"], "G": []},
        ],
        "limits": {"reads": 2, "writes": 2, "max_read_cost": 2.0},
    }
    cert = synthesize(load_k0_instance(raw))
    assert cert["verdict"] == "READ"
    assert verify_certificate(raw, cert).accepted

