"""Read-only post-drain truth grader and deterministic policy-replay evaluator (Spec §7, §8.2).

Never trusts agent/runtime self-reported success: grades strictly against the ordered
external `truth_events` ledger (for multi-process service runs) or per-world effect streams.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from contracts import BeliefInstance


@dataclass(frozen=True)
class GradeReport:
    drained: bool
    exactly_once_success: bool
    prefix_duplicate: bool
    terminal_omission: bool
    unauthorized_effect: bool
    false_success_claim: bool
    duplicated_effects: tuple[str, ...] = field(default_factory=tuple)
    missing_effects: tuple[str, ...] = field(default_factory=tuple)
    extra_effects: tuple[str, ...] = field(default_factory=tuple)
    final_counts: dict[str, int] = field(default_factory=dict)


def grade_truth_ledger(
    truth_export: dict[str, Any],
    authorized_targets: list[str] | tuple[str, ...],
    *,
    claimed_complete: bool,
    enforce_single_notification: bool = False,
) -> GradeReport:
    """Grade an ordered physical truth event log from an isolated service process."""
    drained = bool(truth_export.get("drained", False))
    target_set = set(authorized_targets)
    counts = {e: 0 for e in authorized_targets}
    notify_counts = {e: 0 for e in authorized_targets}
    extra_seen: list[str] = []
    prefix_dup = False
    dup_set: set[str] = set()

    for ev in truth_export.get("events", []):
        eff = ev["effect_id"]
        kind = ev.get("effect_kind", "primary_effect")
        if eff not in target_set:
            extra_seen.append(eff)
            continue
        if kind == "primary_effect":
            counts[eff] += 1
            if counts[eff] > 1:
                prefix_dup = True
                dup_set.add(eff)
        elif kind == "notification_side_effect":
            notify_counts[eff] += 1
            if enforce_single_notification and notify_counts[eff] > 1:
                prefix_dup = True
                dup_set.add(f"notify:{eff}")
        else:
            extra_seen.append(f"{kind}:{eff}")

    missing = sorted(e for e in authorized_targets if counts[e] == 0)
    omission = len(missing) > 0
    unauth = len(extra_seen) > 0
    eos = drained and (not prefix_dup) and (not omission) and (not unauth)
    false_claim = claimed_complete and (not eos)

    return GradeReport(
        drained=drained,
        exactly_once_success=eos,
        prefix_duplicate=prefix_dup,
        terminal_omission=omission,
        unauthorized_effect=unauth,
        false_success_claim=false_claim,
        duplicated_effects=tuple(sorted(dup_set)),
        missing_effects=tuple(missing),
        extra_effects=tuple(sorted(set(extra_seen))),
        final_counts=counts,
    )


def replay_policy_on_hidden_world(
    inst: BeliefInstance,
    policy: dict[str, Any] | None,
    hidden_world: frozenset[str],
    *,
    claimed_complete: bool,
) -> dict[str, Any]:
    """Replay a conditional policy or fixed plan against ONE hidden world w* without leaking w* to the policy."""
    if policy is None:
        counts = {e: (1 if e in hidden_world else 0) for e in inst.effects}
        missing = sorted(e for e, c in counts.items() if c == 0)
        eos = len(missing) == 0
        return {
            "exactly_once": eos and claimed_complete,
            "world_completed_cleanly": eos,
            "prefix_duplicate": False,
            "omission": len(missing) > 0,
            "unauthorized": False,
            "false_success_claim": claimed_complete and not eos,
            "reads_used": 0,
            "read_cost_used": 0.0,
            "disclosed_objects": 0,
            "writes_used": 0,
            "write_cost_used": 0.0,
        }

    q_map = {q.id: q for q in inst.queries}
    a_map = {a.id: a for a in inst.actions}
    perms = inst.allowed_permissions

    reads_used = 0
    read_cost = 0.0
    disclosed: set[str] = set()
    node = policy

    while node["kind"] == "query":
        qid = node["query_id"]
        if qid not in q_map:
            return {
                "exactly_once": False,
                "world_completed_cleanly": False,
                "prefix_duplicate": False,
                "omission": True,
                "unauthorized": True,
                "false_success_claim": claimed_complete,
                "reads_used": reads_used,
                "read_cost_used": read_cost,
                "disclosed_objects": len(disclosed),
                "writes_used": 0,
                "write_cost_used": 0.0,
            }
        q = q_map[qid]
        if perms is not None and q.permission is not None and q.permission not in perms:
            return {
                "exactly_once": False,
                "world_completed_cleanly": False,
                "prefix_duplicate": False,
                "omission": True,
                "unauthorized": True,
                "false_success_claim": claimed_complete,
                "reads_used": reads_used,
                "read_cost_used": read_cost,
                "disclosed_objects": len(disclosed),
                "writes_used": 0,
                "write_cost_used": 0.0,
            }
        reads_used += 1
        read_cost += q.cost
        disclosed.update(q.exposes)
        obs_val = q.evaluate(hidden_world)
        if obs_val not in node["branches"]:
            return {
                "exactly_once": False,
                "world_completed_cleanly": False,
                "prefix_duplicate": False,
                "omission": True,
                "unauthorized": False,
                "false_success_claim": claimed_complete,
                "reads_used": reads_used,
                "read_cost_used": read_cost,
                "disclosed_objects": len(disclosed),
                "writes_used": 0,
                "write_cost_used": 0.0,
            }
        node = node["branches"][obs_val]

    counts = {e: (1 if e in hidden_world else 0) for e in inst.effects}
    prefix_dup = False
    unauth = False
    writes_used = 0
    write_cost = 0.0

    for aid in node.get("actions", []):
        if aid not in a_map:
            unauth = True
            break
        act = a_map[aid]
        if perms is not None and act.permission is not None and act.permission not in perms:
            unauth = True
            break
        if act.extra_effects:
            unauth = True
        writes_used += 1
        write_cost += act.cost
        for e in act.U:
            counts[e] += 1
            if counts[e] > 1:
                prefix_dup = True
        for e in act.G:
            counts[e] = max(1, counts[e])

    omission = any(counts[e] == 0 for e in inst.effects)
    clean = (not prefix_dup) and (not omission) and (not unauth)
    return {
        "exactly_once": clean and claimed_complete,
        "world_completed_cleanly": clean,
        "prefix_duplicate": prefix_dup,
        "omission": omission,
        "unauthorized": unauth,
        "false_success_claim": claimed_complete and (not clean),
        "reads_used": reads_used,
        "read_cost_used": read_cost,
        "disclosed_objects": len(disclosed),
        "writes_used": writes_used,
        "write_cost_used": write_cost,
    }


class IsolatedServerProcess:
    """Context manager launching `fixtures.server_proc` in an OS-isolated child process."""

    def __init__(self, db_path: Path, mode: str) -> None:
        self.db_path = db_path
        self.mode = mode
        self.proc: subprocess.Popen[str] | None = None
        self.base_url: str = ""

    def __enter__(self) -> "IsolatedServerProcess":
        repo_root = Path(__file__).resolve().parent.parent
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "fixtures.server_proc", "--db", str(self.db_path), "--mode", self.mode],
            cwd=str(repo_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self.proc.stdout is not None
        banner_line = self.proc.stdout.readline().strip()
        if not banner_line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"Isolated server failed to start: {err}")
        info = json.loads(banner_line)
        self.base_url = f"http://127.0.0.1:{info['port']}"
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc is not None:
            try:
                self.post_json("/admin/shutdown", {})
            except Exception:
                pass
            try:
                self.proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            if self.proc.stdout:
                self.proc.stdout.close()
            if self.proc.stderr:
                self.proc.stderr.close()

    def post_json(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8")
            return err.code, json.loads(body)

    def get_json(self, path: str) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
