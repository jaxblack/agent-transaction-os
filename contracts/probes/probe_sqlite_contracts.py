"""Executable black-box contract probe #1: SQLite 3.49+ transactional & dedup variants.

Challenges four concrete SQL storage mechanisms under partial batch interruption:
1. Positive control (same-key resumable / shared per-item UNIQUE(tenant, effect_id)):
   batch interrupted at k=2 -> single-item fallback with shared domain key produces 0 duplicates.
2. Cross-path counterexample (endpoint-scoped HTTP Idempotency-Key UNIQUE(endpoint, req_key)):
   batch interrupted at k=2 -> switching to `/single` with fresh or batch key duplicates items 1..2.
3. Defective split-transaction `G` claim (ledger insert committed in TX1, dedup key in TX2):
   crash between TX1 and TX2 causes black-box probe to catch duplicate ledger row on retry (T12).
4. Negative control (single BEGIN IMMEDIATE batch transaction):
   interruption mid-loop rolls back entire batch; partial worlds cannot arise.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any


def run_sqlite_probe() -> dict[str, Any]:
    results: dict[str, Any] = {
        "engine": f"SQLite {sqlite3.sqlite_version}",
        "probes": {},
    }

    with tempfile.TemporaryDirectory(prefix="atos_sql_probe_") as tmp:
        db_path = Path(tmp) / "probe.db"

        # 1. Shared domain-key positive control
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE shared_ledger (seq INTEGER PRIMARY KEY AUTOINCREMENT, tenant TEXT, effect_id TEXT, payload TEXT, UNIQUE(tenant, effect_id))"
        )
        items = ["A", "B", "C", "D"]
        for i, item in enumerate(items):
            if i == 2:
                break  # Fault after 2 items committed
            with conn:
                conn.execute(
                    "INSERT INTO shared_ledger(tenant, effect_id, payload) VALUES (?, ?, ?) ON CONFLICT(tenant, effect_id) DO NOTHING",
                    ("t1", f"eff:{item}", "v1"),
                )
        # Switch to single-item fallback over all 4 items without reading
        for item in items:
            with conn:
                conn.execute(
                    "INSERT INTO shared_ledger(tenant, effect_id, payload) VALUES (?, ?, ?) ON CONFLICT(tenant, effect_id) DO NOTHING",
                    ("t1", f"eff:{item}", "v1"),
                )
        rows = conn.execute("SELECT effect_id, COUNT(*) FROM shared_ledger GROUP BY effect_id").fetchall()
        total_rows = conn.execute("SELECT COUNT(*) FROM shared_ledger").fetchone()[0]
        results["probes"]["shared_domain_key_positive_control"] = {
            "total_ledger_rows": total_rows,
            "per_effect_counts": dict(rows),
            "observed_mode_on_switch": "G",
            "duplicates_detected": any(c > 1 for _, c in rows),
        }

        # 2. Endpoint-scoped request key counterexample
        conn.execute("CREATE TABLE ep_keys (endpoint TEXT, req_key TEXT, PRIMARY KEY(endpoint, req_key))")
        conn.execute("CREATE TABLE ep_ledger (seq INTEGER PRIMARY KEY AUTOINCREMENT, effect_id TEXT)")
        for i, item in enumerate(items):
            if i == 2:
                break  # Non-atomic batch interrupted before batch req_key recorded
            with conn:
                conn.execute("INSERT INTO ep_ledger(effect_id) VALUES (?)", (f"eff:{item}",))
        # Fallback to `/single` endpoint with per-item HTTP Idempotency-Key
        for item in items:
            req_key = f"single-key-{item}"
            with conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO ep_keys(endpoint, req_key) VALUES (?, ?)",
                    ("/v1/single", req_key),
                )
                if cur.rowcount == 1:
                    conn.execute("INSERT INTO ep_ledger(effect_id) VALUES (?)", (f"eff:{item}",))
        ep_rows = conn.execute("SELECT effect_id, COUNT(*) FROM ep_ledger GROUP BY effect_id").fetchall()
        results["probes"]["endpoint_scoped_key_cross_path_counterexample"] = {
            "per_effect_counts": dict(ep_rows),
            "observed_mode_on_switch": "U",
            "duplicates_detected": any(c > 1 for _, c in ep_rows),
            "duplicated_effects": sorted(e for e, c in ep_rows if c > 1),
        }

        # 3. Split-transaction defective G implementation (T12)
        conn.execute("CREATE TABLE split_keys (effect_id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE split_ledger (seq INTEGER PRIMARY KEY AUTOINCREMENT, effect_id TEXT)")
        # Attempt 1 commits ledger row in TX1, crashes before TX2 records split_keys!
        with conn:
            conn.execute("INSERT INTO split_ledger(effect_id) VALUES (?)", ("eff:A",))
        # Simulated crash before TX2 -> Retry checks split_keys, sees missing, inserts again!
        with conn:
            already = conn.execute("SELECT 1 FROM split_keys WHERE effect_id = ?", ("eff:A",)).fetchone()
            if not already:
                conn.execute("INSERT INTO split_ledger(effect_id) VALUES (?)", ("eff:A",))
                conn.execute("INSERT INTO split_keys(effect_id) VALUES (?)", ("eff:A",))
        split_cnt = conn.execute("SELECT COUNT(*) FROM split_ledger WHERE effect_id = 'eff:A'").fetchone()[0]
        results["probes"]["split_tx_defective_guard_counterexample"] = {
            "claimed_mode": "G",
            "actual_mode_under_inter_tx_crash": "U",
            "eff_A_commit_count": split_cnt,
            "contract_falsified": split_cnt > 1,
        }

        # 4. Single-transaction atomic batch negative control
        conn.execute("CREATE TABLE atomic_ledger (seq INTEGER PRIMARY KEY AUTOINCREMENT, effect_id TEXT)")
        try:
            with conn:
                for i, item in enumerate(items):
                    if i == 2:
                        raise RuntimeError("Simulated mid-transaction abort after 2 inserts")
                    conn.execute("INSERT INTO atomic_ledger(effect_id) VALUES (?)", (f"eff:{item}",))
        except RuntimeError:
            pass
        atomic_cnt = conn.execute("SELECT COUNT(*) FROM atomic_ledger").fetchone()[0]
        results["probes"]["single_tx_atomic_negative_control"] = {
            "committed_after_mid_loop_abort": atomic_cnt,
            "partial_batch_possible": atomic_cnt not in (0, len(items)),
        }
        conn.close()

    return results


if __name__ == "__main__":
    out = run_sqlite_probe()
    print(json.dumps(out, indent=2, sort_keys=True))
    assert not out["probes"]["shared_domain_key_positive_control"]["duplicates_detected"]
    assert out["probes"]["endpoint_scoped_key_cross_path_counterexample"]["duplicates_detected"]
    assert out["probes"]["split_tx_defective_guard_counterexample"]["contract_falsified"]
    assert not out["probes"]["single_tx_atomic_negative_control"]["partial_batch_possible"]
