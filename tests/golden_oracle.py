# SPDX-License-Identifier: MIT
"""Independent SQL golden oracle and PostgreSQL EXPLAIN plan analyzer."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import asyncpg

from app.models import BlacklistEntry, MerchantProfile, ScoreRequest, VelocityStats
from app.scorer import compute_risk_score


def collect_plan_nodes(explain_payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recursively flatten all plan nodes from PostgreSQL EXPLAIN (FORMAT JSON)."""
    nodes: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        nodes.append(
            {
                "node_type": node.get("Node Type", ""),
                "relation": node.get("Relation Name", ""),
                "index_name": node.get("Index Name", ""),
                "actual_rows": node.get("Actual Rows", 0),
            }
        )
        for child in node.get("Plans", []):
            _walk(child)

    for top in explain_payload:
        plan = top.get("Plan")
        if isinstance(plan, dict):
            _walk(plan)
    return nodes


async def compute_golden_score(
    conn: asyncpg.Connection,
    req: ScoreRequest,
    as_of: datetime,
) -> dict[str, Any]:
    """Compute authoritative ground-truth score directly from Postgres tables."""
    m_row = await conn.fetchrow(
        """
        SELECT merchant_id, merchant_name, category_code, base_risk_bps,
               high_risk_country, avg_ticket_cents
        FROM merchants
        WHERE merchant_id = $1
        """,
        req.merchant_id,
    )
    if m_row is None:
        raise ValueError(f"Unknown merchant: {req.merchant_id}")
    merchant = MerchantProfile(
        merchant_id=m_row["merchant_id"],
        merchant_name=m_row["merchant_name"],
        category_code=m_row["category_code"],
        base_risk_bps=int(m_row["base_risk_bps"]),
        high_risk_country=bool(m_row["high_risk_country"]),
        avg_ticket_cents=int(m_row["avg_ticket_cents"]),
    )

    bl_row = await conn.fetchrow(
        "SELECT card_hash, reason, severity, added_at FROM card_blacklist WHERE card_hash = $1",
        req.card_hash,
    )
    blacklist = (
        BlacklistEntry(
            card_hash=bl_row["card_hash"],
            reason=bl_row["reason"],
            severity=bl_row["severity"],
            added_at=bl_row["added_at"],
        )
        if bl_row is not None
        else None
    )

    rows = await conn.fetch(
        """
        SELECT amount_cents, status, device_fp, ip_prefix, event_ts
        FROM checkout_events
        WHERE merchant_id = $1
          AND card_hash = $2
          AND event_ts <= $3::timestamptz
          AND event_ts >= $3::timestamptz - INTERVAL '30 days'
        """,
        req.merchant_id,
        req.card_hash,
        as_of,
    )

    cnt_5m = sum_5m = cnt_1h = sum_1h = cnt_24h = sum_24h = 0
    declined_24h = chargeback_30d = 0
    devices_24h: set[str] = set()
    ips_24h: set[str] = set()
    last_ts: datetime | None = None

    for r in rows:
        ts: datetime = r["event_ts"]
        delta_s = (as_of - ts).total_seconds()
        amt = int(r["amount_cents"])
        status = str(r["status"])
        if last_ts is None or ts > last_ts:
            last_ts = ts
        if status == "CHARGEBACK":
            chargeback_30d += 1
        if delta_s <= 86_400:
            cnt_24h += 1
            sum_24h += amt
            devices_24h.add(str(r["device_fp"]))
            ips_24h.add(str(r["ip_prefix"]))
            if status == "DECLINED":
                declined_24h += 1
        if delta_s <= 3_600:
            cnt_1h += 1
            sum_1h += amt
        if delta_s <= 300:
            cnt_5m += 1
            sum_5m += amt

    velocity = VelocityStats(
        cnt_5m=cnt_5m,
        sum_5m=sum_5m,
        cnt_1h=cnt_1h,
        sum_1h=sum_1h,
        cnt_24h=cnt_24h,
        sum_24h=sum_24h,
        declined_24h=declined_24h,
        chargeback_30d=chargeback_30d,
        distinct_devices_24h=len(devices_24h),
        distinct_ips_24h=len(ips_24h),
        last_event_ts=last_ts,
    )
    decision = compute_risk_score(req, merchant, blacklist, velocity)
    return {
        "risk_score": decision.risk_score,
        "risk_band": decision.risk_band,
        "decision": decision.decision,
        "reason_codes": list(decision.reason_codes),
        "blacklisted": blacklist is not None,
        "velocity": {
            "cnt_5m": cnt_5m,
            "sum_5m": sum_5m,
            "cnt_1h": cnt_1h,
            "sum_1h": sum_1h,
            "cnt_24h": cnt_24h,
            "sum_24h": sum_24h,
            "declined_24h": declined_24h,
            "chargeback_30d": chargeback_30d,
            "distinct_devices_24h": len(devices_24h),
            "distinct_ips_24h": len(ips_24h),
            "last_event_ts": last_ts.isoformat() if last_ts is not None else None,
        },
    }
