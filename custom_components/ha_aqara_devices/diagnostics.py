"""Redacted diagnostics for transport and Aqara state observations."""

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    data = hass.data[DOMAIN][entry.entry_id]
    bridge = data["bridge_manager"]
    return {
        "bridge": bridge.diagnostics() if bridge is not None else None,
        "monitored_devices": [
            coordinator.diagnostics()
            for coordinator in data["child_coordinators"].values()
            if getattr(coordinator, "independent_polling", False)
        ],
    }
