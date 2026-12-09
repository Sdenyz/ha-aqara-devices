"""Explicit HA actions for one-shot Music and read-only scene discovery."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import A100_PRO_MODEL, DOMAIN, M1S_CN_MODEL
from .scenes import read_scene_metadata

PLAY_NOTIFICATION = "play_notification"
DISCOVER_SCENES = "discover_scenes"
_DEVICE_ID = vol.Required("device_id")

PLAY_SCHEMA = vol.Schema({
    _DEVICE_ID: cv.string,
    vol.Exclusive("ringtone", "selection"): vol.Any(int, str),
    vol.Exclusive("custom_ringtone", "selection"): vol.Any(int, str),
    vol.Required("volume"): vol.Any(int, float, str),
    vol.Optional("isolated_manual_check", default=False): cv.boolean,
})
SCENE_SCHEMA = vol.Schema({
    _DEVICE_ID: cv.string,
    vol.Optional("scene_id"): vol.All(cv.string, vol.Length(min=1, max=128)),
})


def _resolve_device(hass: HomeAssistant, device_id: str, models: set[str]):
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise HomeAssistantError("Select an Aqara device loaded by this integration")
    identifiers = {identifier for domain, identifier in device.identifiers if domain == DOMAIN}
    runtime = hass.data.get(DOMAIN, {})
    matches = []
    owner = getattr(device, "config_entry_id", None)
    for entry_id in (owner,) if owner is not None else device.config_entries:
        entry = runtime.get(entry_id)
        if entry is None or entry.get("bridge_manager") is None:
            continue
        for group in ("hubs_m1s", "a100_pro_locks"):
            matches.extend(
                (entry, item["did"]) for item in entry.get(group, ())
                if item["did"] in identifiers and item["model"] in models
            )
    if len(matches) != 1:
        raise HomeAssistantError("Select one supported device from a single loaded Aqara entry")
    return matches[0]


async def _require_admin(hass: HomeAssistant, call: ServiceCall) -> None:
    user_id = call.context.user_id
    user = await hass.auth.async_get_user(user_id) if user_id is not None else None
    if user is None or not user.is_admin:
        raise HomeAssistantError("This Aqara action requires a Home Assistant administrator")


def register_actions(hass: HomeAssistant) -> None:
    async def play_notification(call: ServiceCall) -> dict:
        isolated_check = call.data["isolated_manual_check"]
        if isolated_check:
            await _require_admin(hass, call)
            if call.context.parent_id is not None:
                raise HomeAssistantError("Isolated commissioning requires a direct manual action")
        entry, did = _resolve_device(hass, call.data["device_id"], {M1S_CN_MODEL})
        actuator = entry["actuators"].get(did)
        if actuator is None:
            raise HomeAssistantError("The selected M1S notification controller is unavailable")
        return await actuator.play_notification(
            ringtone=call.data.get("ringtone"),
            custom=call.data.get("custom_ringtone"),
            volume=call.data["volume"],
            isolated_check=isolated_check,
        )

    async def discover_scenes(call: ServiceCall) -> dict:
        await _require_admin(hass, call)
        entry, did = _resolve_device(hass, call.data["device_id"], {M1S_CN_MODEL, A100_PRO_MODEL})
        return await read_scene_metadata(entry["api"], did, call.data.get("scene_id"))

    hass.services.async_register(
        DOMAIN, PLAY_NOTIFICATION, play_notification, schema=PLAY_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, DISCOVER_SCENES, discover_scenes, schema=SCENE_SCHEMA, supports_response=SupportsResponse.ONLY
    )
