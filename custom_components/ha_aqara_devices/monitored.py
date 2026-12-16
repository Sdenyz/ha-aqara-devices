"""Per-device reconciliation for timestamped Aqara observations."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from inspect import signature
from typing import Any

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AqaraAuthError
from .child_devices import LEAK_MODEL, LEAK_STATUS, parse_monitoring_value
from .observations import ObservationSource, ResourceObservation


class MonitoredCoordinator(DataUpdateCoordinator):
    """Keep push freshness and cloud health separate from HA's update scheduler."""

    independent_polling = True

    def __init__(self, hass, logger, name, api, did, resource_ids, specs, *, entry=None, leak_journal=None):
        kwargs = {"name": name}
        # Home Assistant 2024.6 predates the explicit config_entry parameter.
        if "config_entry" in signature(DataUpdateCoordinator.__init__).parameters:
            kwargs["config_entry"] = entry
        super().__init__(hass, logger, **kwargs)
        self._api = api
        self.subject_id = did
        self.resource_ids = resource_ids
        self._specs = {spec["resource_id"]: spec for spec in specs}
        self.model = specs[0]["model"]
        self.leak_journal = leak_journal if self.model == LEAK_MODEL else None
        self.dry_poll_started: datetime | None = None
        self._poll_started: datetime | None = None
        self._poll_wet_revision = 0
        self.poller = None
        self._poll_lock = asyncio.Lock()
        self._push_revisions: dict[str, object] = {}
        self._observations: dict[str, ResourceObservation] = {}
        self._seen_push_reports: dict[tuple[str, int | None, bytes], None] = {}
        self._watermarks: dict[str, int] = {}
        self._last_poll_missing: dict[str, datetime] = {}
        self._last_poll_agreement: dict[str, tuple[ResourceObservation, datetime]] = {}
        self.last_push_received: str | None = None
        self.last_cloud_attempt: str | None = None
        self.last_cloud_failure: str | None = None
        self.last_cloud_success: str | None = None
        self.last_cloud_read_ok: bool | None = None
        self.last_poll_coverage: tuple[int, int] | None = None

    def latest_observation(self, resource_id: str) -> ResourceObservation | None:
        return self._observations.get(resource_id)

    def observation_reliable(self, resource_id: str, since: datetime) -> bool:
        """Require an accepted sample within this connection and after any missed read."""
        observation = self.latest_observation(resource_id)
        if observation is None or observation.timestamp_ms is None or not self.last_update_success:
            return False
        proof = observation.received_at
        agreement = self._last_poll_agreement.get(resource_id)
        if agreement is not None and agreement[0] is observation:
            proof = max(proof, agreement[1])
        missing = self._last_poll_missing.get(resource_id)
        return proof >= since and (missing is None or proof > missing)

    def _ordered(self, observation: ResourceObservation) -> bool:
        resource_id = observation.resource_id
        timestamp = observation.timestamp_ms
        watermark = self._watermarks.get(resource_id)
        if watermark is None:
            return True
        if timestamp is None:
            # A new untimed wet push can raise an alarm. It must not clear one.
            return observation.source is ObservationSource.PUSH and resource_id == LEAK_STATUS and (
                parse_monitoring_value(observation.value, (0, 1)) == 1
            )
        if timestamp < watermark:
            return False
        previous = self._observations[resource_id]
        return not (
            timestamp == watermark and observation.source is ObservationSource.POLL
            and (previous.source is ObservationSource.PUSH or str(previous.value) != str(observation.value))
        )

    def _remember(self, observation: ResourceObservation) -> None:
        self._observations[observation.resource_id] = observation
        if (timestamp := observation.timestamp_ms) is not None:
            self._watermarks[observation.resource_id] = timestamp

    def _decode(self, observation: ResourceObservation) -> Any:
        if not observation.available or not observation.valid or observation.subject_id != self.subject_id:
            return None
        spec = self._specs.get(observation.resource_id)
        if spec is None:
            return None
        bounds = spec.get("value_bounds")
        return parse_monitoring_value(observation.value, bounds) if bounds is not None else observation.value

    def record_push(
        self, resource_id: str, value: Any, timestamp: Any, message_id: Any = None,
        *, historical: bool = False, reliable: bool = False, receipt: str | None = None,
    ) -> bool:
        observation = ResourceObservation(
            self.subject_id, resource_id, value, timestamp, datetime.now(UTC), ObservationSource.PUSH,
        )
        identity = None
        if isinstance(message_id, str) and 0 < len(message_id) <= 256:
            identity = (resource_id, observation.timestamp_ms, hashlib.sha256(message_id.encode()).digest()[:16])
            if identity in self._seen_push_reports:
                return False
        decoded = self._decode(observation)
        if decoded is None:
            return False
        leak = resource_id == LEAK_STATUS and self.leak_journal is not None
        if leak and decoded == 1:
            self.dry_poll_started = None
            # A late occurrence can change the incident without changing moisture.
            latest = self._watermarks.get(resource_id, 0)
            self.leak_journal.observe(
                self.subject_id, 1, observation.timestamp_ms, receipt=receipt,
                historical=historical or bool(latest and (observation.timestamp_ms or 0) < latest),
            )
        if not self._ordered(observation):
            return False
        if leak and decoded == 0:
            cleared = self.leak_journal.observe(
                self.subject_id, 0, observation.timestamp_ms, historical=historical,
            )
            if not cleared and (not reliable or observation.timestamp_ms is None):
                return False
        if identity is not None:
            self._seen_push_reports[identity] = None
            if len(self._seen_push_reports) > 256:
                self._seen_push_reports.pop(next(iter(self._seen_push_reports)))
        self._remember(observation)
        self._push_revisions[resource_id] = object()
        self.last_push_received = observation.received_at.isoformat()
        return True

    def begin_poll(self) -> dict[str, object]:
        if self.leak_journal is not None:
            self.dry_poll_started = None
            self._poll_wet_revision = self.leak_journal.wet_revision(self.subject_id)
        self._poll_started = datetime.now(UTC)
        self.last_cloud_attempt = self._poll_started.isoformat()
        return self._push_revisions.copy()

    def _confirm_dry_poll(self):
        # A poll started before a late wet cannot reconcile that occurrence.
        if self._poll_wet_revision == self.leak_journal.wet_revision(self.subject_id):
            self.dry_poll_started = self._poll_started

    def _merge_poll(
        self, requested: tuple[str, ...], observations: dict[str, ResourceObservation],
        before: dict[str, object],
    ) -> dict[str, Any]:
        values = self.data.copy() if self.data is not None else {}
        usable = 0
        received = datetime.now(UTC)
        for resource_id in requested:
            observation = observations.get(resource_id)
            decoded = self._decode(observation) if observation is not None and observation.resource_id == resource_id else None
            if decoded is None:
                self._last_poll_missing[resource_id] = received
                continue
            usable += 1
            leak = self.leak_journal is not None and resource_id == LEAK_STATUS
            if leak and decoded == 1:
                self.dry_poll_started = None
                self.leak_journal.observe(
                    self.subject_id, 1, observation.timestamp_ms, poll=True,
                    historical=not self._ordered(observation),
                )
            if not self._ordered(observation):
                current = self.latest_observation(resource_id)
                if current is not None and observation.timestamp_ms is not None and (
                    current.timestamp_ms == observation.timestamp_ms and self._decode(current) == decoded
                ):
                    if leak and decoded == 0:
                        self._confirm_dry_poll()
                    self._last_poll_agreement[resource_id] = (current, observation.received_at)
                    self._last_poll_missing.pop(resource_id, None)
                continue
            if self._push_revisions.get(resource_id) is not before.get(resource_id):
                push_time = self._observations[resource_id].timestamp_ms
                if push_time is None or (observation.timestamp_ms or 0) <= push_time:
                    continue
            if leak and decoded == 0:
                # Timed dry can reconcile moisture but never closes an incident.
                if self.leak_journal.unresolved(self.subject_id) and (
                    observation.timestamp_ms is None or not self.leak_journal.needs_review(self.subject_id)
                ):
                    continue
                if observation.timestamp_ms is not None:
                    self._confirm_dry_poll()
            values[self._specs[resource_id].get("state_key", resource_id)] = decoded
            self._remember(observation)
            self._last_poll_missing.pop(resource_id, None)

        self.last_poll_coverage = (usable, len(requested))
        if not usable:
            raise UpdateFailed("Aqara omitted the device or returned no valid resource values")
        self.last_cloud_read_ok = True
        self.last_cloud_success = datetime.now(UTC).isoformat()
        return {**values, "last_successful_cloud_read": self.last_cloud_success}

    def _failed_poll(self) -> None:
        self.last_cloud_read_ok = False
        self.last_cloud_failure = datetime.now(UTC).isoformat()

    def publish_command_observations(self, observations: dict[str, ResourceObservation]) -> None:
        """Merge a confirmed command read using the same per-resource watermarks."""
        values = self.data.copy() if self.data is not None else {}
        changed = False
        for resource_id, observation in observations.items():
            if observation is self.latest_observation(resource_id) or not self._ordered(observation):
                continue
            if (decoded := self._decode(observation)) is not None:
                values[self._specs[resource_id].get("state_key", resource_id)] = decoded
                self._remember(observation)
                changed = True
        if changed:
            self.async_set_updated_data(values)

    def apply_poll(
        self, requested: tuple[str, ...], observations: dict[str, ResourceObservation],
        before: dict[str, object],
    ) -> None:
        try:
            values = self._merge_poll(requested, observations, before)
        except UpdateFailed as err:
            self._failed_poll()
            self.async_set_update_error(err)
        else:
            self.async_set_updated_data(values)

    async def async_request_refresh(self) -> None:
        if self.poller is not None:
            self.poller.request_refresh(self.subject_id)
        else:
            await super().async_request_refresh()

    async def async_refresh(self) -> None:
        if self.poller is not None:
            self.poller.request_refresh(self.subject_id)
        else:
            await super().async_refresh()

    async def _async_update_data(self) -> dict[str, Any]:
        """Retain individual refresh for coordinators without a group scheduler."""
        async with self._poll_lock:
            requested = tuple(self.resource_ids)
            if not requested:
                return self.data or {}
            before = self.begin_poll()
            try:
                async with asyncio.timeout(15):
                    raw = await self._api.get_resource_values(self.subject_id, requested)
                received = datetime.now(UTC)
                observations = {
                    key: ResourceObservation(self.subject_id, key, value, None, received, ObservationSource.POLL)
                    for key, value in raw.items()
                }
                return self._merge_poll(requested, observations, before)
            except AqaraAuthError as err:
                self._failed_poll()
                raise ConfigEntryAuthFailed(str(err)) from err
            except Exception as err:
                self._failed_poll()
                raise UpdateFailed(f"Aqara monitored read failed ({type(err).__name__})") from None

    def diagnostics(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "last_cloud_attempt": self.last_cloud_attempt,
            "last_cloud_success": self.last_cloud_success,
            "last_cloud_failure": self.last_cloud_failure,
            "last_cloud_read_ok": self.last_cloud_read_ok,
            "last_poll_coverage": self.last_poll_coverage,
            "last_valid_push_received": self.last_push_received,
            "physical_device_freshness": "unknown",
        }
