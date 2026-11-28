"""Reported state of the Aqara C3 curtain motor."""
from __future__ import annotations

from homeassistant.components.cover import ATTR_POSITION, CoverDeviceClass, CoverEntity, CoverEntityFeature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .actuators import C3_MODEL, COVER_OPERATION, COVER_POSITION
from .child_devices import parse_monitoring_value
from .const import DOMAIN
from .device_info import build_child_device_info

async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinators = data["child_coordinators"]
    async_add_entities([
        AqaraC3Cover(coordinators[child["did"]], child, data["actuators"].get(child["did"]))
        for child in data["child_devices"]
        if child.get("model") == C3_MODEL and child["did"] in coordinators
    ])


class AqaraC3Cover(CoordinatorEntity, CoverEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = CoverDeviceClass.CURTAIN
    def __init__(self, coordinator, child: dict, actuator=None) -> None:
        super().__init__(coordinator)
        self._actuator = actuator
        self._attr_supported_features = CoverEntityFeature(0)
        if actuator is not None:
            for name, feature in (
                ("cover_open", CoverEntityFeature.OPEN),
                ("cover_close", CoverEntityFeature.CLOSE),
                ("cover_stop", CoverEntityFeature.STOP),
                ("cover_position", CoverEntityFeature.SET_POSITION),
            ):
                if actuator.enabled(name):
                    self._attr_supported_features |= feature
        did = child["did"]
        self._attr_unique_id = f"{did}_curtain_cover"
        self._attr_device_info = build_child_device_info(
            did, child["parentDid"], child.get("deviceName") or "Aqara C3",
            C3_MODEL, child.get("firmwareVersion"),
        )

    @property
    def current_cover_position(self) -> int | None:
        return parse_monitoring_value((self.coordinator.data or {}).get(COVER_POSITION), (0, 100))

    @property
    def is_closed(self) -> bool | None:
        position = self.current_cover_position
        return None if position is None else position == 0

    @property
    def is_opening(self) -> bool | None:
        operation = self._operation
        return None if operation is None else operation == 1

    @property
    def extra_state_attributes(self) -> dict[str, bool | str | None]:
        operation = self._operation
        return {
            "obstacle_detected": None if operation is None else operation == 3,
            "last_successful_cloud_read": (self.coordinator.data or {}).get("last_successful_cloud_read"),
        }

    @property
    def _operation(self) -> int | None:
        return parse_monitoring_value((self.coordinator.data or {}).get(COVER_OPERATION), (0, 3))

    async def _move(self, command: str, position=None) -> None:
        if self._actuator is None:
            raise HomeAssistantError("This Aqara curtain has no commissioned capabilities")
        await self._actuator.move_curtain(command, position)

    async def async_open_cover(self, **kwargs) -> None:
        await self._move("cover_open")

    async def async_close_cover(self, **kwargs) -> None:
        await self._move("cover_close")

    async def async_stop_cover(self, **kwargs) -> None:
        await self._move("cover_stop")

    async def async_set_cover_position(self, **kwargs) -> None:
        await self._move("cover_position", kwargs.get(ATTR_POSITION))
