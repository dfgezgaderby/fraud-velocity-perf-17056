#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Reference oracle entrypoint for fraud_velocity_perf_17056.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK_DIR="${HARBOR_WORKSPACE:-/workspace}"
PATCH_FILE="${HARBOR_PATCH_FILE:-${SCRIPT_DIR}/reference.patch}"

if [[ ! -d "${WORK_DIR}/environment" ]]; then
  echo "ERROR: ${WORK_DIR}/environment does not exist" >&2
  exit 1
fi

if [[ ! -f "${PATCH_FILE}" ]]; then
  echo "ERROR: patch file not found: ${PATCH_FILE}" >&2
  exit 1
fi

cd "${WORK_DIR}"
patch -p1 --forward < "${PATCH_FILE}"

# Apply composite velocity index idempotently when Postgres is reachable
if [[ -n "${DATABASE_URL:-}" ]]; then
  PYTHONPATH="${WORK_DIR}/environment" python3 - <<'PY'
import asyncio
from app.db import DatabaseManager

async def _apply() -> None:
    db = DatabaseManager()
    try:
        await db.start()
        await db.ensure_indexes()
    except Exception:
        pass
    finally:
        await db.close()

asyncio.run(_apply())
PY
fi

echo "Applied $(basename "${PATCH_FILE}") cleanly to ${WORK_DIR}"
