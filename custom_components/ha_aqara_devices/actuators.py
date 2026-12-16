"""Narrow, opt-in Aqara actuator profiles for hardware commissioning."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
import time
from typing import Any

from aiohttp import ClientError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .audio import (
    ALARM_STATUS,
    IDLE_VALIDITY_MS,
    MIN_NOTIFICATION_TIMESTAMP_MS,
    MUSIC_DURATION,
    MUSIC_STATUS,
    MUSIC_TONE,
    MUSIC_VOLUME,
    NOTIFICATION_CAPABILITY,
    NOTIFICATION_RESOURCES,
    custom_ringtones,
    notification_tone,
    notification_volume,
)
from .child_devices import parse_monitoring_value
from .const import DOMAIN, M1S_CN_MODEL
from .device_info import build_child_device_info
from .notification_scenes import SCENE_NOTIFICATION_CAPABILITY
from .observations import ObservationSource, ResourceObservation

C3_MODEL = "lumi.curtain.acn04"
CONF_COMMISSIONED_ACTUATORS = "commissioned_actuators"
DURATION_LIMIT = 10
COVER_OPERATION = "13.4.85"
COVER_CALIBRATED = "4.1.85"
COVER_POSITION = "1.1.85"
COVER_MOTOR_COMMAND = "14.2.85"
LIGHT_STATUS = "14.7.111"
LIGHT_ARGB = "14.7.85"
LIGHT_BRIGHTNESS = "14.7.1006"
LIGHT_BOUNDS = {LIGHT_STATUS: (0, 1), LIGHT_BRIGHTNESS: (1, 100), LIGHT_ARGB: (0, 0xFFFFFFFF)}
LIGHT_VERIFY_DELAYS = (0, 0.35, 0.8)
LIGHT_VERIFY_TIMEOUT = 4


@dataclass(frozen=True)
class SoundChannel:
    prefix: str
    tones: tuple[int, ...]

    @property
    def status(self) -> str:
        return f"{self.prefix}.111"


SOUND_CHANNELS = {
    "alarm": SoundChannel("14.1", tuple(range(9))),
    "doorbell": SoundChannel("14.2", tuple(range(9))),
    "music": SoundChannel("14.3", (*range(10, 16), *range(20, 30))),
}
SOUND_STATUS_RESOURCES = tuple(channel.status for channel in SOUND_CHANNELS.values())


@dataclass(frozen=True)
class Setting:
    resource_id: str
    label: str
    minimum: int
    maximum: int
    options: tuple[int, ...] = ()

    def decode(self, raw: Any) -> int | None:
        value = parse_monitoring_value(raw, (self.minimum, self.maximum))
        return value if not self.options or value in self.options else None

    def validate(self, raw: Any) -> int:
        if type(raw) is float and raw.is_integer():
            raw = int(raw)
        value = self.decode(raw)
        if value is None:
            raise HomeAssistantError(f"Invalid value for {self.label}")
        return value


def _sound_settings() -> dict[str, Setting]:
    settings = {}
    for name, channel in SOUND_CHANNELS.items():
        label = name.capitalize()
        settings[f"{name}_tone"] = Setting(f"{channel.prefix}.85", f"{label} tone", 0, max(channel.tones), channel.tones)
        settings[f"{name}_volume"] = Setting(f"{channel.prefix}.1000", f"{label} volume", 0, 100)
        settings[f"{name}_duration"] = Setting(f"{channel.prefix}.113", f"{label} duration", 1, DURATION_LIMIT)
    return settings


SETTINGS = {
    M1S_CN_MODEL: _sound_settings(),
    C3_MODEL: {"curtain_speed": Setting("1.35.85", "Curtain speed", 1, 100)},
}
COVER_COMMANDS = {"cover_open": 0, "cover_close": 1, "cover_stop": 2}
CAPABILITIES = {
    M1S_CN_MODEL: {
        SCENE_NOTIFICATION_CAPABILITY: "Enable native scene notifications",
        NOTIFICATION_CAPABILITY: "Commission experimental direct Music playback",
        **{f"{name}_play": f"Start {name} playback" for name in SOUND_CHANNELS},
        **{key: f"Set {setting.label.lower()}" for key, setting in SETTINGS[M1S_CN_MODEL].items()},
    },
    C3_MODEL: {
        "cover_open": "Open curtain",
        "cover_close": "Close curtain",
        "cover_stop": "Stop curtain",
        "cover_position": "Set curtain position",
        "curtain_speed": "Set curtain speed",
    },
}


def commissioned_capabilities(options, did: str, model: str) -> frozenset[str]:
    devices = options.get(CONF_COMMISSIONED_ACTUATORS, {})
    profile = devices.get(did) if isinstance(devices, dict) else None
    if not isinstance(profile, dict) or profile.get("model") != model:
        return frozenset()
    allowed = profile.get("capabilities")
    if not isinstance(allowed, list):
        return frozenset()
    return frozenset(key for key in CAPABILITIES.get(model, {}) if key in allowed)


def _response_accepted(response: Any) -> bool:
    if not isinstance(response, dict) or str(response.get("code")) != "0":
        return False

    def accepted(item: Any) -> bool:
        if isinstance(item, list):
            return all(accepted(value) for value in item)
        if isinstance(item, dict):
            return all(
                str(value) == "0" if key in {"code", "statusCode"} else accepted(value)
                for key, value in item.items()
            )
        return True

    return accepted(response.get("result"))


class AqaraActuator:
    """Serialize explicit commands on a device and check live prerequisites."""

    def __init__(self, api, device, config_entry, coordinator):
        self._api = api
        self.device = device
        self.did = device["did"]
        self.model = device["model"]
        self.coordinator = coordinator
        self._entry = config_entry
        self._lock = asyncio.Lock()
        self.command_outcome: str | None = None

    @property
    def command_lock(self) -> asyncio.Lock:
        """Share the per-hub command transaction with scene notifications."""
        return self._lock

    def enabled(self, capability: str) -> bool:
        return capability in commissioned_capabilities(self._entry.options, self.did, self.model)

    def _require(self, capability: str) -> None:
        if not self.enabled(capability):
            raise HomeAssistantError("This Aqara capability is disabled for commissioning")

    async def _read(self, *resources: str) -> dict[str, Any]:
        try:
            async with asyncio.timeout(10):
                return await self._api.get_resource_values(self.did, resources)
        except Exception:
            raise HomeAssistantError("Aqara command prerequisites could not be read") from None

    async def _write(self, capability: str | None, values: dict[str, int], *, before_send=None) -> None:
        # Check again after awaited preflight operations in case the grant changed.
        if capability is not None:
            self._require(capability)
        self.command_outcome = "requested"
        try:
            async with asyncio.timeout(10):
                options = {"before_send": before_send} if before_send is not None else {}
                response = await self._api.res_write(
                    {"subjectId": self.did, "data": values}, retry_on_auth=False, **options,
                )
        except HomeAssistantError:
            self.command_outcome = "blocked"
            raise
        except (Exception, asyncio.CancelledError) as err:
            self.command_outcome = "uncertain"
            if isinstance(err, asyncio.CancelledError):
                raise
            raise HomeAssistantError("Aqara command outcome is unknown; check the device before repeating it") from None
        if not _response_accepted(response):
            self.command_outcome = "rejected" if isinstance(response, dict) else "uncertain"
            raise HomeAssistantError("Aqara did not accept the complete command (rejected or partial response)")
        self.command_outcome = "accepted_unconfirmed"

    async def set_light(self, values: dict[str, int]) -> None:
        if self.model != M1S_CN_MODEL:
            raise HomeAssistantError("Aqara night light is unsupported for this model")
        if not values or any(
            key not in LIGHT_BOUNDS or type(value) is not int or parse_monitoring_value(value, LIGHT_BOUNDS[key]) is None
            for key, value in values.items()
        ):
            raise HomeAssistantError("Invalid M1S night light values")
        async with self._lock:
            resources = tuple(dict.fromkeys((LIGHT_STATUS, *values)))
            try:
                async with asyncio.timeout(10):
                    preflight = await self._read_light(resources)
            except (ClientError, OSError, RuntimeError):
                raise HomeAssistantError(
                    "Aqara night light prerequisites could not be read",
                    translation_domain=DOMAIN, translation_key="night_light_prerequisites",
                ) from None
            baseline = self._recent_light_rows(resources, preflight)
            self._require_manual_light(baseline, preflight)
            if all(self._light_matches(key, baseline.get(key), values) and baseline[key].timestamp_ms is not None for key in values):
                self.command_outcome = "confirmed_existing"
                self.coordinator.publish_command_observations({key: baseline[key] for key in values})
                return

            sent_at = None

            def mark_dispatch() -> None:
                nonlocal baseline, sent_at
                baseline = self._recent_light_rows(resources, preflight)
                self._require_manual_light(baseline, preflight)
                sent_at = datetime.now(UTC)

            await self._write(None, values, before_send=mark_dispatch)
            await self._verify_light(values, baseline, sent_at)

    @staticmethod
    def _require_manual_light(rows: dict[str, ResourceObservation], queried: dict[str, ResourceObservation]) -> None:
        status = rows.get(LIGHT_STATUS)
        reported = queried.get(LIGHT_STATUS)
        if status is None or reported is None or not reported.valid or not reported.available or (
            parse_monitoring_value(status.value, (0, 1)) is None
        ) or (
            (reported.timestamp_ms or 0) >= (status.timestamp_ms or 0)
            and parse_monitoring_value(reported.value, (0, 1)) is None
        ):
            raise HomeAssistantError(
                "M1S night light mode is unknown or controlled by Aqara",
                translation_domain=DOMAIN, translation_key="night_light_mode_unknown",
            )

    async def _read_light(self, resources: tuple[str, ...]) -> dict[str, ResourceObservation]:
        response = await self._api.get_resource_observations({self.did: resources})
        return response.get(self.did, {})

    def _recent_light_rows(self, resources, queried) -> dict[str, ResourceObservation]:
        rows = {}
        for key in resources:
            live = self.coordinator.latest_observation(key)
            cloud = queried.get(key)
            if cloud is not None and (
                not cloud.valid or not cloud.available or cloud.subject_id != self.did or cloud.resource_id != key
            ):
                cloud = None
            # An already accepted observation wins when a cloud row ties it.
            if live is not None and (cloud is None or (live.timestamp_ms or 0) >= (cloud.timestamp_ms or 0)):
                rows[key] = live
            elif cloud is not None:
                rows[key] = cloud
        return rows

    @staticmethod
    def _light_matches(key: str, row: ResourceObservation | None, expected: dict[str, int]) -> bool:
        if row is None or (value := parse_monitoring_value(row.value, LIGHT_BOUNDS[key])) is None:
            return False
        if key == LIGHT_ARGB and LIGHT_BRIGHTNESS in expected:
            # With dedicated brightness confirmation, compare the color channels
            # independently of the ARGB brightness echo.
            return value & 0xFFFFFF == expected[key] & 0xFFFFFF
        return value == expected[key]

    @staticmethod
    def _light_after_dispatch(row: ResourceObservation, previous: ResourceObservation | None, sent_at: datetime) -> bool:
        timestamp = row.timestamp_ms
        if timestamp is None or row.received_at < sent_at or timestamp < sent_at.timestamp() * 1000 - 5_000:
            return False
        before = previous.timestamp_ms if previous is not None else None
        return before is None or timestamp > before or (
            timestamp == before and row.source is ObservationSource.PUSH and row is not previous
            and str(row.value) != str(previous.value)
        )

    async def _verify_light(self, expected, baseline, sent_at: datetime | None) -> None:
        self.command_outcome = "accepted_unconfirmed"
        if sent_at is None:
            raise self._light_unconfirmed()

        queried = {key: row for key, row in baseline.items() if key in expected and self._light_matches(key, row, expected)}

        def confirm() -> bool:
            rows = self._recent_light_rows(expected, queried)
            for key in expected:
                row = rows.get(key)
                before = baseline.get(key)
                if not self._light_matches(key, row, expected) or row.timestamp_ms is None:
                    return False
                if not self._light_matches(key, before, expected) and not self._light_after_dispatch(row, before, sent_at):
                    return False
            self.coordinator.publish_command_observations(rows)
            changed = [row for key, row in rows.items() if not self._light_matches(key, baseline.get(key), expected)]
            sources = {row.source for row in changed}
            if sources == {ObservationSource.PUSH}:
                self.command_outcome = "confirmed_push"
            elif ObservationSource.PUSH in sources:
                self.command_outcome = "confirmed_mixed"
            else:
                self.command_outcome = "confirmed_readback"
            return True

        if confirm():
            return
        with suppress(TimeoutError):
            async with asyncio.timeout(LIGHT_VERIFY_TIMEOUT):
                for delay in LIGHT_VERIFY_DELAYS:
                    if delay:
                        await asyncio.sleep(delay)
                        if confirm():
                            return
                    try:
                        reply = await self._read_light(tuple(expected))
                    except (ClientError, OSError, RuntimeError):
                        continue
                    for key, row in reply.items():
                        prior = queried.get(key)
                        if row.valid and row.available and (prior is None or (row.timestamp_ms or 0) >= (prior.timestamp_ms or 0)):
                            queried[key] = row
                    if confirm():
                        return
        if not confirm():
            raise self._light_unconfirmed()

    @staticmethod
    def _light_unconfirmed() -> HomeAssistantError:
        return HomeAssistantError(
            "M1S night light command was not confirmed by telemetry",
            translation_domain=DOMAIN, translation_key="night_light_unconfirmed",
        )

    @staticmethod
    def _require_idle_sound(values: dict[str, Any]) -> None:
        if any(
            parse_monitoring_value(values.get(resource), (0, 1)) != 0
            for resource in SOUND_STATUS_RESOURCES
        ):
            raise HomeAssistantError("Aqara sound is active or its status is unknown")

    async def _require_ready_curtain(self) -> None:
        values = await self._read(COVER_OPERATION, COVER_CALIBRATED)
        if parse_monitoring_value(values.get(COVER_OPERATION), (0, 3)) not in (0, 2) or (
            parse_monitoring_value(values.get(COVER_CALIBRATED), (0, 1)) != 1
        ):
            raise HomeAssistantError("Aqara curtain is moving, obstructed, uncalibrated or its status is unknown")

    async def set_setting(self, key: str, raw: Any) -> None:
        async with self._lock:
            self._require(key)
            setting = SETTINGS[self.model][key]
            value = setting.validate(raw)
            if self.model == M1S_CN_MODEL:
                self._require_idle_sound(await self._read(*SOUND_STATUS_RESOURCES))
            else:
                await self._require_ready_curtain()
            await self._write(key, {setting.resource_id: value})
            observed = await self._read(setting.resource_id)
            self.command_outcome = "observed_unconfirmed"
            if setting.decode(observed.get(setting.resource_id)) != value:
                raise HomeAssistantError("Aqara setting was not confirmed by cloud readback")
            self.command_outcome = "confirmed_readback"

        await self.coordinator.async_request_refresh()

    async def play(self, name: str, *, tone=None, volume_level=None, duration=None) -> None:
        capability = f"{name}_play"
        async with self._lock:
            self._require(capability)
            settings = SETTINGS[self.model]
            keys = tuple(f"{name}_{field}" for field in ("tone", "volume", "duration"))
            if volume_level is not None:
                if type(volume_level) not in (int, float) or not 0 <= volume_level <= 1:
                    raise HomeAssistantError("Invalid Aqara volume level")
                volume_level = round(volume_level * 100)
            overrides = {}
            for key, raw in zip(keys, (tone, volume_level, duration), strict=True):
                if raw is not None:
                    self._require(key)
                    overrides[key] = settings[key].validate(raw)

            resources = (*SOUND_STATUS_RESOURCES, *(settings[key].resource_id for key in keys))
            current = await self._read(*resources)
            self._require_idle_sound(current)
            current_settings = {
                key: settings[key].decode(current.get(settings[key].resource_id))
                for key in keys
            }
            expected = {**current_settings, **overrides}
            if any(value is None for value in expected.values()):
                raise HomeAssistantError("Aqara playback requires a valid tone, volume and bounded duration")

            changes = {
                key: value for key, value in overrides.items()
                if current_settings[key] != value
            }
            if changes:
                for key in changes:
                    self._require(key)
                await self._write(capability, {settings[key].resource_id: value for key, value in changes.items()})
                observed = await self._read(*resources)
                self._require_idle_sound(observed)
                if any(
                    settings[key].decode(observed.get(settings[key].resource_id)) != value
                    for key, value in expected.items()
                ):
                    raise HomeAssistantError("Aqara playback settings were not confirmed by cloud readback")

            await self._write(capability, {SOUND_CHANNELS[name].status: 1})

    async def _read_notification_resources(self):
        try:
            async with asyncio.timeout(10):
                observations = await self._api.get_resource_observations({self.did: NOTIFICATION_RESOURCES})
        except Exception:
            raise HomeAssistantError("Aqara notification status or settings could not be read") from None
        return observations.get(self.did, {})

    def _require_notification_idle(self, observations, isolated_check: bool) -> None:
        now = time.time_ns() // 1_000_000
        for resource in (ALARM_STATUS, MUSIC_STATUS):
            reported = observations.get(resource)
            if reported is None or not reported.valid:
                raise HomeAssistantError("Aqara notification requires reported Alarm and Music status")
            status = parse_monitoring_value(reported.value, (0, 1))
            timestamp = reported.timestamp_ms
            if status is None or timestamp is None or timestamp < MIN_NOTIFICATION_TIMESTAMP_MS:
                raise HomeAssistantError("Aqara notification status has no usable value or sample time")
            # A recent push can be newer than the separate cloud value query.
            live = self.coordinator.latest_observation(resource)
            if live is not None:
                live_status = parse_monitoring_value(live.value, (0, 1))
                live_time = live.timestamp_ms
                if (live_time or 0) < MIN_NOTIFICATION_TIMESTAMP_MS:
                    live_time = None
                if live_time is None and live_status == 1 and (
                    0 <= now - int(live.received_at.timestamp() * 1000) <= IDLE_VALIDITY_MS
                ):
                    raise HomeAssistantError("Aqara reported a recent active sound with unknown ordering")
                if live_time is not None and live_status is not None and (
                    live_time > timestamp or (live_time == timestamp and live_status == 1)
                ):
                    status, timestamp = live_status, live_time
            fresh = now - timestamp <= IDLE_VALIDITY_MS
            if fresh and status != 0:
                raise HomeAssistantError("Aqara reported recent active Alarm or Music status")
            if not fresh and not isolated_check:
                raise HomeAssistantError("Aqara Alarm or Music status is historical; isolated manual commissioning is required")

    async def play_notification(
        self, *, ringtone=None, custom=None, volume: int, isolated_check: bool = False, guard=None
    ) -> dict[str, Any]:
        """Prepare persistent Music parameters, then issue a single unverified start."""
        async with self._lock:
            self._require(NOTIFICATION_CAPABILITY)
            tone = notification_tone(ringtone, custom, custom_ringtones(self._entry.options, self.did))
            volume = notification_volume(volume)
            expected = {MUSIC_DURATION: 0, MUSIC_TONE: tone, MUSIC_VOLUME: volume}
            current = await self._read_notification_resources()
            self._require_notification_idle(current, isolated_check)
            if any(
                current.get(resource) is None or not current[resource].valid
                or (current[resource].timestamp_ms or 0) < MIN_NOTIFICATION_TIMESTAMP_MS
                or parse_monitoring_value(current[resource].value, (-1, None)) is None
                for resource in expected
            ):
                raise HomeAssistantError("Aqara did not return the Music parameters with usable timestamps")

            changed = {}
            for resource, value in expected.items():
                if parse_monitoring_value(current[resource].value, (-1, None)) != value:
                    changed[resource] = time.time_ns() // 1_000_000
                    await self._write(NOTIFICATION_CAPABILITY, {resource: value}, before_send=guard)

            if changed:
                observed = await self._read_notification_resources()
                self.command_outcome = "observed_unconfirmed"
                for resource, value in expected.items():
                    row = observed.get(resource)
                    if row is None or not row.valid or parse_monitoring_value(row.value, (0, None)) != value:
                        raise HomeAssistantError("Aqara Music parameters were not confirmed; playback was not requested")
                    if resource in changed and (
                        row.timestamp_ms is None
                        or row.timestamp_ms <= current[resource].timestamp_ms
                        or row.timestamp_ms < changed[resource] - 5000
                    ):
                        raise HomeAssistantError("Aqara returned cached Music parameters; playback was not requested")
                self._require_notification_idle(observed, isolated_check)

            await self._write(NOTIFICATION_CAPABILITY, {MUSIC_STATUS: 1}, before_send=guard)
            return {"outcome": self.command_outcome, "ringtone_id": tone, "one_shot": True}

    async def move_curtain(self, capability: str, position: Any = None) -> None:
        async with self._lock:
            self._require(capability)
            if capability == "cover_position":
                if type(position) is not int or not 0 <= position <= 100:
                    raise HomeAssistantError("Aqara curtain position must be an integer from 0 to 100")
                values = {COVER_POSITION: position}
            else:
                values = {COVER_MOTOR_COMMAND: COVER_COMMANDS[capability]}
            if capability != "cover_stop":
                await self._require_ready_curtain()
            await self._write(capability, values)


class AqaraActuatorEntity(CoordinatorEntity):
    """Shared identity and live state for new commissioned entities."""

    _attr_has_entity_name = True

    def __init__(self, actuator: AqaraActuator, capability: str, label: str | None = None) -> None:
        super().__init__(actuator.coordinator)
        self.actuator = actuator
        self.capability = capability
        self._attr_name = label or CAPABILITIES[actuator.model][capability]
        self._attr_unique_id = f"{actuator.did}_ha08_{capability}"
        device = actuator.device
        firmware = device.get("firmwareVersion")
        self._attr_device_info = build_child_device_info(
            actuator.did, device.get("parentDid") or "", device.get("deviceName") or "",
            actuator.model, str(firmware) if firmware is not None else None,
        )
