from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .bridge_specs import g410_specs_for_model, spec_event_time_key, spec_event_token_key
from .const import A100_PRO_MODEL, A100_PRO_DEVICE_LABEL, DOMAIN, G410_DEVICE_LABEL
from .device_info import build_device_info
from .events import A100_PRO_LIVE_DOOR_EVENT_KEY, G410_EVENTS_DEF
from .sensors import A100_PRO_DOOR_EVENT


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinators: dict[str, DataUpdateCoordinator] = data.get("g410_coordinators", {})
    entities = []

    for doorbell in data.get("g410_doorbells", []):
        did = doorbell["did"]
        coordinator = coordinators.get(did)
        if coordinator is None:
            continue
        for spec in g410_specs_for_model(G410_EVENTS_DEF, doorbell["model"]):
            entities.append(
                AqaraG410Event(
                    coordinator,
                    did,
                    doorbell["deviceName"],
                    doorbell["model"],
                    spec,
                )
            )

    lock_coordinators = data.get("a100_pro_coordinators", {})
    for lock in data.get("a100_pro_locks", []):
        if lock["model"] == A100_PRO_MODEL and (coordinator := lock_coordinators.get(lock["did"])) is not None:
            entities.append(AqaraA100ProDoorEvent(coordinator, lock))

    async_add_entities(entities)


class AqaraG410Event(CoordinatorEntity, EventEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        did: str,
        device_name: str,
        model: str,
        spec: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._did = did
        self._device_name = device_name
        self._model = model
        self._spec = spec
        self._event_token_key = spec_event_token_key(spec)
        self._event_time_key = spec_event_time_key(spec)
        self._last_event_id: Any = None

        self._attr_translation_key = spec["translation_key"]
        self._attr_icon = spec["icon"]
        self._attr_unique_id = f"{did}_{spec['inApp']}"
        self._attr_event_types = [spec["event_type"]]

    @property
    def device_info(self):
        return build_device_info(
            self._did,
            self._device_name,
            self._model,
            G410_DEVICE_LABEL,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._last_event_id = (self.coordinator.data or {}).get(self._event_token_key)

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data or {}
        event_id = data.get(self._event_token_key)
        if event_id is None or event_id == self._last_event_id:
            super()._handle_coordinator_update()
            return

        member_id = data.get(self._spec["key"])
        self._last_event_id = event_id
        if member_id is None:
            super()._handle_coordinator_update()
            return

        event_data: dict[str, Any] = {"member_id": str(member_id)}
        event_time = data.get(self._event_time_key)
        if event_time is not None:
            event_data["time"] = event_time
        self._trigger_event(self._spec["event_type"], event_data)
        self.async_write_ha_state()


class AqaraA100ProDoorEvent(CoordinatorEntity, EventEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "a100_pro_live_door_event"
    _attr_event_types = list(A100_PRO_DOOR_EVENT["options"])

    def __init__(self, coordinator: DataUpdateCoordinator, device: dict[str, Any]) -> None:
        super().__init__(coordinator)
        did = device["did"]
        self._attr_unique_id = f"{did}_{A100_PRO_LIVE_DOOR_EVENT_KEY}"
        self._attr_device_info = build_device_info(
            did, device["deviceName"], device["model"], A100_PRO_DEVICE_LABEL
        )
        self._last_event_id = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        existing = (self.coordinator.data or {}).get(A100_PRO_LIVE_DOOR_EVENT_KEY)
        if existing is not None:
            self._last_event_id = existing[0]

    @callback
    def _handle_coordinator_update(self) -> None:
        occurrence = (self.coordinator.data or {}).get(A100_PRO_LIVE_DOOR_EVENT_KEY)
        if occurrence is None or occurrence[0] == self._last_event_id:
            super()._handle_coordinator_update()
            return
        self._last_event_id, event_type = occurrence
        self._trigger_event(event_type)
        self.async_write_ha_state()
