# Checkpoint M3: Bounded TTL LRU Cache & Single-Flight Coalescing

Applies `m3.patch` (M2 + bounded `OrderedDict` TTL LRU, `asyncio.Future` single-flight coalescing, zero snapshot bloat, generation-guarded blacklist invalidation) and verifies M1 + M2 + M3 invariants (RSS < 256 MB, bounded entries, single-flight coalescing, instant blacklist invalidation).
