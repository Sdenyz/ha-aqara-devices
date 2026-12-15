"""Resource data with separate Aqara sample and local receipt times."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any


class ObservationSource(StrEnum):
    PUSH = "push"
    POLL = "poll"
    HISTORY = "history"


@dataclass(frozen=True, slots=True)
class ResourceObservation:
    subject_id: str
    resource_id: str
    value: Any
    source_timestamp: Any
    received_at: datetime
    source: ObservationSource
    available: bool = True
    valid: bool = True

    @property
    def timestamp_ms(self) -> int | None:
        """Normalize a trusted millisecond timestamp without changing the original."""
        raw = self.source_timestamp
        if type(raw) is int:
            value = raw
        elif isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 15:
            value = int(raw)
        else:
            return None
        return value if 0 < value <= int(self.received_at.timestamp() * 1000) + 5000 else None


def resource_observations(
    items: list[dict],
    requested: dict[str, set[str]],
    received_at: datetime,
    source: ObservationSource,
    *,
    allow_unlabelled_single: bool = False,
) -> list[ResourceObservation]:
    """Accept records only for the requested subject/resource pairs."""
    observations = []
    for item in items:
        subject_id = item.get("subjectId")
        if subject_id in (None, "") and allow_unlabelled_single and len(requested) == 1:
            subject_id = next(iter(requested))
        resource_id = item.get("resourceId") or item.get("attr")
        if not isinstance(subject_id, str) or not isinstance(resource_id, str):
            continue
        if resource_id not in requested.get(subject_id, ()):
            continue
        value = item.get("value")
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        source_time = next((item[field] for field in ("timeStamp", "timestamp", "time") if field in item), None)
        available = str(item.get("statusCode", 0)) == "0"
        observations.append(ResourceObservation(
            subject_id, resource_id, value, source_time, received_at, source,
            available=available, valid=available and value is not None,
        ))
    return observations


def latest_by_resource(
    observations: list[ResourceObservation],
) -> dict[str, dict[str, ResourceObservation]]:
    """Resolve duplicate value rows without allowing older or failed rows to win."""
    devices: dict[str, dict[str, ResourceObservation]] = {}
    conflicts: set[tuple[str, str]] = set()
    for observation in observations:
        resources = devices.setdefault(observation.subject_id, {})
        resource_id = observation.resource_id
        previous = resources.get(resource_id)
        key = (observation.subject_id, resource_id)
        timestamp = observation.timestamp_ms or 0
        if previous is None:
            resources[resource_id] = observation
            continue
        previous_time = previous.timestamp_ms or 0
        if key in conflicts and timestamp <= previous_time:
            continue
        if previous.valid and observation.valid and timestamp == previous_time and str(previous.value) != str(observation.value):
            # Conflicting rows at the same instant give no basis for choosing a state.
            resources[resource_id] = replace(previous, valid=False)
            conflicts.add(key)
        elif (observation.valid, timestamp) >= (previous.valid, previous_time):
            resources[resource_id] = observation
            conflicts.discard(key)
    return devices
