# SPDX-License-Identifier: MIT
"""Shared pytest fixtures, clean DB reset/seeding, and live uvicorn launcher."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import asyncpg
import pytest

ENV_DIR = Path(os.environ.get("HARBOR_ENV_DIR", "/workspace/environment")).resolve()
if str(ENV_DIR) not in sys.path:
    sys.path.insert(0, str(ENV_DIR))

from bench.loadgen import http_json  # noqa: E402
from fixtures.seed_checkout import DEFAULT_DSN, seed_database  # noqa: E402


def get_dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def reset_and_seed_database(dsn: str) -> dict[str, Any]:
    """Drop all tables cleanly so prior index state never leaks across runs, then re-seed."""
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            "DROP TABLE IF EXISTS risk_audit_log, checkout_events, "
            "card_blacklist, merchants CASCADE"
        )
    finally:
        await conn.close()
    # Apply schema from active candidate ENV_DIR/db/schema.sql then seed
    schema_path = ENV_DIR / "db" / "schema.sql"
    conn2 = await asyncpg.connect(dsn)
    try:
        await conn2.execute(schema_path.read_text(encoding="utf-8"))
    finally:
        await conn2.close()
    return await seed_database(dsn, reset=True)


@pytest.fixture()
def seeded_db() -> dict[str, Any]:
    """Provide a fresh cleanly seeded Postgres database for the active candidate."""
    return asyncio.run(reset_and_seed_database(get_dsn()))


@contextmanager
def live_server(
    env_overrides: dict[str, str] | None = None,
) -> Iterator[tuple[str, subprocess.Popen[str]]]:
    """Launch uvicorn for ENV_DIR on an ephemeral localhost port with graceful SIGTERM."""
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ENV_DIR)
    env["DATABASE_URL"] = get_dsn()
    env.setdefault("FRAUD_CLOCK_ISO", "2026-05-01T12:00:00+00:00")
    if env_overrides:
        env.update(env_overrides)

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    log_fh = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        cwd=str(ENV_DIR),
        env=env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 15.0
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log_fh.seek(0)
            out = log_fh.read()
            log_fh.close()
            raise RuntimeError(f"uvicorn exited early ({proc.returncode}):\n{out}")
        try:
            status, _, _ = http_json(base_url, "GET", "/health", timeout=1.0)
            if status == 200:
                ready = True
                break
        except OSError:
            time.sleep(0.1)

    if not ready:
        proc.terminate()
        proc.wait(timeout=5)
        log_fh.seek(0)
        out = log_fh.read()
        log_fh.close()
        raise RuntimeError(f"uvicorn failed health check within 15s:\n{out}")

    try:
        yield base_url, proc
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        log_fh.close()
