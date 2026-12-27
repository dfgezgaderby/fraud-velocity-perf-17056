-- SPDX-License-Identifier: MIT
-- M2 SQL Index Migration: composite (merchant_id, card_hash, event_ts DESC) index

CREATE INDEX IF NOT EXISTS idx_checkout_events_mch_card_ts
    ON checkout_events (merchant_id, card_hash, event_ts DESC);

ANALYZE checkout_events;
