#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Deterministic synthetic checkout dataset generator and Postgres seeder (seed=417056)."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

SEED = 417056
MERCHANT_COUNT = 60
EVENT_COUNT = 12_000
CARD_COUNT = 600
BLACKLIST_COUNT = 250
BASE_CLOCK = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
DEFAULT_DSN = "postgresql://fraud:fraud_offline_dev@db:5432/fraud_lab"

CATEGORIES = ("5411", "5732", "5812", "5999", "4816", "7995")
CURRENCIES = ("USD", "EUR", "GBP")


def _deterministic_blob(seed_int: int, length: int) -> str:
    """Build deterministic high-entropy hex string so Postgres heap size is realistic."""
    chunks: list[str] = []
    block = 0
    while sum(len(c) for c in chunks) < length:
        digest = hashlib.sha256(f"{seed_int}:{block}".encode()).hexdigest()
        chunks.append(digest)
        block += 1
    return "".join(chunks)[:length]


def generate_dataset(
    seed: int = SEED,
    event_count: int = EVENT_COUNT,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]], str]:
    """Generate deterministic merchants, checkout_events, card_blacklist, and SHA-256 digest."""
    rng = random.Random(seed)
    merchants: list[tuple[Any, ...]] = []
    for i in range(1, MERCHANT_COUNT + 1):
        mid = f"MCH-{i:04d}"
        cat = CATEGORIES[(i - 1) % len(CATEGORIES)]
        base_risk_bps = rng.randint(80, 2600)
        high_risk = (i % 7) == 0
        avg_ticket = rng.randint(4_500, 42_000)
        policy_hex = _deterministic_blob(seed * 1000 + i, 3800)
        profile_blob = json.dumps(
            {
                "merchant_id": mid,
                "category": cat,
                "tier": (i % 4) + 1,
                "rules_digest": policy_hex,
            },
            separators=(",", ":"),
            sort_keys=True,
        )
        merchants.append(
            (
                mid,
                f"Synthetic Merchant {i:04d}",
                cat,
                base_risk_bps,
                high_risk,
                avg_ticket,
                profile_blob,
                BASE_CLOCK - timedelta(days=40),
            )
        )

    cards = [f"card_{seed}_{i:04d}" for i in range(1, CARD_COUNT + 1)]
    blacklist: list[tuple[Any, ...]] = []
    for idx in range(BLACKLIST_COUNT):
        card_hash = cards[idx]
        severity = "HARD" if idx % 3 != 0 else "SOFT"
        reason = "synthetic_chargeback_ring" if severity == "HARD" else "synthetic_velocity_watch"
        added_at = BASE_CLOCK - timedelta(hours=(idx % 72) + 1)
        blacklist.append((card_hash, reason, severity, added_at))

    # Pre-compute 256 deterministic non-repetitive telemetry blocks (~1500B each)
    # so 12,000 rows materialize cleanly and quickly with realistic ~22 MB Postgres heap size.
    telemetry_pool = [_deterministic_blob(seed * 10_000 + k, 1480) for k in range(256)]

    events: list[tuple[Any, ...]] = []
    for idx in range(event_count):
        if idx < 300:
            mid = f"MCH-{(idx % 12) + 1:04d}"
            card = cards[(idx % 40) + 10]
            offset_s = rng.randint(5, 280)
            status = "DECLINED" if idx % 5 == 0 else "APPROVED"
            dev = f"dev_{idx % 5:03d}"
            ip = f"10.{(idx % 8) + 1}.{(idx % 6) + 1}.0/24"
        elif idx < 900:
            mid = f"MCH-{(idx % 20) + 1:04d}"
            card = cards[(idx % 90) + 20]
            offset_s = rng.randint(301, 3550)
            status = "DECLINED" if idx % 7 == 0 else "APPROVED"
            dev = f"dev_{idx % 9:03d}"
            ip = f"10.{(idx % 16) + 1}.{(idx % 12) + 1}.0/24"
        else:
            mid = f"MCH-{rng.randint(1, MERCHANT_COUNT):04d}"
            card = cards[rng.randrange(CARD_COUNT)]
            offset_s = rng.randint(3600, 34 * 86_400)
            roll = rng.random()
            if roll < 0.03:
                status = "CHARGEBACK"
            elif roll < 0.14:
                status = "DECLINED"
            else:
                status = "APPROVED"
            dev = f"dev_{rng.randint(1, 240):04d}"
            ip = f"10.{rng.randint(1, 60)}.{rng.randint(1, 200)}.0/24"

        amount_cents = rng.randint(500, 125_000)
        currency = CURRENCIES[idx % len(CURRENCIES)]
        event_ts = BASE_CLOCK - timedelta(seconds=offset_s)
        meta = f"{idx:06d}:{telemetry_pool[idx & 255]}"
        events.append((mid, card, dev, ip, amount_cents, currency, status, event_ts, meta))

    digest = hashlib.sha256()
    for m in merchants:
        blob_hash = hashlib.sha256(m[6].encode()).hexdigest()
        digest.update(f"M|{m[0]}|{m[2]}|{m[3]}|{int(m[4])}|{m[5]}|{blob_hash}\n".encode())
    for b in blacklist:
        digest.update(f"B|{b[0]}|{b[1]}|{b[2]}|{b[3].isoformat()}\n".encode())
    for e in events:
        digest.update(
            f"E|{e[0]}|{e[1]}|{e[2]}|{e[3]}|{e[4]}|{e[5]}|{e[6]}|{e[7].isoformat()}|{e[8][:24]}\n".encode()
        )
    return merchants, events, blacklist, digest.hexdigest()


async def seed_database(dsn: str, reset: bool = True) -> dict[str, Any]:
    """Apply schema, optionally truncate tables, seed deterministic dataset, and ANALYZE."""
    merchants, events, blacklist, dataset_sha256 = generate_dataset()
    conn = await asyncpg.connect(dsn)
    try:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        await conn.execute(schema_sql)
        if reset:
            await conn.execute(
                "TRUNCATE TABLE risk_audit_log, checkout_events, card_blacklist, merchants "
                "RESTART IDENTITY CASCADE"
            )
        await conn.copy_records_to_table(
            "merchants",
            records=merchants,
            columns=[
                "merchant_id",
                "merchant_name",
                "category_code",
                "base_risk_bps",
                "high_risk_country",
                "avg_ticket_cents",
                "profile_blob",
                "updated_at",
            ],
        )
        await conn.copy_records_to_table(
            "card_blacklist",
            records=blacklist,
            columns=["card_hash", "reason", "severity", "added_at"],
        )
        await conn.copy_records_to_table(
            "checkout_events",
            records=events,
            columns=[
                "merchant_id",
                "card_hash",
                "device_fp",
                "ip_prefix",
                "amount_cents",
                "currency",
                "status",
                "event_ts",
                "payload_meta",
            ],
        )
        await conn.execute("ANALYZE merchants; ANALYZE card_blacklist; ANALYZE checkout_events;")
        ev_cnt = await conn.fetchval("SELECT COUNT(*) FROM checkout_events")
        m_cnt = await conn.fetchval("SELECT COUNT(*) FROM merchants")
        bl_cnt = await conn.fetchval("SELECT COUNT(*) FROM card_blacklist")
    finally:
        await conn.close()

    return {
        "seed": SEED,
        "merchants": int(m_cnt),
        "checkout_events": int(ev_cnt),
        "blacklisted_cards": int(bl_cnt),
        "dataset_sha256": dataset_sha256,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed synthetic checkout events (seed=417056).")
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", DEFAULT_DSN))
    parser.add_argument("--no-reset", action="store_true")
    args = parser.parse_args()
    summary = asyncio.run(seed_database(args.dsn, reset=not args.no_reset))
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
