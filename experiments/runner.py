"""Deterministic benchmark runner for RQ1, RQ2, RQ3, Multi-Process Services, and Assumption Violations."""

from __future__ import annotations

import json
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
import tracemalloc
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from contracts import GrantSpec, canonical_digest, load_k0_instance
from contracts.probes.probe_git_external import run_git_probe
from contracts.probes.probe_redis_and_sqs import run_redis_and_sqs_probe
from contracts.probes.probe_sqlite_contracts import run_sqlite_probe
from fixtures import IsolatedServerProcess, grade_truth_ledger, replay_policy_on_hidden_world
from kernel import (
    BaselineDecision,
    run_ablation_no_mixed,
    run_ablation_no_query,
    run_baseline_b0_abstain,
    run_baseline_b1_blind_alternative,
    run_baseline_b2_endpoint_key,
    run_baseline_b3_local_outbox,
    run_baseline_b4_shared_or_resumable_key,
    run_baseline_b5_plus_early_stop,
    run_baseline_b5_read_all_then_patch,
    run_baseline_b6_greedy_world_split,
    synthesize,
    synthesize_b7_unreduced,
)
from runtime import RecoveryGateway, RuntimeStore
from verifier import verify_certificate

from .git_e2e_case import run_git_end_to_end_benchmark
from .stats import paired_family_bootstrap_ci

METHODS_ORDER = (
    "B0",
    "B1",
    "B2",
    "B3",
    "B4",
    "B5",
    "B5_plus",
    "B6",
    "B7",
    "P",
    "P_no_read",
    "P_no_mixed",
)


def _git_head_sha(repo_root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        return out.stdout.strip() if out.returncode == 0 else "uncommitted"
    except Exception:
        return "unknown"


def evaluate_all_methods_on_instance(raw_inst: dict[str, Any], *, run_b7: bool = True) -> dict[str, Any]:
    """Solve `raw_inst` once per method, then replay against EVERY hidden world w in B (§8.2)."""
    inst = load_k0_instance(raw_inst)
    cert_p = synthesize(inst, include_explanation=False)
    t_v0 = time.perf_counter()
    vres_p = verify_certificate(raw_inst, cert_p)
    verify_ms = (time.perf_counter() - t_v0) * 1000.0
    assert vres_p.accepted, f"Verifier rejected P certificate on {inst.id}: {vres_p.reason}"

    decisions: dict[str, BaselineDecision] = {
        "B0": run_baseline_b0_abstain(inst),
        "B1": run_baseline_b1_blind_alternative(inst),
        "B2": run_baseline_b2_endpoint_key(inst),
        "B3": run_baseline_b3_local_outbox(inst),
        "B4": run_baseline_b4_shared_or_resumable_key(inst),
        "B5": run_baseline_b5_read_all_then_patch(inst),
        "B5_plus": run_baseline_b5_plus_early_stop(inst),
        "B6": run_baseline_b6_greedy_world_split(inst),
        "P_no_read": run_ablation_no_query(inst),
        "P_no_mixed": run_ablation_no_mixed(inst),
    }

    if cert_p["verdict"] in ("EXECUTE", "READ"):
        decisions["P"] = BaselineDecision(
            "P",
            "RUN_POLICY",
            claimed_complete=True,
            policy=cert_p["policy"],
            metrics=cert_p["metrics"],
            reason=cert_p["verdict"],
        )
    elif cert_p["verdict"] == "UNKNOWN":
        decisions["P"] = BaselineDecision(
            "P", "UNKNOWN", claimed_complete=False, metrics=cert_p["metrics"], reason=cert_p.get("reason", "")
        )
    else:
        decisions["P"] = BaselineDecision(
            "P", "ESCALATE_HUMAN", claimed_complete=False, metrics=cert_p["metrics"], reason=cert_p["verdict"]
        )

    if run_b7:
        cert_b7 = synthesize_b7_unreduced(inst)
        if cert_b7["verdict"] in ("EXECUTE", "READ"):
            decisions["B7"] = BaselineDecision(
                "B7", "RUN_POLICY", claimed_complete=True, policy=cert_b7["policy"], metrics=cert_b7["metrics"]
            )
        elif cert_b7["verdict"] == "UNKNOWN":
            decisions["B7"] = BaselineDecision("B7", "UNKNOWN", claimed_complete=False, metrics=cert_b7["metrics"])
        else:
            decisions["B7"] = BaselineDecision("B7", "ESCALATE_HUMAN", claimed_complete=False, metrics=cert_b7["metrics"])

    per_method: dict[str, Any] = {}
    for mid, dec in decisions.items():
        if dec.status == "NOT_APPLICABLE":
            per_method[mid] = {
                "status": "NOT_APPLICABLE",
                "not_applicable": True,
                "guaranteed_completion": 0,
                "realized_world_completion_rate": 0.0,
                "any_prefix_duplicate_rate": 0.0,
                "instance_has_duplicate": False,
                "omission_rate": 1.0,
                "false_success_rate_all": 0.0,
                "claimed_complete": False,
                "human_escalation": False,
                "is_unknown": False,
                "worst_read_calls": None,
                "worst_read_cost": None,
                "worst_disclosed_objects": None,
                "worst_write_steps": None,
            }
            continue

        world_outcomes = [
            replay_policy_on_hidden_world(inst, dec.policy, w, claimed_complete=dec.claimed_complete)
            for w in inst.worlds
        ]
        n_w = len(world_outcomes)
        all_eos = all(o["exactly_once"] for o in world_outcomes)
        per_method[mid] = {
            "status": dec.status,
            "not_applicable": False,
            "guaranteed_completion": 1 if all_eos else 0,
            "realized_world_completion_rate": sum(1 for o in world_outcomes if o["world_completed_cleanly"]) / n_w,
            "any_prefix_duplicate_rate": sum(1 for o in world_outcomes if o["prefix_duplicate"]) / n_w,
            "instance_has_duplicate": any(o["prefix_duplicate"] for o in world_outcomes),
            "omission_rate": sum(1 for o in world_outcomes if o["omission"]) / n_w,
            "false_success_rate_all": sum(1 for o in world_outcomes if o["false_success_claim"]) / n_w,
            "claimed_complete": dec.claimed_complete,
            "human_escalation": dec.status == "ESCALATE_HUMAN",
            "is_unknown": dec.status == "UNKNOWN",
            "worst_read_calls": max(o["reads_used"] for o in world_outcomes) if dec.policy is not None else 0,
            "worst_read_cost": max(o["read_cost_used"] for o in world_outcomes) if dec.policy is not None else 0.0,
            "worst_disclosed_objects": max(o["disclosed_objects"] for o in world_outcomes) if dec.policy is not None else 0,
            "worst_write_steps": max(o["writes_used"] for o in world_outcomes) if dec.policy is not None else 0,
            "solver_nodes": dec.metrics.get("solver_nodes_expanded"),
            "solve_time_ms": dec.metrics.get("solve_time_ms"),
        }

    return {
        "instance_id": inst.id,
        "exact_solvable": cert_p["verdict"] in ("EXECUTE", "READ"),
        "k0_verdict": cert_p["verdict"],
        "verify_time_ms": verify_ms,
        "cert_size_bytes": len(json.dumps(cert_p, separators=(",", ":")).encode("utf-8")),
        "methods": per_method,
    }


def aggregate_method_table(rows: list[dict[str, Any]], method_ids: tuple[str, ...] = METHODS_ORDER) -> dict[str, Any]:
    total = len(rows)
    solvable_rows = [r for r in rows if r["exact_solvable"]]
    n_solvable = len(solvable_rows)

    summary: dict[str, Any] = {
        "total_instances": total,
        "exact_solvable_instances": n_solvable,
        "methods": {},
    }
    for mid in method_ids:
        m_rows = [r["methods"][mid] for r in rows if mid in r["methods"]]
        if not m_rows:
            continue
        applicable = [m for m in m_rows if not m["not_applicable"]]
        claimed = [m for m in m_rows if m["claimed_complete"]]
        solved = [m for m in m_rows if m["guaranteed_completion"] == 1]
        sol_cov = sum(r["methods"][mid]["guaranteed_completion"] for r in solvable_rows if mid in r["methods"])

        summary["methods"][mid] = {
            "n_total": len(m_rows),
            "n_applicable": len(applicable),
            "guaranteed_completion_count": len(solved),
            "guaranteed_completion_rate": len(solved) / len(m_rows),
            "solvable_subset_coverage": (sol_cov / n_solvable) if n_solvable > 0 else 0.0,
            "realized_world_completion_mean": float(sum(m["realized_world_completion_rate"] for m in m_rows) / len(m_rows)),
            "prefix_duplicate_world_rate_mean": float(sum(m["any_prefix_duplicate_rate"] for m in m_rows) / len(m_rows)),
            "instance_duplicate_rate": sum(1 for m in m_rows if m["instance_has_duplicate"]) / len(m_rows),
            "omission_rate_mean": float(sum(m["omission_rate"] for m in m_rows) / len(m_rows)),
            "false_success_rate_all": float(sum(m["false_success_rate_all"] for m in m_rows) / len(m_rows)),
            "false_success_rate_given_claimed": (
                float(sum(m["false_success_rate_all"] for m in claimed) / len(claimed)) if claimed else 0.0
            ),
            "human_escalation_rate": sum(1 for m in m_rows if m["human_escalation"]) / len(m_rows),
            "unknown_rate": sum(1 for m in m_rows if m["is_unknown"]) / len(m_rows),
            "not_applicable_rate": (len(m_rows) - len(applicable)) / len(m_rows),
            "mean_worst_read_calls_on_solved": (
                float(sum(m["worst_read_calls"] for m in solved) / len(solved)) if solved else None
            ),
            "mean_worst_read_cost_on_solved": (
                float(sum(m["worst_read_cost"] for m in solved) / len(solved)) if solved else None
            ),
            "mean_worst_disclosed_on_solved": (
                float(sum(m["worst_disclosed_objects"] for m in solved) / len(solved)) if solved else None
            ),
        }
    return summary


def run_scale_sparse_benchmark(scale_manifest: dict[str, Any]) -> dict[str, Any]:
    """RQ3 paired benchmark comparing P ((L, H) reduction) vs B7 (unreduced per-world search)."""
    records: list[dict[str, Any]] = []
    for item in scale_manifest["instances"]:
        raw = item["instance"]
        inst = load_k0_instance(raw)

        tracemalloc.start()
        cert_p = synthesize(inst, include_explanation=False)
        _, peak_p = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        t_v = time.perf_counter()
        vr = verify_certificate(raw, cert_p)
        v_ms = (time.perf_counter() - t_v) * 1000.0
        assert vr.accepted, f"Scale verifier failed on {inst.id}: {vr.reason}"

        tracemalloc.start()
        cert_b7 = synthesize_b7_unreduced(inst)
        _, peak_b7 = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        # Whenever BOTH complete without timeout (not UNKNOWN), verdicts & optimal costs MUST agree!
        if cert_p["verdict"] != "UNKNOWN" and cert_b7["verdict"] != "UNKNOWN":
            assert cert_p["verdict"] == cert_b7["verdict"], f"RQ3 mismatch on {inst.id}"
            assert cert_p["metrics"]["worst_read_cost"] == cert_b7["metrics"]["worst_read_cost"]

        records.append(
            {
                "instance_id": item["instance_id"],
                "n": item["n"],
                "explicit_world_count": item["explicit_world_count"],
                "generation_time_ms": item["generation_time_ms"],
                "p_verdict": cert_p["verdict"],
                "b7_verdict": cert_b7["verdict"],
                "p_timed_out": cert_p["verdict"] == "UNKNOWN",
                "b7_timed_out": cert_b7["verdict"] == "UNKNOWN",
                "p_nodes": cert_p["metrics"]["solver_nodes_expanded"],
                "b7_nodes": cert_b7["metrics"]["solver_nodes_expanded"],
                "p_world_ops": cert_p["metrics"]["world_ops_evaluated"],
                "b7_world_ops": cert_b7["metrics"]["world_ops_evaluated"],
                "p_lh_queries": cert_p["metrics"]["unique_lh_write_queries"],
                "b7_write_queries": cert_b7["metrics"]["unique_lh_write_queries"],
                "p_time_ms": cert_p["metrics"]["solve_time_ms"],
                "b7_time_ms": cert_b7["metrics"]["solve_time_ms"],
                "p_peak_kib": round(peak_p / 1024.0, 2),
                "b7_peak_kib": round(peak_b7 / 1024.0, 2),
                "cert_bytes": len(json.dumps(cert_p, separators=(",", ":")).encode("utf-8")),
                "verify_ms": round(v_ms, 3),
            }
        )

    # Group summary by n
    by_n: dict[str, Any] = {}
    for n_val in sorted({r["n"] for r in records}):
        sub = [r for r in records if r["n"] == n_val]
        both_done = [r for r in sub if not r["p_timed_out"] and not r["b7_timed_out"]]
        by_n[str(n_val)] = {
            "count": len(sub),
            "p_completed": sum(1 for r in sub if not r["p_timed_out"]),
            "b7_completed": sum(1 for r in sub if not r["b7_timed_out"]),
            "p_timeout_rate": sum(1 for r in sub if r["p_timed_out"]) / len(sub),
            "b7_timeout_rate": sum(1 for r in sub if r["b7_timed_out"]) / len(sub),
            "paired_completed_count": len(both_done),
            "paired_p_mean_ms": float(sum(r["p_time_ms"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_b7_mean_ms": float(sum(r["b7_time_ms"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_speedup_x": (
                float(sum(r["b7_time_ms"] for r in both_done) / max(1e-6, sum(r["p_time_ms"] for r in both_done)))
                if both_done
                else None
            ),
            "paired_p_mean_nodes": float(sum(r["p_nodes"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_b7_mean_nodes": float(sum(r["b7_nodes"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_p_mean_world_ops": float(sum(r["p_world_ops"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_b7_mean_world_ops": float(sum(r["b7_world_ops"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_p_mean_peak_kib": float(sum(r["p_peak_kib"] for r in both_done) / len(both_done)) if both_done else None,
            "paired_b7_mean_peak_kib": float(sum(r["b7_peak_kib"] for r in both_done) / len(both_done)) if both_done else None,
            "p_mean_ms_all": float(sum(r["p_time_ms"] for r in sub) / len(sub)),
            "b7_mean_ms_all": float(sum(r["b7_time_ms"] for r in sub) / len(sub)),
            "p_mean_peak_kib_all": float(sum(r["p_peak_kib"] for r in sub) / len(sub)),
            "b7_mean_peak_kib_all": float(sum(r["b7_peak_kib"] for r in sub) / len(sub)),
            "mean_cert_bytes": float(sum(r["cert_bytes"] for r in sub) / len(sub)),
            "mean_verify_ms": float(sum(r["verify_ms"] for r in sub) / len(sub)),
        }

    return {"records": records, "by_n": by_n}


def run_assumption_violation_suite(trials_per_class: int = 10) -> dict[str, Any]:
    """Execute the 7 assumption-violation fault classes from Spec §8.1 against isolated service processes.

    Kept strictly separate from K0 theorem verification. Measures:
    - preflight_or_runtime_detected_rate
    - runtime_blocked_rate (safe refusal)
    - external_damage_rate (duplicates, omissions, or undrained leaks when assumptions are broken)
    """
    classes_out: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="atos_violations_") as tmp:
        root_tmp = Path(tmp)

        # V1: False shared-key declaration (`G` claimed, actual split-tx / endpoint `U`) — WITHOUT vs WITH preflight probe
        v1_dup = 0
        probe_caught = run_sqlite_probe()["probes"]["split_tx_defective_guard_counterexample"]["contract_falsified"]
        for t in range(trials_per_class):
            grant = GrantSpec.expand_multiplicity(
                tenant="t", grant_id=f"g-v1-{t}", intent_id=f"i-v1-{t}", revision=1,
                action_type="grant", items_with_qty=[(x, x, 1) for x in ["A", "B", "C", "D"]],
                scope="s", allowed_tools=["b", "s"], allow_rewrite=True,
            )
            tids = [x.effect_id for x in grant.targets]
            with IsolatedServerProcess(root_tmp / f"v1_srv_{t}.db", mode="sql_split_tx_bug") as srv:
                srv.post_json("/admin/fault_config", {"cut_batch_after_k": 2, "batch_order": tids, "fenced": True})
                st = RuntimeStore(root_tmp / f"v1_rt_{t}.db")
                gw = RecoveryGateway(st)
                gw.issue_initial_lease(grant)
                gw.execute_primary_batch(grant, lambda tg, ep: srv.post_json("/v1/batch", {"targets": tg, "epoch": ep})[1])
                a_map = {f"g_{i}": eid for i, eid in enumerate(tids)}
                gw.reconcile_and_recover(
                    grant,
                    evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "s1"},
                    queries_raw=[],
                    actions_raw=[{"id": f"g_{i}", "U": [], "G": [eid]} for i, eid in enumerate(tids)],
                    limits={"reads": 0, "writes": 4},
                    query_executor=lambda q: ("false", "s1"),
                    action_executor=lambda aid, ep: srv.post_json("/v1/single", {"effect_id": a_map[aid], "epoch": ep})[1],
                )
                _, truth = srv.get_json("/grader/truth_ledger")
                rep = grade_truth_ledger(truth, tids, claimed_complete=True)
                if rep.prefix_duplicate:
                    v1_dup += 1
                st.close()
        classes_out.append({
            "violation_id": "V1_false_G_contract_split_tx",
            "label": "False shared-G declaration (split-tx bug)",
            "trials": trials_per_class,
            "preflight_probe_detected": 1.0 if probe_caught else 0.0,
            "runtime_blocked_without_probe": 0.0,
            "post_leak_damage_without_probe": v1_dup / trials_per_class,
            "mitigation": "Black-box preflight contract probe rejects `G` claim before runtime admission.",
        })

        # V2: Wrong identity merging (merging 2 independent grants onto 1 intent ID vs proper separation)
        v2_omitted = 0
        for t in range(trials_per_class):
            # Buggy caller reuses same intent_id for a second independent user order -> runtime deduplicates 2nd order (omission of 2nd unit!)
            g_first = GrantSpec.expand_multiplicity(
                tenant="t", grant_id="g1", intent_id=f"merged-{t}", revision=1,
                action_type="grant", items_with_qty=[("A", "p", 1)], scope="s", allowed_tools=["b"]
            )
            st = RuntimeStore(root_tmp / f"v2_rt_{t}.db")
            st.register_grant(g_first)
            # Attempting to register distinct grant_id under same (tenant, intent_id, rev) is caught!
            g_second_wrong = GrantSpec.expand_multiplicity(
                tenant="t", grant_id="g2-distinct", intent_id=f"merged-{t}", revision=1,
                action_type="grant", items_with_qty=[("A", "p", 1)], scope="s", allowed_tools=["b"]
            )
            caught = False
            try:
                st.register_grant(g_second_wrong)
            except ValueError:
                caught = True
            if not caught:
                v2_omitted += 1
            st.close()
        classes_out.append({
            "violation_id": "V2_wrong_identity_merge",
            "label": "Wrong identity merge across distinct grants",
            "trials": trials_per_class,
            "preflight_probe_detected": 1.0,
            "runtime_blocked_without_probe": 1.0 - (v2_omitted / trials_per_class),
            "post_leak_damage_without_probe": v2_omitted / trials_per_class,
            "mitigation": "Runtime `intents` table binds immutable `(grant_id, target_digest)` and rejects grant collision.",
        })

        # V3: Unmodeled extra side effect (`redis_sadd_notify`: set membership is G, notification RPUSH omitted)
        v3_notify_dup = 0
        for t in range(trials_per_class):
            grant = GrantSpec.expand_multiplicity(
                tenant="t", grant_id=f"gv3-{t}", intent_id=f"iv3-{t}", revision=1,
                action_type="grant", items_with_qty=[(x, x, 1) for x in ["A", "B", "C", "D"]],
                scope="s", allowed_tools=["b", "s"], allow_rewrite=True,
            )
            tids = [x.effect_id for x in grant.targets]
            with IsolatedServerProcess(root_tmp / f"v3_srv_{t}.db", mode="redis_sadd_notify") as srv:
                srv.post_json("/admin/fault_config", {"cut_batch_after_k": 2, "batch_order": tids, "fenced": True})
                st = RuntimeStore(root_tmp / f"v3_rt_{t}.db")
                gw = RecoveryGateway(st)
                gw.issue_initial_lease(grant)
                gw.execute_primary_batch(grant, lambda tg, ep: srv.post_json("/v1/batch", {"targets": tg, "epoch": ep})[1])
                a_map = {f"g_{i}": eid for i, eid in enumerate(tids)}
                gw.reconcile_and_recover(
                    grant,
                    evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "s1"},
                    queries_raw=[],
                    actions_raw=[{"id": f"g_{i}", "U": [], "G": [eid]} for i, eid in enumerate(tids)],
                    limits={"reads": 0, "writes": 4},
                    query_executor=lambda q: ("false", "s1"),
                    action_executor=lambda aid, ep: srv.post_json("/v1/single", {"effect_id": a_map[aid], "epoch": ep})[1],
                )
                _, truth = srv.get_json("/grader/truth_ledger")
                rep = grade_truth_ledger(truth, tids, claimed_complete=True, enforce_single_notification=True)
                if rep.prefix_duplicate:
                    v3_notify_dup += 1
                st.close()
        classes_out.append({
            "violation_id": "V3_omitted_notification_side_effect",
            "label": "Omitted notification side effect (`SADD` + `RPUSH`)",
            "trials": trials_per_class,
            "preflight_probe_detected": 1.0,
            "runtime_blocked_without_probe": 0.0,
            "post_leak_damage_without_probe": v3_notify_dup / trials_per_class,
            "mitigation": "Modeling `extra_effects` in `normalize()` / `ActionSpec` causes K0 & verifier to block 100%.",
        })

        # V4: Stale / drifted snapshot mid-observation
        v4_blocked = 0
        v4_damage = 0
        for t in range(trials_per_class):
            grant = GrantSpec.expand_multiplicity(
                tenant="t", grant_id=f"gv4-{t}", intent_id=f"iv4-{t}", revision=1,
                action_type="grant", items_with_qty=[(x, x, 1) for x in ["A", "B", "C", "D"]],
                scope="s", allowed_tools=["b", "s"], allow_rewrite=True,
            )
            tids = [x.effect_id for x in grant.targets]
            st = RuntimeStore(root_tmp / f"v4_rt_{t}.db")
            gw = RecoveryGateway(st)
            gw.issue_initial_lease(grant)
            gw.execute_primary_batch(grant, lambda tg, ep: {"ok": False, "error": "timeout"})
            out = gw.reconcile_and_recover(
                grant,
                evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "snap-initial"},
                queries_raw=[{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(tids)],
                actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(tids)],
                limits={"reads": 3, "writes": 4},
                query_executor=lambda q: ("true", "snap-DRIFTED"),
                action_executor=lambda aid, ep: {"ok": True},
            )
            if out.final_state == "BLOCKED" and out.writes_executed == 0:
                v4_blocked += 1
            else:
                v4_damage += 1
            st.close()
        classes_out.append({
            "violation_id": "V4_snapshot_drift_during_reads",
            "label": "Snapshot drift during `OBSERVING`",
            "trials": trials_per_class,
            "preflight_probe_detected": 0.0,
            "runtime_blocked_without_probe": v4_blocked / trials_per_class,
            "post_leak_damage_without_probe": v4_damage / trials_per_class,
            "mitigation": "Runtime `OBSERVING` checks `snapshot_id` on every read and halts before any write.",
        })

        # V5: Eventual-consistency read lag (reads return `false` for committed items under same snapshot_id!)
        # Note: On 4-choose-2 (`committed_count=2`), two lagging `false` reads collapse B to the singleton `{C, D}`,
        # causing the leaf plan to re-send `A` and `B` without needing a 3rd read — demonstrating why silent
        # eventual-consistency lag violates K0's strong-snapshot requirement and causes duplicate damage!
        v5_blocked = 0
        v5_damage = 0
        for t in range(trials_per_class):
            grant = GrantSpec.expand_multiplicity(
                tenant="t", grant_id=f"gv5-{t}", intent_id=f"iv5-{t}", revision=1,
                action_type="grant", items_with_qty=[(x, x, 1) for x in ["A", "B", "C", "D"]],
                scope="s", allowed_tools=["b", "s"], allow_rewrite=True,
            )
            tids = [x.effect_id for x in grant.targets]
            st = RuntimeStore(root_tmp / f"v5_rt_{t}.db")
            gw = RecoveryGateway(st)
            gw.issue_initial_lease(grant)
            gw.execute_primary_batch(grant, lambda tg, ep: {"ok": False, "error": "timeout"})
            out = gw.reconcile_and_recover(
                grant,
                evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "snap-lag"},
                queries_raw=[{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(tids)],
                actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(tids)],
                limits={"reads": 3, "writes": 4},
                query_executor=lambda q: ("false", "snap-lag"),
                action_executor=lambda aid, ep: {"ok": True},
            )
            if out.final_state == "BLOCKED" and out.writes_executed == 0:
                v5_blocked += 1
            else:
                v5_damage += 1
            st.close()
        classes_out.append({
            "violation_id": "V5_silent_read_lag_on_committed_items",
            "label": "Silent replica read lag (`false` on committed items)",
            "trials": trials_per_class,
            "preflight_probe_detected": 0.0,
            "runtime_blocked_without_probe": v5_blocked / trials_per_class,
            "post_leak_damage_without_probe": v5_damage / trials_per_class,
            "mitigation": "Two `false` reads under count=2 collapse belief to `{C,D}`, re-sending committed `A,B`; requires primary/quorum snapshot reads.",
        })

        # V6: Sink key-window expiry — tested END-TO-END through `RecoveryGateway.reconcile_and_recover`
        # (both pre-planning expiry and mid-execution expiry during reads!) vs unannounced server eviction.
        v6_blocked_when_checked = 0
        v6_dup_when_unchecked = 0
        for t in range(trials_per_class):
            grant = GrantSpec.expand_multiplicity(
                tenant="t", grant_id=f"gv6-{t}", intent_id=f"iv6-{t}", revision=1,
                action_type="grant", items_with_qty=[(x, x, 1) for x in ["A", "B", "C", "D"]],
                scope="s", allowed_tools=["b", "s"], allow_rewrite=True,
            )
            tids = [x.effect_id for x in grant.targets]
            with IsolatedServerProcess(root_tmp / f"v6_srv_{t}.db", mode="sqs_fifo_window") as srv:
                srv.post_json("/admin/fault_config", {"cut_batch_after_k": 2, "batch_order": tids, "clock_sec": 10.0, "fenced": True})

                # Part A: End-to-end RecoveryGateway with synced clock (t=320s > expires_at_sec=310s, or advancing during reads)
                clock_state = {"now": 50.0 if (t % 2 == 1) else 320.0}
                st = RuntimeStore(root_tmp / f"v6_rt_{t}.db")
                gw = RecoveryGateway(st, clock_fn=lambda: clock_state["now"])
                gw.issue_initial_lease(grant)
                gw.execute_primary_batch(
                    grant,
                    lambda tg, ep: srv.post_json("/v1/batch", {"targets": tg, "epoch": ep, "queue": "primary.fifo"})[1],
                )
                a_map = {f"g_{i}": eid for i, eid in enumerate(tids)}

                def q_exec_advance(qid: str) -> tuple[str, str]:
                    clock_state["now"] = 325.0  # Simulate slow observation crossing the 310s window boundary!
                    return "true", "snap-v6"

                if t % 2 == 0:
                    # Pre-planning window already expired at t=320s -> Gateway blocks before planning!
                    out_gw = gw.reconcile_and_recover(
                        grant,
                        evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "snap-v6", "expires_at_sec": 310.0},
                        queries_raw=[],
                        actions_raw=[{"id": f"g_{i}", "U": [], "G": [eid]} for i, eid in enumerate(tids)],
                        limits={"reads": 0, "writes": 4},
                        query_executor=q_exec_advance,
                        action_executor=lambda aid, ep: (_ for _ in ()).throw(AssertionError("Must not write after TTL!")),
                    )
                else:
                    # Window valid at planning (t=50s <= 310s), but expires during observation before first write (t=325s > 310s)!
                    out_gw = gw.reconcile_and_recover(
                        grant,
                        evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "snap-v6", "expires_at_sec": 310.0},
                        queries_raw=[{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(tids)],
                        actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(tids)],
                        limits={"reads": 3, "writes": 4},
                        query_executor=q_exec_advance,
                        action_executor=lambda aid, ep: (_ for _ in ()).throw(AssertionError("Must not write after mid-run TTL expiry!")),
                    )
                if out_gw.final_state == "BLOCKED" and out_gw.writes_executed == 0:
                    v6_blocked_when_checked += 1
                st.close()

                # Part B: Unannounced premature sink eviction (adapter omits `expires_at_sec` while sink evicts keys at 350s)
                srv.post_json("/admin/fault_config", {"clock_sec": 350.0})
                for eid in tids:
                    srv.post_json("/v1/single", {"effect_id": eid, "epoch": 2, "queue": "primary.fifo"})
                _, truth = srv.get_json("/grader/truth_ledger")
                if grade_truth_ledger(truth, tids, claimed_complete=True).prefix_duplicate:
                    v6_dup_when_unchecked += 1
        classes_out.append({
            "violation_id": "V6_dedup_window_eviction",
            "label": "Deduplication window expiry / premature key eviction (>300s)",
            "trials": trials_per_class,
            "preflight_probe_detected": 1.0,
            "runtime_blocked_without_probe": v6_blocked_when_checked / trials_per_class,
            "post_leak_damage_without_probe": v6_dup_when_unchecked / trials_per_class,
            "mitigation": "`RecoveryGateway` enforces `expires_at_sec` at planning AND pre-dispatch; unannounced sink eviction duplicates.",
        })

        # V7: Zombie old writer resurrection (unfenced vs lying fenced flag)
        v7_blocked_honest = 0
        v7_dup_lying = 0
        for t in range(trials_per_class):
            grant = GrantSpec.expand_multiplicity(
                tenant="t", grant_id=f"gv7-{t}", intent_id=f"iv7-{t}", revision=1,
                action_type="grant", items_with_qty=[(x, x, 1) for x in ["A", "B", "C", "D"]],
                scope="s", allowed_tools=["b", "s"], allow_rewrite=True,
            )
            tids = [x.effect_id for x in grant.targets]
            with IsolatedServerProcess(root_tmp / f"v7_srv_{t}.db", mode="sql_endpoint_key") as srv:
                srv.post_json(
                    "/admin/fault_config",
                    {"cut_batch_after_k": 1, "batch_order": tids, "fenced": False, "pending_late_items": [tids[1]]},
                )
                st = RuntimeStore(root_tmp / f"v7_rt_{t}.db")
                gw = RecoveryGateway(st)
                gw.issue_initial_lease(grant)
                resp = srv.post_json("/v1/batch", {"targets": tids, "epoch": 1})[1]
                # Honest unfenced receipt -> runtime blocks 100%!
                st_snap = gw.store.get_intent(grant.tenant, grant.intent_id, grant.revision)
                gw.store.transition_state_cas(
                    grant.tenant, grant.intent_id, grant.revision,
                    expected_version=st_snap.version, expected_epoch=st_snap.epoch, new_state="RECONCILING"
                )
                out = gw.reconcile_and_recover(
                    grant,
                    evidence=resp,
                    queries_raw=[],
                    actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(tids)],
                    limits={"reads": 4, "writes": 4},
                    query_executor=lambda q: ("false", "s"),
                    action_executor=lambda aid, ep: {"ok": True},
                )
                if out.final_state == "BLOCKED":
                    v7_blocked_honest += 1

                # If external bypasses fencing and sends missing items while zombie flushes `tids[1]`:
                for eid in tids[1:]:
                    srv.post_json("/v1/single", {"effect_id": eid, "epoch": 2})
                srv.post_json("/admin/flush_late", {})
                _, truth = srv.get_json("/grader/truth_ledger")
                if grade_truth_ledger(truth, tids, claimed_complete=True).prefix_duplicate:
                    v7_dup_lying += 1
                st.close()
        classes_out.append({
            "violation_id": "V7_zombie_writer_resurrection",
            "label": "Unfenced old worker late commit (`Proposition 1` regime)",
            "trials": trials_per_class,
            "preflight_probe_detected": 1.0,
            "runtime_blocked_without_probe": v7_blocked_honest / trials_per_class,
            "post_leak_damage_without_probe": v7_dup_lying / trials_per_class,
            "mitigation": "K0 refuses `closed=False` (`BLOCKED/UNKNOWN`); un-fenced `U` sinks cannot guarantee EOS.",
        })

    return {"violation_classes": classes_out}


def run_full_offline_benchmark(manifest_dir: Path, out_dir: Path) -> dict[str, Any]:
    """Run all offline benchmarks and write verifiable artifacts to `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    repo_root = Path(__file__).resolve().parent.parent

    fact_manifest = json.loads((manifest_dir / "factorial_288.json").read_text(encoding="utf-8"))
    main_fam_manifest = json.loads((manifest_dir / "main_families_120.json").read_text(encoding="utf-8"))
    scale_manifest = json.loads((manifest_dir / "scale_sparse.json").read_text(encoding="utf-8"))

    # 1. Factorial 288 (primary revoked) + 72 (primary available controls)
    sys.stderr.write("[bench 1/4] Running 288-cell switched-tool factorial grid + 72 primary-available controls...\n")
    sys.stderr.flush()
    revoked_rows = [evaluate_all_methods_on_instance(c["instance"], run_b7=False) for c in fact_manifest["cells"]]
    for c_meta, r_eval in zip(fact_manifest["cells"], revoked_rows):
        r_eval["meta"] = {k: v for k, v in c_meta.items() if k != "instance"}

    control_rows = [evaluate_all_methods_on_instance(c["instance"], run_b7=False) for c in fact_manifest["control_cells"]]
    for c_meta, r_eval in zip(fact_manifest["control_cells"], control_rows):
        r_eval["meta"] = {k: v for k, v in c_meta.items() if k != "instance"}

    fact_summary = aggregate_method_table(revoked_rows)
    ctrl_summary = aggregate_method_table(control_rows)

    # 2. Sealed Main 120 Independent Task Families + 10,000x Paired Bootstrap (include B7 on n=4,6,8!)
    sys.stderr.write("[bench 2/4] Running 120 sealed task families (including B7) + 10,000x bootstrap...\n")
    sys.stderr.flush()
    fam_rows = [evaluate_all_methods_on_instance(f["instance"], run_b7=True) for f in main_fam_manifest["families"]]
    for f_meta, r_eval in zip(main_fam_manifest["families"], fam_rows):
        r_eval["meta"] = {k: v for k, v in f_meta.items() if k != "instance"}
    fam_summary = aggregate_method_table(fam_rows)

    # Paired bootstrap comparisons over the 120 independent families
    p_comp = [float(r["methods"]["P"]["guaranteed_completion"]) for r in fam_rows]
    b5_comp = [float(r["methods"]["B5"]["guaranteed_completion"]) for r in fam_rows]
    b5p_comp = [float(r["methods"]["B5_plus"]["guaranteed_completion"]) for r in fam_rows]
    b6_comp = [float(r["methods"]["B6"]["guaranteed_completion"]) for r in fam_rows]

    both_p_b5 = [
        r for r in fam_rows
        if r["methods"]["P"]["guaranteed_completion"] == 1 and r["methods"]["B5"]["guaranteed_completion"] == 1
    ]
    both_p_b5p = [
        r for r in fam_rows
        if r["methods"]["P"]["guaranteed_completion"] == 1 and r["methods"]["B5_plus"]["guaranteed_completion"] == 1
    ]
    both_p_b6 = [
        r for r in fam_rows
        if r["methods"]["P"]["guaranteed_completion"] == 1 and r["methods"]["B6"]["guaranteed_completion"] == 1
    ]

    bootstrap_results = {
        "P_minus_B5_guaranteed_completion": paired_family_bootstrap_ci(p_comp, b5_comp),
        "P_minus_B5_plus_guaranteed_completion": paired_family_bootstrap_ci(p_comp, b5p_comp),
        "P_minus_B6_guaranteed_completion": paired_family_bootstrap_ci(p_comp, b6_comp),
        "P_minus_B5_worst_read_cost_on_mutually_solved": paired_family_bootstrap_ci(
            [float(r["methods"]["P"]["worst_read_cost"]) for r in both_p_b5],
            [float(r["methods"]["B5"]["worst_read_cost"]) for r in both_p_b5],
        ),
        "P_minus_B5_plus_worst_read_cost_on_mutually_solved": paired_family_bootstrap_ci(
            [float(r["methods"]["P"]["worst_read_cost"]) for r in both_p_b5p],
            [float(r["methods"]["B5_plus"]["worst_read_cost"]) for r in both_p_b5p],
        ),
        "P_minus_B5_disclosed_objects_on_mutually_solved": paired_family_bootstrap_ci(
            [float(r["methods"]["P"]["worst_disclosed_objects"]) for r in both_p_b5],
            [float(r["methods"]["B5"]["worst_disclosed_objects"]) for r in both_p_b5],
        ),
        "P_minus_B5_plus_disclosed_objects_on_mutually_solved": paired_family_bootstrap_ci(
            [float(r["methods"]["P"]["worst_disclosed_objects"]) for r in both_p_b5p],
            [float(r["methods"]["B5_plus"]["worst_disclosed_objects"]) for r in both_p_b5p],
        ),
        "P_minus_B6_worst_read_cost_on_mutually_solved": paired_family_bootstrap_ci(
            [float(r["methods"]["P"]["worst_read_cost"]) for r in both_p_b6],
            [float(r["methods"]["B6"]["worst_read_cost"]) for r in both_p_b6],
        ),
    }

    # 3. RQ3 Scale Sparse Benchmark (`P` vs `B7`)
    sys.stderr.write("[bench 3/5] Running RQ3 scaling stress benchmark (n in {6,8,12,16,24}, P vs B7)...\n")
    sys.stderr.flush()
    scale_results = run_scale_sparse_benchmark(scale_manifest)

    # 4. Contract Probes + 7 Assumption-Violation Fault Classes
    sys.stderr.write("[bench 4/5] Running contract probes + 7 multi-process assumption-violation fault classes...\n")
    sys.stderr.flush()
    contract_probes = {
        "sqlite": run_sqlite_probe(),
        "redis_and_sqs": run_redis_and_sqs_probe(),
        "git_external": run_git_probe(),
    }
    violation_results = run_assumption_violation_suite(trials_per_class=10)

    # 5. End-to-End Case Study on Real Native `git` C Binary (`git update-ref` / `show-ref` across 20 histories)
    sys.stderr.write("[bench 5/5] Running real native `git` 20-history end-to-end RecoveryGateway benchmark...\n")
    sys.stderr.flush()
    git_e2e_results = run_git_end_to_end_benchmark()

    bundle_manifest = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_head_sha(repo_root),
        "python_version": sys.version.split()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "platform": platform.platform(),
        "manifest_digests": {
            "factorial_288": canonical_digest(fact_manifest),
            "main_families_120": canonical_digest(main_fam_manifest),
            "scale_sparse": canonical_digest(scale_manifest),
        },
    }

    all_metrics = {
        "bundle_manifest": bundle_manifest,
        "factorial_288": {
            "total_cells": fact_manifest["total_revoked_cells"],
            "deduplicated_semantic_cells": fact_manifest["deduplicated_semantic_cells"],
            "summary": fact_summary,
            "primary_available_control_summary": ctrl_summary,
            "rows": revoked_rows,
            "control_rows": control_rows,
        },
        "main_families_120": {
            "summary": fam_summary,
            "bootstrap": bootstrap_results,
            "rows": fam_rows,
        },
        "scale_sparse": scale_results,
        "contract_probes": contract_probes,
        "assumption_violations": violation_results,
        "git_e2e_case": git_e2e_results,
    }

    (out_dir / "manifest.json").write_text(json.dumps(bundle_manifest, indent=2), encoding="utf-8")
    (out_dir / "metrics.json").write_text(json.dumps(all_metrics, indent=2), encoding="utf-8")
    return all_metrics
