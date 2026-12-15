"""Local HTTP and bridge counts. Aqara's account ledger is independent."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

HTTP_ATTEMPTS = "http_attempted"
HTTP_SUCCESSES = "http_succeeded"
HTTP_FAILURES = "http_failed"
HTTP_RATE_LIMITS = "http_rate_limited"
BRIDGE_MESSAGES = "bridge_unique_messages"
RESOURCE_REPORTS = "bridge_resource_reports"
_HTTP_FIELDS = (HTTP_ATTEMPTS, HTTP_SUCCESSES, HTTP_FAILURES, HTTP_RATE_LIMITS)
_FIELDS = (*_HTTP_FIELDS, BRIDGE_MESSAGES, RESOURCE_REPORTS)
_MAX_MESSAGE_IDS = 4096
_SAVE_DELAY_SECONDS = 30


def _day() -> str:
    return datetime.now(UTC).date().isoformat()


def _bucket(fields, stored=None) -> dict[str, int]:
    stored = stored if isinstance(stored, dict) else {}
    return {
        key: value if type(value := stored.get(key)) is int and value >= 0 else 0
        for key in fields
    }


def _periods(stored, limit: int) -> dict:
    if not isinstance(stored, dict):
        return {}
    result = {}
    for key in sorted(stored)[-limit:]:
        record = stored[key]
        if not isinstance(record, dict):
            continue
        intents = record.get("by_intent")
        result[key] = {
            **_bucket(_FIELDS, record),
            "by_intent": {
                intent: _bucket(_HTTP_FIELDS, counters)
                for intent, counters in intents.items()
            } if isinstance(intents, dict) else {},
        }
    return result


class UsageCounters:
    """Keep bounded UTC period totals and a bounded bridge deduplication window."""

    def __init__(self, store, stored=None):
        data = stored if isinstance(stored, dict) else {}
        self._store = store
        self._days = _periods(data.get("days"), 62)
        self._months = _periods(data.get("months"), 24)
        digests = data.get("bridge_window")
        self._bridge_window = dict.fromkeys(
            value for value in digests[-_MAX_MESSAGE_IDS:]
            if isinstance(value, str) and len(value) == 32
        ) if isinstance(digests, list) else {}
        self._dirty = False

    def _buckets(self, day: str):
        for periods, key, limit in ((self._days, day, 62), (self._months, day[:7], 24)):
            if (bucket := periods.get(key)) is None:
                bucket = periods[key] = {**_bucket(_FIELDS), "by_intent": {}}
                if len(periods) > limit:
                    periods.pop(min(periods))
            yield bucket

    def _http(self, day: str, intent: str, *fields: str) -> None:
        for bucket in self._buckets(day):
            intents = bucket["by_intent"]
            if intent not in intents:
                intents[intent] = _bucket(_HTTP_FIELDS)
            for field in fields:
                bucket[field] += 1
                intents[intent][field] += 1
        self._changed()

    def begin_http(self, intent: str) -> str:
        day = _day()
        self._http(day, intent, HTTP_ATTEMPTS)
        return day

    def finish_http(self, day: str, intent: str, *, succeeded: bool, rate_limited: bool) -> None:
        fields = [HTTP_SUCCESSES if succeeded else HTTP_FAILURES]
        if rate_limited:
            fields.append(HTTP_RATE_LIMITS)
        self._http(day, intent, *fields)

    def record_bridge_reports(self, reports: list[Any]) -> None:
        processed = unique = 0
        for row in reports:
            if not isinstance(row, dict) or not row.get("subjectId") or not row.get("resourceId"):
                continue
            processed += 1
            identity = row.get("msgId")
            if not isinstance(identity, str) or not identity or len(identity) > 256:
                continue
            digest = hashlib.sha256(identity.encode()).hexdigest()[:32]
            if digest in self._bridge_window:
                continue
            unique += 1
            self._bridge_window[digest] = None
            if len(self._bridge_window) > _MAX_MESSAGE_IDS:
                self._bridge_window.pop(next(iter(self._bridge_window)))
        if processed:
            for bucket in self._buckets(_day()):
                bucket[BRIDGE_MESSAGES] += unique
                bucket[RESOURCE_REPORTS] += processed
            self._changed()

    def _changed(self) -> None:
        if not self._dirty:
            self._dirty = True
            self._store.async_delay_save(self._snapshot, _SAVE_DELAY_SECONDS)

    def _snapshot(self) -> dict:
        self._dirty = False
        return {
            "days": _periods(self._days, 62),
            "months": _periods(self._months, 24),
            "bridge_window": list(self._bridge_window),
        }

    def summary(self) -> dict:
        day = _day()
        month = day[:7]
        return {
            "timezone": "UTC",
            "day": day,
            "today": _bucket(_FIELDS, self._days.get(day)),
            "month": month,
            "this_month": _bucket(_FIELDS, self._months.get(month)),
        }

    def diagnostics(self) -> dict:
        return {
            **self.summary(),
            "daily": _periods(self._days, 62),
            "monthly": _periods(self._months, 24),
        }

    async def async_flush(self) -> None:
        if self._dirty:
            await self._store.async_save(self._snapshot())
