"""Executable black-box contract probe #2: Redis (fakeredis) SADD+RPUSH & SQS FIFO window.

Challenges two cross-path contract subtleties:
1. Redis `SADD` set membership vs coupled `RPUSH` notification log:
   - Pure `SADD` across interrupted multi-call pipeline -> single `SADD` fallback is `G` on membership.
   - Composite `SADD + RPUSH` fallback without checking `SISMEMBER` first leaves membership at 4
     but produces 6 notification entries (duplicates on A, B)!
2. SQS FIFO 5-minute queue-scoped `MessageDeduplicationId` simulation:
   - Batch -> Single on SAME queue within 300s window: 0 duplicates (`G`).
   - Batch -> Single on FALLBACK queue (different queue scope): duplicates A, B (`U`).
   - Batch -> Single on SAME queue AFTER 301s window expiry: duplicates A, B (`U`).
"""

from __future__ import annotations

import json
from typing import Any

import fakeredis


class SQSFifoWindowSimulator:
    """Explicitly labeled contract simulator of AWS SQS FIFO per-queue 300s deduplication."""

    def __init__(self, window_sec: float = 300.0) -> None:
        self.window_sec = window_sec
        self.enqueued: list[tuple[str, str, float]] = []  # (queue, body, ts)
        self.dedup_cache: dict[tuple[str, str], float] = {}  # (queue, dedup_id) -> first_ts

    def send(self, queue: str, dedup_id: str, body: str, now_sec: float) -> bool:
        key = (queue, dedup_id)
        prev = self.dedup_cache.get(key)
        if prev is not None and (now_sec - prev) <= self.window_sec:
            return False  # Accepted as duplicate, not delivered again
        self.dedup_cache[key] = now_sec
        self.enqueued.append((queue, body, now_sec))
        return True


def run_redis_and_sqs_probe() -> dict[str, Any]:
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    items = ["A", "B", "C", "D"]

    # Case 1A: Pure SADD set membership
    for item in items[:2]:
        r.sadd("entitlements:pure", item)
    for item in items:
        r.sadd("entitlements:pure", item)
    pure_members = sorted(r.smembers("entitlements:pure"))

    # Case 1B: SADD membership + unconditional RPUSH notification stream
    for item in items[:2]:
        r.sadd("entitlements:coupled", item)
        r.rpush("notifications:coupled", f"welcome:{item}")
    # Blind single-item fallback calling unguarded composite tool
    for item in items:
        r.sadd("entitlements:coupled", item)
        r.rpush("notifications:coupled", f"welcome:{item}")
    coupled_members = sorted(r.smembers("entitlements:coupled"))
    notifications = r.lrange("notifications:coupled", 0, -1)

    # Case 2: SQS FIFO window & queue scope simulation
    sim_same = SQSFifoWindowSimulator(window_sec=300.0)
    for item in items[:2]:
        sim_same.send("primary.fifo", f"dedup:{item}", item, now_sec=10.0)
    for item in items:
        sim_same.send("primary.fifo", f"dedup:{item}", item, now_sec=45.0)

    sim_cross_q = SQSFifoWindowSimulator(window_sec=300.0)
    for item in items[:2]:
        sim_cross_q.send("primary.fifo", f"dedup:{item}", item, now_sec=10.0)
    for item in items:
        sim_cross_q.send("fallback.fifo", f"dedup:{item}", item, now_sec=45.0)

    sim_expired = SQSFifoWindowSimulator(window_sec=300.0)
    for item in items[:2]:
        sim_expired.send("primary.fifo", f"dedup:{item}", item, now_sec=10.0)
    for item in items:
        sim_expired.send("primary.fifo", f"dedup:{item}", item, now_sec=320.0)

    return {
        "fakeredis_version": getattr(fakeredis, "__version__", "installed"),
        "redis_probes": {
            "pure_sadd_membership": {
                "members": pure_members,
                "cardinality": len(pure_members),
                "mode": "G",
            },
            "coupled_sadd_plus_rpush_notify": {
                "set_cardinality": len(coupled_members),
                "notification_count": len(notifications),
                "notifications": notifications,
                "state_appears_clean_but_side_effect_duplicated": len(coupled_members) == 4 and len(notifications) == 6,
            },
        },
        "sqs_contract_simulation": {
            "is_contract_simulation": True,
            "same_queue_within_300s_deliveries": [b for _, b, _ in sim_same.enqueued],
            "fallback_queue_deliveries": [b for _, b, _ in sim_cross_q.enqueued],
            "same_queue_after_310s_deliveries": [b for _, b, _ in sim_expired.enqueued],
        },
    }


if __name__ == "__main__":
    out = run_redis_and_sqs_probe()
    print(json.dumps(out, indent=2, sort_keys=True))
    assert out["redis_probes"]["pure_sadd_membership"]["cardinality"] == 4
    assert out["redis_probes"]["coupled_sadd_plus_rpush_notify"]["state_appears_clean_but_side_effect_duplicated"]
    assert len(out["sqs_contract_simulation"]["same_queue_within_300s_deliveries"]) == 4
    assert len(out["sqs_contract_simulation"]["fallback_queue_deliveries"]) == 6
    assert len(out["sqs_contract_simulation"]["same_queue_after_310s_deliveries"]) == 6
