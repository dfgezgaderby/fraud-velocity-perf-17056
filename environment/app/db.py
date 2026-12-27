# SPDX-License-Identifier: MIT
"""PostgreSQL connection management and runtime RSS telemetry (baseline: unpooled)."""

from __future__ import annotations

import json
import os
import resource
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg

DEFAULT_DSN = "postgresql://fraud:fraud_offline_dev@db:5432/fraud_lab"


def get_database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


def get_process_rss_mb() -> float:
    """Read current Linux process VmRSS in MiB (falls back to ru_maxrss)."""
    status_path = Path("/proc/self/status")
    if status_path.is_file():
        for line in status_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return round(int(parts[1]) / 1024.0, 2)
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


class DatabaseManager:
    """Baseline DB manager: opens a fresh unpooled asyncpg connection per operation."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or get_database_url()
        self.pooled = False
        self.connect_count = 0
        self.total_queries = 0

    async def start(self) -> None:
        """Initialize DB resources (baseline opens no pool)."""
        self.pooled = False

    async def close(self) -> None:
        """Close DB resources (baseline holds no pool)."""
        return None

    async def ensure_indexes(self) -> None:
        """Hook for idempotent index migrations (no-op in baseline)."""
        return None

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[asyncpg.Connection]:
        """Acquire a connection (baseline opens and closes a brand-new connection)."""
        self.connect_count += 1
        conn = await asyncpg.connect(self.dsn)
        try:
            yield conn
        finally:
            await conn.close()

    async def apply_schema(self, schema_path: Path) -> None:
        sql = schema_path.read_text(encoding="utf-8")
        async with self.acquire() as conn:
            await conn.execute(sql)

    async def explain_json(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        """Run EXPLAIN (ANALYZE, FORMAT JSON) and return decoded plan payload."""
        async with self.acquire() as conn:
            raw = await conn.fetchval(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", *args)
        return json.loads(raw) if isinstance(raw, str) else raw

    def stats(self) -> dict[str, Any]:
        return {
            "pooled": self.pooled,
            "connect_count": self.connect_count,
            "total_queries": self.total_queries,
        }
