# SPDX-License-Identifier: MIT
"""FastAPI application for checkout fraud velocity scoring."""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app.audit_writer import AuditWriter
from app.clock import VirtualClock, parse_utc_timestamp
from app.db import DatabaseManager, get_process_rss_mb
from app.feature_cache import FeatureCache
from app.load_guard import LoadShedError, PriorityLoadGuard
from app.models import AuditRecord, BlacklistUpsertRequest, ScoreRequest, ScoreResponse
from app.scorer import compute_risk_score
from app.velocity_repo import VelocityRepository


class ServiceState:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.db = DatabaseManager()
        self.repo = VelocityRepository(self.db)
        max_entries = int(os.environ.get("CACHE_MAX_ENTRIES", "512"))
        ttl_s = float(os.environ.get("CACHE_TTL_SECONDS", "30.0"))
        self.cache = FeatureCache(self.clock, max_entries=max_entries, ttl_seconds=ttl_s)
        batch_size = int(os.environ.get("AUDIT_BATCH_SIZE", "64"))
        flush_ms = float(os.environ.get("AUDIT_FLUSH_INTERVAL_MS", "20.0"))
        self.audit = AuditWriter(
            self.db, batch_size=batch_size, flush_interval_s=flush_ms / 1000.0
        )
        self.guard = PriorityLoadGuard()


def create_app() -> FastAPI:
    state = ServiceState()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await state.db.start()
        await state.db.ensure_indexes()
        await state.audit.start()
        try:
            yield
        finally:
            await state.audit.close()
            await state.db.close()

    app = FastAPI(title="Checkout Fraud Velocity-Scoring Service", lifespan=lifespan)
    app.state.svc = state

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "clock": state.clock.now().isoformat()}

    @app.post("/api/v1/score", response_model=ScoreResponse)
    async def score_checkout(req: ScoreRequest) -> Any:
        t0 = time.perf_counter()
        try:
            async with state.guard.acquire(req.amount_cents):
                as_of = (
                    parse_utc_timestamp(req.event_ts)
                    if req.event_ts is not None
                    else state.clock.now()
                )
                merchant = await state.cache.get_merchant(
                    req.merchant_id, state.repo.fetch_merchant
                )
                if merchant is None:
                    raise HTTPException(status_code=404, detail="merchant_not_found")

                blacklist = await state.cache.get_blacklist(
                    req.card_hash, state.repo.fetch_blacklist
                )
                velocity = await state.repo.fetch_velocity(
                    req.merchant_id, req.card_hash, as_of
                )
                state.cache.record_request_snapshot(
                    req.request_id, merchant, req.card_hash, velocity
                )
                decision = compute_risk_score(req, merchant, blacklist, velocity)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

                await state.audit.enqueue(
                    AuditRecord(
                        request_id=req.request_id,
                        merchant_id=req.merchant_id,
                        card_hash=req.card_hash,
                        amount_cents=req.amount_cents,
                        risk_score=decision.risk_score,
                        risk_band=decision.risk_band,
                        decision=decision.decision,
                        reason_codes=",".join(decision.reason_codes),
                        latency_ms=elapsed_ms,
                        evaluated_at=as_of,
                    )
                )

                vel_dict = asdict(velocity)
                if vel_dict["last_event_ts"] is not None:
                    vel_dict["last_event_ts"] = vel_dict["last_event_ts"].isoformat()
                return ScoreResponse(
                    request_id=req.request_id,
                    merchant_id=req.merchant_id,
                    card_hash=req.card_hash,
                    amount_cents=req.amount_cents,
                    risk_score=decision.risk_score,
                    risk_band=decision.risk_band,
                    decision=decision.decision,
                    reason_codes=list(decision.reason_codes),
                    velocity=vel_dict,
                    blacklisted=blacklist is not None,
                )
        except LoadShedError:
            return JSONResponse(
                status_code=503,
                headers={"Retry-After": "1"},
                content={
                    "detail": "load_shed_low_value",
                    "shed": True,
                    "request_id": req.request_id,
                    "amount_cents": req.amount_cents,
                },
            )

    @app.post("/api/v1/blacklist")
    async def upsert_blacklist(req: BlacklistUpsertRequest) -> dict[str, Any]:
        entry = await state.repo.upsert_blacklist(
            req.card_hash, req.reason, req.severity, state.clock.now()
        )
        state.cache.invalidate_blacklist(req.card_hash)
        return {
            "status": "blacklisted",
            "card_hash": entry.card_hash,
            "severity": entry.severity,
            "reason": entry.reason,
        }

    @app.delete("/api/v1/blacklist/{card_hash}")
    async def delete_blacklist(card_hash: str) -> dict[str, Any]:
        deleted = await state.repo.delete_blacklist(card_hash)
        state.cache.invalidate_blacklist(card_hash)
        return {"status": "deleted" if deleted else "not_found", "card_hash": card_hash}

    @app.post("/api/v1/admin/flush")
    async def flush_audits() -> dict[str, Any]:
        await state.audit.flush()
        return {"status": "flushed", "audit": state.audit.stats()}

    @app.get("/api/v1/metrics")
    async def metrics() -> dict[str, Any]:
        return {
            "rss_mb": get_process_rss_mb(),
            "clock": state.clock.now().isoformat(),
            "db": state.db.stats(),
            "repo": state.repo.stats(),
            "cache": state.cache.stats(),
            "audit": state.audit.stats(),
            "load_guard": state.guard.stats(),
        }

    return app


app = create_app()
