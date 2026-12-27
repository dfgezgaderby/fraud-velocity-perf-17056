# SPDX-License-Identifier: MIT
"""Priority concurrency load-shedding guard (baseline: unbounded pass-through)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.scorer import HIGH_VALUE_THRESHOLD_CENTS


class LoadShedError(Exception):
    """Raised when excess low-value traffic is shed under saturation."""


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return max(1, int(raw))


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return max(0.05, float(raw))


class PriorityLoadGuard:
    """Baseline pass-through guard: applies no concurrency limit and sheds zero excess."""

    def __init__(
        self,
        max_concurrent: int | None = None,
        low_value_limit: int | None = None,
        high_value_wait_s: float | None = None,
        high_value_threshold_cents: int = HIGH_VALUE_THRESHOLD_CENTS,
    ) -> None:
        self.max_concurrent = max_concurrent or _env_int("LOAD_GUARD_MAX_CONCURRENT", 16)
        default_low = min(self.max_concurrent, _env_int("LOAD_GUARD_LOW_LIMIT", 6))
        self.low_value_limit = (
            min(self.max_concurrent, low_value_limit)
            if low_value_limit is not None
            else default_low
        )
        self.high_value_wait_s = high_value_wait_s or _env_float("LOAD_GUARD_HIGH_WAIT_S", 2.5)
        self.high_value_threshold_cents = high_value_threshold_cents
        self.enabled = False
        self.in_flight = 0
        self.peak_in_flight = 0
        self.admitted_high = 0
        self.admitted_low = 0
        self.shed_low = 0
        self.shed_high = 0

    def is_high_value(self, amount_cents: int) -> bool:
        return amount_cents >= self.high_value_threshold_cents

    @asynccontextmanager
    async def acquire(self, amount_cents: int) -> AsyncIterator[str]:
        """Baseline: admits all traffic without shedding regardless of saturation."""
        tier = "high" if self.is_high_value(amount_cents) else "low"
        self.in_flight += 1
        if self.in_flight > self.peak_in_flight:
            self.peak_in_flight = self.in_flight
        if tier == "high":
            self.admitted_high += 1
        else:
            self.admitted_low += 1
        try:
            yield tier
        finally:
            self.in_flight -= 1

    def stats(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_concurrent": self.max_concurrent,
            "low_value_limit": self.low_value_limit,
            "high_value_threshold_cents": self.high_value_threshold_cents,
            "in_flight": self.in_flight,
            "peak_in_flight": self.peak_in_flight,
            "admitted_high": self.admitted_high,
            "admitted_low": self.admitted_low,
            "shed_low": self.shed_low,
            "shed_high": self.shed_high,
        }
