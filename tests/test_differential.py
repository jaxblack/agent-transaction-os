"""Differential verification suite (Spec §8.2, §9 M1):
1. Exhaustive enumeration over n=1..3 for all 2^(2^n)-1 non-empty belief sets across
   multiple action/query catalog families: P == B7 == independent verifier.
2. Stratified random fuzzing over n=4..7 with mixed (U, G) composite actions,
   heterogeneous action/query costs, count/item/snapshot queries, and random plan checks:
   check_plan (Theorem 1) == check_fixed_plan_per_world, and synthesize (P) == B7 == verifier.
"""

from __future__ import annotations

import itertools
import random
from typing import Any

from contracts import load_k0_instance
from kernel import check_plan, synthesize, synthesize_b7_unreduced
from verifier import check_fixed_plan_per_world, verify_certificate


def _all_nonempty_belief_sets(effects: list[str]) -> list[list[list[str]]]:
    all_worlds: list[list[str]] = []
    for r in range(len(effects) + 1):
        for combo in itertools.combinations(effects, r):
            all_worlds.append(list(combo))
    belief_sets: list[list[list[str]]] = []
    for k in range(1, len(all_worlds) + 1):
        for b_combo in itertools.combinations(all_worlds, k):
            belief_sets.append(list(b_combo))
    return belief_sets


def _catalog_families(effects: list[str]) -> list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]]:
    item_queries = [{"id": f"q_{e}", "has": e, "cost": 1} for e in effects]
    total_query = [{"id": "q_tot", "count_of": effects, "cost": 1}]

    fams = [
        (
            "u_singles_item_q",
            item_queries,
            [{"id": f"u_{e}", "U": [e], "G": []} for e in effects],
        ),
        (
            "g_singles_no_q",
            [],
            [{"id": f"g_{e}", "U": [], "G": [e]} for e in effects],
        ),
        (
            "mixed_composite_total_and_first_q",
            total_query + (item_queries[:1] if item_queries else []),
            [
                {"id": f"mix_{e}", "U": [e], "G": [x for x in effects if x != e]}
                for e in effects
            ]
            + ([{"id": "u_first", "U": [effects[0]], "G": []}] if effects else []),
        ),
    ]
    return fams


def test_exhaustive_small_n_1_to_3_p_equals_b7_and_verifier_accepts() -> None:
    checked = 0
    for n in (1, 2, 3):
        effects = [chr(ord("a") + i) for i in range(n)]
        beliefs = _all_nonempty_belief_sets(effects)
        # For n=3 there are 2^8 - 1 = 255 non-empty belief sets!
        for fam_name, queries, actions in _catalog_families(effects):
            for read_cap in (0, 1, n):
                # For n=3 exhaustive 255 * 3 * 3 = 2,295 exact checks — super fast (<2s)!
                for b_idx, worlds in enumerate(beliefs):
                    raw = {
                        "schema": "atos.k0.v1",
                        "id": f"exh-n{n}-{fam_name}-r{read_cap}-b{b_idx}",
                        "effects": effects,
                        "worlds": worlds,
                        "closed": True,
                        "queries": queries,
                        "actions": actions,
                        "limits": {"reads": read_cap, "writes": n},
                    }
                    inst = load_k0_instance(raw)
                    cert_p = synthesize(inst, include_explanation=False)
                    cert_b7 = synthesize_b7_unreduced(inst)

                    assert cert_p["verdict"] == cert_b7["verdict"], (
                        f"Verdict mismatch on {raw['id']}: P={cert_p['verdict']} vs B7={cert_b7['verdict']}"
                    )
                    assert cert_p["metrics"]["worst_read_cost"] == cert_b7["metrics"]["worst_read_cost"]
                    assert cert_p["metrics"]["worst_write_cost"] == cert_b7["metrics"]["worst_write_cost"]
                    if cert_p["verdict"] in ("EXECUTE", "READ"):
                        assert cert_p["policy"] == cert_b7["policy"]

                    vres = verify_certificate(raw, cert_p)
                    assert vres.accepted, f"Verifier rejected P certificate on {raw['id']}: {vres.reason}"
                    checked += 1

    assert checked >= 2000


def test_random_differential_fuzzing_n4_to_n7_and_projection_theorem() -> None:
    rng = random.Random(20261229)
    for trial in range(180):
        n = rng.choice([4, 5, 6, 7])
        effects = [f"e{i}" for i in range(n)]
        all_w_masks = list(range(1 << n))
        k_worlds = rng.randint(1, min(12, len(all_w_masks)))
        chosen_masks = rng.sample(all_w_masks, k_worlds)
        worlds = [[effects[i] for i in range(n) if (m >> i) & 1] for m in chosen_masks]

        # Random composite actions with disjoint U and G and varied positive costs
        n_actions = rng.randint(2, n + 3)
        actions = []
        for ai in range(n_actions):
            u_list, g_list = [], []
            for e in effects:
                roll = rng.random()
                if roll < 0.22:
                    u_list.append(e)
                elif roll < 0.48:
                    g_list.append(e)
            if not u_list and not g_list:
                (u_list if rng.random() < 0.5 else g_list).append(rng.choice(effects))
            cost = round(rng.choice([0.5, 1.0, 1.5, 2.0]), 2)
            actions.append({"id": f"a{ai}", "U": u_list, "G": g_list, "cost": cost})

        # Random query mix (has, group count, snapshot)
        queries = []
        for qi, e in enumerate(rng.sample(effects, rng.randint(1, min(4, n)))):
            queries.append({"id": f"qh{qi}", "has": e, "cost": rng.choice([1.0, 1.5])})
        if rng.random() < 0.6:
            grp = sorted(rng.sample(effects, rng.randint(2, n)))
            queries.append({"id": "q_grp", "count_of": grp, "cost": 1.0})
        if rng.random() < 0.25:
            queries.append({"id": "q_snap", "snapshot_of": effects, "cost": 2.5})

        read_cap = rng.choice([0, 1, 2, 3])
        write_cap = rng.randint(1, n)
        raw: dict[str, Any] = {
            "schema": "atos.k0.v1",
            "id": f"fuzz-{trial}",
            "effects": effects,
            "worlds": worlds,
            "closed": True,
            "queries": queries,
            "actions": actions,
            "limits": {"reads": read_cap, "writes": write_cap},
        }
        if rng.random() < 0.35:
            raw["limits"]["max_write_cost"] = float(rng.randint(1, n * 2))
        if rng.random() < 0.35:
            raw["limits"]["max_read_cost"] = float(rng.randint(1, 4))

        inst = load_k0_instance(raw)
        actions_map = {a.id: a for a in inst.actions}

        # 1. Differential test Theorem 1 projection check_plan vs per-world counter interpreter
        action_ids_pool = [a["id"] for a in actions]
        for _ in range(8):
            seq_len = rng.randint(0, write_cap + 1)
            seq = [rng.choice(action_ids_pool) for _ in range(seq_len)]
            res_proj = check_plan(inst, seq)
            ok_pw, info_pw = check_fixed_plan_per_world(
                inst.effects,
                inst.worlds,
                actions_map,
                seq,
                write_limit=inst.write_limit,
                max_write_cost=inst.max_write_cost,
            )
            assert res_proj.valid == ok_pw, (
                f"Theorem 1 mismatch on {raw['id']} seq={seq}: proj={res_proj} vs pw={(ok_pw, info_pw)}"
            )

        # 2. Differential test P (L/H reduction) vs B7 (unreduced per-world) vs independent Verifier
        cert_p = synthesize(inst, include_explanation=False)
        cert_b7 = synthesize_b7_unreduced(inst)
        assert cert_p["verdict"] == cert_b7["verdict"], f"Mismatch on {raw['id']}"
        assert cert_p["metrics"]["worst_read_cost"] == cert_b7["metrics"]["worst_read_cost"]
        assert cert_p["metrics"]["worst_write_cost"] == cert_b7["metrics"]["worst_write_cost"]
        if cert_p["verdict"] in ("EXECUTE", "READ"):
            assert cert_p["policy"] == cert_b7["policy"]

        vres = verify_certificate(raw, cert_p)
        assert vres.accepted, f"Verifier rejected fuzz certificate {raw['id']}: {vres.reason}"
