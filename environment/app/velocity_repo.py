# SPDX-License-Identifier: MIT
"""Velocity, merchant profile, and blacklist data access (baseline: 6 N+1 scans)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.db import DatabaseManager
from app.models import BlacklistEntry, MerchantProfile, VelocityStats

SQL_SCAN_5M = """
SELECT COUNT(*)::INT AS cnt, COALESCE(SUM(amount_cents), 0)::BIGINT AS total
FROM checkout_events
WHERE merchant_id = $1
  AND card_hash = $2
  AND event_ts <= $3::timestamptz
  AND event_ts >= $3::timestamptz - INTERVAL '5 minutes'
"""

SQL_SCAN_1H = """
SELECT COUNT(*)::INT AS cnt, COALESCE(SUM(amount_cents), 0)::BIGINT AS total
FROM checkout_events
WHERE merchant_id = $1
  AND card_hash = $2
  AND event_ts <= $3::timestamptz
  AND event_ts >= $3::timestamptz - INTERVAL '1 hour'
"""

SQL_SCAN_24H = """
SELECT COUNT(*)::INT AS cnt, COALESCE(SUM(amount_cents), 0)::BIGINT AS total
FROM checkout_events
WHERE merchant_id = $1
  AND card_hash = $2
  AND event_ts <= $3::timestamptz
  AND event_ts >= $3::timestamptz - INTERVAL '24 hours'
"""

SQL_SCAN_DECLINED_24H = """
SELECT COUNT(*)::INT AS cnt
FROM checkout_events
WHERE merchant_id = $1
  AND card_hash = $2
  AND status = 'DECLINED'
  AND event_ts <= $3::timestamptz
  AND event_ts >= $3::timestamptz - INTERVAL '24 hours'
"""

SQL_SCAN_CHARGEBACK_30D = """
SELECT COUNT(*)::INT AS cnt
FROM checkout_events
WHERE merchant_id = $1
  AND card_hash = $2
  AND status = 'CHARGEBACK'
  AND event_ts <= $3::timestamptz
  AND event_ts >= $3::timestamptz - INTERVAL '30 days'
"""

SQL_SCAN_DISPERSION_AND_LAST = """
SELECT
    COUNT(DISTINCT device_fp) FILTER (
        WHERE event_ts >= $3::timestamptz - INTERVAL '24 hours'
    )::INT AS distinct_devices_24h,
    COUNT(DISTINCT ip_prefix) FILTER (
        WHERE event_ts >= $3::timestamptz - INTERVAL '24 hours'
    )::INT AS distinct_ips_24h,
    MAX(event_ts) AS last_event_ts
FROM checkout_events
WHERE merchant_id = $1
  AND card_hash = $2
  AND event_ts <= $3::timestamptz
  AND event_ts >= $3::timestamptz - INTERVAL '30 days'
"""


class VelocityRepository:
    """Repository for checkout velocity windows, merchant policies, and blacklists."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.velocity_requests = 0
        self.velocity_sql_calls = 0
        self.merchant_db_fetches = 0
        self.blacklist_db_fetches = 0

    async def fetch_velocity(
        self, merchant_id: str, card_hash: str, as_of: datetime
    ) -> VelocityStats:
        """Baseline N+1 implementation: runs 6 separate unindexed scans over checkout_events."""
        self.velocity_requests += 1

        async with self.db.acquire() as conn:
            r_5m = await conn.fetchrow(SQL_SCAN_5M, merchant_id, card_hash, as_of)
            self.velocity_sql_calls += 1
            self.db.total_queries += 1

        async with self.db.acquire() as conn:
            r_1h = await conn.fetchrow(SQL_SCAN_1H, merchant_id, card_hash, as_of)
            self.velocity_sql_calls += 1
            self.db.total_queries += 1

        async with self.db.acquire() as conn:
            r_24h = await conn.fetchrow(SQL_SCAN_24H, merchant_id, card_hash, as_of)
            self.velocity_sql_calls += 1
            self.db.total_queries += 1

        async with self.db.acquire() as conn:
            r_dec = await conn.fetchrow(SQL_SCAN_DECLINED_24H, merchant_id, card_hash, as_of)
            self.velocity_sql_calls += 1
            self.db.total_queries += 1

        async with self.db.acquire() as conn:
            r_cb = await conn.fetchrow(SQL_SCAN_CHARGEBACK_30D, merchant_id, card_hash, as_of)
            self.velocity_sql_calls += 1
            self.db.total_queries += 1

        async with self.db.acquire() as conn:
            r_disp = await conn.fetchrow(
                SQL_SCAN_DISPERSION_AND_LAST, merchant_id, card_hash, as_of
            )
            self.velocity_sql_calls += 1
            self.db.total_queries += 1

        return VelocityStats(
            cnt_5m=int(r_5m["cnt"]),
            sum_5m=int(r_5m["total"]),
            cnt_1h=int(r_1h["cnt"]),
            sum_1h=int(r_1h["total"]),
            cnt_24h=int(r_24h["cnt"]),
            sum_24h=int(r_24h["total"]),
            declined_24h=int(r_dec["cnt"]),
            chargeback_30d=int(r_cb["cnt"]),
            distinct_devices_24h=int(r_disp["distinct_devices_24h"]),
            distinct_ips_24h=int(r_disp["distinct_ips_24h"]),
            last_event_ts=r_disp["last_event_ts"],
        )

    async def explain_velocity_plan(
        self, merchant_id: str, card_hash: str, as_of: datetime
    ) -> list[dict[str, Any]]:
        """Return EXPLAIN (ANALYZE, FORMAT JSON) for the primary velocity SQL query."""
        return await self.db.explain_json(SQL_SCAN_5M, merchant_id, card_hash, as_of)

    async def fetch_merchant(self, merchant_id: str) -> MerchantProfile | None:
        self.merchant_db_fetches += 1
        self.db.total_queries += 1
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT merchant_id, merchant_name, category_code, base_risk_bps,
                       high_risk_country, avg_ticket_cents, profile_blob
                FROM merchants
                WHERE merchant_id = $1
                """,
                merchant_id,
            )
        if row is None:
            return None
        return MerchantProfile(
            merchant_id=row["merchant_id"],
            merchant_name=row["merchant_name"],
            category_code=row["category_code"],
            base_risk_bps=int(row["base_risk_bps"]),
            high_risk_country=bool(row["high_risk_country"]),
            avg_ticket_cents=int(row["avg_ticket_cents"]),
            profile_blob=str(row["profile_blob"]),
        )

    async def fetch_blacklist(self, card_hash: str) -> BlacklistEntry | None:
        self.blacklist_db_fetches += 1
        self.db.total_queries += 1
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT card_hash, reason, severity, added_at
                FROM card_blacklist
                WHERE card_hash = $1
                """,
                card_hash,
            )
        if row is None:
            return None
        return BlacklistEntry(
            card_hash=row["card_hash"],
            reason=row["reason"],
            severity=row["severity"],
            added_at=row["added_at"],
        )

    async def upsert_blacklist(
        self, card_hash: str, reason: str, severity: str, added_at: datetime
    ) -> BlacklistEntry:
        self.db.total_queries += 1
        async with self.db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO card_blacklist (card_hash, reason, severity, added_at)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (card_hash) DO UPDATE
                SET reason = EXCLUDED.reason,
                    severity = EXCLUDED.severity,
                    added_at = EXCLUDED.added_at
                """,
                card_hash,
                reason,
                severity,
                added_at,
            )
        return BlacklistEntry(
            card_hash=card_hash, reason=reason, severity=severity, added_at=added_at
        )

    async def delete_blacklist(self, card_hash: str) -> bool:
        self.db.total_queries += 1
        async with self.db.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM card_blacklist WHERE card_hash = $1", card_hash
            )
        return status.endswith(" 1")

    def stats(self) -> dict[str, Any]:
        avg_sql = (
            round(self.velocity_sql_calls / self.velocity_requests, 3)
            if self.velocity_requests
            else 0.0
        )
        return {
            "velocity_requests": self.velocity_requests,
            "velocity_sql_calls": self.velocity_sql_calls,
            "avg_velocity_sql_per_score": avg_sql,
            "merchant_db_fetches": self.merchant_db_fetches,
            "blacklist_db_fetches": self.blacklist_db_fetches,
        }
