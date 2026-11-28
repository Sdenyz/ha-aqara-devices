"""Independent cloud reconciliation for push-monitored devices."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from inspect import signature
from typing import Any

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AqaraAuthError
from .child_devices import LEAK_MODEL, LEAK_STATUS, parse_monitoring_value, validate_monitoring_values
from .const import BRIDGE_SANITY_INTERVAL_SECONDS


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
        self._did = did
        self.resource_ids = resource_ids
        self._specs = {spec["resource_id"]: spec for spec in specs}
        self.model = specs[0]["model"]
        self.leak_journal = leak_journal if self.model == LEAK_MODEL else None
        self._poll_lock = asyncio.Lock()
        self._push_revisions: dict[str, object] = {}
        self._push_times: dict[str, int] = {}
        self.last_push_received: str | None = None
        self.last_cloud_attempt: str | None = None
        self.last_cloud_failure: str | None = None
        self.last_cloud_success: str | None = None
        self.last_cloud_read_ok: bool | None = None

    def record_push(self, resource_id: str, value: Any, timestamp: Any) -> bool:
        bounds = self._specs[resource_id].get("value_bounds")
        if value is None or (bounds is not None and parse_monitoring_value(value, bounds) is None):
            return False
        timestamp = parse_monitoring_value(timestamp, (1, time.time_ns() // 1_000_000 + 5_000))
        if timestamp is not None and timestamp < self._push_times.get(resource_id, 0):
            return False
        if resource_id == LEAK_STATUS and self.leak_journal is not None:
            moisture = parse_monitoring_value(value, (0, 1))
            if moisture is None or not self.leak_journal.observe(self._did, moisture, timestamp):
                return False
        if timestamp is not None:
            self._push_times[resource_id] = timestamp
        self._push_revisions[resource_id] = object()
        self.last_push_received = datetime.now(UTC).isoformat()
        return True

    async def _async_update_data(self) -> dict[str, Any]:
        async with self._poll_lock:
            requested = tuple(self.resource_ids)
            if not requested:
                return self.data or {}
            before = self._push_revisions.copy()
            self.last_cloud_attempt = datetime.now(UTC).isoformat()
            try:
                async with asyncio.timeout(15):
                    raw = await self._api.get_resource_values(self._did, requested)
                values = validate_monitoring_values(raw, [self._specs[key] for key in requested])
                if not values:
                    raise UpdateFailed("Aqara device returned no valid monitored values")
            except AqaraAuthError as err:
                self.last_cloud_read_ok = False
                self.last_cloud_failure = datetime.now(UTC).isoformat()
                raise ConfigEntryAuthFailed(str(err)) from err
            except Exception as err:
                self.last_cloud_read_ok = False
                self.last_cloud_failure = datetime.now(UTC).isoformat()
                raise UpdateFailed(f"Aqara monitored read failed ({type(err).__name__})") from None
            self.last_cloud_read_ok = True
            self.last_cloud_success = datetime.now(UTC).isoformat()

            # The API supplies values without comparable observation times. Preserve
            # accepted push values received while this request was outstanding.
            current = self.data or {}
            for key in requested:
                if self._push_revisions.get(key) is not before.get(key) and key in current:
                    values[key] = current[key]
            if self.leak_journal is not None:
                moisture = values.get(LEAK_STATUS)
                if moisture == 1:
                    self.leak_journal.observe(self._did, moisture)
                elif moisture == 0 and self.leak_journal.unresolved(self._did):
                    values.pop(LEAK_STATUS)
            if self.model == LEAK_MODEL and current.get(LEAK_STATUS) == 1:
                values.setdefault(LEAK_STATUS, 1)
            return {**values, "last_successful_cloud_read": self.last_cloud_success}

    def diagnostics(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "last_cloud_attempt": self.last_cloud_attempt,
            "last_cloud_success": self.last_cloud_success,
            "last_cloud_failure": self.last_cloud_failure,
            "last_cloud_read_ok": self.last_cloud_read_ok,
            "last_valid_push_received": self.last_push_received,
            "physical_device_freshness": "unknown",
        }


async def poll_monitored_devices(coordinators) -> None:
    """Poll independently of SSE, with at most three devices in flight."""
    limit = asyncio.Semaphore(3)

    async def refresh(coordinator):
        async with limit:
            try:
                await coordinator.async_refresh()
            except Exception as err:
                logging.getLogger(__name__).warning("Aqara poll failed (%s)", type(err).__name__)

    while True:
        await asyncio.gather(*(refresh(coordinator) for coordinator in coordinators))
        await asyncio.sleep(BRIDGE_SANITY_INTERVAL_SECONDS)
