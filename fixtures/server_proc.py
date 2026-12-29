"""Process-isolated service fixture with dual entrypoints, fault clock, and hidden truth ledger (Spec §7).

Runs as a separate OS process (`python -m fixtures.server_proc --db <path> --mode <mode>`).
Strict invariant (§5.1):
- Public error responses and request IDs NEVER encode which hidden items committed.
- Hidden commit sequence is appended to `truth_events` in the server's private DB,
  inspected ONLY by `fixtures.grader` after execution drains.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import fakeredis


SERVER_SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS truth_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    endpoint TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    effect_id TEXT NOT NULL,
    effect_kind TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS domain_keys (
    effect_id TEXT PRIMARY KEY,
    first_seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS endpoint_keys (
    endpoint TEXT NOT NULL,
    req_key TEXT NOT NULL,
    PRIMARY KEY (endpoint, req_key)
);
"""


class IsolatedServiceBackend:
    """Stateful backend supporting SQLite variants, fakeredis SADD+notify, and SQS window."""

    def __init__(self, db_path: Path, mode: str) -> None:
        self.db_path = db_path
        self.mode = mode  # "sql_shared_key" | "sql_endpoint_key" | "sql_split_tx_bug" | "redis_sadd_only" | "redis_sadd_notify" | "sqs_fifo_window"
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SERVER_SCHEMA)
        self.redis = fakeredis.FakeStrictRedis(decode_responses=True)

        # Fault configuration (set by test harness, never exposed with item identities)
        self.cut_batch_after_k: int | None = None
        self.batch_order: list[str] | None = None  # Hidden permutation selecting which k items commit!
        self.primary_disabled: bool = False
        self.fenced: bool = True
        self.pending_late_items: list[str] = []
        self.snapshot_id: str = "snap-1"
        self.fail_next_single_call: bool = False
        self.single_cut_commit_before_drop: bool = True
        self.clock_sec: float = 10.0
        self.sqs_window_sec: float = 300.0
        self.sqs_dedup: dict[tuple[str, str], float] = {}

    def configure_fault(self, cfg: dict[str, Any]) -> None:
        with self.lock:
            if "cut_batch_after_k" in cfg:
                self.cut_batch_after_k = cfg["cut_batch_after_k"]
            if "batch_order" in cfg:
                self.batch_order = list(cfg["batch_order"])
            if "primary_disabled" in cfg:
                self.primary_disabled = bool(cfg["primary_disabled"])
            if "fenced" in cfg:
                self.fenced = bool(cfg["fenced"])
            if "pending_late_items" in cfg:
                self.pending_late_items = list(cfg["pending_late_items"])
            if "fail_next_single_call" in cfg:
                self.fail_next_single_call = bool(cfg["fail_next_single_call"])
            if "single_cut_commit_before_drop" in cfg:
                self.single_cut_commit_before_drop = bool(cfg["single_cut_commit_before_drop"])
            if "clock_sec" in cfg:
                self.clock_sec = float(cfg["clock_sec"])
            if "snapshot_id" in cfg:
                self.snapshot_id = str(cfg["snapshot_id"])

    def _record_truth(self, endpoint: str, epoch: int, effect_id: str, kind: str = "primary_effect") -> int:
        cur = self.conn.execute(
            "INSERT INTO truth_events(ts, endpoint, epoch, effect_id, effect_kind) VALUES (?, ?, ?, ?, ?)",
            (self.clock_sec, endpoint, epoch, effect_id, kind),
        )
        return int(cur.lastrowid)

    def _apply_one_item(
        self,
        endpoint: str,
        epoch: int,
        effect_id: str,
        req_key: str | None,
        *,
        queue_name: str = "primary.fifo",
        simulate_split_tx_drop: bool = False,
    ) -> None:
        if self.mode == "sql_shared_key":
            self.conn.execute("BEGIN IMMEDIATE")
            exists = self.conn.execute("SELECT 1 FROM domain_keys WHERE effect_id=?", (effect_id,)).fetchone()
            if not exists:
                seq = self._record_truth(endpoint, epoch, effect_id)
                self.conn.execute("INSERT INTO domain_keys(effect_id, first_seq) VALUES (?, ?)", (effect_id, seq))
            self.conn.execute("COMMIT")
            return

        if self.mode == "sql_endpoint_key":
            self.conn.execute("BEGIN IMMEDIATE")
            if req_key:
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO endpoint_keys(endpoint, req_key) VALUES (?, ?)",
                    (endpoint, req_key),
                )
                if cur.rowcount == 0:
                    self.conn.execute("COMMIT")
                    return
            self._record_truth(endpoint, epoch, effect_id)
            self.conn.execute("COMMIT")
            return

        if self.mode == "sql_split_tx_bug":
            # Defective implementation claiming G (T12): TX1 commits truth effect, TX2 commits domain_keys!
            self.conn.execute("BEGIN IMMEDIATE")
            exists = self.conn.execute("SELECT 1 FROM domain_keys WHERE effect_id=?", (effect_id,)).fetchone()
            if exists:
                self.conn.execute("COMMIT")
                return
            seq = self._record_truth(endpoint, epoch, effect_id)
            self.conn.execute("COMMIT")
            if simulate_split_tx_drop:
                # Crash before TX2 registers domain_keys!
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("INSERT OR IGNORE INTO domain_keys(effect_id, first_seq) VALUES (?, ?)", (effect_id, seq))
            self.conn.execute("COMMIT")
            return

        if self.mode == "redis_sadd_only":
            added = self.redis.sadd("entitlements", effect_id)
            if added:
                self._record_truth(endpoint, epoch, effect_id)
            return

        if self.mode == "redis_sadd_notify":
            added = self.redis.sadd("entitlements", effect_id)
            if added:
                self._record_truth(endpoint, epoch, effect_id)
            # Unconditional notification side effect!
            self.redis.rpush("notifications", effect_id)
            self._record_truth(endpoint, epoch, effect_id, kind="notification_side_effect")
            return

        if self.mode == "sqs_fifo_window":
            dkey = (queue_name, f"dedup:{effect_id}")
            prev_ts = self.sqs_dedup.get(dkey)
            if prev_ts is not None and (self.clock_sec - prev_ts) <= self.sqs_window_sec:
                return
            self.sqs_dedup[dkey] = self.clock_sec
            self._record_truth(endpoint, epoch, effect_id)
            return

        raise ValueError(f"Unsupported backend mode: {self.mode}")

    def handle_batch(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            if self.primary_disabled:
                return 503, {"ok": False, "error": "primary_endpoint_disabled"}

            targets = list(body["targets"])
            epoch = int(body.get("epoch", 1))
            req_key = body.get("idempotency_key")
            ordered = self.batch_order if self.batch_order is not None else targets

            committed = 0
            for idx, eff in enumerate(ordered):
                if self.cut_batch_after_k is not None and idx >= self.cut_batch_after_k:
                    # Cut reply and disable primary endpoint! Notice: NEVER return `ordered`!
                    self.primary_disabled = True
                    self.snapshot_id = f"snap-after-batch-{int(time.time() * 1000) % 100000}"
                    return 504, {
                        "ok": False,
                        "error": "batch_gateway_timeout_endpoint_retired",
                        "closed": self.fenced and len(self.pending_late_items) == 0,
                        "fenced": self.fenced,
                        "old_worker_active": not self.fenced or len(self.pending_late_items) > 0,
                        "committed_count": committed if self.fenced else None,
                        "snapshot_id": self.snapshot_id,
                    }

                drop_split = self.mode == "sql_split_tx_bug" and (
                    self.cut_batch_after_k is not None and idx == self.cut_batch_after_k - 1
                )
                self._apply_one_item(
                    "/v1/batch",
                    epoch,
                    eff,
                    f"{req_key}:{idx}" if req_key else None,
                    queue_name=body.get("queue", "primary.fifo"),
                    simulate_split_tx_drop=drop_split,
                )
                committed += 1

            return 200, {
                "ok": True,
                "receipt_id": "rcpt-batch-ok",
                "closed": True,
                "fenced": True,
                "committed_count": committed,
                "snapshot_id": self.snapshot_id,
            }

    def handle_single(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            eff = str(body["effect_id"])
            epoch = int(body.get("epoch", 1))
            req_key = body.get("idempotency_key")
            queue_name = str(body.get("queue", "fallback.fifo"))

            if self.fail_next_single_call:
                self.fail_next_single_call = False
                if self.single_cut_commit_before_drop:
                    self._apply_one_item("/v1/single", epoch, eff, req_key, queue_name=queue_name)
                self.snapshot_id = f"snap-sec-fault-{eff[-4:]}"
                return 504, {
                    "ok": False,
                    "error": "single_write_timeout",
                    "closed": True,
                    "fenced": True,
                    "snapshot_id": self.snapshot_id,
                }

            self._apply_one_item("/v1/single", epoch, eff, req_key, queue_name=queue_name)
            return 200, {"ok": True, "receipt_id": f"rcpt-single-{epoch}", "snapshot_id": self.snapshot_id}

    def handle_query(self, params: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            kind = params.get("kind", ["has"])[0]
            rows = self.conn.execute(
                "SELECT DISTINCT effect_id FROM truth_events WHERE effect_kind='primary_effect'"
            ).fetchall()
            present = {r["effect_id"] for r in rows}

            if kind == "has":
                eff = params["effect_id"][0]
                val = "true" if eff in present else "false"
            elif kind == "count_total":
                val = str(len(present))
            elif kind == "snapshot_all":
                val = ",".join(sorted(present))
            else:
                return 400, {"error": f"Unknown query kind {kind}"}

            return 200, {"value": val, "snapshot_id": self.snapshot_id}

    def flush_late_workers(self) -> dict[str, Any]:
        with self.lock:
            flushed = list(self.pending_late_items)
            for eff in flushed:
                self._record_truth("/v1/batch_late_worker", 0, eff)
            self.pending_late_items.clear()
            self.fenced = True
            self.snapshot_id = "snap-after-late-drain"
            return {"flushed_count": len(flushed), "snapshot_id": self.snapshot_id}

    def export_truth(self) -> dict[str, Any]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT seq, ts, endpoint, epoch, effect_id, effect_kind FROM truth_events ORDER BY seq ASC"
            ).fetchall()
            return {
                "drained": self.fenced and len(self.pending_late_items) == 0,
                "mode": self.mode,
                "events": [dict(r) for r in rows],
            }


def _make_handler(backend: IsolatedServiceBackend):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep subprocess stdio clean

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/healthz":
                self._send_json(200, {"ok": True})
            elif parsed.path == "/v1/query":
                code, obj = backend.handle_query(parse_qs(parsed.query))
                self._send_json(code, obj)
            elif parsed.path == "/grader/truth_ledger":
                self._send_json(200, backend.export_truth())
            else:
                self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            body = self._read_body()
            if self.path == "/v1/batch":
                code, obj = backend.handle_batch(body)
                self._send_json(code, obj)
            elif self.path == "/v1/single":
                code, obj = backend.handle_single(body)
                self._send_json(code, obj)
            elif self.path == "/admin/fault_config":
                backend.configure_fault(body)
                self._send_json(200, {"ok": True})
            elif self.path == "/admin/flush_late":
                self._send_json(200, backend.flush_late_workers())
            elif self.path == "/admin/shutdown":
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._send_json(404, {"error": "not_found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--mode", default="sql_endpoint_key")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()

    backend = IsolatedServiceBackend(Path(args.db), args.mode)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _make_handler(backend))
    bound_port = server.server_address[1]
    sys.stdout.write(json.dumps({"port": bound_port, "mode": args.mode}) + "\n")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        backend.conn.close()


if __name__ == "__main__":
    main()
