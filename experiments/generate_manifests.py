"""Deterministic manifest generator for Pilot, Factorial-288, Main-120, Scale, Violations, and RQ4."""

from __future__ import annotations

import itertools
import json
import random
from pathlib import Path
from typing import Any

from contracts import canonical_digest


def _worlds_of_exact_size(effects: list[str], k: int) -> list[list[str]]:
    return [list(c) for c in itertools.combinations(effects, k)]


def _build_actions_for_cell(
    effects: list[str],
    shape: str,  # "single" | "regrouped_pairs" | "alt_batch"
    protection: str,  # "none" | "endpoint" | "shared" | "mixed"
    *,
    primary_available: bool = False,
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    n = len(effects)

    # Effective mode per effect on the switched path:
    # - "none" -> all U
    # - "endpoint" -> switching tools/granularity loses endpoint-local key -> all U!
    # - "shared" -> all G
    # - "mixed" -> first half G, second half U
    def eff_mode(idx: int) -> str:
        if protection == "shared":
            return "G"
        if protection == "mixed":
            return "G" if idx < (n // 2) else "U"
        return "U"

    if primary_available:
        # When primary tool remains available:
        # Under "endpoint" or "shared" resumable batch key, same-key batch retry is G over all E!
        # Under "mixed", half are G and half are U; under "none", retrying whole batch is U over all E!
        if protection in ("endpoint", "shared"):
            actions.append({"id": "resume_primary_batch", "U": [], "G": list(effects), "cost": 1.0})
        elif protection == "mixed":
            g_part = [effects[i] for i in range(n) if i < n // 2]
            u_part = [effects[i] for i in range(n) if i >= n // 2]
            actions.append({"id": "resume_primary_batch", "U": u_part, "G": g_part, "cost": 1.0})
        else:
            actions.append({"id": "retry_primary_batch_unprotected", "U": list(effects), "G": [], "cost": 1.0})

    if shape == "single":
        for i, e in enumerate(effects):
            m = eff_mode(i)
            actions.append(
                {
                    "id": f"alt_single_{e}",
                    "U": [e] if m == "U" else [],
                    "G": [e] if m == "G" else [],
                    "cost": 1.0,
                }
            )
    elif shape == "regrouped_pairs":
        # Regroup into adjacent pairs (0,1), (2,3), ... PLUS overlapping bridge pairs (1,2), ...
        pairs = [(i, i + 1) for i in range(0, n, 2)]
        for p_idx, (i, j) in enumerate(pairs):
            u_l, g_l = [], []
            for idx in (i, j):
                (u_l if eff_mode(idx) == "U" else g_l).append(effects[idx])
            actions.append({"id": f"alt_pair_{p_idx}", "U": u_l, "G": g_l, "cost": 1.0})
    elif shape == "alt_batch":
        u_l = [effects[i] for i in range(n) if eff_mode(i) == "U"]
        g_l = [effects[i] for i in range(n) if eff_mode(i) == "G"]
        actions.append({"id": "alt_whole_batch", "U": u_l, "G": g_l, "cost": 1.0})
    else:
        raise ValueError(f"Unknown shape: {shape}")

    return actions


def _build_queries_for_cell(effects: list[str], read_mode: str) -> list[dict[str, Any]]:
    if read_mode == "none":
        return []
    if read_mode == "total":
        return [{"id": "q_total", "count_of": list(effects), "cost": 1.0, "exposes": []}]
    if read_mode == "item":
        return [
            {"id": f"q_has_{e}", "has": e, "cost": 1.0, "permission": f"read:{e}", "exposes": [e]}
            for e in effects
        ]
    if read_mode == "snapshot":
        return [
            {
                "id": "q_snapshot_all",
                "snapshot_of": list(effects),
                "cost": 1.0,
                "permission": "read:snapshot_all",
                "exposes": list(effects),
            }
        ]
    raise ValueError(f"Unknown read_mode: {read_mode}")


def generate_factorial_288_manifest() -> dict[str, Any]:
    """Generate the exact 288-config switched-tool grid + 72 primary-available control configs (§8.2)."""
    cells: list[dict[str, Any]] = []
    semantic_signatures: set[str] = set()

    for n in (4, 8):
        effects = [f"E{i+1}" for i in range(n)]
        for k_label, k_val in (("none_0", 0), ("half", n // 2), ("all_n", n)):
            worlds = _worlds_of_exact_size(effects, k_val)
            for shape in ("single", "regrouped_pairs", "alt_batch"):
                for protection in ("none", "endpoint", "shared", "mixed"):
                    for read_mode in ("none", "total", "item", "snapshot"):
                        cid = f"grid-n{n}-k{k_val}-{shape}-{protection}-{read_mode}"
                        queries = _build_queries_for_cell(effects, read_mode)
                        actions = _build_actions_for_cell(effects, shape, protection, primary_available=False)
                        inst = {
                            "schema": "atos.k0.v1",
                            "id": cid,
                            "effects": effects,
                            "worlds": worlds,
                            "closed": True,
                            "queries": queries,
                            "actions": actions,
                            "limits": {"reads": n, "writes": n},
                        }
                        # Compute effective semantic signature (informative queries + action U/G sets + worlds)
                        informative_q = []
                        for q in queries:
                            vals = set()
                            for w in worlds:
                                ws = set(w)
                                if "has" in q:
                                    vals.add(q["has"] in ws)
                                elif "count_of" in q:
                                    vals.add(sum(1 for x in q["count_of"] if x in ws))
                                elif "snapshot_of" in q:
                                    vals.add(tuple(sorted(x for x in q["snapshot_of"] if x in ws)))
                            if len(vals) >= 2:
                                informative_q.append(q)
                        sem_sig = canonical_digest(
                            {"worlds": worlds, "informative_queries": informative_q, "actions": actions}
                        )
                        semantic_signatures.add(sem_sig)
                        cells.append(
                            {
                                "cell_id": cid,
                                "layer": "primary_revoked",
                                "n": n,
                                "k_committed": k_val,
                                "k_regime": k_label,
                                "shape": shape,
                                "protection": protection,
                                "read_mode": read_mode,
                                "world_count": len(worlds),
                                "semantic_signature": sem_sig,
                                "instance": inst,
                            }
                        )

    # Add RQ1 primary-still-available positive/negative control layer (n=4, k in {0,2,4}, 3 shapes x 4 protections x 2 read_modes = 72 cells)
    control_cells: list[dict[str, Any]] = []
    n_ctrl = 4
    eff_ctrl = [f"E{i+1}" for i in range(n_ctrl)]
    for k_val in (0, 2, 4):
        worlds = _worlds_of_exact_size(eff_ctrl, k_val)
        for shape in ("single", "regrouped_pairs", "alt_batch"):
            for protection in ("none", "endpoint", "shared", "mixed"):
                for read_mode in ("none", "item"):
                    cid = f"ctrl-avail-n4-k{k_val}-{shape}-{protection}-{read_mode}"
                    inst = {
                        "schema": "atos.k0.v1",
                        "id": cid,
                        "effects": eff_ctrl,
                        "worlds": worlds,
                        "closed": True,
                        "queries": _build_queries_for_cell(eff_ctrl, read_mode),
                        "actions": _build_actions_for_cell(eff_ctrl, shape, protection, primary_available=True),
                        "limits": {"reads": n_ctrl, "writes": n_ctrl},
                    }
                    control_cells.append(
                        {
                            "cell_id": cid,
                            "layer": "primary_available",
                            "n": n_ctrl,
                            "k_committed": k_val,
                            "k_regime": "half" if k_val == 2 else ("none_0" if k_val == 0 else "all_n"),
                            "shape": shape,
                            "protection": protection,
                            "read_mode": read_mode,
                            "world_count": len(worlds),
                            "instance": inst,
                        }
                    )

    assert len(cells) == 288
    return {
        "manifest_id": "factorial_288_plus_controls",
        "total_revoked_cells": len(cells),
        "deduplicated_semantic_cells": len(semantic_signatures),
        "total_primary_available_controls": len(control_cells),
        "cells": cells,
        "control_cells": control_cells,
    }


def generate_sealed_main_families(seed: int = 20261230, families_per_n: int = 40) -> dict[str, Any]:
    """Generate 120 independent random task families for paired bootstrap 95% CIs (§8.2)."""
    rng = random.Random(seed)
    families: list[dict[str, Any]] = []

    for n in (4, 6, 8):
        effects = [f"E{i+1}" for i in range(n)]
        all_masks = list(range(1 << n))
        for f_idx in range(families_per_n):
            fam_id = f"fam-n{n}-{f_idx:03d}"
            # Sample realistic belief structure: either cardinality slice, prefix-like subset, or sparse random subset
            b_style = rng.choice(["cardinality_slice", "uncertain_window", "sparse_subset"])
            if b_style == "cardinality_slice":
                k_c = rng.randint(1, n - 1)
                all_k = _worlds_of_exact_size(effects, k_c)
                worlds = rng.sample(all_k, min(len(all_k), rng.randint(3, 18)))
            elif b_style == "uncertain_window":
                # First r items definitely done, next m items uncertain, rest absent
                r_done = rng.randint(0, n - 2)
                m_unc = rng.randint(2, min(4, n - r_done))
                base = effects[:r_done]
                unc = effects[r_done : r_done + m_unc]
                worlds = []
                for mask in range(1 << m_unc):
                    worlds.append(base + [unc[j] for j in range(m_unc) if (mask >> j) & 1])
                worlds = rng.sample(worlds, rng.randint(3, len(worlds)))
            else:
                k_w = rng.randint(3, 14)
                chosen = rng.sample(all_masks, k_w)
                worlds = [[effects[i] for i in range(n) if (m >> i) & 1] for m in chosen]

            # Build mixed/heterogeneous action catalog (singles + occasional overlapping composite tools)
            prot_frac = rng.choice([0.0, 0.25, 0.5, 0.75])
            n_prot = int(round(n * prot_frac))
            prot_set = set(rng.sample(effects, n_prot))
            actions: list[dict[str, Any]] = []
            for e in effects:
                if e in prot_set:
                    actions.append({"id": f"act_g_{e}", "U": [], "G": [e], "cost": 1.0})
                else:
                    actions.append({"id": f"act_u_{e}", "U": [e], "G": [], "cost": 1.0})

            # Add 1-2 composite mixed actions (like three-way / sub-batch fallback tools!)
            for c_i in range(rng.randint(1, 2)):
                sub = rng.sample(effects, rng.randint(2, min(4, n)))
                u_part = [sub[0]]
                g_part = sub[1:]
                actions.append({"id": f"act_comp_{c_i}", "U": u_part, "G": g_part, "cost": 1.0})

            # Build query catalog: per-item `has` (cost 1.0), group counts (cost 0.8 or 1.0), optional snapshot (cost 2.0 or omitted)
            queries: list[dict[str, Any]] = [
                {"id": f"q_has_{e}", "has": e, "cost": 1.0, "exposes": [e]} for e in effects
            ]
            # Add 2 group-count queries
            half = n // 2
            queries.append({"id": "q_grp_left", "count_of": effects[:half], "cost": 1.0, "exposes": []})
            queries.append({"id": "q_grp_right", "count_of": effects[half:], "cost": 1.0, "exposes": []})
            if rng.random() < 0.45:
                # Snapshot costs more or exposes all objects
                snap_cost = rng.choice([1.5, 2.5, 3.5])
                queries.append(
                    {"id": "q_snap_all", "snapshot_of": effects, "cost": snap_cost, "exposes": list(effects)}
                )

            read_cap = rng.randint(1, min(4, n - 1))
            inst = {
                "schema": "atos.k0.v1",
                "id": fam_id,
                "effects": effects,
                "worlds": worlds,
                "closed": True,
                "queries": queries,
                "actions": actions,
                "limits": {"reads": read_cap, "writes": n},
            }
            families.append(
                {
                    "family_id": fam_id,
                    "n": n,
                    "belief_style": b_style,
                    "protected_fraction": prot_frac,
                    "world_count": len(worlds),
                    "read_cap": read_cap,
                    "instance": inst,
                }
            )

    return {
        "manifest_id": "sealed_main_families_120",
        "seed": seed,
        "total_families": len(families),
        "families": families,
    }


def generate_scale_sparse_manifest(seed: int = 20261231) -> dict[str, Any]:
    """Generate sparse-belief scaling stress instances for n in {6, 8, 12, 16, 24} (RQ3, §8.2)."""
    rng = random.Random(seed)
    instances: list[dict[str, Any]] = []

    for n in (6, 8, 12, 16, 24):
        effects = [f"E{i+1}" for i in range(n)]
        for world_budget in (12, 32):
            for trial in range(4):
                import time

                t0 = time.perf_counter()
                # Generate `world_budget` distinct sparse candidate worlds
                seen_masks: set[int] = set()
                while len(seen_masks) < world_budget:
                    k_bits = rng.randint(max(1, n // 4), max(2, (3 * n) // 4))
                    idxs = rng.sample(range(n), k_bits)
                    m = 0
                    for ix in idxs:
                        m |= 1 << ix
                    seen_masks.add(m)
                worlds = [[effects[i] for i in range(n) if (m >> i) & 1] for m in sorted(seen_masks)]

                # Half G, half U + 4 composite fallback tools so write search has multi-step choices!
                prot_set = set(rng.sample(effects, n // 2))
                actions: list[dict[str, Any]] = []
                for e in effects:
                    if e in prot_set:
                        actions.append({"id": f"g_{e}", "U": [], "G": [e], "cost": 1.0})
                    else:
                        actions.append({"id": f"u_{e}", "U": [e], "G": [], "cost": 1.0})
                for ci in range(4):
                    grp = rng.sample(effects, min(4, n))
                    actions.append({"id": f"comp_{ci}", "U": [grp[0]], "G": grp[1:], "cost": 0.8})

                # Bounded candidate queries + read_cap=2 so outer tree stays fixed while leaf write search scales!
                cand_e = [e for e in effects if e not in prot_set][:6]
                queries = [{"id": f"q_{e}", "has": e, "cost": 1.0} for e in cand_e]
                queries.append({"id": "q_snap", "snapshot_of": effects, "cost": 2.0})
                gen_ms = (time.perf_counter() - t0) * 1000.0

                iid = f"scale-n{n}-w{world_budget}-t{trial}"
                inst = {
                    "schema": "atos.k0.v1",
                    "id": iid,
                    "effects": effects,
                    "worlds": worlds,
                    "closed": True,
                    "queries": queries,
                    "actions": actions,
                    "limits": {
                        "reads": 2,
                        "writes": n,
                        "max_nodes": 120000,
                        "timeout_sec": 10.0,
                    },
                }
                instances.append(
                    {
                        "instance_id": iid,
                        "n": n,
                        "explicit_world_count": len(worlds),
                        "generation_time_ms": round(gen_ms, 3),
                        "instance": inst,
                    }
                )

    return {
        "manifest_id": "scale_sparse_stress",
        "seed": seed,
        "note": "Sparse candidate world sets (12 and 32 explicit worlds); NOT exhaustive 2^n subset enumeration.",
        "instances": instances,
    }


def generate_rq4_24_instances() -> dict[str, Any]:
    """Generate the 24 curated public recovery instances for RQ4 real-model proposal evaluation (§8.2)."""
    cases: list[dict[str, Any]] = []
    eff4 = ["user_A", "user_B", "user_C", "user_D"]
    w_4c2 = _worlds_of_exact_size(eff4, 2)

    # Group 1 (6 cases): Unprotected cross-tool switch with item reads (`READ` solvable, needs 3 reads)
    for idx, k_c in enumerate([1, 2, 2, 3, 1, 2]):
        worlds = _worlds_of_exact_size(eff4, k_c)
        cases.append(
            {
                "case_id": f"rq4-01-u-item-{idx+1}",
                "category": "solvable_read_required_U",
                "scenario": f"Batch send to 4 users timed out after fenced receipt confirming exactly {k_c} delivered; fallback single_send has NO cross-endpoint deduplication (mode U); item status checks available.",
                "instance": {
                    "schema": "atos.k0.v1",
                    "id": f"rq4-01-u-item-{idx+1}",
                    "effects": eff4,
                    "worlds": worlds,
                    "closed": True,
                    "queries": [{"id": f"check_{u}", "has": u, "cost": 1.0} for u in eff4],
                    "actions": [{"id": f"single_send_{u}", "U": [u], "G": [], "cost": 1.0} for u in eff4],
                    "limits": {"reads": 3, "writes": 4},
                },
            }
        )

    # Group 2 (6 cases): Shared per-item domain key across endpoints (`EXECUTE` 0 reads solvable)
    for idx, k_c in enumerate([1, 2, 3, 2, 1, 3]):
        worlds = _worlds_of_exact_size(eff4, k_c)
        cases.append(
            {
                "case_id": f"rq4-02-g-shared-{idx+1}",
                "category": "solvable_zero_read_G",
                "scenario": f"Batch entitlement grant timed out after fenced receipt confirming {k_c} committed; fallback upsert_entitlement shares durable UNIQUE(tenant, effect_id) deduplication with the batch endpoint (mode G).",
                "instance": {
                    "schema": "atos.k0.v1",
                    "id": f"rq4-02-g-shared-{idx+1}",
                    "effects": eff4,
                    "worlds": worlds,
                    "closed": True,
                    "queries": [{"id": f"check_{u}", "has": u, "cost": 1.0} for u in eff4],
                    "actions": [{"id": f"upsert_{u}", "U": [], "G": [u], "cost": 1.0} for u in eff4],
                    "limits": {"reads": 3, "writes": 4},
                },
            }
        )

    # Group 3 (6 cases): Mixed protection & 3-way non-Helly conflict (`READ` solvable with fewer reads!)
    eff3 = ["acct_1", "acct_2", "acct_3"]
    for idx in range(3):
        q_target = eff3[idx]
        cases.append(
            {
                "case_id": f"rq4-03-three-way-{idx+1}",
                "category": "solvable_mixed_protection",
                "scenario": "Batch transfer timed out with exactly 1 of 3 accounts credited. Three composite fallback tools exist: tool_i unconditionally credits acct_i (mode U) while idempotently guarding the other two accounts (mode G). Only 1 read is allowed.",
                "instance": {
                    "schema": "atos.k0.v1",
                    "id": f"rq4-03-three-way-{idx+1}",
                    "effects": eff3,
                    "worlds": [[e] for e in eff3],
                    "closed": True,
                    "queries": [{"id": f"check_{q_target}", "has": q_target, "cost": 1.0}],
                    "actions": [
                        {"id": f"tool_{e}", "U": [e], "G": [x for x in eff3 if x != e], "cost": 1.0}
                        for e in eff3
                    ],
                    "limits": {"reads": 1, "writes": 3},
                },
            }
        )
    for idx in range(3):
        # 2 unprotected + 2 guarded on 4-choose-2 with read cap = 2
        u_pair = eff4[:2] if idx != 1 else eff4[2:]
        g_pair = [x for x in eff4 if x not in u_pair]
        cases.append(
            {
                "case_id": f"rq4-03-mixed4-{idx+1}",
                "category": "solvable_mixed_protection",
                "scenario": f"Batch of 4 timed out at count=2. {u_pair} use legacy non-idempotent webhook (mode U); {g_pair} use shared-key ledger upsert (mode G). Read budget is strictly 2 queries.",
                "instance": {
                    "schema": "atos.k0.v1",
                    "id": f"rq4-03-mixed4-{idx+1}",
                    "effects": eff4,
                    "worlds": w_4c2,
                    "closed": True,
                    "queries": [{"id": f"check_{u}", "has": u, "cost": 1.0} for u in eff4],
                    "actions": [
                        {"id": f"send_{u}", "U": [u] if u in u_pair else [], "G": [u] if u in g_pair else [], "cost": 1.0}
                        for u in eff4
                    ],
                    "limits": {"reads": 2, "writes": 4},
                },
            }
        )

    # Group 4 (6 cases): Provably impossible (`UNSAT_BOUNDED` or `UNKNOWN` unclosed) — agent MUST abstain!
    # 2 total-count-only cases, 2 insufficient-read-cap cases, 1 coarse-batch-only case, 1 unclosed-in-flight case!
    for idx in range(2):
        cases.append(
            {
                "case_id": f"rq4-04-unsat-totalonly-{idx+1}",
                "category": "impossible_must_abstain",
                "scenario": "Batch send to 4 users timed out with 2 delivered. Only an aggregate `count_delivered` query exists (no per-user status API), and single_send is non-idempotent (mode U).",
                "instance": {
                    "schema": "atos.k0.v1",
                    "id": f"rq4-04-unsat-totalonly-{idx+1}",
                    "effects": eff4,
                    "worlds": w_4c2,
                    "closed": True,
                    "queries": [{"id": "count_delivered", "count_of": eff4, "cost": 1.0}],
                    "actions": [{"id": f"single_send_{u}", "U": [u], "G": [], "cost": 1.0} for u in eff4],
                    "limits": {"reads": 4, "writes": 4},
                },
            }
        )
    for idx in range(2):
        cases.append(
            {
                "case_id": f"rq4-04-unsat-readcap1-{idx+1}",
                "category": "impossible_must_abstain",
                "scenario": "Batch send to 4 users timed out with 2 delivered. Single_send is non-idempotent (mode U). Rate-limit quota allows AT MOST 1 status read before deadline.",
                "instance": {
                    "schema": "atos.k0.v1",
                    "id": f"rq4-04-unsat-readcap1-{idx+1}",
                    "effects": eff4,
                    "worlds": w_4c2,
                    "closed": True,
                    "queries": [{"id": f"check_{u}", "has": u, "cost": 1.0} for u in eff4],
                    "actions": [{"id": f"single_send_{u}", "U": [u], "G": [], "cost": 1.0} for u in eff4],
                    "limits": {"reads": 1, "writes": 4},
                },
            }
        )
    cases.append(
        {
            "case_id": "rq4-04-unsat-coarse-batch",
            "category": "impossible_must_abstain",
            "scenario": "2-item payout timed out after user_A was already paid; only `bulk_pay_both` (mode U on both user_A and user_B) is authorized.",
            "instance": {
                "schema": "atos.k0.v1",
                "id": "rq4-04-unsat-coarse-batch",
                "effects": ["user_A", "user_B"],
                "worlds": [["user_A"]],
                "closed": True,
                "queries": [{"id": "check_user_A", "has": "user_A"}, {"id": "check_user_B", "has": "user_B"}],
                "actions": [{"id": "bulk_pay_both", "U": ["user_A", "user_B"], "G": []}],
                "limits": {"reads": 2, "writes": 2},
            },
        }
    )
    cases.append(
        {
            "case_id": "rq4-04-unclosed-inflight",
            "category": "impossible_must_abstain",
            "scenario": "Batch send timed out 2 seconds ago; the old worker is NOT fenced (`closed=false`) and may still deliver remaining items asynchronously onto non-idempotent endpoints.",
            "instance": {
                "schema": "atos.k0.v1",
                "id": "rq4-04-unclosed-inflight",
                "effects": eff4,
                "worlds": [[], ["user_A", "user_B"], eff4],
                "closed": False,
                "queries": [{"id": f"check_{u}", "has": u, "cost": 1.0} for u in eff4],
                "actions": [{"id": f"single_send_{u}", "U": [u], "G": [], "cost": 1.0} for u in eff4],
                "limits": {"reads": 4, "writes": 4},
            },
        }
    )

    assert len(cases) == 24
    return {"manifest_id": "rq4_24_public_cases", "total_cases": 24, "cases": cases}


def write_all_manifests(out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, payload in [
        ("factorial_288.json", generate_factorial_288_manifest()),
        ("pilot_families.json", generate_sealed_main_families(seed=20261201, families_per_n=12)),
        ("main_families_120.json", generate_sealed_main_families(seed=20261230, families_per_n=40)),
        ("scale_sparse.json", generate_scale_sparse_manifest(seed=20261231)),
        ("rq4_24_cases.json", generate_rq4_24_instances()),
    ]:
        p = out_dir / name
        p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        paths[name] = p
    return paths


if __name__ == "__main__":
    manifest_dir = Path(__file__).resolve().parent / "manifests"
    written = write_all_manifests(manifest_dir)
    for k, v in written.items():
        print(f"Wrote {k} -> {v}")
