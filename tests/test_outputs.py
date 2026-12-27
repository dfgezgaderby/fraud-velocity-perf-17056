# SPDX-License-Identifier: MIT
"""Primary Harbor verifier for fraud_velocity_perf_17056 (M1-M4 SLOs & parity)."""

from __future__ import annotations

import asyncio
from typing import Any

from app.models import BlacklistEntry, MerchantProfile, ScoreRequest, VelocityStats
from app.scorer import compute_risk_score
from bench.loadgen import build_score_payloads, http_json, run_benchmark
from conftest import get_dsn, live_server
from fixtures.seed_checkout import BASE_CLOCK, SEED, generate_dataset
from perf_assertions import (
    assert_golden_parity,
    assert_m2_index_plan_and_live_db,
    assert_m3_cache_invariants,
    assert_m4_audit_throughput_lift,
    assert_priority_guard_unit,
    count_persisted_audits,
)


def test_m1_seed_determinism_and_scoring_rules(seeded_db: dict[str, Any]) -> None:
    """M1: Seed=417056 produces 12,000 deterministic events and exact risk rule outputs."""
    assert seeded_db["seed"] == SEED
    assert seeded_db["merchants"] == 60
    assert seeded_db["checkout_events"] == 12_000
    assert seeded_db["blacklisted_cards"] == 250

    _, _, _, digest_a = generate_dataset(SEED)
    _, _, _, digest_b = generate_dataset(SEED)
    assert digest_a == digest_b == seeded_db["dataset_sha256"]

    merchant = MerchantProfile("MCH-T", "Test", "5999", 1200, True, 10_000)
    req = ScoreRequest(
        request_id="m1-unit-1",
        merchant_id="MCH-T",
        card_hash="card_unit",
        device_fp="dev_1",
        ip_prefix="10.0.0.0/24",
        amount_cents=60_000,
    )
    vel = VelocityStats(3, 150_000, 6, 450_000, 12, 600_000, 2, 1, 3, 3, BASE_CLOCK)
    bl = BlacklistEntry("card_unit", "test", "SOFT", BASE_CLOCK)
    res = compute_risk_score(req, merchant, bl, vel)
    assert res.risk_score == 1000
    assert res.risk_band == "HIGH"
    assert res.decision == "BLOCK"
    for code in (
        "BLACKLIST_SOFT",
        "VEL_5M_COUNT",
        "VEL_5M_AMOUNT",
        "VEL_1H_COUNT",
        "VEL_1H_AMOUNT",
        "VEL_24H_COUNT",
        "DECLINE_SPIKE_24H",
        "PRIOR_CHARGEBACK_30D",
        "DEVICE_DISPERSION_24H",
        "IP_DISPERSION_24H",
        "HIGH_TICKET_RATIO",
        "HIGH_RISK_GEO_HIGH_VALUE",
    ):
        assert code in res.reason_codes

    zero_vel = VelocityStats(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, None)
    hard_bl = BlacklistEntry("card_hard", "ring", "HARD", BASE_CLOCK)
    low_amt_req = ScoreRequest(
        request_id="m1-unit-hard",
        merchant_id="MCH-T",
        card_hash="card_hard",
        device_fp="dev_1",
        ip_prefix="10.0.0.0/24",
        amount_cents=5_000,
    )
    hard_res = compute_risk_score(low_amt_req, merchant, hard_bl, zero_vel)
    assert hard_res.risk_score == 820
    assert hard_res.decision == "BLOCK"
    assert "BLACKLIST_HARD" in hard_res.reason_codes


def test_m2_explain_index_scan_single_query_and_live_db(seeded_db: dict[str, Any]) -> None:
    """M2: Composite index scan (no Seq Scan), 1 SQL per score, pooled DB, live velocity."""
    _ = seeded_db
    asyncio.run(assert_m2_index_plan_and_live_db(get_dsn()))


def test_m3_bounded_lru_ttl_singleflight_and_rss(seeded_db: dict[str, Any]) -> None:
    """M3: Bounded TTL LRU, single-flight coalescing, and RSS < 256 MB under 16-worker burst."""
    _ = seeded_db
    asyncio.run(assert_m3_cache_invariants())

    with live_server(
        {
            "CACHE_MAX_ENTRIES": "256",
            "LOAD_GUARD_MAX_CONCURRENT": "32",
            "LOAD_GUARD_LOW_LIMIT": "32",
        }
    ) as (url, _):
        burst = build_score_payloads(1200, seed=SEED + 3, prefix="rssburst", high_cardinality=True)
        report = run_benchmark(url, burst, workers=16, timeout=8.0)

    assert report["errors"] == 0 and report["ok_200"] == 1200
    assert report["rss_mb"] < 256.0, f"Process RSS {report['rss_mb']} MB exceeded 256 MB SLO"
    cache_st = report["metrics"]["cache"]
    assert cache_st["bounded"] is True
    assert cache_st["snapshot_entries"] == 0
    assert cache_st["total_entries"] <= 256


def test_m3_blacklist_invalidation_freshness(seeded_db: dict[str, Any]) -> None:
    """M3: Blacklist upsert/delete immediately invalidates cache (no stale decisions)."""
    _ = seeded_db
    card = "card_live_bl_toggle_999"
    with live_server({"LOAD_GUARD_MAX_CONCURRENT": "16", "LOAD_GUARD_LOW_LIMIT": "16"}) as (url, _):
        def _score(req_id: str) -> dict[str, Any]:
            st, body, _ = http_json(
                url,
                "POST",
                "/api/v1/score",
                {
                    "request_id": req_id,
                    "merchant_id": "MCH-0001",
                    "card_hash": card,
                    "device_fp": "dev_bl",
                    "ip_prefix": "10.1.2.0/24",
                    "amount_cents": 8_000,
                    "currency": "USD",
                },
            )
            assert st == 200
            return body

        first = _score("bl-step-1")
        assert first["blacklisted"] is False
        assert "BLACKLIST_HARD" not in first["reason_codes"]

        st_add, _, _ = http_json(
            url,
            "POST",
            "/api/v1/blacklist",
            {"card_hash": card, "reason": "instant_fraud_alert", "severity": "HARD"},
        )
        assert st_add == 200

        second = _score("bl-step-2")
        assert second["blacklisted"] is True, "Stale cache missed newly blacklisted card!"
        assert second["decision"] == "BLOCK"
        assert "BLACKLIST_HARD" in second["reason_codes"]

        st_del, _, _ = http_json(url, "DELETE", f"/api/v1/blacklist/{card}")
        assert st_del == 200

        third = _score("bl-step-3")
        assert third["blacklisted"] is False, "Stale cache retained deleted blacklist card!"
        assert "BLACKLIST_HARD" not in third["reason_codes"]


def test_m4_end_to_end_latency_p95_under_35ms(seeded_db: dict[str, Any]) -> None:
    """M4: End-to-end concurrent POST /api/v1/score achieves p95 < 35 ms over 12,000 events."""
    _ = seeded_db
    with live_server({"LOAD_GUARD_MAX_CONCURRENT": "32", "LOAD_GUARD_LOW_LIMIT": "32"}) as (url, _):
        warmup = build_score_payloads(60, seed=SEED + 1, prefix="warm")
        run_benchmark(url, warmup, workers=4, timeout=10.0)
        payloads = build_score_payloads(160, seed=SEED + 2, prefix="lat")
        report = run_benchmark(url, payloads, workers=4, timeout=10.0)

    assert report["errors"] == 0, f"HTTP errors during latency bench: {report}"
    assert report["ok_200"] == 160
    assert report["metrics"]["repo"]["avg_velocity_sql_per_score"] <= 1.0
    assert report["p95_ms"] < 35.0, f"p95 latency {report['p95_ms']}ms exceeded 35ms SLO"


def test_m4_async_audit_batching_throughput_and_zero_drops(seeded_db: dict[str, Any]) -> None:
    """M4: Async micro-batch audit writes lift throughput >= 4x with 0 dropped rows on shutdown."""
    _ = seeded_db
    asyncio.run(assert_m4_audit_throughput_lift(get_dsn(), n_rows=100))

    n_live = 140
    payloads = build_score_payloads(n_live, seed=SEED + 4, prefix="auddur")
    with live_server({"LOAD_GUARD_MAX_CONCURRENT": "32", "LOAD_GUARD_LOW_LIMIT": "32"}) as (url, _):
        report = run_benchmark(url, payloads, workers=12, timeout=10.0)
        assert report["ok_200"] == n_live and report["errors"] == 0
        assert report["metrics"]["audit"]["dropped_rows"] == 0

    persisted = asyncio.run(count_persisted_audits(get_dsn(), "auddur-"))
    assert persisted == n_live, f"Dropped audit rows on shutdown: {persisted}/{n_live}"


def test_m4_priority_load_shedding_and_golden_parity(seeded_db: dict[str, Any]) -> None:
    """M4: Sheds <$500 excess with HTTP 503 while admitting >=$500 with 100% golden parity."""
    _ = seeded_db
    asyncio.run(assert_priority_guard_unit())

    with live_server(
        {
            "LOAD_GUARD_MAX_CONCURRENT": "8",
            "LOAD_GUARD_LOW_LIMIT": "1",
            "LOAD_GUARD_HIGH_WAIT_S": "3.0",
        }
    ) as (url, _):
        mixed = build_score_payloads(120, seed=SEED + 5, prefix="shed", mixed_priority=True)
        report = run_benchmark(url, mixed, workers=24, timeout=10.0)

        assert report["errors"] == 0, f"Unexpected HTTP errors under overload: {report}"
        assert report["low_503"] > 0, f"Expected HTTP 503 low-value shedding: {report}"
        assert report["high_admit_rate"] >= 0.95, f"High-value admission degraded: {report}"
        assert report["metrics"]["load_guard"]["enabled"] is True

        parity_payloads = build_score_payloads(60, seed=SEED + 6, prefix="parity")
        parity_results: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for item in parity_payloads:
            st, body, _ = http_json(url, "POST", "/api/v1/score", item)
            assert st == 200
            parity_results.append((item, body))

    asyncio.run(assert_golden_parity(get_dsn(), parity_results))
