# SPDX-License-Identifier: MIT
"""Domain dataclasses and API schemas for checkout fraud velocity scoring."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


@dataclass(frozen=True, slots=True)
class MerchantProfile:
    merchant_id: str
    merchant_name: str
    category_code: str
    base_risk_bps: int
    high_risk_country: bool
    avg_ticket_cents: int
    profile_blob: str = ""


@dataclass(frozen=True, slots=True)
class BlacklistEntry:
    card_hash: str
    reason: str
    severity: str
    added_at: datetime


@dataclass(frozen=True, slots=True)
class VelocityStats:
    cnt_5m: int
    sum_5m: int
    cnt_1h: int
    sum_1h: int
    cnt_24h: int
    sum_24h: int
    declined_24h: int
    chargeback_30d: int
    distinct_devices_24h: int
    distinct_ips_24h: int
    last_event_ts: datetime | None


@dataclass(frozen=True, slots=True)
class RiskDecision:
    risk_score: int
    risk_band: str
    decision: str
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AuditRecord:
    request_id: str
    merchant_id: str
    card_hash: str
    amount_cents: int
    risk_score: int
    risk_band: str
    decision: str
    reason_codes: str
    latency_ms: float
    evaluated_at: datetime


class ScoreRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    merchant_id: str = Field(min_length=1, max_length=64)
    card_hash: str = Field(min_length=1, max_length=128)
    device_fp: str = Field(min_length=1, max_length=128)
    ip_prefix: str = Field(min_length=1, max_length=64)
    amount_cents: int = Field(ge=1)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    event_ts: datetime | None = None


class ScoreResponse(BaseModel):
    request_id: str
    merchant_id: str
    card_hash: str
    amount_cents: int
    risk_score: int
    risk_band: str
    decision: str
    reason_codes: list[str]
    velocity: dict[str, Any]
    blacklisted: bool


class BlacklistUpsertRequest(BaseModel):
    card_hash: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="manual_risk_block", min_length=1, max_length=256)
    severity: str = Field(default="HARD", pattern="^(HARD|SOFT)$")
