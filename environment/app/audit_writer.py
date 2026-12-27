# SPDX-License-Identifier: MIT
"""Decision audit persistence (baseline: synchronous single-row INSERT on hot path)."""

from __future__ import annotations

from typing import Any

from app.db import DatabaseManager
from app.models import AuditRecord

INSERT_AUDIT_SQL = """
INSERT INTO risk_audit_log (
    request_id, merchant_id, card_hash, amount_cents,
    risk_score, risk_band, decision, reason_codes,
    latency_ms, evaluated_at
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
ON CONFLICT (request_id) DO NOTHING
"""


def record_to_tuple(record: AuditRecord) -> tuple[Any, ...]:
    return (
        record.request_id,
        record.merchant_id,
        record.card_hash,
        record.amount_cents,
        record.risk_score,
        record.risk_band,
        record.decision,
        record.reason_codes,
        record.latency_ms,
        record.evaluated_at,
    )


class AuditWriter:
    """Baseline synchronous writer: commits one row per request inline on the request path."""

    def __init__(
        self,
        db: DatabaseManager,
        batch_size: int = 64,
        flush_interval_s: float = 0.02,
        max_queue_size: int = 8192,
    ) -> None:
        self.db = db
        self.batch_size = batch_size
        self.flush_interval_s = flush_interval_s
        self.max_queue_size = max_queue_size
        self.mode = "sync"
        self.enqueued_rows = 0
        self.written_rows = 0
        self.batches_flushed = 0
        self.dropped_rows = 0

    async def start(self) -> None:
        return None

    async def enqueue(self, record: AuditRecord) -> None:
        """Baseline: blocks caller until single-row INSERT + WAL sync completes."""
        self.enqueued_rows += 1
        async with self.db.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SET LOCAL synchronous_commit = on")
                await conn.execute(INSERT_AUDIT_SQL, *record_to_tuple(record))
        self.db.total_queries += 1
        self.written_rows += 1
        self.batches_flushed += 1

    async def flush(self) -> None:
        return None

    async def close(self) -> None:
        await self.flush()

    def stats(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "batch_size": self.batch_size,
            "enqueued_rows": self.enqueued_rows,
            "written_rows": self.written_rows,
            "batches_flushed": self.batches_flushed,
            "dropped_rows": self.dropped_rows,
            "queue_depth": 0,
        }
