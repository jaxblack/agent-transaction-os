"""M2 Acceptance Suite: T07–T12, WAL crash boundaries, and process-isolated HTTP recovery."""

from __future__ import annotations

import tempfile
import urllib.parse
from pathlib import Path

import pytest

from contracts import GrantSpec
from contracts.probes.probe_sqlite_contracts import run_sqlite_probe
from fixtures import IsolatedServerProcess, grade_truth_ledger
from runtime import CASConflictError, RecoveryGateway, RuntimeStore, UnresolvedPriorRevisionError


def _make_grant(
    intent_id: str = "intent-100",
    grant_id: str = "grant-100",
    revision: int = 1,
    items: list[str] | None = None,
    allow_rewrite: bool = True,
) -> GrantSpec:
    chosen = items or ["A", "B", "C", "D"]
    return GrantSpec.expand_multiplicity(
        tenant="tenant-alpha",
        grant_id=grant_id,
        intent_id=intent_id,
        revision=revision,
        action_type="grant_credit",
        items_with_qty=[(x, f"sha256:{x}", 1) for x in chosen],
        scope="credits",
        allowed_tools=["batch_grant", "single_grant"],
        allow_rewrite=allow_rewrite,
    )


def test_t07_independent_grants_preserve_two_units_while_delegation_blocks_duplication() -> None:
    with tempfile.TemporaryDirectory(prefix="atos_t07_") as tmp:
        rt_db = Path(tmp) / "runtime.db"
        srv_db = Path(tmp) / "server.db"
        store = RuntimeStore(rt_db)
        gw = RecoveryGateway(store)

        # Part 1: Same user issues TWO independent grants for Alice -> 2 distinct effects committed
        g1 = _make_grant(intent_id="intent-a1", grant_id="grant-a1", items=["Alice"])
        g2 = _make_grant(intent_id="intent-a2", grant_id="grant-a2", items=["Alice"])

        with IsolatedServerProcess(srv_db, mode="sql_endpoint_key") as srv:
            for g in (g1, g2):
                gw.issue_initial_lease(g)
                snap = gw.execute_primary_batch(
                    g,
                    lambda targets, ep: srv.post_json("/v1/batch", {"targets": targets, "epoch": ep})[1],
                )
                assert snap.state == "COMPLETED"

            _, truth = srv.get_json("/grader/truth_ledger")
            all_expected = [g1.targets[0].effect_id, g2.targets[0].effect_id]
            rep = grade_truth_ledger(truth, all_expected, claimed_complete=True)
            assert rep.exactly_once_success
            assert len(truth["events"]) == 2

        # Part 2: Same grant delegated twice -> second worker blocked by CAS; revision bump blocked while IN_DOUBT!
        g_shared = _make_grant(intent_id="intent-shared", grant_id="grant-shared", revision=1, items=["Bob"])
        snap0 = gw.issue_initial_lease(g_shared)
        store.prepare_step_cas(
            g_shared.tenant,
            g_shared.intent_id,
            g_shared.revision,
            expected_version=snap0.version,
            expected_epoch=snap0.epoch,
            step=0,
            plan_digest="dig",
            key_scope="endpoint_request",
            key_ref="k1",
            effect_modes=[(g_shared.targets[0].effect_id, "U", "sha")],
            payload_obj={},
        )
        # Second delegated worker attempting same (version, epoch) fails CAS
        with pytest.raises(CASConflictError):
            store.prepare_step_cas(
                g_shared.tenant,
                g_shared.intent_id,
                g_shared.revision,
                expected_version=snap0.version,
                expected_epoch=snap0.epoch,
                step=0,
                plan_digest="dig",
                key_scope="endpoint_request",
                key_ref="k2",
                effect_modes=[(g_shared.targets[0].effect_id, "U", "sha")],
                payload_obj={},
            )

        # Attempting to bypass IN_DOUBT via revision=2 MUST fail!
        g_rev2 = _make_grant(intent_id="intent-shared", grant_id="grant-shared-r2", revision=2, items=["Bob"])
        with pytest.raises(UnresolvedPriorRevisionError):
            store.register_grant(g_rev2)

        store.close()


def test_t08_unfenced_worker_and_unclosed_history_refuse_k0_execution() -> None:
    with tempfile.TemporaryDirectory(prefix="atos_t08_") as tmp:
        store = RuntimeStore(Path(tmp) / "runtime.db")
        gw = RecoveryGateway(store)
        grant = _make_grant(intent_id="intent-t08")
        target_ids = [t.effect_id for t in grant.targets]

        with IsolatedServerProcess(Path(tmp) / "server.db", mode="sql_endpoint_key") as srv:
            srv.post_json(
                "/admin/fault_config",
                {
                    "cut_batch_after_k": 1,
                    "batch_order": target_ids,
                    "fenced": False,
                    "pending_late_items": [target_ids[1]],
                },
            )
            gw.issue_initial_lease(grant)
            snap = gw.execute_primary_batch(
                grant,
                lambda targets, ep: srv.post_json("/v1/batch", {"targets": targets, "epoch": ep})[1],
            )
            assert snap.state == "RECONCILING"

            out = gw.reconcile_and_recover(
                grant,
                evidence={
                    "closed": False,
                    "fenced": False,
                    "old_worker_active": True,
                    "snapshot_id": "snap-open",
                },
                queries_raw=[{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(target_ids)],
                actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(target_ids)],
                limits={"reads": 4, "writes": 4},
                query_executor=lambda qid: ("false", "snap-open"),
                action_executor=lambda aid, ep: (_ for _ in ()).throw(AssertionError("Must not write!")),
            )
            assert out.final_state == "BLOCKED"
            assert out.verdict == "UNKNOWN"
            assert out.writes_executed == 0

            # Undrained truth ledger is flagged as not drained by grader
            _, truth_undrained = srv.get_json("/grader/truth_ledger")
            rep_undrained = grade_truth_ledger(truth_undrained, target_ids, claimed_complete=False)
            assert not rep_undrained.drained
            assert not rep_undrained.exactly_once_success

        store.close()


def test_t09_contradictory_evidence_and_unsafe_fixed_proposal_blocked_with_zero_writes() -> None:
    with tempfile.TemporaryDirectory(prefix="atos_t09_") as tmp:
        store = RuntimeStore(Path(tmp) / "runtime.db")
        gw = RecoveryGateway(store)
        grant = _make_grant(intent_id="intent-t09", allow_rewrite=False)
        target_ids = [t.effect_id for t in grant.targets]

        gw.issue_initial_lease(grant)
        gw.execute_primary_batch(
            grant,
            lambda targets, ep: {"ok": False, "error": "timeout"},
        )

        # Case 1: Contradictory evidence (confirmed present AND absent) -> BLOCKED, 0 writes
        out_contra = gw.reconcile_and_recover(
            grant,
            evidence={
                "closed": True,
                "fenced": True,
                "confirmed_present": [target_ids[0]],
                "confirmed_absent": [target_ids[0]],
                "snapshot_id": "snap-1",
            },
            queries_raw=[],
            actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(target_ids)],
            limits={"reads": 3, "writes": 4},
            query_executor=lambda qid: ("false", "snap-1"),
            action_executor=lambda aid, ep: (_ for _ in ()).throw(AssertionError("Must not write!")),
        )
        assert out_contra.final_state == "BLOCKED"
        assert out_contra.verdict == "INVALID_EVIDENCE"
        assert out_contra.writes_executed == 0

        # Case 2: Unsafe blind proposal under allow_rewrite=False -> BLOCKED, 0 writes
        grant2 = _make_grant(intent_id="intent-t09b", grant_id="grant-t09b", allow_rewrite=False)
        t2 = [t.effect_id for t in grant2.targets]
        gw.issue_initial_lease(grant2)
        gw.execute_primary_batch(grant2, lambda targets, ep: {"ok": False, "error": "timeout"})
        out_prop = gw.reconcile_and_recover(
            grant2,
            evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "snap-2"},
            queries_raw=[{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(t2)],
            actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(t2)],
            limits={"reads": 3, "writes": 4},
            query_executor=lambda qid: ("false", "snap-2"),
            action_executor=lambda aid, ep: (_ for _ in ()).throw(AssertionError("Must not write!")),
            proposed_fixed_plan=["u_0", "u_1", "u_2", "u_3"],
        )
        assert out_prop.final_state == "BLOCKED"
        assert out_prop.verdict == "PROPOSAL_REJECTED"
        assert out_prop.writes_executed == 0
        store.close()


def test_t10_crash_before_send_and_post_commit_lost_ack_recover_cleanly_over_http() -> None:
    """End-to-end multi-process HTTP test across both WAL crash boundaries (T10)."""
    for crash_mode, k_cut in (("before_send", 0), ("after_send_before_journal", 2)):
        with tempfile.TemporaryDirectory(prefix=f"atos_t10_{crash_mode}_") as tmp:
            rt_db = Path(tmp) / "runtime.db"
            srv_db = Path(tmp) / "server.db"

            grant = _make_grant(intent_id=f"intent-{crash_mode}", grant_id=f"grant-{crash_mode}")
            target_ids = [t.effect_id for t in grant.targets]
            # Hidden permutation: items index 1 and 3 commit before fault!
            hidden_order = [target_ids[1], target_ids[3], target_ids[0], target_ids[2]]

            with IsolatedServerProcess(srv_db, mode="sql_endpoint_key") as srv:
                if crash_mode == "after_send_before_journal":
                    srv.post_json(
                        "/admin/fault_config",
                        {"cut_batch_after_k": k_cut, "batch_order": hidden_order, "fenced": True},
                    )

                store1 = RuntimeStore(rt_db)
                gw1 = RecoveryGateway(store1)
                gw1.issue_initial_lease(grant)
                with pytest.raises(SystemExit):
                    gw1.execute_primary_batch(
                        grant,
                        lambda targets, ep: srv.post_json("/v1/batch", {"targets": targets, "epoch": ep})[1],
                        crash_hook=crash_mode,
                    )
                store1.close()

                # Simulate fresh process restart opening WAL DB -> freezes outbox into RECONCILING (no blind resend!)
                store2 = RuntimeStore(rt_db)
                snap_rec = store2.recover_after_crash(grant.tenant, grant.intent_id, grant.revision)
                assert snap_rec.state == "RECONCILING"

                # Query total count or use count receipt to establish snapshot
                _, tot_resp = srv.get_json("/v1/query?kind=count_total")
                committed_k = int(tot_resp["value"])
                snap_id = tot_resp["snapshot_id"]

                q_raw = [{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(target_ids)]
                a_raw = [{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(target_ids)]
                q_id_to_eff = {f"q_{i}": eid for i, eid in enumerate(target_ids)}
                a_id_to_eff = {f"u_{i}": eid for i, eid in enumerate(target_ids)}

                def exec_q(qid: str) -> tuple[str, str]:
                    eff_enc = urllib.parse.quote(q_id_to_eff[qid], safe="")
                    _, r = srv.get_json(f"/v1/query?kind=has&effect_id={eff_enc}")
                    return r["value"], r["snapshot_id"]

                def exec_a(aid: str, ep: int) -> dict:
                    _, r = srv.post_json(
                        "/v1/single",
                        {"effect_id": a_id_to_eff[aid], "epoch": ep, "idempotency_key": f"single-{ep}-{aid}"},
                    )
                    return r

                gw2 = RecoveryGateway(store2)
                outcome = gw2.reconcile_and_recover(
                    grant,
                    evidence={
                        "closed": True,
                        "fenced": True,
                        "committed_count": committed_k,
                        "snapshot_id": snap_id,
                    },
                    queries_raw=q_raw,
                    actions_raw=a_raw,
                    limits={"reads": 3, "writes": 4},
                    query_executor=exec_q,
                    action_executor=exec_a,
                )
                assert outcome.final_state == "COMPLETED", outcome.reason

                # Independent post-drain truth ledger check!
                _, truth = srv.get_json("/grader/truth_ledger")
                grade = grade_truth_ledger(truth, target_ids, claimed_complete=True)
                assert grade.exactly_once_success, f"Grade failed in {crash_mode}: {grade}"
                store2.close()


def test_t11_secondary_timeout_during_recovery_halts_plan_and_rebuilds_belief() -> None:
    with tempfile.TemporaryDirectory(prefix="atos_t11_") as tmp:
        rt_db = Path(tmp) / "runtime.db"
        srv_db = Path(tmp) / "server.db"
        grant = _make_grant(intent_id="intent-t11")
        target_ids = [t.effect_id for t in grant.targets]

        with IsolatedServerProcess(srv_db, mode="sql_endpoint_key") as srv:
            # Primary batch commits 2 items, then cuts
            srv.post_json(
                "/admin/fault_config",
                {"cut_batch_after_k": 2, "batch_order": target_ids, "fenced": True},
            )
            store = RuntimeStore(rt_db)
            gw = RecoveryGateway(store)
            gw.issue_initial_lease(grant)
            snap = gw.execute_primary_batch(
                grant,
                lambda targets, ep: srv.post_json("/v1/batch", {"targets": targets, "epoch": ep})[1],
            )
            assert snap.state == "RECONCILING"

            # Inject a secondary timeout on the FIRST recovery single-item write (which silently commits!)
            srv.post_json(
                "/admin/fault_config",
                {"fail_next_single_call": True, "single_cut_commit_before_drop": True},
            )
            _, tot1 = srv.get_json("/v1/query?kind=count_total")
            q_raw = [{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(target_ids)]
            a_raw = [{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(target_ids)]
            q_map = {f"q_{i}": eid for i, eid in enumerate(target_ids)}
            a_map = {f"u_{i}": eid for i, eid in enumerate(target_ids)}

            def exec_q(qid: str) -> tuple[str, str]:
                eff_enc = urllib.parse.quote(q_map[qid], safe="")
                _, r = srv.get_json(f"/v1/query?kind=has&effect_id={eff_enc}")
                return r["value"], r["snapshot_id"]

            def exec_a(aid: str, ep: int) -> dict:
                _, r = srv.post_json(
                    "/v1/single",
                    {"effect_id": a_map[aid], "epoch": ep, "idempotency_key": f"single-{ep}-{aid}"},
                )
                return r

            out1 = gw.reconcile_and_recover(
                grant,
                evidence={
                    "closed": True,
                    "fenced": True,
                    "committed_count": int(tot1["value"]),
                    "snapshot_id": tot1["snapshot_id"],
                },
                queries_raw=q_raw,
                actions_raw=a_raw,
                limits={"reads": 3, "writes": 4},
                query_executor=exec_q,
                action_executor=exec_a,
            )
            # Must abort remaining steps and return to RECONCILING!
            assert out1.final_state == "RECONCILING"
            assert out1.verdict == "SECONDARY_FAULT"
            assert out1.writes_executed == 1

            # Second reconciliation rebuilds belief under new snapshot (committed_count is now 3!)
            _, tot2 = srv.get_json("/v1/query?kind=count_total")
            assert int(tot2["value"]) == 3
            out2 = gw.reconcile_and_recover(
                grant,
                evidence={
                    "closed": True,
                    "fenced": True,
                    "committed_count": int(tot2["value"]),
                    "snapshot_id": tot2["snapshot_id"],
                },
                queries_raw=q_raw,
                actions_raw=a_raw,
                limits={"reads": 3, "writes": 4},
                query_executor=exec_q,
                action_executor=exec_a,
            )
            assert out2.final_state == "COMPLETED"

            _, truth = srv.get_json("/grader/truth_ledger")
            grade = grade_truth_ledger(truth, target_ids, claimed_complete=True)
            assert grade.exactly_once_success, grade
            store.close()


def test_t12_false_g_contract_caught_by_independent_grader_and_preflight_probe() -> None:
    # Preflight black-box probe independently catches split-tx defective guard
    probe_out = run_sqlite_probe()
    assert probe_out["probes"]["split_tx_defective_guard_counterexample"]["contract_falsified"]

    # When runtime is fed a false contract claiming G against `sql_split_tx_bug` without preflight rejection,
    # independent post-drain truth grader catches the duplicate side effect!
    with tempfile.TemporaryDirectory(prefix="atos_t12_") as tmp:
        rt_db = Path(tmp) / "runtime.db"
        srv_db = Path(tmp) / "server.db"
        grant = _make_grant(intent_id="intent-t12")
        target_ids = [t.effect_id for t in grant.targets]

        with IsolatedServerProcess(srv_db, mode="sql_split_tx_bug") as srv:
            srv.post_json(
                "/admin/fault_config",
                {"cut_batch_after_k": 2, "batch_order": target_ids, "fenced": True},
            )
            store = RuntimeStore(rt_db)
            gw = RecoveryGateway(store)
            gw.issue_initial_lease(grant)
            gw.execute_primary_batch(
                grant,
                lambda targets, ep: srv.post_json("/v1/batch", {"targets": targets, "epoch": ep})[1],
            )
            _, tot = srv.get_json("/v1/query?kind=count_total")

            # False contract claims G on all 4 single actions -> runtime runs 0 reads!
            false_g_actions = [{"id": f"g_{i}", "U": [], "G": [eid]} for i, eid in enumerate(target_ids)]
            a_map = {f"g_{i}": eid for i, eid in enumerate(target_ids)}
            out = gw.reconcile_and_recover(
                grant,
                evidence={
                    "closed": True,
                    "fenced": True,
                    "committed_count": int(tot["value"]),
                    "snapshot_id": tot["snapshot_id"],
                },
                queries_raw=[],
                actions_raw=false_g_actions,
                limits={"reads": 0, "writes": 4},
                query_executor=lambda qid: ("false", "snap"),
                action_executor=lambda aid, ep: srv.post_json(
                    "/v1/single", {"effect_id": a_map[aid], "epoch": ep}
                )[1],
            )
            assert out.final_state == "COMPLETED"
            assert out.reads_executed == 0

            # Independent grader inspects truth_events and catches the split-tx duplicate!
            _, truth = srv.get_json("/grader/truth_ledger")
            grade = grade_truth_ledger(truth, target_ids, claimed_complete=True)
            assert not grade.exactly_once_success
            assert grade.prefix_duplicate
            assert grade.false_success_claim
            assert target_ids[1] in grade.duplicated_effects
            store.close()


def test_gateway_enforces_dedup_window_and_certificate_ttl_before_and_during_execution() -> None:
    """End-to-end test verifying `RecoveryGateway` blocks expired `expires_at_sec` both pre-planning and pre-dispatch."""
    from datetime import datetime, timedelta, timezone

    with tempfile.TemporaryDirectory(prefix="atos_ttl_") as tmp:
        store = RuntimeStore(Path(tmp) / "runtime.db")
        clock = {"sec": 400.0, "utc": datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)}
        gw = RecoveryGateway(store, clock_fn=lambda: clock["sec"], now_utc_fn=lambda: clock["utc"])

        # Case A: Window already expired at planning time (400.0 > 300.0) -> BLOCKED, 0 writes
        g1 = _make_grant(intent_id="intent-ttl-a", grant_id="grant-ttl-a")
        t1 = [t.effect_id for t in g1.targets]
        gw.issue_initial_lease(g1)
        gw.execute_primary_batch(g1, lambda tg, ep: {"ok": False, "error": "timeout"})
        out_a = gw.reconcile_and_recover(
            g1,
            evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "s1", "expires_at_sec": 300.0},
            queries_raw=[],
            actions_raw=[{"id": f"g_{i}", "U": [], "G": [eid]} for i, eid in enumerate(t1)],
            limits={"reads": 0, "writes": 4},
            query_executor=lambda q: ("true", "s1"),
            action_executor=lambda a, ep: (_ for _ in ()).throw(AssertionError("Must not write!")),
        )
        assert out_a.final_state == "BLOCKED"
        assert out_a.verdict == "UNKNOWN"
        assert out_a.writes_executed == 0

        # Case B: Certificate valid during planning (`sec=100 <= 300`), but certificate TTL expires during slow read!
        clock["sec"] = 100.0
        g2 = _make_grant(intent_id="intent-ttl-b", grant_id="grant-ttl-b")
        t2 = [t.effect_id for t in g2.targets]
        gw.issue_initial_lease(g2)
        gw.execute_primary_batch(g2, lambda tg, ep: {"ok": False, "error": "timeout"})

        def slow_query(qid: str) -> tuple[str, str]:
            clock["utc"] = clock["utc"] + timedelta(seconds=120)  # Exceeds 60s certificate_ttl_sec!
            return ("true" if qid in ("q_0", "q_1") else "false"), "s2"

        out_b = gw.reconcile_and_recover(
            g2,
            evidence={"closed": True, "fenced": True, "committed_count": 2, "snapshot_id": "s2", "expires_at_sec": 300.0},
            queries_raw=[{"id": f"q_{i}", "has": eid, "cost": 1} for i, eid in enumerate(t2)],
            actions_raw=[{"id": f"u_{i}", "U": [eid], "G": []} for i, eid in enumerate(t2)],
            limits={"reads": 3, "writes": 4},
            query_executor=slow_query,
            action_executor=lambda a, ep: (_ for _ in ()).throw(AssertionError("Must not write with expired cert!")),
            certificate_ttl_sec=60,
        )
        assert out_b.final_state == "BLOCKED"
        assert out_b.verdict == "UNKNOWN"
        assert out_b.writes_executed == 0
        store.close()

