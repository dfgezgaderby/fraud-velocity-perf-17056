# SPDX-License-Identifier: MIT
"""Deterministic integer fraud risk scoring engine (100% golden parity contract)."""

from __future__ import annotations

from app.models import (
    BlacklistEntry,
    MerchantProfile,
    RiskDecision,
    ScoreRequest,
    VelocityStats,
)

HIGH_VALUE_THRESHOLD_CENTS = 50_000


def compute_risk_score(
    req: ScoreRequest,
    merchant: MerchantProfile,
    blacklist: BlacklistEntry | None,
    velocity: VelocityStats,
) -> RiskDecision:
    """Compute exact integer risk score (0..1000), risk band, decision, and reasons."""
    score = merchant.base_risk_bps // 10
    reasons: list[str] = []

    if blacklist is not None:
        if blacklist.severity == "HARD":
            score += 700
            reasons.append("BLACKLIST_HARD")
        else:
            score += 300
            reasons.append("BLACKLIST_SOFT")

    if velocity.cnt_5m >= 3:
        score += 180
        reasons.append("VEL_5M_COUNT")
    elif velocity.cnt_5m >= 1:
        score += 60
        reasons.append("VEL_5M_REPEAT")

    if velocity.sum_5m + req.amount_cents >= 200_000:
        score += 120
        reasons.append("VEL_5M_AMOUNT")

    if velocity.cnt_1h >= 6:
        score += 140
        reasons.append("VEL_1H_COUNT")

    if velocity.sum_1h + req.amount_cents >= 500_000:
        score += 110
        reasons.append("VEL_1H_AMOUNT")

    if velocity.cnt_24h >= 12:
        score += 90
        reasons.append("VEL_24H_COUNT")

    if velocity.declined_24h >= 2:
        score += 160
        reasons.append("DECLINE_SPIKE_24H")
    elif velocity.declined_24h == 1:
        score += 70
        reasons.append("PRIOR_DECLINE_24H")

    if velocity.chargeback_30d >= 1:
        score += 240
        reasons.append("PRIOR_CHARGEBACK_30D")

    if velocity.distinct_devices_24h >= 3:
        score += 110
        reasons.append("DEVICE_DISPERSION_24H")

    if velocity.distinct_ips_24h >= 3:
        score += 95
        reasons.append("IP_DISPERSION_24H")

    if merchant.avg_ticket_cents > 0 and req.amount_cents >= merchant.avg_ticket_cents * 4:
        score += 100
        reasons.append("HIGH_TICKET_RATIO")

    if merchant.high_risk_country and req.amount_cents >= HIGH_VALUE_THRESHOLD_CENTS:
        score += 80
        reasons.append("HIGH_RISK_GEO_HIGH_VALUE")

    clamped = min(1000, max(0, score))
    canonical_reasons = tuple(sorted(reasons))

    if clamped >= 700 or "BLACKLIST_HARD" in canonical_reasons:
        risk_band = "HIGH"
        decision = "BLOCK"
    elif clamped >= 400:
        risk_band = "MEDIUM"
        decision = "REVIEW"
    else:
        risk_band = "LOW"
        decision = "APPROVE"

    return RiskDecision(
        risk_score=clamped,
        risk_band=risk_band,
        decision=decision,
        reason_codes=canonical_reasons,
    )
