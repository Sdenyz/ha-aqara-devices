"""Durable leak alarms, separate from the current moisture measurement."""
from __future__ import annotations

import time


class LeakJournal:
    """Persist the unresolved alarm and the ordering watermark per device."""

    def __init__(self, store, records=None):
        self._store = store
        self._records = {
            did: record for did, record in (records.items() if isinstance(records, dict) else ())
            if isinstance(record, dict) and type(record.get("wet")) is bool
            and type(record.get("watermark")) is int and record["watermark"] >= 0
        }
        self._dirty = False
        self._wet_revisions: dict[str, int] = {}

    def unresolved(self, did: str) -> bool:
        return self._records.get(did, {}).get("wet") is True

    def wet_revision(self, did: str) -> int:
        """Detect a wet occurrence even if a live dry report has already followed it."""
        return self._wet_revisions.get(did, 0)

    def observe(self, did: str, value: int, timestamp: int | None = None) -> bool:
        """Reject dry observations that cannot resolve an existing alarm."""
        now = time.time_ns() // 1_000_000
        # Use a bounded window for live dry events. Wet without trusted time
        # still raises an alarm, with receive time as the conservative floor.
        trusted = timestamp is not None and 0 < timestamp <= now + 5_000
        ordered = trusted and timestamp >= now - 60_000
        prior = self._records.get(did, {})
        watermark = prior.get("watermark", 0)
        if value == 0 and (not ordered or timestamp <= watermark):
            return not self.unresolved(did)
        if value == 1 and trusted and timestamp <= watermark:
            return self.unresolved(did)
        if value == 0 and not self.unresolved(did):
            return True
        if value == 1 and self.unresolved(did) and not trusted:
            return True
        self._records[did] = {
            "wet": value == 1,
            "watermark": max(watermark, timestamp if trusted else now),
        }
        if value == 1:
            self._wet_revisions[did] = self.wet_revision(did) + 1
        self._dirty = True
        self._store.async_delay_save(self._snapshot, 1)
        return True

    def _snapshot(self):
        return {did: dict(record) for did, record in self._records.items()}

    async def async_flush(self):
        if self._dirty:
            await self._store.async_save(self._snapshot())
            self._dirty = False
