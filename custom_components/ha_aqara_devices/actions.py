"""Public HA actions for native notifications, commissioning and scene management."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import A100_PRO_MODEL, DOMAIN, M1S_CN_MODEL
from .notification_scenes import aqara_id
from .safety import StorageFailure
from .scene_notifications import SceneNotificationError
from .scenes import read_scene_metadata

PLAY_NOTIFICATION = "play_notification"
PLAY_NOTIFICATION_DIRECT = "play_notification_direct"
MANAGE_NOTIFICATION_SCENE = "manage_notification_scene"
DISCOVER_SCENES = "discover_scenes"
_DEVICE_ID = vol.Required("device_id")
_SOUND_FIELDS = {
    vol.Exclusive("ringtone", "selection"): vol.Any(int, str),
    vol.Exclusive("custom_ringtone", "selection"): vol.Any(int, str),
}

PLAY_SCHEMA = vol.Schema({
    _DEVICE_ID: cv.string,
    **_SOUND_FIELDS,
    vol.Required("volume"): vol.Any(int, float, str),
    vol.Optional("isolated_manual_check", default=False): cv.boolean,
})
MANAGE_SCHEMA = vol.Schema({
    _DEVICE_ID: cv.string,
    vol.Required("operation"): vol.In(("list", "prepare", "adopt", "delete", "detach")),
    **_SOUND_FIELDS,
    vol.Optional("volume"): vol.Any(int, float, str),
    vol.Optional("scene_id"): vol.All(cv.string, vol.Length(min=1, max=128)),
    vol.Optional("confirmation"): vol.All(cv.string, vol.Length(min=1, max=128)),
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
        raise SceneNotificationError("notification_admin")


def _resolve_hub(hass: HomeAssistant, device_id: str):
    try:
        return _resolve_device(hass, device_id, {M1S_CN_MODEL})
    except HomeAssistantError:
        raise SceneNotificationError("invalid_notification_hub") from None


def register_actions(hass: HomeAssistant) -> None:
    async def recover_bridge(call: ServiceCall) -> None:
        await _require_admin(hass, call)
        runtime = hass.data.get(DOMAIN, {}).get(call.data["config_entry_id"], {})
        bridge = runtime.get("bridge_manager")
        try:
            if (call.context.parent_id is None and call.data["confirm"] is True and bridge
                    and await bridge.recover(call.data["operation"])):
                return
        except StorageFailure:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="bridge_storage") from None
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="bridge_recovery_denied")

    async def play_notification(call: ServiceCall) -> dict:
        if call.data["isolated_manual_check"]:
            raise SceneNotificationError("notification_legacy_option")
        entry, did = _resolve_hub(hass, call.data["device_id"])
        engine = entry.get("scene_notifications")
        if engine is None:
            raise SceneNotificationError("scene_registry_unavailable")
        return await engine.play(did, engine.parse_sound(did, call.data))

    async def play_notification_direct(call: ServiceCall) -> dict:
        isolated_check = call.data["isolated_manual_check"]
        if isolated_check:
            await _require_admin(hass, call)
            if call.context.parent_id is not None:
                raise HomeAssistantError("Isolated commissioning requires a direct manual action")
        entry, did = _resolve_hub(hass, call.data["device_id"])
        actuator = entry["actuators"].get(did)
        if actuator is None:
            raise HomeAssistantError("The selected M1S notification controller is unavailable")
        return await actuator.play_notification(
            ringtone=call.data.get("ringtone"),
            custom=call.data.get("custom_ringtone"),
            volume=call.data["volume"],
            isolated_check=isolated_check,
            guard=entry["scene_notifications"].direct_guard(did),
        )

    async def manage_notification_scene(call: ServiceCall) -> dict:
        await _require_admin(hass, call)
        entry, did = _resolve_hub(hass, call.data["device_id"])
        engine = entry.get("scene_notifications")
        if engine is None:
            raise SceneNotificationError("scene_registry_unavailable")
        operation = call.data["operation"]
        scene_id = call.data.get("scene_id")
        confirmation = call.data.get("confirmation")
        sound = None
        if operation in {"prepare", "adopt"}:
            if confirmation is not None or (operation == "prepare" and scene_id is not None) or (
                operation == "adopt" and aqara_id(scene_id) is None
            ):
                raise SceneNotificationError("notification_manage_input")
            sound = engine.parse_sound(did, call.data)
        elif any(field in call.data for field in ("ringtone", "custom_ringtone", "volume")) or (
            operation == "list" and (scene_id is not None or confirmation is not None)
        ):
            raise SceneNotificationError("notification_manage_input")
        return await engine.manage(did, operation, sound=sound, scene_id=scene_id, confirmation=confirmation)

    async def discover_scenes(call: ServiceCall) -> dict:
        await _require_admin(hass, call)
        entry, did = _resolve_device(hass, call.data["device_id"], {M1S_CN_MODEL, A100_PRO_MODEL})
        return await read_scene_metadata(entry["api"], did, call.data.get("scene_id"))

    hass.services.async_register(
        DOMAIN, "recover_bridge", recover_bridge, schema=vol.Schema({
            vol.Required("config_entry_id"): cv.string,
            vol.Required("operation"): vol.In(("accept_retention", "reenroll", "acknowledge")),
            vol.Required("confirm"): bool,
        }),
    )
    hass.services.async_register(
        DOMAIN, PLAY_NOTIFICATION, play_notification, schema=PLAY_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, PLAY_NOTIFICATION_DIRECT, play_notification_direct, schema=PLAY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, MANAGE_NOTIFICATION_SCENE, manage_notification_scene, schema=MANAGE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, DISCOVER_SCENES, discover_scenes, schema=SCENE_SCHEMA, supports_response=SupportsResponse.ONLY
    )
