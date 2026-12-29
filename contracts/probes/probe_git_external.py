"""Executable black-box contract probe #3: External Open-Source Binary (`git update-ref`).

Executes real native `git` subprocesses against a fresh local repository to verify an
independently maintained external tool's atomic batch, CAS guard, and audit-log behavior:
1. `git update-ref --stdin` transactional batch: aborting mid-input commits 0 refs (all-or-nothing).
2. Per-ref `git update-ref -m "grant" refs/entitlements/<id> <oid>` (no old-oid CAS):
   after partial execution of A, B, blindly running all A..D leaves 4 refs at `<oid>`,
   but `.git/logs/refs/entitlements/A` has 2 reflog entries (audit side-effect duplication -> `U`).
3. Per-ref CAS `git update-ref -m "grant" refs/entitlements/<id> <oid> 0000...0000`:
   already-created refs A, B exit non-zero (`cannot lock ref ... reference already exists`)
   with ZERO duplicate reflog entries, while C, D are created cleanly (`G` under idempotent wrapper).
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _git(repo: Path, *args: str, stdin_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin_text,
        text=True,
        capture_output=True,
        check=check,
    )


def run_git_probe() -> dict[str, Any]:
    ver = subprocess.run(["git", "--version"], text=True, capture_output=True, check=True).stdout.strip()
    zero_oid = "0" * 40
    items = ["A", "B", "C", "D"]

    with tempfile.TemporaryDirectory(prefix="atos_git_probe_") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _git(repo, "config", "core.logAllRefUpdates", "always")
        _git(repo, "config", "user.name", "ATOS Probe")
        _git(repo, "config", "user.email", "probe@example.invalid")
        blob_oid = _git(repo, "hash-object", "-w", "--stdin", stdin_text="entitlement-v1\n").stdout.strip()

        # 1. Atomic `--stdin` transaction rollback on conflict/error
        # Pre-create conflict ref to force `--stdin` batch failure mid-stream
        _git(repo, "update-ref", "refs/atomic/conflict", blob_oid)
        stdin_cmds = "\n".join(
            [
                f"create refs/atomic/A {blob_oid}",
                f"create refs/atomic/B {blob_oid}",
                f"create refs/atomic/conflict {blob_oid}",  # Fails because it already exists!
            ]
        ) + "\n"
        proc_atomic = _git(repo, "update-ref", "--stdin", stdin_text=stdin_cmds, check=False)
        atomic_a_exists = _git(repo, "show-ref", "--verify", "refs/atomic/A", check=False).returncode == 0

        # 2A. Content-addressed same `blob_oid`: Git short-circuits no-op update -> G even without CAS!
        for item in items[:2]:
            _git(repo, "update-ref", "-m", f"grant:{item}", f"refs/same_blob/{item}", blob_oid)
        for item in items:
            _git(repo, "update-ref", "-m", f"grant:{item}", f"refs/same_blob/{item}", blob_oid)
        same_blob_reflog_counts = {}
        for item in items:
            log_file = repo / ".git" / "logs" / "refs" / "same_blob" / item
            same_blob_reflog_counts[item] = len(log_file.read_text(encoding="utf-8").splitlines())

        # 2B. Commit-envelope fallback (`commit-tree` mints distinct attempt commit OID without CAS) -> U!
        empty_tree = _git(repo, "mktree", stdin_text="").stdout.strip()
        for item in items[:2]:
            c_oid = _git(repo, "commit-tree", empty_tree, "-m", f"attempt1:{item}").stdout.strip()
            _git(repo, "update-ref", "-m", f"grant:{item}", f"refs/commit_env/{item}", c_oid)
        for item in items:
            c_oid = _git(repo, "commit-tree", empty_tree, "-m", f"attempt2:{item}").stdout.strip()
            _git(repo, "update-ref", "-m", f"grant:{item}", f"refs/commit_env/{item}", c_oid)
        commit_env_reflog_counts = {}
        for item in items:
            log_file = repo / ".git" / "logs" / "refs" / "commit_env" / item
            commit_env_reflog_counts[item] = len(log_file.read_text(encoding="utf-8").splitlines())

        # 3. CAS `<zero-oid>` guarded creation even with distinct `commit-tree` OIDs -> G!
        for item in items[:2]:
            c_oid = _git(repo, "commit-tree", empty_tree, "-m", f"attempt1:{item}").stdout.strip()
            _git(repo, "update-ref", "-m", f"grant:{item}", f"refs/cas/{item}", c_oid, zero_oid)
        for item in items:
            c_oid = _git(repo, "commit-tree", empty_tree, "-m", f"attempt2:{item}").stdout.strip()
            _git(
                repo,
                "update-ref",
                "-m",
                f"grant:{item}",
                f"refs/cas/{item}",
                c_oid,
                zero_oid,
                check=False,
            )
        cas_reflog_counts = {}
        for item in items:
            log_file = repo / ".git" / "logs" / "refs" / "cas" / item
            cas_reflog_counts[item] = len(log_file.read_text(encoding="utf-8").splitlines())

    return {
        "git_version": ver,
        "is_independent_open_source_tool": True,
        "stdin_atomic_batch": {
            "exit_code_on_conflict": proc_atomic.returncode,
            "partial_ref_A_leaked": atomic_a_exists,
        },
        "same_blob_oid_update_ref_surprise_positive_control": {
            "reflog_entry_counts": same_blob_reflog_counts,
            "noop_short_circuited_by_git": all(v == 1 for v in same_blob_reflog_counts.values()),
        },
        "commit_envelope_unconditional_fallback": {
            "reflog_entry_counts": commit_env_reflog_counts,
            "audit_log_duplicated": any(v > 1 for v in commit_env_reflog_counts.values()),
        },
        "cas_zero_oid_guarded_fallback": {
            "reflog_entry_counts": cas_reflog_counts,
            "exactly_once_across_all_items": all(v == 1 for v in cas_reflog_counts.values()),
        },
    }


if __name__ == "__main__":
    out = run_git_probe()
    print(json.dumps(out, indent=2, sort_keys=True))
    assert not out["stdin_atomic_batch"]["partial_ref_A_leaked"]
    assert out["same_blob_oid_update_ref_surprise_positive_control"]["noop_short_circuited_by_git"]
    assert out["commit_envelope_unconditional_fallback"]["audit_log_duplicated"]
    assert out["cas_zero_oid_guarded_fallback"]["exactly_once_across_all_items"]
