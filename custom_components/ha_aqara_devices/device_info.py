from __future__ import annotations

from inspect import signature

from homeassistant.helpers.device_registry import DeviceInfo, DeviceRegistry

from .const import DOMAIN


_REGISTRY_PARAMETERS = signature(DeviceRegistry.async_get_or_create).parameters
_SUPPORTS_MODEL_ID = "model_id" in _REGISTRY_PARAMETERS
_SUPPORTS_PARENT_ID = "via_device_id" in _REGISTRY_PARAMETERS


def device_parent_fields(registry, entry_id: str, parent_did: str) -> dict:
    if _SUPPORTS_PARENT_ID:
        parent = registry.async_get_device_by_identifier((DOMAIN, parent_did), entry_id)
        return {"via_device_id": parent.id} if parent is not None else {}
    return {"via_device": (DOMAIN, parent_did)}


def build_device_info(did: str, device_name: str, model: str, label: str) -> DeviceInfo:
    info: DeviceInfo = {
        "identifiers": {(DOMAIN, did)},
        "manufacturer": "Aqara",
        "model": model,
        "name": f"{label} ({device_name})",
    }
    if _SUPPORTS_MODEL_ID:
        info["model_id"] = did
    return info


def build_child_device_info(
    did: str,
    parent_did: str,
    device_name: str,
    model: str,
    firmware_version: str | None = None,
) -> DeviceInfo:
    info: DeviceInfo = {
        "identifiers": {(DOMAIN, did)},
        "manufacturer": "Aqara",
        "model": model or "Aqara child device",
        "name": device_name or model or did,
    }
    if _SUPPORTS_MODEL_ID:
        info["model_id"] = model or did
    # Current HA links children by registry ID once all platforms are loaded.
    if parent_did and not _SUPPORTS_PARENT_ID:
        info["via_device"] = (DOMAIN, parent_did)
    if firmware_version:
        info["sw_version"] = firmware_version
    return info
