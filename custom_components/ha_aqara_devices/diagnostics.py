"""Redacted diagnostics for transport and Aqara state observations."""

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    bridge = data.get("bridge_manager")
    usage = data.get("usage")
    notifications = data.get("scene_notifications")
    return {
        "local_usage": usage.diagnostics() if usage is not None else None,
        "scene_notifications": notifications.diagnostics() if notifications is not None else None,
        "bridge": bridge.diagnostics() if bridge is not None else None,
        "actuator_outcomes": [
            {"model": actuator.model, "outcome": actuator.command_outcome}
            for actuator in data.get("actuators", {}).values()
        ],
        "monitored_devices": [
            coordinator.diagnostics()
            for key in ("child_coordinators", "a100_pro_coordinators")
            for coordinator in data.get(key, {}).values()
            if getattr(coordinator, "independent_polling", False)
        ],
    }
