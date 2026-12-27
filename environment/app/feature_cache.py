# SPDX-License-Identifier: MIT
"""Merchant and blacklist feature cache (baseline: unbounded dict leak, no single-flight)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.clock import VirtualClock
from app.models import BlacklistEntry, MerchantProfile, VelocityStats

DEFAULT_MAX_ENTRIES = 512
DEFAULT_TTL_SECONDS = 30.0


class FeatureCache:
    """Baseline leaking cache: unbounded dicts, bloated snapshots, no TTL, no single-flight."""

    def __init__(
        self,
        clock: VirtualClock,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self.clock = clock
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._merchants: dict[str, MerchantProfile] = {}
        self._blacklist: dict[str, BlacklistEntry | None] = {}
        self._request_snapshots: dict[str, dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0
        self.coalesced = 0
        self.evictions = 0
        self.invalidations = 0

    async def get_merchant(
        self,
        merchant_id: str,
        loader: Callable[[str], Awaitable[MerchantProfile | None]],
    ) -> MerchantProfile | None:
        if merchant_id in self._merchants:
            self.hits += 1
            return self._merchants[merchant_id]
        self.misses += 1
        loaded = await loader(merchant_id)
        if loaded is not None:
            self._merchants[merchant_id] = loaded
        return loaded

    async def get_blacklist(
        self,
        card_hash: str,
        loader: Callable[[str], Awaitable[BlacklistEntry | None]],
    ) -> BlacklistEntry | None:
        if card_hash in self._blacklist:
            self.hits += 1
            return self._blacklist[card_hash]
        self.misses += 1
        loaded = await loader(card_hash)
        self._blacklist[card_hash] = loaded
        return loaded

    def record_request_snapshot(
        self,
        request_id: str,
        merchant: MerchantProfile,
        card_hash: str,
        velocity: VelocityStats,
    ) -> None:
        """Baseline leak: retains bloated per-request feature copies forever without eviction."""
        expanded_policy = (merchant.profile_blob or "x" * 4096) * 28
        self._request_snapshots[request_id] = {
            "merchant_id": merchant.merchant_id,
            "card_hash": card_hash,
            "cnt_24h": velocity.cnt_24h,
            "sum_24h": velocity.sum_24h,
            "expanded_policy": expanded_policy,
        }

    def invalidate_blacklist(self, card_hash: str) -> None:
        """Remove a single card_hash from the blacklist cache."""
        if card_hash in self._blacklist:
            del self._blacklist[card_hash]
            self.invalidations += 1

    def invalidate_all_blacklist(self) -> None:
        count = len(self._blacklist)
        self._blacklist.clear()
        self.invalidations += count

    def clear(self) -> None:
        self._merchants.clear()
        self._blacklist.clear()
        self._request_snapshots.clear()

    def stats(self) -> dict[str, Any]:
        total_entries = (
            len(self._merchants) + len(self._blacklist) + len(self._request_snapshots)
        )
        return {
            "bounded": False,
            "max_entries": self.max_entries,
            "ttl_seconds": self.ttl_seconds,
            "merchant_entries": len(self._merchants),
            "blacklist_entries": len(self._blacklist),
            "snapshot_entries": len(self._request_snapshots),
            "total_entries": total_entries,
            "hits": self.hits,
            "misses": self.misses,
            "coalesced": self.coalesced,
            "evictions": self.evictions,
            "invalidations": self.invalidations,
        }
