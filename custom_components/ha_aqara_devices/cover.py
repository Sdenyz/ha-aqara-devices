"""Reported state of the Aqara C3 curtain motor."""
from __future__ import annotations

from homeassistant.components.cover import CoverDeviceClass, CoverEntity, CoverEntityFeature
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .child_devices import parse_monitoring_value
from .const import DOMAIN
from .device_info import build_child_device_info

MODEL = "lumi.curtain.acn04"


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinators = data["child_coordinators"]
    async_add_entities([
        AqaraC3Cover(coordinators[child["did"]], child)
        for child in data["child_devices"]
        if child.get("model") == MODEL and child["did"] in coordinators
    ])


class AqaraC3Cover(CoordinatorEntity, CoverEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = CoverDeviceClass.CURTAIN
    # The physical command direction and write behavior require acceptance testing.
    _attr_supported_features = CoverEntityFeature(0)

    def __init__(self, coordinator, child: dict) -> None:
        super().__init__(coordinator)
        did = child["did"]
        self._attr_unique_id = f"{did}_curtain_cover"
        self._attr_device_info = build_child_device_info(
            did, child["parentDid"], child.get("deviceName") or "Aqara C3",
            MODEL, child.get("firmwareVersion"),
        )

    @property
    def current_cover_position(self) -> int | None:
        return parse_monitoring_value((self.coordinator.data or {}).get("1.1.85"), (0, 100))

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
        return parse_monitoring_value((self.coordinator.data or {}).get("13.4.85"), (0, 3))
