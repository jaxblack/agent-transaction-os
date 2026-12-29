"""Automated verification of `paper/claims.csv` and manuscript reproducibility invariants."""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_claims_csv_links_to_real_proofs_tests_and_digests() -> None:
    claims_path = REPO_ROOT / "paper" / "claims.csv"
    assert claims_path.exists(), "Missing paper/claims.csv"

    metrics_sha = hashlib.sha256((REPO_ROOT / "results" / "metrics.json").read_bytes()).hexdigest()
    rq4_sha = hashlib.sha256((REPO_ROOT / "results" / "rq4_metrics.json").read_bytes()).hexdigest()
    all_tex = "\n".join(
        p.read_text(encoding="utf-8") for p in (REPO_ROOT / "paper" / "sections").glob("*.tex")
    )

    with claims_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert len(rows) >= 10
    for row in rows:
        loc = row["artifact_or_test_locator"]
        ev_type = row["evidence_type"]
        dig = row["data_sha256"]
        if "app:" in loc:
            label = loc.split("|")[0].strip()
            assert f"\\label{{{label}}}" in all_tex, f"Missing LaTeX proof label {label}"
        if ev_type in ("proof+test", "test", "benchmark_data", "probe_script"):
            assert dig == metrics_sha, f"Stale metrics.json SHA-256 in {row['claim_id']}"
        elif ev_type == "captured_llm_data":
            assert dig.startswith(rq4_sha), f"Stale rq4_metrics.json SHA-256 in {row['claim_id']}"
