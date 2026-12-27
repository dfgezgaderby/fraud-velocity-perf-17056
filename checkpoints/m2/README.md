# Checkpoint M2: Batched Indexed Velocity CTE & Connection Pool

Applies `m2.patch` (pooled `asyncpg` connections, composite `(merchant_id, card_hash, event_ts DESC)` index, and 1 batched SQL CTE) and verifies M1 + M2 tests (EXPLAIN Index Scan, <=1 SQL per score, live DB accuracy, p95 < 35 ms).
