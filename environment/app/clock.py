# SPDX-License-Identifier: MIT
"""Deterministic monotonic VirtualClock immune to host wall-clock spoofing."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

DEFAULT_CLOCK_ISO = "2026-05-01T12:00:00+00:00"


def parse_utc_timestamp(raw: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp or aware datetime normalized to UTC."""
    if isinstance(raw, datetime):
        dt = raw
    else:
        cleaned = raw.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class VirtualClock:
    """Monotonic logical clock anchored to FRAUD_CLOCK_ISO."""

    def __init__(self, initial_iso: str | None = None) -> None:
        raw = initial_iso or os.environ.get("FRAUD_CLOCK_ISO", DEFAULT_CLOCK_ISO)
        self._origin = parse_utc_timestamp(raw)
        self._current = self._origin

    def now(self) -> datetime:
        """Return the current logical UTC timestamp."""
        return self._current

    def elapsed_seconds(self) -> float:
        """Return non-negative logical seconds elapsed since clock origin."""
        return (self._current - self._origin).total_seconds()

    def advance(self, seconds: float) -> datetime:
        """Advance virtual time forward; negative deltas are rejected."""
        if seconds < 0:
            raise ValueError(f"VirtualClock cannot move backward by {seconds}s")
        self._current = self._current + timedelta(seconds=seconds)
        return self._current

    def set(self, target: str | datetime) -> datetime:
        """Set virtual time monotonically forward; backward rewinds fail."""
        parsed = parse_utc_timestamp(target)
        if parsed < self._current:
            raise ValueError(
                f"VirtualClock rewind rejected: {parsed.isoformat()} < {self._current.isoformat()}"
            )
        self._current = parsed
        return self._current
