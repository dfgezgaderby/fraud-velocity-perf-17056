-- SPDX-License-Identifier: MIT
-- Baseline schema for Checkout Fraud Velocity-Scoring Service (seed=417056)
-- Intentionally omits composite (merchant_id, card_hash, event_ts DESC) index in baseline.

CREATE TABLE IF NOT EXISTS merchants (
    merchant_id TEXT PRIMARY KEY,
    merchant_name TEXT NOT NULL,
    category_code TEXT NOT NULL,
    base_risk_bps INTEGER NOT NULL,
    high_risk_country BOOLEAN NOT NULL DEFAULT FALSE,
    avg_ticket_cents BIGINT NOT NULL,
    profile_blob TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS checkout_events (
    event_id BIGSERIAL PRIMARY KEY,
    merchant_id TEXT NOT NULL REFERENCES merchants(merchant_id),
    card_hash TEXT NOT NULL,
    device_fp TEXT NOT NULL,
    ip_prefix TEXT NOT NULL,
    amount_cents BIGINT NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL,
    event_ts TIMESTAMPTZ NOT NULL,
    payload_meta TEXT NOT NULL
);

ALTER TABLE checkout_events ALTER COLUMN payload_meta SET STORAGE MAIN;

CREATE TABLE IF NOT EXISTS card_blacklist (
    card_hash TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    severity TEXT NOT NULL,
    added_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_audit_log (
    audit_id BIGSERIAL PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    merchant_id TEXT NOT NULL,
    card_hash TEXT NOT NULL,
    amount_cents BIGINT NOT NULL,
    risk_score INTEGER NOT NULL,
    risk_band TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason_codes TEXT NOT NULL,
    latency_ms DOUBLE PRECISION NOT NULL,
    evaluated_at TIMESTAMPTZ NOT NULL
);
