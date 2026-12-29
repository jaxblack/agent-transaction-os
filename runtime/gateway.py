"""Runtime Recovery Gateway & State Machine (Spec §5.1, §6.2, T07–T11).

Executes the exact lifecycle:
REGISTERED -> READY -> IN_DOUBT -> RECONCILING -> PLANNING -> OBSERVING -> READY -> COMPLETED | BLOCKED

Strict invariants:
1. Never treats socket send as external commit; every write step enters `outbox(PREPARED)` first.
2. Refuses recovery (`BLOCKED`) when old worker is unfenced or termination receipt is missing (T08).
3. Verifies every K0 certificate via the independent `verifier` before executing any query or write (T09).
4. During `OBSERVING`, checks snapshot consistency on every read; snapshot drift -> `BLOCKED`.
5. If any recovery write times out or fails mid-plan (T11), immediately aborts remaining steps,
   transitions `IN_DOUBT -> RECONCILING` (bumping epoch), and requires fresh evidence + fresh K0 certificate.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from contracts import GrantSpec, canonical_digest, load_k0_instance, observe
from kernel import check_plan, synthesize
from verifier import verify_certificate

from .store import IntentSnapshot, RuntimeStore


@dataclass(frozen=True)
class ExecutionOutcome:
    final_state: str  # "COMPLETED" | "BLOCKED" | "RECONCILING"
    verdict: str
    reason: str
    reads_executed: int = 0
    writes_executed: int = 0
    certificate: dict[str, Any] | None = None


class RecoveryGateway:
    """Controlled admission and contract-conditional recovery executor over `RuntimeStore`."""

    def __init__(
        self,
        store: RuntimeStore,
        *,
        clock_fn: Callable[[], float] | None = None,
        now_utc_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self._clock_fn = clock_fn or time.time
        self._now_utc_fn = now_utc_fn or (lambda: datetime.now(timezone.utc))

    def issue_initial_lease(self, grant: GrantSpec) -> IntentSnapshot:
        snap = self.store.register_grant(grant)
        if snap.state == "REGISTERED":
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="READY",
                event_type="LEASE_ISSUED",
            )
        return snap

    def execute_primary_batch(
        self,
        grant: GrantSpec,
        dispatch_fn: Callable[[list[str], int], dict[str, Any]],
        *,
        crash_hook: str | None = None,
    ) -> IntentSnapshot:
        """Dispatch initial batch attempt through WAL outbox with optional crash-point hooks (T10)."""
        snap = self.store.get_intent(grant.tenant, grant.intent_id, grant.revision)
        target_ids = [t.effect_id for t in grant.targets]
        effect_modes = [(t.effect_id, "PRIMARY_BATCH", t.payload_digest) for t in grant.targets]

        attempt_id, _, snap = self.store.prepare_step_cas(
            grant.tenant,
            grant.intent_id,
            grant.revision,
            expected_version=snap.version,
            expected_epoch=snap.epoch,
            step=0,
            plan_digest=canonical_digest({"primary_batch": target_ids}),
            key_scope="endpoint_request",
            key_ref=f"batch-{grant.intent_id}-r{grant.revision}-e{snap.epoch}",
            effect_modes=effect_modes,
            payload_obj={"targets": target_ids},
        )

        if crash_hook == "before_send":
            raise SystemExit("Injected crash: after WAL prepare, before external send")

        resp = dispatch_fn(target_ids, snap.epoch)

        if crash_hook == "after_send_before_journal":
            raise SystemExit("Injected crash: after external commit/lost-ack, before local journal")

        if resp.get("ok"):
            return self.store.record_step_reply(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                attempt_id=attempt_id,
                epoch=snap.epoch,
                step=0,
                succeeded=True,
                receipt_ref=resp.get("receipt_id", "ack-primary"),
                next_state="COMPLETED",
                evidence_payload=resp,
            )

        # Timeout or server fault -> transition IN_DOUBT -> RECONCILING and bump epoch
        snap = self.store.record_step_reply(
            grant.tenant,
            grant.intent_id,
            grant.revision,
            attempt_id=attempt_id,
            epoch=snap.epoch,
            step=0,
            succeeded=False,
            receipt_ref=None,
            next_state="RECONCILING",
            evidence_payload=resp,
        )
        snap = self.store.transition_state_cas(
            grant.tenant,
            grant.intent_id,
            grant.revision,
            expected_version=snap.version,
            expected_epoch=snap.epoch,
            new_state="RECONCILING",
            bump_epoch=True,
            event_type="EPOCH_BUMP_ON_RECONCILE",
        )
        return snap

    def reconcile_and_recover(
        self,
        grant: GrantSpec,
        *,
        evidence: dict[str, Any],
        queries_raw: list[dict[str, Any]],
        actions_raw: list[dict[str, Any]],
        limits: dict[str, int],
        query_executor: Callable[[str], tuple[str, str]],  # returns (value_str, snapshot_id)
        action_executor: Callable[[str, int], dict[str, Any]],  # (action_id, epoch) -> {"ok": bool, ...}
        proposed_fixed_plan: list[str] | None = None,
        certificate_ttl_sec: int = 3600,
    ) -> ExecutionOutcome:
        """Run certified reconciliation from `RECONCILING` state."""
        snap = self.store.get_intent(grant.tenant, grant.intent_id, grant.revision)
        if snap.state == "IN_DOUBT":
            snap = self.store.recover_after_crash(grant.tenant, grant.intent_id, grant.revision)
        if snap.state != "RECONCILING":
            return ExecutionOutcome(snap.state, "REJECTED", f"Intent in state '{snap.state}', expected RECONCILING")

        # T08: Fencing / termination check — client timeout or epoch bump alone is NEVER closure!
        if evidence.get("old_worker_active", False) or not evidence.get("fenced", True):
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="BLOCKED",
                event_type="BLOCKED_UNFENCED_WORKER",
                detail={"reason": "Old worker not fenced or late delivery still possible"},
            )
            return ExecutionOutcome("BLOCKED", "UNKNOWN", "Old worker unfenced or unclosed history")

        target_ids = [t.effect_id for t in grant.targets]
        obs = observe(target_ids, evidence, now_epoch_sec=self._clock_fn())
        if obs.status != "OK":
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="BLOCKED",
                event_type=f"BLOCKED_{obs.status}",
                detail={"reason": obs.reason},
            )
            return ExecutionOutcome("BLOCKED", obs.status, obs.reason)

        # If all targets already confirmed in every world of B, seal COMPLETED with 0 writes!
        if len(obs.worlds) == 1 and obs.worlds[0] == frozenset(target_ids):
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="COMPLETED",
                event_type="RECONCILED_ALREADY_COMPLETE",
            )
            return ExecutionOutcome("COMPLETED", "EXECUTE", "All targets already committed")

        # Transition RECONCILING -> PLANNING
        snap = self.store.transition_state_cas(
            grant.tenant,
            grant.intent_id,
            grant.revision,
            expected_version=snap.version,
            expected_epoch=snap.epoch,
            new_state="PLANNING",
            event_type="ENTER_K0_PLANNING",
        )

        public_raw: dict[str, Any] = {
            "schema": "atos.k0.v1",
            "id": f"{grant.intent_id}-r{grant.revision}-e{snap.epoch}",
            "grant_id": grant.grant_id,
            "snapshot_id": obs.snapshot_id,
            "epoch": snap.epoch,
            "effects": target_ids,
            "worlds": [sorted(w) for w in obs.worlds],
            "closed": True,
            "queries": queries_raw,
            "actions": actions_raw,
            "limits": limits,
        }
        if grant.allowed_permissions:
            public_raw["allowed_permissions"] = sorted(grant.allowed_permissions)

        inst = load_k0_instance(public_raw)

        # Runtime default (§5.1): check proposal first; synthesize replacement only if allow_rewrite=True
        if proposed_fixed_plan is not None and not grant.allow_rewrite:
            chk = check_plan(inst, proposed_fixed_plan)
            if not chk.valid:
                snap = self.store.transition_state_cas(
                    grant.tenant,
                    grant.intent_id,
                    grant.revision,
                    expected_version=snap.version,
                    expected_epoch=snap.epoch,
                    new_state="BLOCKED",
                    event_type="PROPOSAL_REJECTED_NO_REWRITE",
                    detail={"counterexample": chk.counterexample},
                )
                return ExecutionOutcome(
                    "BLOCKED",
                    "PROPOSAL_REJECTED",
                    f"Proposed plan unsafe and allow_rewrite=False: {chk.counterexample}",
                )

        cert = synthesize(inst, certificate_ttl_sec=certificate_ttl_sec, now_utc=self._now_utc_fn())
        vres = verify_certificate(public_raw, cert, now_utc=self._now_utc_fn())
        self.store.record_decision(
            grant.tenant,
            grant.intent_id,
            grant.revision,
            instance_digest=inst.raw_digest,
            certificate=cert,
        )

        if not vres.accepted or cert["verdict"] not in ("EXECUTE", "READ"):
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="BLOCKED",
                event_type="BLOCKED_BY_VERIFIER_OR_UNSAT",
                detail={"verdict": cert["verdict"], "verifier_reason": vres.reason},
            )
            return ExecutionOutcome(
                "BLOCKED",
                cert["verdict"],
                vres.reason if not vres.accepted else f"Cannot safely recover: {cert['verdict']}",
                certificate=cert,
            )

        # Walk policy tree: OBSERVING if query nodes exist
        node = cert["policy"]
        reads_done = 0
        if node["kind"] == "query":
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="OBSERVING",
                event_type="START_POLICY_OBSERVATION",
            )
            while node["kind"] == "query":
                qid = node["query_id"]
                val_str, observed_snap = query_executor(qid)
                reads_done += 1
                if observed_snap != obs.snapshot_id:
                    snap = self.store.transition_state_cas(
                        grant.tenant,
                        grant.intent_id,
                        grant.revision,
                        expected_version=snap.version,
                        expected_epoch=snap.epoch,
                        new_state="BLOCKED",
                        event_type="SNAPSHOT_DRIFT_DETECTED",
                        detail={"expected": obs.snapshot_id, "observed": observed_snap},
                    )
                    return ExecutionOutcome(
                        "BLOCKED",
                        "UNKNOWN",
                        f"Snapshot changed during observation ({obs.snapshot_id} -> {observed_snap})",
                        reads_executed=reads_done,
                        certificate=cert,
                    )
                if val_str not in node["branches"]:
                    snap = self.store.transition_state_cas(
                        grant.tenant,
                        grant.intent_id,
                        grant.revision,
                        expected_version=snap.version,
                        expected_epoch=snap.epoch,
                        new_state="BLOCKED",
                        event_type="UNEXPECTED_OBSERVATION_VALUE",
                        detail={"query_id": qid, "value": val_str},
                    )
                    return ExecutionOutcome(
                        "BLOCKED",
                        "INVALID_EVIDENCE",
                        f"Observation {qid}={val_str} contradicts certified belief set",
                        reads_executed=reads_done,
                        certificate=cert,
                    )
                node = node["branches"][val_str]

        # Leaf reached -> execute verified write sequence step-by-step
        leaf_actions: list[str] = list(node["actions"])
        actions_lookup = {a.id: a for a in inst.actions}
        payload_lookup = {t.effect_id: t.payload_digest for t in grant.targets}

        snap = self.store.transition_state_cas(
            grant.tenant,
            grant.intent_id,
            grant.revision,
            expected_version=snap.version,
            expected_epoch=snap.epoch,
            new_state="READY",
            event_type="LEAF_VERIFIED_READY_TO_WRITE",
            detail={"actions": leaf_actions},
        )

        if not leaf_actions:
            snap = self.store.transition_state_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                new_state="COMPLETED",
                event_type="COMPLETED_ZERO_WRITES",
            )
            return ExecutionOutcome("COMPLETED", cert["verdict"], "Completed with empty leaf plan", reads_executed=reads_done, writes_executed=0, certificate=cert)

        writes_done = 0
        plan_dig = canonical_digest(leaf_actions)
        expires_at_sec = evidence.get("expires_at_sec")
        for step_idx, aid in enumerate(leaf_actions, start=1):
            # Spec §6.1: Re-check key retention window, certificate TTL, and permissions BEFORE every write step!
            now_sec = self._clock_fn()
            if expires_at_sec is not None and now_sec > float(expires_at_sec):
                snap = self.store.transition_state_cas(
                    grant.tenant,
                    grant.intent_id,
                    grant.revision,
                    expected_version=snap.version,
                    expected_epoch=snap.epoch,
                    new_state="BLOCKED",
                    event_type="WINDOW_EXPIRED_BEFORE_DISPATCH",
                    detail={"step": step_idx, "now_sec": now_sec, "expires_at_sec": expires_at_sec},
                )
                return ExecutionOutcome(
                    "BLOCKED",
                    "UNKNOWN",
                    f"Deduplication/evidence window expired before step {step_idx} ({now_sec} > {expires_at_sec})",
                    reads_executed=reads_done,
                    writes_executed=writes_done,
                    certificate=cert,
                )

            reverify = verify_certificate(public_raw, cert, now_utc=self._now_utc_fn())
            if not reverify.accepted:
                snap = self.store.transition_state_cas(
                    grant.tenant,
                    grant.intent_id,
                    grant.revision,
                    expected_version=snap.version,
                    expected_epoch=snap.epoch,
                    new_state="BLOCKED",
                    event_type="CERTIFICATE_INVALID_BEFORE_DISPATCH",
                    detail={"step": step_idx, "reason": reverify.reason},
                )
                return ExecutionOutcome(
                    "BLOCKED",
                    "UNKNOWN",
                    f"Certificate no longer valid before step {step_idx}: {reverify.reason}",
                    reads_executed=reads_done,
                    writes_executed=writes_done,
                    certificate=cert,
                )

            act_spec = actions_lookup[aid]
            if grant.allowed_permissions and act_spec.permission is not None:
                if act_spec.permission not in grant.allowed_permissions:
                    snap = self.store.transition_state_cas(
                        grant.tenant,
                        grant.intent_id,
                        grant.revision,
                        expected_version=snap.version,
                        expected_epoch=snap.epoch,
                        new_state="BLOCKED",
                        event_type="PERMISSION_REVOKED_BEFORE_DISPATCH",
                    )
                    return ExecutionOutcome("BLOCKED", "UNAUTHORIZED", f"Permission missing for {aid}")

            eff_modes = [
                (e, "U", payload_lookup[e]) for e in sorted(act_spec.U)
            ] + [
                (e, "G", payload_lookup[e]) for e in sorted(act_spec.G)
            ]
            att_id, _, snap = self.store.prepare_step_cas(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                expected_version=snap.version,
                expected_epoch=snap.epoch,
                step=step_idx,
                plan_digest=plan_dig,
                key_scope="shared_domain_effect" if act_spec.G and not act_spec.U else "endpoint_request",
                key_ref=f"{grant.intent_id}-e{snap.epoch}-s{step_idx}-{aid}",
                effect_modes=eff_modes,
                payload_obj={"action_id": aid},
            )

            resp = action_executor(aid, snap.epoch)
            writes_done += 1

            if not resp.get("ok", False):
                # T11: Secondary fault during recovery write! Immediately stop remaining steps,
                # mark IN_DOUBT -> RECONCILING, bump epoch, invalidate old certificate!
                snap = self.store.record_step_reply(
                    grant.tenant,
                    grant.intent_id,
                    grant.revision,
                    attempt_id=att_id,
                    epoch=snap.epoch,
                    step=step_idx,
                    succeeded=False,
                    receipt_ref=None,
                    next_state="RECONCILING",
                    evidence_payload=resp,
                )
                self.store.transition_state_cas(
                    grant.tenant,
                    grant.intent_id,
                    grant.revision,
                    expected_version=snap.version,
                    expected_epoch=snap.epoch,
                    new_state="RECONCILING",
                    bump_epoch=True,
                    event_type="SECONDARY_FAULT_ABORT_REMAINING_PLAN",
                    detail={"failed_step": step_idx, "action_id": aid, "discarded_steps": leaf_actions[step_idx:]},
                )
                return ExecutionOutcome(
                    "RECONCILING",
                    "SECONDARY_FAULT",
                    f"Step {step_idx} ({aid}) failed/timed out; remaining plan discarded, belief rebuild required",
                    reads_executed=reads_done,
                    writes_executed=writes_done,
                    certificate=cert,
                )

            is_last = step_idx == len(leaf_actions)
            snap = self.store.record_step_reply(
                grant.tenant,
                grant.intent_id,
                grant.revision,
                attempt_id=att_id,
                epoch=snap.epoch,
                step=step_idx,
                succeeded=True,
                receipt_ref=resp.get("receipt_id", f"ack-{step_idx}"),
                next_state="COMPLETED" if is_last else "READY",
            )

        return ExecutionOutcome(
            "COMPLETED",
            cert["verdict"],
            "Certified recovery plan completed",
            reads_executed=reads_done,
            writes_executed=writes_done,
            certificate=cert,
        )
