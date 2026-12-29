"""Verifier-first standalone tests (written and executed BEFORE `kernel/` exists)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from contracts import canonical_digest, load_k0_instance
from verifier import check_fixed_plan_per_world, verify_certificate

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
FUTURE_ISO = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()


def _cert_envelope(raw: dict, verdict: str, **extra) -> dict:
    base = {
        "schema": "atos.certificate.v1",
        "verdict": verdict,
        "instance_id": raw["id"],
        "instance_digest": canonical_digest(raw),
        "contract_version": raw.get("contract_version", "1.0.0"),
        "snapshot_id": raw.get("snapshot_id", "snap-0"),
        "grant_id": raw.get("grant_id", "grant-default"),
        "limits": raw["limits"],
        "epoch": raw.get("epoch", 1),
        "expires_at": FUTURE_ISO,
    }
    base.update(extra)
    return base


def test_t14_order_sensitivity_g_before_u_rejected_u_before_g_accepted() -> None:
    raw = json.loads((EXAMPLES / "t14_order_sensitivity.json").read_text(encoding="utf-8"))
    inst = load_k0_instance(raw)
    actions_map = {a.id: a for a in inst.actions}

    # G(a) then U(a,b) -> counts[a] goes 0 -> 1 -> 2 (REJECTED!)
    ok_bad, info_bad = check_fixed_plan_per_world(
        inst.effects, inst.worlds, actions_map, ["act_G_a", "act_U_ab"], write_limit=2
    )
    assert not ok_bad
    assert info_bad["kind"] == "prefix_duplicate"
    assert info_bad["effect"] == "a"

    # U(a,b) then G(a) when initially absent -> counts[a] goes 0 -> 1 -> max(1,1)=1 (ACCEPTED!)
    ok_good, info_good = check_fixed_plan_per_world(
        inst.effects, inst.worlds, actions_map, ["act_U_ab", "act_G_a"], write_limit=2
    )
    assert ok_good
    assert info_good["write_steps"] == 2


def test_three_way_handcrafted_read_certificate_and_branch_omission_rejection() -> None:
    raw = json.loads((EXAMPLES / "three-way.json").read_text(encoding="utf-8"))
    good_cert = _cert_envelope(
        raw,
        "READ",
        metrics={
            "worst_read_cost": 1.0,
            "worst_read_calls": 1,
            "worst_disclosed_objects": 1,
            "worst_write_cost": 1.0,
            "worst_write_steps": 1,
        },
        policy={
            "kind": "query",
            "query_id": "qa",
            "branches": {
                "true": {"kind": "plan", "actions": ["tb"]},
                "false": {"kind": "plan", "actions": ["ta"]},
            },
        },
    )
    res = verify_certificate(raw, good_cert)
    assert res.accepted, res.reason

    # T09: Missing branch `false` MUST be rejected
    missing_branch_cert = _cert_envelope(
        raw,
        "READ",
        policy={
            "kind": "query",
            "query_id": "qa",
            "branches": {
                "true": {"kind": "plan", "actions": ["tb"]},
            },
        },
    )
    res_missing = verify_certificate(raw, missing_branch_cert)
    assert not res_missing.accepted
    assert "omits realized observation branch" in res_missing.reason

    # T09: Payload modified after certificate issued MUST be rejected
    tampered_raw = dict(raw)
    tampered_raw["worlds"] = [["a"], ["b"]]
    res_tampered = verify_certificate(tampered_raw, good_cert)
    assert not res_tampered.accepted
    assert "instance_digest mismatch" in res_tampered.reason


def test_three_way_zero_reads_unsat_refutation_certificate() -> None:
    raw = json.loads((EXAMPLES / "three-way.json").read_text(encoding="utf-8"))
    raw["limits"] = {"reads": 0, "writes": 3}

    unsat_cert = _cert_envelope(
        raw,
        "UNSAT_BOUNDED",
        unsat_dag={
            "root": "n0",
            "nodes": {
                "n0": {
                    "worlds": [["a"], ["b"], ["c"]],
                    "reads_remaining": 0,
                    "write_refutation": {
                        "root": "w0",
                        "nodes": {
                            "w0": {
                                "missing_witness": {"world": ["a"], "effect": "b"},
                                "action_refutations": {
                                    "ta": {"reason": "duplicate", "world": ["a"], "effect": "a"},
                                    "tb": {"reason": "duplicate", "world": ["b"], "effect": "b"},
                                    "tc": {"reason": "duplicate", "world": ["c"], "effect": "c"},
                                },
                            }
                        },
                    },
                    "query_refutations": {},
                }
            },
        },
    )
    res = verify_certificate(raw, unsat_cert)
    assert res.accepted, res.reason


