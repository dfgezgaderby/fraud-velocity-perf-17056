#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Checkpoint M1 verifier: validates seed=417056 determinism, scoring rules, and baseline boundary.

set -euo pipefail

PROJECT="${COMPOSE_PROJECT_NAME:-ch17056}"
docker compose -p "${PROJECT}" up -d --wait db >/dev/null
docker compose -p "${PROJECT}" run --rm -T grader bash -c '
set -euo pipefail
pytest -q -o cache_dir=/tmp/pytest_cache /tests/test_outputs.py -k "test_m1_"
python3 - <<PY
import asyncio
from app.db import DatabaseManager
from app.velocity_repo import VelocityRepository
from fixtures.seed_checkout import BASE_CLOCK

async def _check() -> None:
    db = DatabaseManager()
    repo = VelocityRepository(db)
    await db.start()
    assert db.pooled is False, "M1 baseline must start unpooled"
    await repo.fetch_velocity("MCH-0001", "card_417056_0015", BASE_CLOCK)
    assert repo.velocity_sql_calls == 6, f"Expected 6 N+1 scans, got {repo.velocity_sql_calls}"
    print("M1 boundary check OK: unpooled DB + 6 N+1 velocity scans reproduced")

asyncio.run(_check())
PY
'
