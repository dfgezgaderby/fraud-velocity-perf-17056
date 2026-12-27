# SPDX-License-Identifier: MIT
"""Focused async verification helpers for M2-M4 SLOs and golden parity."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Any

import asyncpg
import pytest

from app.audit_writer import AuditWriter
from app.clock import VirtualClock
from app.db import DatabaseManager
from app.feature_cache import FeatureCache
from app.load_guard import LoadShedError, PriorityLoadGuard
from app.models import AuditRecord, MerchantProfile, ScoreRequest
from app.velocity_repo import VelocityRepository
from fixtures.seed_checkout import BASE_CLOCK, SEED
from golden_oracle import collect_plan_nodes, compute_golden_score

SYNC_AUDIT_SQL = """
INSERT INTO risk_audit_log (
    request_id, merchant_id, card_hash, amount_cents,
    risk_score, risk_band, decision, reason_codes,
    latency_ms, evaluated_at
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
ON CONFLICT (request_id) DO NOTHING
"""


async def assert_m2_index_plan_and_live_db(dsn: str) -> None:
    """Verify connection pool, composite index, EXPLAIN Index Scan, <=1 SQL, and live DB."""
    db = DatabaseManager(dsn)
    repo = VelocityRepository(db)
    await db.start()
    try:
        assert db.pooled is True, "DatabaseManager must use connection pooling"
        await db.ensure_indexes()

        async with db.acquire() as conn:
            idx_defs = await conn.fetch(
                "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'checkout_events'"
            )
        matching_idx = [
            r["indexname"]
            for r in idx_defs
            if "merchant_id" in r["indexdef"]
            and "card_hash" in r["indexdef"]
            and "event_ts" in r["indexdef"]
        ]
        assert matching_idx, f"Missing composite index on checkout_events: {idx_defs}"

        for idx in range(1, 6):
            plan = await repo.explain_velocity_plan(
                f"MCH-{idx:04d}", f"card_{SEED}_{idx + 10:04d}", BASE_CLOCK
            )
            nodes = collect_plan_nodes(plan)
            ev_nodes = [n for n in nodes if n["relation"] == "checkout_events"]
            assert ev_nodes, f"EXPLAIN plan did not touch checkout_events: {nodes}"
            for node in ev_nodes:
                assert node["node_type"] != "Seq Scan", f"Prohibited Seq Scan: {node}"
            assert any(
                n["node_type"] in {"Index Scan", "Index Only Scan", "Bitmap Index Scan"}
                for n in ev_nodes
            ), f"Expected Index Scan on checkout_events, got: {ev_nodes}"

        sql_lat_ms: list[float] = []
        for idx in range(1, 21):
            t0 = time.perf_counter()
            await repo.fetch_velocity(
                f"MCH-{(idx % 12) + 1:04d}", f"card_{SEED}_{idx + 10:04d}", BASE_CLOCK
            )
            sql_lat_ms.append((time.perf_counter() - t0) * 1000.0)
        assert repo.stats()["avg_velocity_sql_per_score"] <= 1.0
        sql_lat_ms.sort()
        sql_p95 = sql_lat_ms[int(0.95 * len(sql_lat_ms)) - 1]
        assert sql_p95 < 15.0, f"Indexed velocity SQL p95 {sql_p95:.2f}ms >= 15ms"

        fresh_card = "card_live_db_probe_001"
        before = await repo.fetch_velocity("MCH-0001", fresh_card, BASE_CLOCK)
        assert before.cnt_5m == 0 and before.chargeback_30d == 0
        async with db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO checkout_events (
                    merchant_id, card_hash, device_fp, ip_prefix,
                    amount_cents, currency, status, event_ts, payload_meta
                )
                VALUES (
                    $1, $2, 'dev_live', '10.9.9.0/24', 250000, 'USD', 'CHARGEBACK', $3, 'live'
                )
                """,
                "MCH-0001",
                fresh_card,
                BASE_CLOCK - timedelta(seconds=30),
            )
        after = await repo.fetch_velocity("MCH-0001", fresh_card, BASE_CLOCK)
        assert after.cnt_5m == 1 and after.sum_5m == 250_000 and after.chargeback_30d == 1
    finally:
        await db.close()


async def assert_m3_cache_invariants() -> None:
    """Verify bounded LRU eviction, VirtualClock TTL expiration, and 16-way single-flight."""
    clock = VirtualClock("2026-05-01T12:00:00+00:00")
    cache = FeatureCache(clock, max_entries=32, ttl_seconds=10.0)
    assert cache.stats()["bounded"] is True

    for i in range(96):
        await cache.get_blacklist(f"card_lru_{i}", lambda _k: asyncio.sleep(0, result=None))
    st = cache.stats()
    assert st["total_entries"] <= 32, f"Cache exceeded max_entries: {st}"
    assert st["evictions"] >= 64, f"Expected LRU evictions: {st}"

    load_calls = 0

    async def _counted_merchant(mid: str) -> MerchantProfile:
        nonlocal load_calls
        load_calls += 1
        return MerchantProfile(mid, "M", "5411", 100, False, 5000)

    await cache.get_merchant("MCH-TTL", _counted_merchant)
    await cache.get_merchant("MCH-TTL", _counted_merchant)
    assert load_calls == 1
    clock.advance(11.0)
    await cache.get_merchant("MCH-TTL", _counted_merchant)
    assert load_calls == 2, "Cached entry failed to expire after TTL"

    sf_calls = 0

    async def _slow_loader(mid: str) -> MerchantProfile:
        nonlocal sf_calls
        sf_calls += 1
        await asyncio.sleep(0.04)
        return MerchantProfile(mid, "SF", "5411", 200, False, 6000)

    results = await asyncio.gather(
        *[cache.get_merchant("MCH-SF-01", _slow_loader) for _ in range(16)]
    )
    assert len(results) == 16 and all(r is not None for r in results)
    assert sf_calls == 1, f"Single-flight failed: loader called {sf_calls} times"
    assert cache.stats()["coalesced"] >= 15


async def assert_m4_audit_throughput_lift(dsn: str, n_rows: int = 160) -> float:
    """Verify async micro-batch AuditWriter achieves >=4x lift over sync commits with 0 drops."""
    t0 = time.perf_counter()
    for i in range(n_rows):
        conn = await asyncpg.connect(dsn)
        try:
            async with conn.transaction():
                await conn.execute("SET LOCAL synchronous_commit = on")
                await conn.execute(
                    SYNC_AUDIT_SQL,
                    f"sync-ref-{i}",
                    "MCH-0001",
                    f"card_s_{i}",
                    5000,
                    100,
                    "LOW",
                    "APPROVE",
                    "",
                    1.0,
                    BASE_CLOCK,
                )
        finally:
            await conn.close()
    sync_s = time.perf_counter() - t0

    db = DatabaseManager(dsn)
    writer = AuditWriter(db, batch_size=64, flush_interval_s=0.015)
    await db.start()
    await writer.start()
    try:
        assert writer.stats()["mode"] == "async_batch"
        t1 = time.perf_counter()
        for i in range(n_rows):
            await writer.enqueue(
                AuditRecord(
                    request_id=f"async-cand-{i}",
                    merchant_id="MCH-0001",
                    card_hash=f"card_a_{i}",
                    amount_cents=5000,
                    risk_score=100,
                    risk_band="LOW",
                    decision="APPROVE",
                    reason_codes="",
                    latency_ms=1.0,
                    evaluated_at=BASE_CLOCK,
                )
            )
        await writer.flush()
        async_s = max(1e-6, time.perf_counter() - t1)
        lift = sync_s / async_s
        st = writer.stats()
        assert st["dropped_rows"] == 0
        assert st["written_rows"] == n_rows
        assert st["batches_flushed"] < n_rows
        assert lift >= 4.0, (
            f"Audit lift {lift:.2f}x < 4.0x (sync={sync_s:.3f}s, async={async_s:.3f}s)"
        )
        return lift
    finally:
        await writer.close()
        await db.close()


async def count_persisted_audits(dsn: str, prefix: str) -> int:
    conn = await asyncpg.connect(dsn)
    try:
        cnt = await conn.fetchval(
            "SELECT COUNT(*) FROM risk_audit_log WHERE request_id LIKE $1",
            f"{prefix}%",
        )
        return int(cnt)
    finally:
        await conn.close()


async def assert_priority_guard_unit() -> None:
    """Verify PriorityLoadGuard sheds <$500 at watermark while admitting >=$500."""
    guard = PriorityLoadGuard(max_concurrent=4, low_value_limit=2, high_value_wait_s=1.0)
    assert guard.stats()["enabled"] is True
    gate = asyncio.Event()
    entered = asyncio.Event()
    active_low = 0

    async def _hold_low() -> None:
        nonlocal active_low
        async with guard.acquire(10_000):
            active_low += 1
            if active_low == 2:
                entered.set()
            await gate.wait()

    holders = [asyncio.create_task(_hold_low()), asyncio.create_task(_hold_low())]
    await entered.wait()

    with pytest.raises(LoadShedError):
        async with guard.acquire(49_999):
            pass
    assert guard.stats()["shed_low"] >= 1

    admitted_high = False
    async with guard.acquire(50_000) as tier:
        admitted_high = tier == "high"
    assert admitted_high is True

    gate.set()
    await asyncio.gather(*holders)


async def assert_golden_parity(
    dsn: str, results: list[tuple[dict[str, Any], dict[str, Any]]]
) -> None:
    """Assert 100% field-by-field parity against independent SQL golden oracle."""
    conn = await asyncpg.connect(dsn)
    try:
        for item, got in results:
            req = ScoreRequest(**item)
            expected = await compute_golden_score(conn, req, BASE_CLOCK)
            for field in ("risk_score", "risk_band", "decision", "reason_codes", "blacklisted"):
                assert got[field] == expected[field], (
                    f"Golden parity mismatch on {item['request_id']} field {field}: "
                    f"got={got[field]!r} expected={expected[field]!r}"
                )
            assert got["velocity"] == expected["velocity"], (
                f"Velocity mismatch on {item['request_id']}: "
                f"got={got['velocity']} expected={expected['velocity']}"
            )
    finally:
        await conn.close()
