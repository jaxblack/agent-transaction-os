"""SQLite WAL persistence layer for Agent Transaction OS runtime (Spec §6.1).

Implements the exact 8 relational tables:
- intents
- effects
- attempts
- attempt_effects
- evidence
- decisions
- journal
- outbox

Enforces:
- Single active revision per (tenant, intent_id) via partial unique index.
- Refuses new revision registration if an older revision has unresolved IN_DOUBT/RECONCILING work.
- Single atomic CAS transaction checking (version, epoch) to record attempt + journal + outbox
  BEFORE any external network dispatch.
- Crash recovery marks any PREPARED/DISPATCHING outbox step as IN_DOUBT and freezes writes
  without ever auto-replaying or wiping the outbox.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts import GrantSpec, canonical_json


class CASConflictError(RuntimeError):
    """Raised when optimistic version or epoch check fails."""


class UnresolvedPriorRevisionError(RuntimeError):
    """Raised when attempting to bypass unresolved effects via a new revision (§3.1)."""


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS intents (
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    grant_id TEXT NOT NULL,
    target_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    epoch INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (tenant, intent_id, revision)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_intents_single_active
ON intents(tenant, intent_id) WHERE is_active = 1;

CREATE TABLE IF NOT EXISTS effects (
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    effect_id TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    domain TEXT NOT NULL,
    observed_state TEXT NOT NULL DEFAULT 'UNKNOWN',
    PRIMARY KEY (tenant, intent_id, revision, effect_id),
    FOREIGN KEY (tenant, intent_id, revision) REFERENCES intents(tenant, intent_id, revision)
);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    plan_digest TEXT NOT NULL,
    step INTEGER NOT NULL,
    epoch INTEGER NOT NULL,
    key_scope TEXT NOT NULL,
    key_ref TEXT,
    status TEXT NOT NULL,
    FOREIGN KEY (tenant, intent_id, revision) REFERENCES intents(tenant, intent_id, revision)
);

CREATE TABLE IF NOT EXISTS attempt_effects (
    attempt_id TEXT NOT NULL,
    effect_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    receipt_ref TEXT,
    PRIMARY KEY (attempt_id, effect_id),
    FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    source TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    closure_scope TEXT NOT NULL,
    expires_at TEXT,
    digest TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (tenant, intent_id, revision) REFERENCES intents(tenant, intent_id, revision)
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    instance_digest TEXT NOT NULL,
    policy TEXT NOT NULL,
    certificate TEXT NOT NULL,
    verifier_version TEXT NOT NULL,
    verdict TEXT NOT NULL,
    FOREIGN KEY (tenant, intent_id, revision) REFERENCES intents(tenant, intent_id, revision)
);

CREATE TABLE IF NOT EXISTS journal (
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    logical_time INTEGER NOT NULL,
    attempt_id TEXT,
    evidence_ref TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant, intent_id, revision, seq),
    FOREIGN KEY (tenant, intent_id, revision) REFERENCES intents(tenant, intent_id, revision)
);

CREATE TABLE IF NOT EXISTS outbox (
    tenant TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    epoch INTEGER NOT NULL,
    step INTEGER NOT NULL,
    attempt_id TEXT NOT NULL,
    payload_ref TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY (tenant, intent_id, revision, epoch, step),
    FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id)
);
"""


@dataclass(frozen=True)
class IntentSnapshot:
    tenant: str
    intent_id: str
    revision: int
    grant_id: str
    target_digest: str
    state: str
    epoch: int
    version: int


class RuntimeStore:
    """Durable SQLite WAL state store for intent lifecycle and pre-write journaling."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._logical_clock = self._init_clock()

    def _init_clock(self) -> int:
        row = self._conn.execute("SELECT COALESCE(MAX(logical_time), 0) AS m FROM journal").fetchone()
        return int(row["m"])

    def _next_time(self) -> int:
        self._logical_clock += 1
        return self._logical_clock

    def _next_seq(self, tenant: str, intent_id: str, revision: int) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS ns FROM journal WHERE tenant=? AND intent_id=? AND revision=?",
            (tenant, intent_id, revision),
        ).fetchone()
        return int(row["ns"])

    def close(self) -> None:
        self._conn.close()

    def get_intent(self, tenant: str, intent_id: str, revision: int) -> IntentSnapshot:
        row = self._conn.execute(
            "SELECT * FROM intents WHERE tenant=? AND intent_id=? AND revision=?",
            (tenant, intent_id, revision),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown intent ({tenant}, {intent_id}, r{revision})")
        return IntentSnapshot(
            tenant=row["tenant"],
            intent_id=row["intent_id"],
            revision=int(row["revision"]),
            grant_id=row["grant_id"],
            target_digest=row["target_digest"],
            state=row["state"],
            epoch=int(row["epoch"]),
            version=int(row["version"]),
        )

    def register_grant(self, grant: GrantSpec) -> IntentSnapshot:
        """Idempotently register an immutable grant or reject unsafe revision bypass (T07)."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self._conn.execute(
                "SELECT * FROM intents WHERE tenant=? AND intent_id=? AND revision=?",
                (grant.tenant, grant.intent_id, grant.revision),
            ).fetchone()
            if existing is not None:
                if existing["target_digest"] != grant.target_digest or existing["grant_id"] != grant.grant_id:
                    raise ValueError("Attempted to mutate immutable grant target_digest under same revision")
                self._conn.execute("COMMIT")
                return self.get_intent(grant.tenant, grant.intent_id, grant.revision)

            # Check older revisions: forbid creating a new revision while any old revision is unresolved (§3.1)
            unresolved = self._conn.execute(
                """
                SELECT revision, state FROM intents
                WHERE tenant=? AND intent_id=? AND revision < ?
                  AND state NOT IN ('COMPLETED')
                """,
                (grant.tenant, grant.intent_id, grant.revision),
            ).fetchall()
            if unresolved:
                states = [(r["revision"], r["state"]) for r in unresolved]
                raise UnresolvedPriorRevisionError(
                    f"Cannot register revision {grant.revision} while prior revisions remain unresolved: {states}"
                )

            # Retire completed older revisions from active slot
            self._conn.execute(
                "UPDATE intents SET is_active = 0 WHERE tenant=? AND intent_id=? AND revision < ?",
                (grant.tenant, grant.intent_id, grant.revision),
            )

            self._conn.execute(
                """
                INSERT INTO intents(tenant, intent_id, revision, grant_id, target_digest, state, epoch, version, is_active)
                VALUES (?, ?, ?, ?, ?, 'REGISTERED', 1, 1, 1)
                """,
                (grant.tenant, grant.intent_id, grant.revision, grant.grant_id, grant.target_digest),
            )
            for t in grant.targets:
                self._conn.execute(
                    """
                    INSERT INTO effects(tenant, intent_id, revision, effect_id, payload_digest, ordinal, domain, observed_state)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'UNKNOWN')
                    """,
                    (
                        grant.tenant,
                        grant.intent_id,
                        grant.revision,
                        t.effect_id,
                        t.payload_digest,
                        t.ordinal,
                        t.scope,
                    ),
                )
            seq = self._next_seq(grant.tenant, grant.intent_id, grant.revision)
            self._conn.execute(
                """
                INSERT INTO journal(tenant, intent_id, revision, seq, event_type, logical_time, detail_json)
                VALUES (?, ?, ?, ?, 'REGISTERED', ?, ?)
                """,
                (
                    grant.tenant,
                    grant.intent_id,
                    grant.revision,
                    seq,
                    self._next_time(),
                    canonical_json({"grant_id": grant.grant_id, "target_count": len(grant.targets)}),
                ),
            )
            self._conn.execute("COMMIT")
            return self.get_intent(grant.tenant, grant.intent_id, grant.revision)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def transition_state_cas(
        self,
        tenant: str,
        intent_id: str,
        revision: int,
        *,
        expected_version: int,
        expected_epoch: int,
        new_state: str,
        bump_epoch: bool = False,
        event_type: str | None = None,
        evidence_ref: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> IntentSnapshot:
        """Atomically advance intent state under strict (version, epoch) CAS."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            next_epoch = expected_epoch + (1 if bump_epoch else 0)
            cur = self._conn.execute(
                """
                UPDATE intents
                SET state = ?, epoch = ?, version = version + 1
                WHERE tenant = ? AND intent_id = ? AND revision = ?
                  AND version = ? AND epoch = ?
                """,
                (new_state, next_epoch, tenant, intent_id, revision, expected_version, expected_epoch),
            )
            if cur.rowcount != 1:
                raise CASConflictError(
                    f"CAS failed for ({tenant}, {intent_id}, r{revision}) at v={expected_version}, epoch={expected_epoch}"
                )
            seq = self._next_seq(tenant, intent_id, revision)
            self._conn.execute(
                """
                INSERT INTO journal(tenant, intent_id, revision, seq, event_type, logical_time, evidence_ref, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant,
                    intent_id,
                    revision,
                    seq,
                    event_type or f"STATE_{new_state}",
                    self._next_time(),
                    evidence_ref,
                    canonical_json(detail or {}),
                ),
            )
            self._conn.execute("COMMIT")
            return self.get_intent(tenant, intent_id, revision)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def prepare_step_cas(
        self,
        tenant: str,
        intent_id: str,
        revision: int,
        *,
        expected_version: int,
        expected_epoch: int,
        step: int,
        plan_digest: str,
        key_scope: str,
        key_ref: str | None,
        effect_modes: list[tuple[str, str, str]],  # (effect_id, mode, payload_digest)
        payload_obj: dict[str, Any],
    ) -> tuple[str, int, IntentSnapshot]:
        """Atomically reserve attempt + journal + outbox and transition READY -> IN_DOUBT."""
        attempt_id = f"att-{uuid.uuid4().hex[:12]}"
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT state, version, epoch FROM intents WHERE tenant=? AND intent_id=? AND revision=?",
                (tenant, intent_id, revision),
            ).fetchone()
            if row is None:
                raise KeyError("Intent not found")
            if row["version"] != expected_version or row["epoch"] != expected_epoch:
                raise CASConflictError("Version or epoch mismatch in prepare_step_cas")
            if row["state"] != "READY":
                raise RuntimeError(f"Cannot prepare dispatch from state '{row['state']}' (must be READY)")

            cur = self._conn.execute(
                """
                UPDATE intents
                SET state = 'IN_DOUBT', version = version + 1
                WHERE tenant=? AND intent_id=? AND revision=? AND version=? AND epoch=?
                """,
                (tenant, intent_id, revision, expected_version, expected_epoch),
            )
            if cur.rowcount != 1:
                raise CASConflictError("CAS race during prepare_step_cas")

            self._conn.execute(
                """
                INSERT INTO attempts(attempt_id, tenant, intent_id, revision, plan_digest, step, epoch, key_scope, key_ref, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'IN_DOUBT')
                """,
                (attempt_id, tenant, intent_id, revision, plan_digest, step, expected_epoch, key_scope, key_ref),
            )
            for eid, mode, pdig in effect_modes:
                self._conn.execute(
                    """
                    INSERT INTO attempt_effects(attempt_id, effect_id, mode, payload_digest)
                    VALUES (?, ?, ?, ?)
                    """,
                    (attempt_id, eid, mode, pdig),
                )

            self._conn.execute(
                """
                INSERT INTO outbox(tenant, intent_id, revision, epoch, step, attempt_id, payload_ref, state)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PREPARED')
                """,
                (tenant, intent_id, revision, expected_epoch, step, attempt_id, canonical_json(payload_obj)),
            )

            seq = self._next_seq(tenant, intent_id, revision)
            self._conn.execute(
                """
                INSERT INTO journal(tenant, intent_id, revision, seq, event_type, logical_time, attempt_id, detail_json)
                VALUES (?, ?, ?, ?, 'PREPARED_DISPATCH', ?, ?, ?)
                """,
                (
                    tenant,
                    intent_id,
                    revision,
                    seq,
                    self._next_time(),
                    attempt_id,
                    canonical_json({"step": step, "epoch": expected_epoch}),
                ),
            )
            self._conn.execute("COMMIT")
            return attempt_id, seq, self.get_intent(tenant, intent_id, revision)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def record_step_reply(
        self,
        tenant: str,
        intent_id: str,
        revision: int,
        *,
        attempt_id: str,
        epoch: int,
        step: int,
        succeeded: bool,
        receipt_ref: str | None,
        next_state: str,
        evidence_payload: dict[str, Any] | None = None,
    ) -> IntentSnapshot:
        """Open a separate transaction upon response receipt to store evidence and update state."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            ev_id: str | None = None
            if evidence_payload is not None:
                ev_id = f"ev-{uuid.uuid4().hex[:12]}"
                raw_ev = canonical_json(evidence_payload)
                import hashlib

                ev_dig = hashlib.sha256(raw_ev.encode("utf-8")).hexdigest()
                self._conn.execute(
                    """
                    INSERT INTO evidence(evidence_id, tenant, intent_id, revision, source, snapshot, closure_scope, expires_at, digest, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev_id,
                        tenant,
                        intent_id,
                        revision,
                        str(evidence_payload.get("source", "service")),
                        str(evidence_payload.get("snapshot_id", "snap-0")),
                        "closed" if evidence_payload.get("closed") else "open",
                        evidence_payload.get("expires_at"),
                        ev_dig,
                        raw_ev,
                    ),
                )

            att_status = "ACKNOWLEDGED" if succeeded else "AMBIGUOUS_FAILURE"
            self._conn.execute(
                "UPDATE attempts SET status = ? WHERE attempt_id = ?",
                (att_status, attempt_id),
            )
            if succeeded and receipt_ref:
                self._conn.execute(
                    "UPDATE attempt_effects SET receipt_ref = ? WHERE attempt_id = ?",
                    (receipt_ref, attempt_id),
                )
                eff_rows = self._conn.execute(
                    "SELECT effect_id FROM attempt_effects WHERE attempt_id = ?",
                    (attempt_id,),
                ).fetchall()
                for er in eff_rows:
                    self._conn.execute(
                        "UPDATE effects SET observed_state = 'COMMITTED' WHERE tenant=? AND intent_id=? AND revision=? AND effect_id=?",
                        (tenant, intent_id, revision, er["effect_id"]),
                    )

            outbox_state = "SETTLED_ACK" if succeeded else "IN_DOUBT_FROZEN"
            self._conn.execute(
                """
                UPDATE outbox SET state = ?
                WHERE tenant=? AND intent_id=? AND revision=? AND epoch=? AND step=?
                """,
                (outbox_state, tenant, intent_id, revision, epoch, step),
            )
            self._conn.execute(
                """
                UPDATE intents SET state = ?, version = version + 1
                WHERE tenant=? AND intent_id=? AND revision=?
                """,
                (next_state, tenant, intent_id, revision),
            )
            seq = self._next_seq(tenant, intent_id, revision)
            self._conn.execute(
                """
                INSERT INTO journal(tenant, intent_id, revision, seq, event_type, logical_time, attempt_id, evidence_ref, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant,
                    intent_id,
                    revision,
                    seq,
                    "STEP_ACKNOWLEDGED" if succeeded else "STEP_IN_DOUBT",
                    self._next_time(),
                    attempt_id,
                    ev_id,
                    canonical_json({"step": step, "next_state": next_state}),
                ),
            )
            self._conn.execute("COMMIT")
            return self.get_intent(tenant, intent_id, revision)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def record_decision(
        self,
        tenant: str,
        intent_id: str,
        revision: int,
        *,
        instance_digest: str,
        certificate: dict[str, Any],
        verifier_version: str = "atos.verifier.v1",
    ) -> str:
        decision_id = f"dec-{uuid.uuid4().hex[:12]}"
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO decisions(decision_id, tenant, intent_id, revision, instance_digest, policy, certificate, verifier_version, verdict)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    tenant,
                    intent_id,
                    revision,
                    instance_digest,
                    canonical_json(certificate.get("policy")),
                    canonical_json(certificate),
                    verifier_version,
                    certificate["verdict"],
                ),
            )
            seq = self._next_seq(tenant, intent_id, revision)
            self._conn.execute(
                """
                INSERT INTO journal(tenant, intent_id, revision, seq, event_type, logical_time, detail_json)
                VALUES (?, ?, ?, ?, 'DECISION_RECORDED', ?, ?)
                """,
                (
                    tenant,
                    intent_id,
                    revision,
                    seq,
                    self._next_time(),
                    canonical_json({"decision_id": decision_id, "verdict": certificate["verdict"]}),
                ),
            )
            self._conn.execute("COMMIT")
            return decision_id
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def recover_after_crash(self, tenant: str, intent_id: str, revision: int) -> IntentSnapshot:
        """Crash recovery (§6.1, T10): freeze any PREPARED/IN_DOUBT outbox entries into RECONCILING.

        NEVER auto-resends or wipes outbox entries!
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT * FROM intents WHERE tenant=? AND intent_id=? AND revision=?",
                (tenant, intent_id, revision),
            ).fetchone()
            if row is None:
                raise KeyError("Intent not found")

            dangling = self._conn.execute(
                """
                SELECT step, attempt_id FROM outbox
                WHERE tenant=? AND intent_id=? AND revision=? AND state IN ('PREPARED', 'DISPATCHING')
                """,
                (tenant, intent_id, revision),
            ).fetchall()

            if dangling or row["state"] == "IN_DOUBT":
                for d in dangling:
                    self._conn.execute(
                        "UPDATE outbox SET state='IN_DOUBT_FROZEN' WHERE attempt_id=?",
                        (d["attempt_id"],),
                    )
                    self._conn.execute(
                        "UPDATE attempts SET status='IN_DOUBT' WHERE attempt_id=?",
                        (d["attempt_id"],),
                    )
                new_epoch = int(row["epoch"]) + 1
                self._conn.execute(
                    """
                    UPDATE intents SET state='RECONCILING', epoch=?, version=version+1
                    WHERE tenant=? AND intent_id=? AND revision=?
                    """,
                    (new_epoch, tenant, intent_id, revision),
                )
                seq = self._next_seq(tenant, intent_id, revision)
                self._conn.execute(
                    """
                    INSERT INTO journal(tenant, intent_id, revision, seq, event_type, logical_time, detail_json)
                    VALUES (?, ?, ?, ?, 'CRASH_RECOVERED_TO_RECONCILING', ?, ?)
                    """,
                    (
                        tenant,
                        intent_id,
                        revision,
                        seq,
                        self._next_time(),
                        canonical_json({"frozen_outbox_steps": [int(d["step"]) for d in dangling], "new_epoch": new_epoch}),
                    ),
                )
            self._conn.execute("COMMIT")
            return self.get_intent(tenant, intent_id, revision)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def dump_journal(self, tenant: str, intent_id: str, revision: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT seq, event_type, logical_time, attempt_id, evidence_ref, detail_json FROM journal WHERE tenant=? AND intent_id=? AND revision=? ORDER BY seq ASC",
            (tenant, intent_id, revision),
        ).fetchall()
        return [
            {
                "seq": int(r["seq"]),
                "event_type": r["event_type"],
                "logical_time": int(r["logical_time"]),
                "attempt_id": r["attempt_id"],
                "evidence_ref": r["evidence_ref"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]
