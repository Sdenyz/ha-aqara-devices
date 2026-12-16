"""Incident history is independent of the last displayed moisture sample."""
from __future__ import annotations

import time


class LeakJournal:
    """Synchronous incident policy. The entry serializes and commits changes."""

    def __init__(self, store, records=None):
        self._store = store
        self._records = records or {}
        self._dirty = False
        self._wet_revisions: dict[str, int] = {}

    def unresolved(self, did: str) -> bool:
        return self._records.get(did, {}).get("wet") is True

    def wet_revision(self, did: str) -> int:
        """Detect wet even when dry followed during a scene request."""
        return self._wet_revisions.get(did, 0)

    @property
    def incidents(self):
        return {did for did in self._records if self.unresolved(did)}

    @property
    def wet_count(self):
        return sum(row.get("count", 0) for row in self._records.values())

    def needs_review(self, did):
        return self._records.get(did, {}).get("manual", False)

    def last_wet(self, did):
        return self._records.get(did, {}).get("last_wet", 0)

    def observe(self, did, value, timestamp=None, *, historical=False, poll=False, receipt=None) -> bool:
        """Record every wet before ordering. Return eligibility for ordinary state."""
        now = time.time_ns() // 1_000_000
        trusted = timestamp is not None and 0 < timestamp <= now + 5_000
        fresh = trusted and timestamp >= now - 60_000
        prior = self._records.get(did, {})
        watermark = prior.get("watermark", 0)
        if value == 1:
            if receipt and receipt == prior.get("receipt"):
                return False
            # Repeated reads of a cached wet sample are not new push occurrences.
            if poll and self.unresolved(did) and (not trusted or timestamp <= watermark):
                return True
            late = trusted and timestamp <= watermark
            self._wet_revisions[did] = self.wet_revision(did) + 1
            self._records[did] = {
                "wet": True, "watermark": max(watermark, timestamp if trusted else now),
                "manual": historical or late or prior.get("manual", False),
                "last_wet": now, "count": prior.get("count", 0) + 1,
                "receipt": receipt or prior.get("receipt"),
            }
            self._dirty = True
            return not late
        if not self.unresolved(did):
            return True
        if historical or poll or prior.get("manual") or not fresh or timestamp <= watermark:
            return False
        self._resolve(did, timestamp)
        return True

    def _resolve(self, did, timestamp):
        prior = self._records[did]
        self._records[did] = {
            **prior, "wet": False, "manual": False, "watermark": max(prior["watermark"], timestamp),
        }
        self._dirty = True

    def _snapshot(self):
        return {did: dict(record) for did, record in self._records.items()}

    async def async_flush(self):
        if self._dirty:
            await self._store.async_save(self._snapshot())
            self._dirty = False
