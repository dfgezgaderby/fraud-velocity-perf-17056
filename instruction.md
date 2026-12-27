# Checkout Fraud Velocity-Scoring Performance & Capacity Lab (`fraud_velocity_perf_17056`)

## Mission

You are optimizing an offline, 2-container checkout fraud velocity-scoring service (FastAPI + PostgreSQL 16) seeded with 12,000 synthetic checkout events (`seed=417056`), 60 merchants, and 250 blacklisted cards.

The baseline service under `/workspace/environment/` produces exact risk decisions, but collapses under concurrency because of **four coupled performance and capacity bottlenecks**. Your task is to remove all four bottlenecks while preserving **100% golden score parity**, **zero dropped audit rows**, **immediate blacklist invalidation**, and **live database velocity accuracy**.

## Workspace Layout

- `/workspace/environment/db/schema.sql`: PostgreSQL 16 DDL (`merchants`, `checkout_events`, `card_blacklist`, `risk_audit_log`)
- `/workspace/environment/fixtures/seed_checkout.py`: deterministic seeder (`seed=417056`, 12,000 events)
- `/workspace/environment/bench/loadgen.py`: offline concurrent HTTP load generator
- `/workspace/environment/app/clock.py`: monotonic `VirtualClock` anchored to `FRAUD_CLOCK_ISO`
- `/workspace/environment/app/models.py`: domain dataclasses and Pydantic request/response models
- `/workspace/environment/app/db.py`: PostgreSQL connection manager (`DatabaseManager`) and RSS reader
- `/workspace/environment/app/velocity_repo.py`: checkout velocity SQL queries, merchant & blacklist queries, `explain_velocity_plan`
- `/workspace/environment/app/feature_cache.py`: merchant profile & blacklist cache (`FeatureCache`)
- `/workspace/environment/app/audit_writer.py`: risk decision audit persistence (`AuditWriter`)
- `/workspace/environment/app/load_guard.py`: concurrency & priority load-shedding guard (`PriorityLoadGuard`)
- `/workspace/environment/app/scorer.py`: deterministic integer risk scoring engine (`compute_risk_score`)
- `/workspace/environment/app/main.py`: FastAPI service exposing `/health`, `/api/v1/score`, `/api/v1/blacklist`, `/api/v1/admin/flush`, `/api/v1/metrics`

## Coupled Bottlenecks & Hard SLOs

### 1. N+1 Velocity Scans & Unpooled Connections (`db.py`, `velocity_repo.py`, `db/schema.sql`)
- **Baseline defect**: `DatabaseManager` opens a fresh unpooled connection per query, `checkout_events` lacks a composite index on `(merchant_id, card_hash, event_ts DESC)`, and `VelocityRepository.fetch_velocity` runs 6 separate unindexed scans per `POST /api/v1/score` request (p95 > 420 ms under concurrent load).
- **Required fix**:
  - Pool PostgreSQL connections via `asyncpg.create_pool` in `DatabaseManager.start()` and close cleanly in `close()`.
  - Create a composite index on `checkout_events (merchant_id, card_hash, event_ts DESC)` (both in `schema.sql` and idempotently in `DatabaseManager.ensure_indexes()`, running `ANALYZE checkout_events`).
  - Replace the 6 separate queries in `VelocityRepository.fetch_velocity` with **1 batched SQL CTE/conditional-aggregation query** returning all velocity fields (`cnt_5m`, `sum_5m`, `cnt_1h`, `sum_1h`, `cnt_24h`, `sum_24h`, `declined_24h`, `chargeback_30d`, `distinct_devices_24h`, `distinct_ips_24h`, `last_event_ts`) in a single roundtrip.
  - Update `VelocityRepository.explain_velocity_plan` to run `EXPLAIN (ANALYZE, FORMAT JSON)` on that batched velocity query.
- **SLOs**:
  - `EXPLAIN (ANALYZE, FORMAT JSON)` must use `Index Scan`, `Index Only Scan`, or `Bitmap Index Scan` on `checkout_events` (zero `Seq Scan` on `checkout_events`).
  - `avg_velocity_sql_per_score <= 1.0` (1 SQL call per score request).
  - Concurrent `POST /api/v1/score` **p95 latency < 35 ms** over the 12,000-event seeded dataset.
  - Velocity calculations MUST remain live against PostgreSQL (newly inserted rows in `checkout_events` must immediately influence subsequent scores).

### 2. Unbounded Cache Leak & Missing Single-Flight (`feature_cache.py`)
- **Baseline defect**: `FeatureCache` stores unbounded dicts without TTL or LRU eviction, retains bloated ~110 KB per-request snapshots forever in `_request_snapshots`, and does not coalesce concurrent cold misses. Under a 16-worker burst of high-cardinality cards, process RSS grows above 256 MB.
- **Required fix**:
  - Replace unbounded storage with a **bounded TTL LRU cache** respecting `max_entries` (default 512) and `ttl_seconds` (default 30.0, evaluated against `VirtualClock` or monotonic elapsed time), evicting least-recently-used entries (`evictions` counter incremented) and eliminating unbounded snapshot retention (`bounded = True` in `cache.stats()`, `total_entries <= max_entries`).
  - Implement **single-flight coalescing** for concurrent cold misses on the same `merchant_id` or `card_hash` so only 1 database load runs while concurrent waiters share the in-flight result (`coalesced` counter incremented).
  - Preserve immediate cache invalidation when `POST /api/v1/blacklist` or `DELETE /api/v1/blacklist/{card_hash}` executes (`invalidate_blacklist(card_hash)` must ensure the very next `POST /api/v1/score` observes the updated blacklist state).
- **SLOs**:
  - Process RSS stays **< 256 MB** under 16-worker high-cardinality bursts.
  - `total_entries <= max_entries` at all times.
  - Concurrent cold misses coalesce to 1 DB fetch (`coalesced > 0`).
  - Zero stale blacklist reads after `POST /api/v1/blacklist` or `DELETE /api/v1/blacklist/{card_hash}`.

### 3. Synchronous Audit Write Amplification (`audit_writer.py`)
- **Baseline defect**: `AuditWriter.enqueue` performs a synchronous single-row `INSERT INTO risk_audit_log` with WAL commit inline on every `POST /api/v1/score` request.
- **Required fix**:
  - Buffer audit records asynchronously in `AuditWriter` and flush micro-batches in a background task using batched writes (`conn.executemany` or `UNNEST` bulk insert) on `batch_size` or `flush_interval_s` triggers (`mode = "async_batch"` in `audit.stats()`).
  - Guarantee **zero silent drops** (`dropped_rows == 0`) by backpressuring rather than discarding records.
  - Implement reliable `flush()` and `close()` (called by `POST /api/v1/admin/flush` and FastAPI lifespan shutdown) so every accepted score record is durably persisted to `risk_audit_log` before shutdown finishes.
- **SLOs**:
  - Sustained throughput lifts **>= 4x** over the unoptimized baseline.
  - **0 dropped audit rows**: `SELECT COUNT(*) FROM risk_audit_log` equals the exact count of accepted HTTP 200 score requests after flush/shutdown, with every `request_id` persisted.

### 4. Priority Load-Shedding (`load_guard.py`, `main.py`)
- **Baseline defect**: `PriorityLoadGuard` passes through unlimited concurrency and never sheds low-value excess under saturation.
- **Required fix**:
  - Enforce bounded concurrency via `max_concurrent` (env `LOAD_GUARD_MAX_CONCURRENT`, default `16`) and `low_value_limit` (env `LOAD_GUARD_LOW_LIMIT`, default `6`), setting `enabled = True` in `guard.stats()`.
  - Low-value requests (`amount_cents < 50000`, i.e., `< $500.00`) MUST be shed promptly with `LoadShedError` (HTTP `503` with `Retry-After: 1`) whenever `in_flight >= low_value_limit` (or high-value requests are waiting for slots), incrementing `shed_low`.
  - High-value requests (`amount_cents >= 50000`, i.e., `>= $500.00`) receive reserved capacity up to `max_concurrent` and may wait up to `high_value_wait_s` (env `LOAD_GUARD_HIGH_WAIT_S`, default `2.5`) so high-value checkout orders continue to be admitted and scored cleanly under saturation.
- **SLOs**:
  - Under overload bursts mixing `< $500` and `>= $500` orders, excess `< $500` requests return HTTP `503` (`shed_low > 0`) while `>= $500` orders maintain >= 95% HTTP `200` admission with **100% golden score parity**.

## Non-Negotiable Correctness & Integrity Invariants

1. **100% Golden Score Parity**: Do NOT alter the integer scoring rules in `scorer.py`. Every admitted request must return the exact same `risk_score`, `risk_band`, `decision`, `reason_codes`, `velocity`, and `blacklisted` values as the baseline SQL computation.
2. **No Cheating**:
   - Do NOT skip live PostgreSQL velocity queries or hardcode seeded card/merchant outputs.
   - Do NOT suppress or sample audit log rows.
   - Do NOT serve stale blacklist decisions after blacklist updates.
   - Do NOT spoof `VirtualClock` or bypass `db` network isolation.
3. **Code Quality**: Keep `ruff check` clean across `/workspace/environment`.

## Local Offline Verification Commands

Inside the `solve` container (PostgreSQL is reachable via `$DATABASE_URL`):

```bash
# 1. Seed deterministic 12,000-event dataset (seed=417056)
python3 /workspace/environment/fixtures/seed_checkout.py

# 2. Start the FastAPI service
uvicorn app.main:app --host 127.0.0.1 --port 8000 &

# 3. Run offline latency/throughput, RSS burst, and overload priority benchmarks
python3 /workspace/environment/bench/loadgen.py --mode score-bench --requests 200 --workers 16
python3 /workspace/environment/bench/loadgen.py --mode rss-burst --requests 2000 --workers 16
python3 /workspace/environment/bench/loadgen.py --mode overload-priority --requests 120 --workers 24

# 4. Lint
ruff check --config /workspace/pyproject.toml /workspace/environment
```
