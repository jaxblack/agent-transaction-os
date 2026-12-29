"""Identity, effect contracts, proposal normalization, and belief construction.

Strict rules (Spec §3.1, §5.1):
- Never infer shared deduplication from natural-language descriptions.
- Preserve multiplicity via explicit ordinals (qty=2 -> ordinal 1 and ordinal 2).
- Never use empty belief sets to vacuously claim safety (B == empty -> INVALID_EVIDENCE).
- Pre-existing historical duplicates -> PREEXISTING_VIOLATION.
- Missing closure proof, unmodeled extra side effects, or expired windows -> UNKNOWN.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"


def canonical_json(obj: Any) -> str:
    """Deterministic UTF-8 JSON serialization with sorted keys and no whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_digest(obj: Any) -> str:
    """SHA-256 hex digest over canonical JSON representation."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def _load_schema(schema_filename: str) -> dict[str, Any]:
    path = SCHEMAS_DIR / schema_filename
    return json.loads(path.read_text(encoding="utf-8"))


def validate_against_schema(payload: dict[str, Any], schema_filename: str) -> None:
    schema = _load_schema(schema_filename)
    jsonschema.validate(instance=payload, schema=schema)


@dataclass(frozen=True)
class TargetEffectSpec:
    effect_id: str
    action_type: str
    object_id: str
    payload_digest: str
    ordinal: int
    scope: str


@dataclass(frozen=True)
class GrantSpec:
    tenant: str
    grant_id: str
    intent_id: str
    revision: int
    targets: tuple[TargetEffectSpec, ...]
    allowed_tools: frozenset[str]
    allowed_permissions: frozenset[str] = field(default_factory=frozenset)
    allow_rewrite: bool = False

    @property
    def target_digest(self) -> str:
        items = [
            {
                "effect_id": t.effect_id,
                "action_type": t.action_type,
                "object_id": t.object_id,
                "payload_digest": t.payload_digest,
                "ordinal": t.ordinal,
                "scope": t.scope,
            }
            for t in sorted(self.targets, key=lambda x: (x.effect_id, x.ordinal))
        ]
        return canonical_digest(
            {
                "tenant": self.tenant,
                "grant_id": self.grant_id,
                "intent_id": self.intent_id,
                "revision": self.revision,
                "targets": items,
            }
        )

    @classmethod
    def expand_multiplicity(
        cls,
        *,
        tenant: str,
        grant_id: str,
        intent_id: str,
        revision: int,
        action_type: str,
        items_with_qty: list[tuple[str, str, int]],
        scope: str,
        allowed_tools: list[str],
        allowed_permissions: list[str] | None = None,
        allow_rewrite: bool = False,
    ) -> "GrantSpec":
        """Expand (object_id, payload_digest, quantity) into distinct ordinal-bound effect_ids."""
        targets: list[TargetEffectSpec] = []
        for object_id, payload_digest, qty in items_with_qty:
            if qty < 1:
                raise ValueError(f"Quantity must be >= 1 for {object_id}")
            for ordinal in range(1, qty + 1):
                eid = f"{intent_id}:r{revision}:{object_id}#{ordinal}"
                targets.append(
                    TargetEffectSpec(
                        effect_id=eid,
                        action_type=action_type,
                        object_id=object_id,
                        payload_digest=payload_digest,
                        ordinal=ordinal,
                        scope=scope,
                    )
                )
        return cls(
            tenant=tenant,
            grant_id=grant_id,
            intent_id=intent_id,
            revision=revision,
            targets=tuple(targets),
            allowed_tools=frozenset(allowed_tools),
            allowed_permissions=frozenset(allowed_permissions or []),
            allow_rewrite=allow_rewrite,
        )


@dataclass(frozen=True)
class QuerySpec:
    id: str
    kind: str  # "has" | "count_of" | "snapshot_of"
    scope_effects: tuple[str, ...]
    cost: float = 1.0
    permission: str | None = None
    exposes: tuple[str, ...] = field(default_factory=tuple)

    def evaluate(self, world: frozenset[str]) -> str:
        if self.kind == "has":
            target = self.scope_effects[0]
            return "true" if target in world else "false"
        if self.kind == "count_of":
            cnt = sum(1 for e in self.scope_effects if e in world)
            return str(cnt)
        if self.kind == "snapshot_of":
            present = sorted(e for e in self.scope_effects if e in world)
            return ",".join(present)
        raise ValueError(f"Unsupported query kind: {self.kind}")


@dataclass(frozen=True)
class ActionSpec:
    id: str
    U: frozenset[str]
    G: frozenset[str]
    extra_effects: frozenset[str] = field(default_factory=frozenset)
    cost: float = 1.0
    permission: str | None = None

    def __post_init__(self) -> None:
        if self.U & self.G:
            overlap = sorted(self.U & self.G)
            raise ValueError(f"Action {self.id} has non-disjoint U and G sets: {overlap}")


@dataclass(frozen=True)
class BeliefInstance:
    id: str
    effects: tuple[str, ...]
    worlds: tuple[frozenset[str], ...]
    closed: bool
    queries: tuple[QuerySpec, ...]
    actions: tuple[ActionSpec, ...]
    read_limit: int
    write_limit: int
    max_read_cost: float | None = None
    max_write_cost: float | None = None
    timeout_sec: float = 10.0
    max_rss_mib: float = 512.0
    max_nodes: int | None = None
    contract_version: str = "1.0.0"
    snapshot_id: str = "snap-0"
    grant_id: str = "grant-default"
    epoch: int = 1
    preexisting_violation: bool = False
    allowed_permissions: frozenset[str] | None = None
    raw_digest: str = ""


def load_k0_instance(raw: dict[str, Any]) -> BeliefInstance:
    """Validate and parse an `atos.k0.v1` JSON dictionary into a BeliefInstance."""
    validate_against_schema(raw, "atos.k0.v1.schema.json")
    digest = canonical_digest(raw)
    effects = tuple(raw["effects"])
    effect_set = frozenset(effects)

    preexisting = bool(raw.get("preexisting_violation", False))
    parsed_worlds: list[frozenset[str]] = []
    seen_worlds: set[frozenset[str]] = set()
    for w_list in raw["worlds"]:
        if len(w_list) != len(set(w_list)):
            # Duplicate effect inside a single world list indicates pre-existing multiplicity > 1
            preexisting = True
        for e in w_list:
            if e not in effect_set:
                raise ValueError(f"World contains unknown effect '{e}' outside target set E")
        wf = frozenset(w_list)
        if wf not in seen_worlds:
            seen_worlds.add(wf)
            parsed_worlds.append(wf)

    queries: list[QuerySpec] = []
    seen_qids: set[str] = set()
    for q in raw["queries"]:
        qid = q["id"]
        if qid in seen_qids:
            raise ValueError(f"Duplicate query id '{qid}'")
        seen_qids.add(qid)
        cost = float(q.get("cost", 1.0))
        perm = q.get("permission")
        if "has" in q:
            target = q["has"]
            if target not in effect_set:
                raise ValueError(f"Query '{qid}' references unknown effect '{target}'")
            exposes = tuple(q.get("exposes", [target]))
            queries.append(
                QuerySpec(id=qid, kind="has", scope_effects=(target,), cost=cost, permission=perm, exposes=exposes)
            )
        elif "count_of" in q:
            scope = tuple(q["count_of"])
            for e in scope:
                if e not in effect_set:
                    raise ValueError(f"Query '{qid}' references unknown effect '{e}'")
            exposes = tuple(q.get("exposes", []))
            queries.append(
                QuerySpec(id=qid, kind="count_of", scope_effects=scope, cost=cost, permission=perm, exposes=exposes)
            )
        elif "snapshot_of" in q:
            scope = tuple(q["snapshot_of"])
            for e in scope:
                if e not in effect_set:
                    raise ValueError(f"Query '{qid}' references unknown effect '{e}'")
            exposes = tuple(q.get("exposes", list(scope)))
            queries.append(
                QuerySpec(id=qid, kind="snapshot_of", scope_effects=scope, cost=cost, permission=perm, exposes=exposes)
            )

    actions: list[ActionSpec] = []
    seen_aids: set[str] = set()
    for a in raw["actions"]:
        aid = a["id"]
        if aid in seen_aids:
            raise ValueError(f"Duplicate action id '{aid}'")
        seen_aids.add(aid)
        u_set = frozenset(a["U"])
        g_set = frozenset(a["G"])
        extra = frozenset(a.get("extra_effects", []))
        for e in u_set | g_set:
            if e not in effect_set:
                raise ValueError(f"Action '{aid}' references target effect '{e}' not in E")
        actions.append(
            ActionSpec(
                id=aid,
                U=u_set,
                G=g_set,
                extra_effects=extra,
                cost=float(a.get("cost", 1.0)),
                permission=a.get("permission"),
            )
        )

    lim = raw["limits"]
    perms = raw.get("allowed_permissions")
    return BeliefInstance(
        id=raw["id"],
        effects=effects,
        worlds=tuple(parsed_worlds),
        closed=bool(raw["closed"]),
        queries=tuple(queries),
        actions=tuple(actions),
        read_limit=int(lim["reads"]),
        write_limit=int(lim["writes"]),
        max_read_cost=float(lim["max_read_cost"]) if "max_read_cost" in lim else None,
        max_write_cost=float(lim["max_write_cost"]) if "max_write_cost" in lim else None,
        timeout_sec=float(lim.get("timeout_sec", 10.0)),
        max_rss_mib=float(lim.get("max_rss_mib", 512.0)),
        max_nodes=int(lim["max_nodes"]) if "max_nodes" in lim else None,
        contract_version=str(raw.get("contract_version", "1.0.0")),
        snapshot_id=str(raw.get("snapshot_id", "snap-0")),
        grant_id=str(raw.get("grant_id", "grant-default")),
        epoch=int(raw.get("epoch", 1)),
        preexisting_violation=preexisting,
        allowed_permissions=frozenset(perms) if perms is not None else None,
        raw_digest=digest,
    )


@dataclass(frozen=True)
class NormalizationOutcome:
    status: str  # "OK" | "UNKNOWN" | "UNAUTHORIZED" | "INVALID_PROPOSAL"
    actions: tuple[ActionSpec, ...] = field(default_factory=tuple)
    reason: str = ""


def normalize(
    grant: GrantSpec,
    proposal: list[dict[str, Any]],
    tool_contracts: dict[str, dict[str, Any]],
    *,
    prior_endpoint: str | None = None,
    within_dedup_window: bool = True,
) -> NormalizationOutcome:
    """Normalize an agent's tool-call proposal against explicit tool contracts and grant scope.

    Never infers shared deduplication from natural-language descriptions: only structured,
    versioned `tool_contracts` declarations determine U vs G semantics.
    """
    valid_effects = {t.effect_id for t in grant.targets}
    normalized: list[ActionSpec] = []

    for idx, step in enumerate(proposal):
        if not isinstance(step, dict) or "tool_id" not in step or "target_effect_ids" not in step:
            return NormalizationOutcome(status="INVALID_PROPOSAL", reason=f"Malformed step at index {idx}")
        tool_id = str(step["tool_id"])
        targets = list(step["target_effect_ids"])
        if tool_id not in grant.allowed_tools:
            return NormalizationOutcome(
                status="UNAUTHORIZED",
                reason=f"Tool '{tool_id}' is not permitted by grant '{grant.grant_id}'",
            )
        if tool_id not in tool_contracts:
            return NormalizationOutcome(
                status="UNKNOWN",
                reason=f"Tool '{tool_id}' has no audited contract declaration",
            )
        if len(targets) != len(set(targets)):
            return NormalizationOutcome(
                status="UNAUTHORIZED",
                reason=f"Step {idx} duplicates target effect IDs within one call",
            )
        for eid in targets:
            if eid not in valid_effects:
                return NormalizationOutcome(
                    status="UNAUTHORIZED",
                    reason=f"Target effect '{eid}' is outside immutable grant '{grant.grant_id}'",
                )

        spec = tool_contracts[tool_id]
        granularity = spec.get("granularity", "single")
        if granularity == "single" and len(targets) != 1:
            return NormalizationOutcome(
                status="INVALID_PROPOSAL",
                reason=f"Single-item tool '{tool_id}' called with {len(targets)} targets",
            )
        if spec.get("unmodeled_side_effects", False):
            return NormalizationOutcome(
                status="UNKNOWN",
                reason=f"Tool '{tool_id}' carries unmodeled external side effects",
            )

        extra_effects = frozenset(spec.get("extra_effects", []))
        key_scope = spec.get("key_scope", "none")
        endpoint = spec.get("endpoint", tool_id)
        has_key = bool(step.get("idempotency_key"))

        mode = spec.get("explicit_mode")
        if mode == "UNKNOWN":
            return NormalizationOutcome(
                status="UNKNOWN",
                reason=f"Contract for '{tool_id}' explicitly marks protection UNKNOWN",
            )

        if mode in ("U", "G"):
            chosen_mode = mode
        elif key_scope == "shared_domain_effect" and has_key and within_dedup_window:
            chosen_mode = "G"
        elif (
            key_scope == "endpoint_request"
            and has_key
            and within_dedup_window
            and prior_endpoint == endpoint
            and spec.get("resumable_same_batch", False)
        ):
            chosen_mode = "G"
        else:
            # Cross-endpoint switch under endpoint-scoped keys, expired window, or missing key -> U
            chosen_mode = "U"

        u_set = frozenset(targets) if chosen_mode == "U" else frozenset()
        g_set = frozenset(targets) if chosen_mode == "G" else frozenset()
        normalized.append(
            ActionSpec(
                id=f"step{idx}_{tool_id}",
                U=u_set,
                G=g_set,
                extra_effects=extra_effects,
                cost=float(spec.get("cost", 1.0)),
                permission=spec.get("permission"),
            )
        )

    return NormalizationOutcome(status="OK", actions=tuple(normalized))


@dataclass(frozen=True)
class ObservationOutcome:
    status: str  # "OK" | "INVALID_EVIDENCE" | "PREEXISTING_VIOLATION" | "UNKNOWN"
    worlds: tuple[frozenset[str], ...] = field(default_factory=tuple)
    snapshot_id: str = ""
    reason: str = ""


def observe(
    effects: list[str] | tuple[str, ...],
    evidence: dict[str, Any],
    *,
    now_epoch_sec: float | None = None,
) -> ObservationOutcome:
    """Construct belief set B of worlds consistent with public completion/observation evidence."""
    effect_tuple = tuple(effects)
    effect_set = frozenset(effect_tuple)

    if not evidence.get("closed", False):
        return ObservationOutcome(
            status="UNKNOWN",
            reason="Prior attempt lacks verified termination/fencing proof (open history)",
        )
    if not evidence.get("trusted_source", True):
        return ObservationOutcome(
            status="UNKNOWN",
            reason="Closure receipt comes from an unverified source",
        )
    expires_at = evidence.get("expires_at_sec")
    if now_epoch_sec is not None and expires_at is not None and now_epoch_sec > float(expires_at):
        return ObservationOutcome(
            status="UNKNOWN",
            reason="Evidence or deduplication window has expired",
        )

    observed_counts: dict[str, int] = evidence.get("observed_counts", {})
    for eid, cnt in observed_counts.items():
        if eid not in effect_set:
            return ObservationOutcome(
                status="INVALID_EVIDENCE",
                reason=f"Observed effect '{eid}' is not in target set E",
            )
        if int(cnt) > 1:
            return ObservationOutcome(
                status="PREEXISTING_VIOLATION",
                reason=f"Effect '{eid}' already executed {cnt} times before recovery",
            )
        if int(cnt) < 0:
            return ObservationOutcome(
                status="INVALID_EVIDENCE",
                reason=f"Negative count {cnt} for effect '{eid}'",
            )

    must_have = set(evidence.get("confirmed_present", []))
    must_lack = set(evidence.get("confirmed_absent", []))
    for eid, cnt in observed_counts.items():
        if int(cnt) == 1:
            must_have.add(eid)
        elif int(cnt) == 0:
            must_lack.add(eid)

    if not must_have.issubset(effect_set) or not must_lack.issubset(effect_set):
        return ObservationOutcome(
            status="INVALID_EVIDENCE",
            reason="Confirmed present/absent effects reference unknown targets",
        )
    if must_have & must_lack:
        overlap = sorted(must_have & must_lack)
        return ObservationOutcome(
            status="INVALID_EVIDENCE",
            reason=f"Contradictory evidence on effects {overlap}",
        )

    exact_total = evidence.get("committed_count")
    min_total = evidence.get("min_committed", 0)
    max_total = evidence.get("max_committed", len(effect_tuple))
    if exact_total is not None:
        exact_k = int(exact_total)
        if exact_k < 0 or exact_k > len(effect_tuple):
            return ObservationOutcome(
                status="INVALID_EVIDENCE",
                reason=f"committed_count={exact_k} outside [0, {len(effect_tuple)}]",
            )
        min_total = max(min_total, exact_k)
        max_total = min(max_total, exact_k)

    explicit_worlds = evidence.get("candidate_worlds")
    candidate_list: list[frozenset[str]] = []
    if explicit_worlds is not None:
        seen: set[frozenset[str]] = set()
        for w in explicit_worlds:
            if len(w) != len(set(w)):
                return ObservationOutcome(
                    status="PREEXISTING_VIOLATION",
                    reason="Candidate world contains duplicate effect entries",
                )
            wf = frozenset(w)
            if not wf.issubset(effect_set):
                return ObservationOutcome(
                    status="INVALID_EVIDENCE",
                    reason="Candidate world references effect outside E",
                )
            if must_have.issubset(wf) and wf.isdisjoint(must_lack) and min_total <= len(wf) <= max_total:
                if wf not in seen:
                    seen.add(wf)
                    candidate_list.append(wf)
    else:
        free_effects = [e for e in effect_tuple if e not in must_have and e not in must_lack]
        base = frozenset(must_have)
        for r in range(len(free_effects) + 1):
            total_sz = len(base) + r
            if total_sz < min_total or total_sz > max_total:
                continue
            for combo in itertools.combinations(free_effects, r):
                candidate_list.append(base | frozenset(combo))

    if not candidate_list:
        return ObservationOutcome(
            status="INVALID_EVIDENCE",
            reason="No possible world satisfies all evidence constraints (empty belief set B)",
        )

    return ObservationOutcome(
        status="OK",
        worlds=tuple(candidate_list),
        snapshot_id=str(evidence.get("snapshot_id", "snap-0")),
    )
