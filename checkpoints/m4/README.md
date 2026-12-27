# Checkpoint M4: Async Micro-Batch Audit Persistence & Priority Load-Shedding

Applies `m4.patch` (complete reference solution: M2 + M3 + async `executemany` audit micro-batching with graceful shutdown flush + semaphore priority load-shedding for `<$500` excess) and verifies the full `test_outputs.py` suite (100% SLOs + 100% golden parity).
