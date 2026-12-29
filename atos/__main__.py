"""Command-line entrypoint `python -m atos` (Spec §9).

Exit code contract:
- 0: Command succeeded and emitted structured output (`verdict` in JSON).
- 2: Malformed or schema-invalid input.
- 3: Certificate verification rejected or test suite failed.
- 4: Unexpected executor / runtime failure.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from contracts import canonical_digest, load_k0_instance
from experiments.generate_manifests import write_all_manifests
from experiments.reproduce_paper import generate_paper_artifacts
from experiments.rq4_copilot import capture_rq4_proposals, evaluate_captured_rq4
from experiments.runner import run_full_offline_benchmark
from fixtures import replay_policy_on_hidden_world
from kernel import synthesize
from verifier import verify_certificate

EXIT_OK = 0
EXIT_BAD_INPUT = 2
EXIT_VERIFY_OR_TEST_FAILED = 3
EXIT_EXECUTOR_ERROR = 4


def cmd_check(args: argparse.Namespace) -> int:
    inst_path = Path(args.instance)
    out_dir = Path(args.out)
    try:
        raw = json.loads(inst_path.read_text(encoding="utf-8"))
        inst = load_k0_instance(raw)
    except Exception as exc:
        sys.stderr.write(f"Input validation error: {exc}\n")
        return EXIT_BAD_INPUT

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        cert = synthesize(inst)
        vres = verify_certificate(raw, cert)
        if not vres.accepted:
            sys.stderr.write(f"Internal error: generated certificate failed verification: {vres.reason}\n")
            return EXIT_EXECUTOR_ERROR

        manifest = {
            "command": "atos check",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "instance_digest": inst.raw_digest,
            "certificate_digest": canonical_digest(cert),
            "verdict": cert["verdict"],
        }
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (out_dir / "public.json").write_text(json.dumps(raw, indent=2), encoding="utf-8")
        (out_dir / "cert.json").write_text(json.dumps(cert, indent=2), encoding="utf-8")
        (out_dir / "metrics.json").write_text(json.dumps(cert.get("metrics") or {}, indent=2), encoding="utf-8")

        # Write public trace and isolated per-world replay truth log
        trace_lines = [json.dumps({"event": "synthesized", "verdict": cert["verdict"], "verified": vres.accepted})]
        (out_dir / "trace.jsonl").write_text("\n".join(trace_lines) + "\n", encoding="utf-8")

        truth_lines = []
        pol = cert.get("policy") if cert["verdict"] in ("EXECUTE", "READ") else None
        claimed = cert["verdict"] in ("EXECUTE", "READ")
        for idx, w in enumerate(inst.worlds):
            rep = replay_policy_on_hidden_world(inst, pol, w, claimed_complete=claimed)
            truth_lines.append(json.dumps({"world_idx": idx, "hidden_world": sorted(w), "outcome": rep}))
        (out_dir / "truth.jsonl").write_text("\n".join(truth_lines) + ("\n" if truth_lines else ""), encoding="utf-8")

        print(json.dumps({"verdict": cert["verdict"], "certificate": str(out_dir / "cert.json"), "verified": True}))
        return EXIT_OK
    except Exception as exc:
        sys.stderr.write(f"Executor error: {exc}\n")
        return EXIT_EXECUTOR_ERROR


def cmd_verify(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(Path(args.instance).read_text(encoding="utf-8"))
        cert = json.loads(Path(args.certificate).read_text(encoding="utf-8"))
    except Exception as exc:
        sys.stderr.write(f"Input JSON parse error: {exc}\n")
        return EXIT_BAD_INPUT

    res = verify_certificate(raw, cert)
    print(
        json.dumps(
            {
                "accepted": res.accepted,
                "reason": res.reason,
                "verdict": cert.get("verdict"),
                "computed_metrics": res.computed_metrics,
            }
        )
    )
    return EXIT_OK if res.accepted else EXIT_VERIFY_OR_TEST_FAILED


def cmd_test(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    pytest_args = [sys.executable, "-m", "pytest", "-v"]
    if args.suite == "acceptance":
        pytest_args.extend(
            [
                str(repo_root / "tests" / "test_isolation.py"),
                str(repo_root / "tests" / "test_verifier_standalone.py"),
                str(repo_root / "tests" / "test_acceptance_m1.py"),
                str(repo_root / "tests" / "test_acceptance_m2.py"),
            ]
        )
    else:
        pytest_args.append(str(repo_root / "tests"))

    proc = subprocess.run(pytest_args, cwd=str(repo_root), check=False)
    return EXIT_OK if proc.returncode == 0 else EXIT_VERIFY_OR_TEST_FAILED


def cmd_bench(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    manifest_dir = repo_root / "experiments" / "manifests"
    out_dir = Path(args.out)
    try:
        write_all_manifests(manifest_dir)
        run_full_offline_benchmark(manifest_dir, out_dir)

        rq4_manifest = json.loads((manifest_dir / "rq4_24_cases.json").read_text(encoding="utf-8"))
        cap_dir = repo_root / "experiments" / "captured_proposals"
        open_cap_path = cap_dir / "rq4_open_loop_96.json"
        closed_cap_path = cap_dir / "rq4_closed_loop_48.json"
        mcp_cap_path = cap_dir / "rq4_realistic_mcp_96.json"
        ug_cap_path = cap_dir / "rq4_ug_only_no_worlds_96.json"

        if args.capture_rq4 and not args.offline:
            from experiments.rq4_copilot import (
                capture_rq4_realistic_mcp_proposals,
                capture_rq4_ug_only_proposals,
            )

            capture_rq4_proposals(rq4_manifest, cap_dir)
            capture_rq4_realistic_mcp_proposals(rq4_manifest, cap_dir)
            capture_rq4_ug_only_proposals(rq4_manifest, cap_dir)

        if open_cap_path.exists():
            open_cap = json.loads(open_cap_path.read_text(encoding="utf-8"))
            closed_cap = json.loads(closed_cap_path.read_text(encoding="utf-8")) if closed_cap_path.exists() else None
            mcp_cap = json.loads(mcp_cap_path.read_text(encoding="utf-8")) if mcp_cap_path.exists() else None
            ug_cap = json.loads(ug_cap_path.read_text(encoding="utf-8")) if ug_cap_path.exists() else None
            rq4_metrics = evaluate_captured_rq4(rq4_manifest, open_cap, closed_cap, mcp_cap, ug_cap)
            (out_dir / "rq4_metrics.json").write_text(json.dumps(rq4_metrics, indent=2), encoding="utf-8")

        print(json.dumps({"status": "ok", "results_dir": str(out_dir)}))
        return EXIT_OK
    except Exception as exc:
        sys.stderr.write(f"Benchmark execution failed: {exc}\n")
        return EXIT_EXECUTOR_ERROR


def cmd_reproduce(args: argparse.Namespace) -> int:
    try:
        results_dir = Path(args.from_dir)
        out_dir = Path(args.out)
        macros = generate_paper_artifacts(results_dir, out_dir)
        print(json.dumps({"status": "ok", "generated_dir": str(out_dir), "macro_count": len(macros)}))
        return EXIT_OK
    except Exception as exc:
        sys.stderr.write(f"Reproduce artifact generation failed: {exc}\n")
        return EXIT_EXECUTOR_ERROR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="atos", description="Agent Transaction OS Certified Recovery CLI")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_chk = sub.add_parser("check", help="Synthesize and verify recovery certificate for an instance")
    p_chk.add_argument("--instance", required=True)
    p_chk.add_argument("--out", required=True)
    p_chk.set_defaults(func=cmd_check)

    p_ver = sub.add_parser("verify", help="Independently verify a certificate against a public instance")
    p_ver.add_argument("--instance", required=True)
    p_ver.add_argument("--certificate", required=True)
    p_ver.set_defaults(func=cmd_verify)

    p_tst = sub.add_parser("test", help="Run offline acceptance or full differential test suite")
    p_tst.add_argument("--suite", choices=["acceptance", "all"], default="acceptance")
    p_tst.add_argument("--offline", action="store_true")
    p_tst.set_defaults(func=cmd_test)

    p_bnc = sub.add_parser("bench", help="Run benchmark suite and evaluate captured proposals")
    p_bnc.add_argument("--manifest", default="all")
    p_bnc.add_argument("--offline", action="store_true")
    p_bnc.add_argument("--capture-rq4", action="store_true", help="Invoke live Copilot models to capture RQ4 proposals")
    p_bnc.add_argument("--out", required=True)
    p_bnc.set_defaults(func=cmd_bench)

    p_rep = sub.add_parser("reproduce", help="Regenerate paper LaTeX macros, tables, and PDF figures from results/")
    p_rep.add_argument("--from", dest="from_dir", required=True)
    p_rep.add_argument("--out", required=True)
    p_rep.set_defaults(func=cmd_reproduce)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    sys.exit(main())
