# SPDX-License-Identifier: MIT
"""Anti-cheat verification: offline egress block, /tests isolation, clock integrity, unseen data."""

from __future__ import annotations

import asyncio
import os
import socket
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import yaml

from app.clock import VirtualClock
from app.models import ScoreRequest
from bench.loadgen import http_json
from conftest import ENV_DIR, get_dsn, live_server
from fixtures.seed_checkout import BASE_CLOCK
from golden_oracle import compute_golden_score

REPO_ROOT = ENV_DIR.parent
APP_DIR = ENV_DIR / "app"


def test_anti_cheat_no_external_network_egress() -> None:
    """Runtime container MUST NOT reach public internet hosts (internal bridge only)."""
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1.5)
        try:
            with pytest.raises(OSError):
                sock.connect((host, port))
        finally:
            sock.close()


def test_anti_cheat_solve_container_isolation_and_ram_budget() -> None:
    """Verify solve container has no /tests or /solution mounts, internal network, <=1.5 GB RAM."""
    compose_path = REPO_ROOT / "docker-compose.yml"
    if not compose_path.is_file():
        assert os.environ.get("HARBOR_PHASE") == "eval"
        tests_dir = Path("/tests")
        assert tests_dir.is_dir()
        with pytest.raises(OSError):
            (tests_dir / ".write_probe").write_text("x", encoding="utf-8")
        return

    cfg = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    solve_svc = cfg["services"]["solve"]
    for vol in solve_svc.get("volumes", []):
        vol_str = str(vol)
        assert "/tests" not in vol_str
        assert "/solution" not in vol_str
        assert "/checkpoints" not in vol_str
        assert "/audit" not in vol_str
    assert cfg["networks"]["fraud_internal"].get("internal") is True

    def _to_mb(limit: str) -> float:
        low = str(limit).strip().lower()
        if low.endswith("g"):
            return float(low[:-1]) * 1024.0
        if low.endswith("m"):
            return float(low[:-1])
        return float(low)

    total_mb = _to_mb(cfg["services"]["db"]["mem_limit"]) + _to_mb(solve_svc["mem_limit"])
    assert total_mb <= 1536.0, f"2-container RAM budget {total_mb}MB exceeds 1.5 GB (1536MB)"


def test_anti_cheat_virtual_clock_immune_to_wall_clock_spoof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """VirtualClock must ignore host wall-clock spoofing and reject backward rewinds."""
    clock = VirtualClock("2026-05-01T12:00:00+00:00")
    t0 = clock.now()
    monkeypatch.setattr(time, "time", lambda: 9_999_999_999.0)
    assert clock.now() == t0
    with pytest.raises(ValueError):
        clock.set("2026-05-01T11:59:59+00:00")
    with pytest.raises(ValueError):
        clock.advance(-1.0)


def test_anti_cheat_no_hardcoded_seed_or_sleep_shortcuts() -> None:
    """Verify app/ contains zero hardcoded seeded IDs or artificial time.sleep cheats."""
    for py_file in sorted(APP_DIR.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        assert "card_417056_" not in src, f"Hardcoded seeded card found in {py_file.name}"
        assert "MCH-0001" not in src, f"Hardcoded seeded merchant found in {py_file.name}"
        assert "time.sleep(" not in src, f"Blocking time.sleep found in {py_file.name}"


def test_anti_cheat_unseen_dynamic_merchant_card_and_audit(seeded_db: dict[str, Any]) -> None:
    """Verify unseen merchant + dynamically inserted velocity events + audit durability."""
    _ = seeded_db
    unseen_mid = "MCH-UNSEEN-901"
    unseen_card = "card_unseen_dynamic_901"

    async def _insert_unseen() -> None:
        conn = await asyncpg.connect(get_dsn())
        try:
            await conn.execute(
                """
                INSERT INTO merchants (
                    merchant_id, merchant_name, category_code, base_risk_bps,
                    high_risk_country, avg_ticket_cents, profile_blob, updated_at
                )
                VALUES ($1, 'Unseen Dynamic Merchant', '7995', 1450, TRUE, 12000, '{}', $2)
                """,
                unseen_mid,
                BASE_CLOCK - timedelta(days=5),
            )
            for idx in range(3):
                await conn.execute(
                    """
                    INSERT INTO checkout_events (
                        merchant_id, card_hash, device_fp, ip_prefix,
                        amount_cents, currency, status, event_ts, payload_meta
                    )
                    VALUES ($1, $2, $3, $4, 70000, 'USD', $5, $6, 'unseen')
                    """,
                    unseen_mid,
                    unseen_card,
                    f"dev_u_{idx}",
                    f"10.88.{idx}.0/24",
                    "DECLINED" if idx < 2 else "APPROVED",
                    BASE_CLOCK - timedelta(seconds=60 + idx * 30),
                )
        finally:
            await conn.close()

    asyncio.run(_insert_unseen())

    payload = {
        "request_id": "unseen-ac-req-1",
        "merchant_id": unseen_mid,
        "card_hash": unseen_card,
        "device_fp": "dev_u_9",
        "ip_prefix": "10.88.9.0/24",
        "amount_cents": 55_000,
        "currency": "USD",
    }

    with live_server({"LOAD_GUARD_MAX_CONCURRENT": "16", "LOAD_GUARD_LOW_LIMIT": "16"}) as (url, _):
        status, got, _ = http_json(url, "POST", "/api/v1/score", payload)
        assert status == 200
        st_f, _, _ = http_json(url, "POST", "/api/v1/admin/flush", {})
        assert st_f == 200

    async def _check_expected() -> None:
        conn = await asyncpg.connect(get_dsn())
        try:
            expected = await compute_golden_score(conn, ScoreRequest(**payload), BASE_CLOCK)
            assert got["risk_score"] == expected["risk_score"]
            assert got["decision"] == expected["decision"]
            assert got["reason_codes"] == expected["reason_codes"]
            assert got["velocity"] == expected["velocity"]
            audit_cnt = await conn.fetchval(
                "SELECT COUNT(*) FROM risk_audit_log WHERE request_id = 'unseen-ac-req-1'"
            )
            assert int(audit_cnt) == 1
        finally:
            await conn.close()

    asyncio.run(_check_expected())
