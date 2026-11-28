"""Redacted diagnostics for transport and Aqara state observations."""

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    bridge = data.get("bridge_manager")
    return {
        "bridge": bridge.diagnostics() if bridge is not None else None,
        "actuator_outcomes": [
            {"model": actuator.model, "outcome": actuator.command_outcome}
            for actuator in data.get("actuators", {}).values()
        ],
        "monitored_devices": [
            coordinator.diagnostics()
            for coordinator in data.get("child_coordinators", {}).values()
            if getattr(coordinator, "independent_polling", False)
        ],
    }
