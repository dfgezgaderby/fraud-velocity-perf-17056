# fraud_velocity_perf_17056

Harbor B4 Ultra Long Horizon performance and capacity engineering benchmark task for a 2-container FastAPI + PostgreSQL 16 checkout fraud velocity-scoring service (`seed=417056`, 12,000 synthetic events).

## Quick Verification

```bash
sha256sum -c audit/SHA256SUMS
bash audit/verify_all.sh
```

## Layout

- `task.yaml`, `task.toml`, `instruction.md`: Harbor task metadata and agent instructions.
- `Dockerfile`, `docker-compose.yml`, `requirements.txt`, `requirements.lock`: offline 2-container runtime (`python:3.12-slim` + `postgres:16-alpine`, zero internet during evaluation, <=1.5 GB RAM).
- `environment/`: baseline service (`app/`), PostgreSQL schema (`db/schema.sql`), deterministic seeder (`fixtures/seed_checkout.py`), and offline benchmark driver (`bench/loadgen.py`).
- `solution/`: `solve.sh`, `reference.patch` (Oracle #1), and `alt_impl.patch` (Oracle #2, distinct valid implementation).
- `tests/`: `test_outputs.py` (SLO and correctness verifier) and `test_anti_cheat.py` (isolation and integrity verifier).
- `milestones/` and `checkpoints/m1..m4/`: DAG definition, trace log, and executable milestone checkpoints.
- `audit/`: master verifier (`verify_all.sh`), mutation suite (`run_mutants.py`, `mutant_catalog.py`), negative controls (`run_negative_controls.py`), reproducibility checker (`check_repro.py`), milestone validator (`verify_milestones.py`), and signed verification logs.
- `LICENSE`, `LICENSE_AND_PROVENANCE.md`: MIT license, AI training/evaluation grant, and SPDX provenance inventory.
