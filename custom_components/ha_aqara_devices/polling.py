"""Bounded cross-device resource reconciliation scheduled per device class."""

from __future__ import annotations

import asyncio
import logging
from time import monotonic

from .api import AqaraAuthError, ResourceQueryRejected
from .child_devices import LEAK_MODEL
from .const import A100_PRO_MODEL, BRIDGE_SANITY_INTERVAL_SECONDS, M1S_CN_MODEL
from .safety import StorageFailure

_LOGGER = logging.getLogger(__name__)
CONF_GROUPED_POLLING = "grouped_polling"
POLLING_DEFAULTS = {
    "devices_per_request": 2,
    "resources_per_request": 24,
    "leak_interval": BRIDGE_SANITY_INTERVAL_SECONDS,
    "hub_interval": BRIDGE_SANITY_INTERVAL_SECONDS,
    "curtain_interval": BRIDGE_SANITY_INTERVAL_SECONDS,
    "lock_interval": BRIDGE_SANITY_INTERVAL_SECONDS,
}
POLLING_RANGES = {
    "devices_per_request": (1, 12),
    "resources_per_request": (1, 64),
    **{key: (60, 3600) for key in POLLING_DEFAULTS if key.endswith("_interval")},
}
_MODEL_INTERVALS = {
    LEAK_MODEL: "leak_interval",
    M1S_CN_MODEL: "hub_interval",
    A100_PRO_MODEL: "lock_interval",
}
MAX_FALLBACKS_PER_SWEEP = 2
FALLBACK_COOLDOWN_SECONDS = 900
MANUAL_REFRESH_GAP_SECONDS = 30


def polling_options(options) -> dict[str, int]:
    stored = options.get(CONF_GROUPED_POLLING)
    stored = stored if isinstance(stored, dict) else {}
    result = POLLING_DEFAULTS.copy()
    for key, (minimum, maximum) in POLLING_RANGES.items():
        value = stored.get(key)
        if type(value) is int and minimum <= value <= maximum:
            result[key] = value
    return result


def resource_batches(requested, device_limit: int, resource_limit: int):
    """Partition resource pairs without dropping a device that spans batches."""
    batch: dict[str, list[str]] = {}
    size = 0
    for subject_id, resource_ids in requested.items():
        for resource_id in dict.fromkeys(resource_ids):
            if size >= resource_limit or (len(batch) >= device_limit and subject_id not in batch):
                yield batch
                batch, size = {}, 0
            batch.setdefault(subject_id, []).append(resource_id)
            size += 1
    if batch:
        yield batch


class GroupedPoller:
    def __init__(self, api, coordinators, options, *, start_reauth=None, journal=None):
        self._api = api
        self._journal = journal
        self._recover_after = 0.0
        self._by_subject = {coordinator.subject_id: coordinator for coordinator in coordinators}
        self._options = polling_options(options)
        self._due = dict.fromkeys(self._by_subject, 0.0)
        self._last_started: dict[str, float] = {}
        self._fallback_after: dict[str, float] = {}
        self._wake = asyncio.Event()
        self._start_reauth = start_reauth
        self._auth_failed = False
        for coordinator in self._by_subject.values():
            coordinator.poller = self

    def request_refresh(self, subject_id: str) -> None:
        requested_at = max(monotonic(), self._last_started.get(subject_id, 0) + MANUAL_REFRESH_GAP_SECONDS)
        if requested_at < self._due[subject_id]:
            self._due[subject_id] = requested_at
            self._wake.set()

    def request_reconciliation(self):
        """Coalesce reconnects. The normal cadence also satisfies recovery."""
        now = monotonic()
        if now < self._recover_after:
            return
        self._recover_after = now + 300
        for did in self._by_subject:
            self.request_refresh(did)

    async def _read_batch(self, batch):
        try:
            async with asyncio.timeout(15):
                return await self._api.get_resource_observations(batch), True
        except AqaraAuthError:
            self._auth_failed = True
            if self._start_reauth is not None:
                try:
                    self._start_reauth()
                except Exception as err:
                    _LOGGER.warning("Aqara could not schedule reauthentication (%s)", type(err).__name__)
        except ResourceQueryRejected as err:
            return {}, err.code == "302"
        except Exception as err:
            _LOGGER.debug("Aqara grouped resource request failed (%s)", type(err).__name__)
        return {}, False

    async def poll_due(self, now: float) -> None:
        subjects = [did for did, due in self._due.items() if due <= now]
        requested = {did: tuple(self._by_subject[did].resource_ids) for did in subjects}
        revisions = {}
        for did in subjects:
            coordinator = self._by_subject[did]
            interval = _MODEL_INTERVALS.get(coordinator.model, "curtain_interval")
            self._due[did] = now + self._options[interval]
            if requested[did]:
                self._last_started[did] = now
                revisions[did] = coordinator.begin_poll()

        values: dict[str, dict] = {did: {} for did in revisions}
        fallback_candidates: dict[str, list[str]] = {}
        for batch in resource_batches(
            requested, self._options["devices_per_request"], self._options["resources_per_request"],
        ):
            if self._api.rate_limited or self._auth_failed:
                break
            results, can_fallback = await self._read_batch(batch)
            for did, resources in batch.items():
                records = results.get(did, {})
                values[did].update(records)
                if len(batch) > 1 and can_fallback and not any(row.valid for row in records.values()):
                    fallback_candidates.setdefault(did, resources)

        # A missing device gets one bounded isolated request, never one call per resource.
        eligible = (
            did for did in fallback_candidates
            if self._fallback_after.get(did, 0) <= now
            and not any(row.valid for row in values[did].values())
        )
        for did in list(eligible)[:MAX_FALLBACKS_PER_SWEEP]:
            if self._api.rate_limited or self._auth_failed:
                break
            self._fallback_after[did] = now + FALLBACK_COOLDOWN_SECONDS
            result, _ = await self._read_batch({did: fallback_candidates[did]})
            values[did].update(result.get(did, {}))

        if self._journal is None:
            self._publish(revisions, requested, values)
        else:
            async with self._journal.lock:
                self._publish(revisions, requested, values)
                try:
                    await self._journal.commit()
                except StorageFailure:
                    # The journal holds the conservative state. Keep polling.
                    pass

        # Let the next scheduled cycle try the current credentials after reauth.
        self._auth_failed = False

    def _publish(self, revisions, requested, values):
        for did, before in revisions.items():
            try:
                self._by_subject[did].apply_poll(requested[did], values[did], before)
            except Exception as err:
                _LOGGER.warning("Aqara grouped reconciliation failed (%s)", type(err).__name__)

    async def async_run(self) -> None:
        while self._due:
            await self.poll_due(monotonic())
            delay = min(self._due.values()) - monotonic()
            if delay <= 0:
                # A timed-out sweep must not create a busy catch-up loop.
                delay = 1
            if self._wake.is_set():
                self._wake.clear()
                continue
            try:
                async with asyncio.timeout(delay):
                    await self._wake.wait()
            except TimeoutError:
                pass
            self._wake.clear()
