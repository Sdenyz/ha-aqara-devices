"""China M1S night light, using the hub's reported state."""
from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_RGB_COLOR, ColorMode, LightEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .child_devices import parse_monitoring_value
from .const import DOMAIN
from .device_info import build_child_device_info

STATUS = "14.7.111"
ARGB = "14.7.85"
BRIGHTNESS = "14.7.1006"


def pack_argb(percent: int, rgb: tuple[int, int, int]) -> int:
    """Pack Aqara's brightness percentage and three RGB channels."""
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError("Invalid brightness percentage")
    if len(rgb) != 3 or any(type(channel) is not int or not 0 <= channel <= 255 for channel in rgb):
        raise ValueError("Invalid RGB channels")
    red, green, blue = rgb
    return percent << 24 | red << 16 | green << 8 | blue


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        AqaraM1SNightLight(data["child_coordinators"][hub["did"]], data["api"], hub)
        for hub in data["hubs_m1s"]
    ])


class AqaraM1SNightLight(CoordinatorEntity, LightEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "m1s_night_light"
    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    # Opt in after checking firmware-specific write behavior in a test installation.
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, api, hub: dict[str, Any]) -> None:
        super().__init__(coordinator)
        self._api = api
        self._did = hub["did"]
        self._command_lock = asyncio.Lock()
        self._attr_unique_id = f"{self._did}_night_light"
        self._attr_device_info = build_child_device_info(
            self._did, "", hub.get("deviceName") or "Aqara Hub M1S",
            hub["model"], hub.get("firmwareVersion"),
        )

    def _value(self, resource: str, maximum: int) -> int | None:
        return parse_monitoring_value((self.coordinator.data or {}).get(resource), (0, maximum))

    @property
    def is_on(self) -> bool | None:
        status = self._value(STATUS, 3)
        return bool(status) if status in (0, 1) else None

    @property
    def brightness(self) -> int | None:
        percent = self._value(BRIGHTNESS, 100)
        return None if percent is None else round(percent * 255 / 100)

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        color = self._value(ARGB, 0xFFFFFFFF)
        if color is None:
            return None
        return (color >> 16 & 255, color >> 8 & 255, color & 255)

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        return {"smart_night_light": self._value(STATUS, 3) == 3}

    async def async_turn_on(self, **kwargs: Any) -> None:
        async with self._command_lock:
            brightness = kwargs.get(ATTR_BRIGHTNESS)
            rgb = kwargs.get(ATTR_RGB_COLOR)
            if brightness is not None and (type(brightness) is not int or not 0 <= brightness <= 255):
                raise HomeAssistantError("Invalid M1S night light brightness")
            if brightness == 0:
                await self._write({STATUS: 0})
                return
            values = {STATUS: 1}
            percent = self._value(BRIGHTNESS, 100)
            if brightness is not None:
                percent = max(1, round(brightness * 100 / 255))
                values[BRIGHTNESS] = percent
            if rgb is not None:
                if not percent:
                    raise HomeAssistantError("M1S brightness is unknown or zero. Supply brightness with RGB.")
                try:
                    values[ARGB] = pack_argb(percent, rgb)
                except (TypeError, ValueError) as err:
                    raise HomeAssistantError("Invalid M1S night light RGB color") from err
            await self._write(values)

    async def async_turn_off(self, **kwargs: Any) -> None:
        async with self._command_lock:
            await self._write({STATUS: 0})

    async def _write(self, values: dict[str, int]) -> None:
        if not self.available or self._value(STATUS, 3) not in (0, 1):
            raise HomeAssistantError("M1S night light mode is unknown or controlled by Aqara")
        try:
            current = await self._api.get_resource_values(self._did, [STATUS])
        except Exception:
            raise HomeAssistantError("Could not check the current M1S night light mode") from None
        if parse_monitoring_value(current.get(STATUS), (0, 1)) is None:
            raise HomeAssistantError("M1S night light mode is unknown or controlled by Aqara")
        try:
            response = await self._api.res_write({"subjectId": self._did, "data": values})
        except Exception:
            raise HomeAssistantError("M1S night light command outcome is unknown") from None
        if not isinstance(response, dict) or str(response.get("code")) != "0":
            raise HomeAssistantError("Aqara rejected the M1S night light command")
        results = response.get("result")
        if isinstance(results, list) and any(
            isinstance(item, dict) and str(item.get("code", item.get("statusCode", 0))) != "0"
            for item in results
        ):
            raise HomeAssistantError("Aqara reported a partial M1S night light command failure")
        try:
            observed = await self._api.get_resource_values(self._did, values)
        except Exception:
            raise HomeAssistantError("M1S night light state readback failed") from None
        if any(parse_monitoring_value(observed.get(resource), (0, 0xFFFFFFFF)) != expected
               for resource, expected in values.items()):
            raise HomeAssistantError("M1S night light command was not confirmed by state readback")
        self.coordinator.async_set_updated_data({**(self.coordinator.data or {}), **observed})
