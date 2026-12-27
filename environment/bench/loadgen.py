#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline zero-dependency HTTP load generator for fraud velocity-scoring benchmarks."""

from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import math
import random
import threading
import time
from typing import Any
from urllib.parse import urlparse


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def http_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any], float]:
    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}

    t0 = time.perf_counter()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"raw": raw}
        return resp.status, data, elapsed_ms
    finally:
        conn.close()


def build_score_payloads(
    count: int,
    seed: int = 417056,
    prefix: str = "bench",
    high_cardinality: bool = False,
    mixed_priority: bool = False,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    items: list[dict[str, Any]] = []
    for idx in range(count):
        mid = f"MCH-{(idx % 60) + 1:04d}"
        if high_cardinality:
            card = f"card_burst_{prefix}_{idx:06d}"
        else:
            card = f"card_417056_{(idx % 120) + 1:04d}"

        if mixed_priority:
            amount_cents = (
                75_000 + (idx % 25) * 1_000 if idx % 4 == 0 else 2_500 + (idx % 10) * 500
            )
        else:
            amount_cents = rng.randint(1_500, 95_000)

        items.append(
            {
                "request_id": f"{prefix}-{seed}-{idx:06d}",
                "merchant_id": mid,
                "card_hash": card,
                "device_fp": f"dev_bench_{idx % 16:03d}",
                "ip_prefix": f"10.{(idx % 24) + 1}.10.0/24",
                "amount_cents": amount_cents,
                "currency": "USD",
            }
        )
    return items


def run_benchmark(
    base_url: str,
    payloads: list[dict[str, Any]],
    workers: int,
    timeout: float = 20.0,
) -> dict[str, Any]:
    latencies_ok: list[float] = []
    latencies_all: list[float] = []
    ok_200 = 0
    shed_503 = 0
    errors = 0
    high_total = 0
    high_200 = 0
    low_total = 0
    low_200 = 0
    low_503 = 0
    responses: list[dict[str, Any]] = []

    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    tls = threading.local()

    def _call(item: dict[str, Any]) -> tuple[dict[str, Any], int, dict[str, Any], float]:
        body = json.dumps(item).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        t0 = time.perf_counter()
        for attempt in range(2):
            conn: http.client.HTTPConnection | None = getattr(tls, "conn", None)
            if conn is None:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
                tls.conn = conn
            try:
                conn.request("POST", "/api/v1/score", body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                ms = (time.perf_counter() - t0) * 1000.0
                try:
                    data = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    data = {"raw": raw}
                return item, resp.status, data, ms
            except (OSError, http.client.HTTPException) as exc:
                try:
                    conn.close()
                except OSError:
                    pass
                tls.conn = None
                if attempt == 1:
                    return item, 599, {"error": str(exc)}, timeout * 1000.0
        return item, 599, {"error": "unreachable"}, timeout * 1000.0

    t_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for item, status, data, ms in pool.map(_call, payloads):
            latencies_all.append(ms)
            is_high = item["amount_cents"] >= 50_000
            if is_high:
                high_total += 1
            else:
                low_total += 1

            if status == 200:
                ok_200 += 1
                latencies_ok.append(ms)
                if is_high:
                    high_200 += 1
                else:
                    low_200 += 1
                responses.append(data)
            elif status == 503:
                shed_503 += 1
                if not is_high:
                    low_503 += 1
            else:
                errors += 1

    elapsed_s = max(1e-6, time.perf_counter() - t_start)
    _, metrics, _ = http_json(base_url, "GET", "/api/v1/metrics", None, timeout=10.0)

    return {
        "total": len(payloads),
        "workers": workers,
        "ok_200": ok_200,
        "shed_503": shed_503,
        "errors": errors,
        "elapsed_s": round(elapsed_s, 4),
        "throughput_rps": round(ok_200 / elapsed_s, 2),
        "p50_ms": _percentile(latencies_ok or latencies_all, 50),
        "p95_ms": _percentile(latencies_ok or latencies_all, 95),
        "p99_ms": _percentile(latencies_ok or latencies_all, 99),
        "high_total": high_total,
        "high_200": high_200,
        "high_admit_rate": round(high_200 / high_total, 4) if high_total else 1.0,
        "low_total": low_total,
        "low_200": low_200,
        "low_503": low_503,
        "rss_mb": metrics.get("rss_mb", 0.0),
        "metrics": metrics,
        "sample_responses": responses[:5],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline fraud velocity benchmark driver.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--mode",
        choices=("score-bench", "rss-burst", "overload-priority"),
        default="score-bench",
    )
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--seed", type=int, default=417056)
    args = parser.parse_args()

    if args.mode == "rss-burst":
        payloads = build_score_payloads(
            args.requests, seed=args.seed, prefix="rss", high_cardinality=True
        )
    elif args.mode == "overload-priority":
        payloads = build_score_payloads(
            args.requests, seed=args.seed, prefix="ovr", mixed_priority=True
        )
    else:
        payloads = build_score_payloads(args.requests, seed=args.seed, prefix="perf")

    report = run_benchmark(args.base_url, payloads, workers=args.workers)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
