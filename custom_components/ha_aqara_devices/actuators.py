"""Narrow, opt-in Aqara actuator profiles for hardware commissioning."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .child_devices import parse_monitoring_value
from .const import M1S_CN_MODEL
from .device_info import build_child_device_info

C3_MODEL = "lumi.curtain.acn04"
CONF_COMMISSIONED_ACTUATORS = "commissioned_actuators"
DURATION_LIMIT = 10
COVER_OPERATION = "13.4.85"
COVER_CALIBRATED = "4.1.85"
COVER_POSITION = "1.1.85"
COVER_MOTOR_COMMAND = "14.2.85"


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

    async def _write(self, capability: str, values: dict[str, int]) -> None:
        # Check again after awaited preflight operations in case the grant changed.
        self._require(capability)
        try:
            async with asyncio.timeout(10):
                response = await self._api.res_write(
                    {"subjectId": self.did, "data": values}, retry_on_auth=False
                )
        except Exception:
            raise HomeAssistantError("Aqara command outcome is unknown; check the device before repeating it") from None
        if not _response_accepted(response):
            raise HomeAssistantError("Aqara did not accept the complete command")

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
            if setting.decode(observed.get(setting.resource_id)) != value:
                raise HomeAssistantError("Aqara setting was not confirmed by cloud readback")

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
