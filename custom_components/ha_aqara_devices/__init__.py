from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
from functools import partial
import logging
from typing import Any, Awaitable, Callable

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import aiohttp_client, config_validation as cv, device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.typing import ConfigType

from .child_devices import (
    MONITORING_RESOURCES,
    VIRTUAL_CURTAIN_MODEL,
    build_child_active_subscriptions,
    build_child_entity_specs,
    child_enabled_resource_ids,
    child_polling_required_dids,
    child_resource_spec_maps,
    child_specs_by_did,
)
from .const import (
    A100_PRO_MODEL,
    A100_PRO_MODELS,
    ACN002_MODELS,
    BRIDGE_SANITY_INTERVAL_SECONDS,
    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
    CONF_APP_ID,
    CONF_APP_KEY,
    CONF_BRIDGE_TOKEN,
    CONF_BRIDGE_URL,
    CONF_KEY_ID,
    DATA_CAMERA_CANDIDATES,
    DOMAIN,
    DEFAULT_BRIDGE_URL,
    FP2_MODEL,
    FP300_MODEL,
    G2H_PRO_MODELS,
    G410_MODELS,
    G4_MODELS,
    G3_MODELS,
    M100_MODELS,
    M1S_CN_MODEL,
    M200_MODELS,
    M3_MODELS,
    PLATFORMS,
    PRESENCE_MODELS,
    TOKEN_REFRESH_STARTUP_MARGIN_SECONDS,
    U200_INTERVAL_SECONDS,
    U200_MODELS,
)
from .entity_migration import remove_obsolete_g410_entities

_LOGGER = logging.getLogger(__name__)

BRIDGE_START_RETRY_INITIAL_SECONDS = 5
BRIDGE_START_RETRY_MAX_SECONDS = 30
SERVICE_OPEN_PAIRING_MODE = "open_pairing_mode"
SERVICE_CLOSE_PAIRING_MODE = "close_pairing_mode"
ATTR_DID = "did"
PAIRING_PARENT_DEVICE_KEYS = (
    "cameras",
    "g2h_pro_cameras",
    "hubs_m3",
    "hubs_m100",
    "hubs_m200",
)

PAIRING_OPEN_SERVICE_SCHEMA = vol.Schema({vol.Required(ATTR_DID): cv.string})
PAIRING_CLOSE_SERVICE_SCHEMA = vol.Schema({vol.Required(ATTR_DID): cv.string})

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    from .actions import register_actions

    async def _handle_open_pairing_mode(call: ServiceCall) -> None:
        did = str(call.data[ATTR_DID]).strip()
        api = _api_for_pairing_hub(hass, did)
        response = await api.open_device_connect(did)
        if str(response.get("code")) != "0":
            raise HomeAssistantError("Failed to open Aqara pairing mode")
        _LOGGER.info("Opened Aqara pairing mode")

    async def _handle_close_pairing_mode(call: ServiceCall) -> None:
        did = str(call.data[ATTR_DID]).strip()
        api = _api_for_pairing_hub(hass, did)
        response = await api.close_device_connect(did)
        if str(response.get("code")) != "0":
            raise HomeAssistantError("Failed to close Aqara pairing mode")
        _LOGGER.info("Closed Aqara pairing mode")

    hass.services.async_register(
        DOMAIN,
        SERVICE_OPEN_PAIRING_MODE,
        _handle_open_pairing_mode,
        schema=PAIRING_OPEN_SERVICE_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CLOSE_PAIRING_MODE,
        _handle_close_pairing_mode,
        schema=PAIRING_CLOSE_SERVICE_SCHEMA,
    )
    register_actions(hass)
    return True


def _build_resilient_update(
    fetch_method: Callable[[], Awaitable[dict[str, Any]]],
    label: str,
    unavailable_after_failures: int,
) -> Callable[[], Awaitable[dict[str, Any]]]:
    from .api import AqaraAuthError

    state: dict[str, Any] = {"failures": 0, "last_data": None}

    async def _async_update() -> dict[str, Any]:
        try:
            data = await fetch_method()
        except AqaraAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:
            state["failures"] += 1
            if state["last_data"] is not None and state["failures"] < unavailable_after_failures:
                _LOGGER.warning(
                    "Aqara %s update failed (%s/%s, %s); retaining last known state",
                    label,
                    state["failures"],
                    unavailable_after_failures,
                    type(err).__name__,
                )
                return state["last_data"]
            raise UpdateFailed(f"Aqara {label} update failed ({type(err).__name__})") from None

        state["last_data"] = data
        state["failures"] = 0
        return data

    return _async_update


def _create_resilient_coordinator(
    hass: HomeAssistant,
    did: str,
    label: str,
    fetch_method: Callable[[], Awaitable[dict[str, Any]]],
    interval_seconds: int,
    unavailable_after_failures: int,
) -> DataUpdateCoordinator:
    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=f"{DOMAIN}-{label}",
        update_method=_build_resilient_update(
            fetch_method,
            label,
            unavailable_after_failures,
        ),
        update_interval=timedelta(seconds=interval_seconds),
    )
    hass.async_create_task(coordinator.async_refresh())
    return coordinator


async def _async_refresh_coordinators_after_setup(
    label: str,
    coordinators: list[DataUpdateCoordinator],
    delay_seconds: int = 5,
) -> None:
    """Refresh coordinators once after entities have subscribed to updates."""
    if not coordinators:
        return

    await asyncio.sleep(delay_seconds)
    for coordinator in coordinators:
        try:
            await coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.debug("Delayed Aqara %s refresh failed (%s)", label, type(err).__name__)


def _setup_device_state_coordinators(
    hass: HomeAssistant,
    api,
    devices: list[dict[str, Any]],
    label: str,
    state_defs: list[dict[str, Any]],
    state_defs_for_model: Callable[[str], list[dict[str, Any]]] | None = None,
) -> dict[str, DataUpdateCoordinator]:
    coordinators: dict[str, DataUpdateCoordinator] = {}
    for device in devices:
        did = device["did"]
        device_state_defs = (
            state_defs_for_model(str(device.get("model") or ""))
            if state_defs_for_model
            else state_defs
        )
        coordinators[did] = _create_resilient_coordinator(
            hass,
            did,
            label,
            partial(api.get_device_states, did, device_state_defs),
            BRIDGE_SANITY_INTERVAL_SECONDS,
            BRIDGE_UNAVAILABLE_AFTER_FAILURES,
        )
    return coordinators


def _setup_presence_coordinators(
    hass: HomeAssistant,
    api,
    presence_devices: list[dict[str, Any]],
) -> dict[str, dict[str, DataUpdateCoordinator]]:
    coordinators: dict[str, dict[str, DataUpdateCoordinator]] = {}

    for presence in presence_devices:
        did = presence["did"]
        model = str(presence.get("model") or "")
        if model == FP2_MODEL:
            device_coordinators = {
                "fast": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-fast",
                    partial(api.get_presence_fast_state, did, model),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
                "presence": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-presence",
                    partial(api.get_fp2_presence, did),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
                "medium": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-medium",
                    partial(api.get_presence_medium_state, did, model),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
                "slow": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-slow",
                    partial(api.get_presence_slow_state, did, model),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
            }
        elif model == FP300_MODEL:
            device_coordinators = {
                "fast": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-fast",
                    partial(api.get_presence_fast_state, did, model),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
                "medium": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-medium",
                    partial(api.get_presence_medium_state, did, model),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
                "slow": _create_resilient_coordinator(
                    hass,
                    did,
                    "presence-slow",
                    partial(api.get_presence_slow_state, did, model),
                    BRIDGE_SANITY_INTERVAL_SECONDS,
                    BRIDGE_UNAVAILABLE_AFTER_FAILURES,
                ),
            }
        else:
            continue

        coordinators[did] = device_coordinators

    return coordinators


def _setup_u200_coordinators(
    hass: HomeAssistant,
    api,
    u200_locks: list[dict[str, Any]],
) -> dict[str, DataUpdateCoordinator]:
    coordinators: dict[str, DataUpdateCoordinator] = {}
    for lock in u200_locks:
        did = lock["did"]
        coordinators[did] = _create_resilient_coordinator(
            hass,
            did,
            "u200-lock-state",
            partial(api.get_u200_state, did),
            U200_INTERVAL_SECONDS,
            BRIDGE_UNAVAILABLE_AFTER_FAILURES,
        )
    return coordinators


def _setup_child_coordinators(
    hass: HomeAssistant,
    entry: ConfigEntry,
    api,
    child_entity_specs: list[dict[str, Any]],
    enabled_unique_ids: set[str],
    known_unique_ids: set[str],
    leak_journal=None,
) -> tuple[dict[str, DataUpdateCoordinator], dict[str, list[str]]]:
    from .monitored import MonitoredCoordinator

    coordinators: dict[str, DataUpdateCoordinator] = {}
    resource_ids_by_did: dict[str, list[str]] = {}
    for did, specs in child_specs_by_did(child_entity_specs).items():
        resource_ids = child_enabled_resource_ids(enabled_unique_ids, specs, known_unique_ids=known_unique_ids)
        resource_ids_by_did[did] = resource_ids
        if any(spec.get("poll_when_connected") for spec in specs):
            coordinators[did] = MonitoredCoordinator(
                hass, _LOGGER, f"{DOMAIN}-child-state", api, did, resource_ids, specs, entry=entry, leak_journal=leak_journal
            )
        else:
            coordinators[did] = _create_resilient_coordinator(
                hass,
                did,
                "child-state",
                partial(api.get_resource_values, did, resource_ids),
                BRIDGE_SANITY_INTERVAL_SECONDS,
                BRIDGE_UNAVAILABLE_AFTER_FAILURES,
            )
    return coordinators, resource_ids_by_did


def _sync_child_coordinator_resources(
    child_entity_specs: list[dict[str, Any]],
    enabled_unique_ids: set[str],
    known_unique_ids: set[str],
    resource_ids_by_did: dict[str, list[str]],
) -> None:
    for did, specs in child_specs_by_did(child_entity_specs).items():
        resource_ids = child_enabled_resource_ids(
            enabled_unique_ids,
            specs,
            known_unique_ids=known_unique_ids,
        )
        resource_ids_by_did.setdefault(did, [])[:] = resource_ids


def _api_for_pairing_hub(hass: HomeAssistant, did: str):
    if not did:
        raise HomeAssistantError("Aqara hub DID is required")

    domain_data = hass.data.get(DOMAIN, {})
    for entry_data in domain_data.values():
        if not isinstance(entry_data, dict):
            continue
        for key in PAIRING_PARENT_DEVICE_KEYS:
            for device in entry_data.get(key, []):
                if str(device.get("did") or "").strip() == did:
                    return entry_data["api"]

    raise HomeAssistantError(
        f"Aqara hub DID {did} was not found among loaded pairing-capable hubs"
    )


def _entry_bridge_value(entry: ConfigEntry, key: str, default: str = "") -> str:
    return str(entry.options.get(key) or entry.data.get(key) or default).strip()


def _has_aqara_value(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def _first_aqara_value(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = data.get(key)
        if _has_aqara_value(value):
            return value
    return None


def _flatten_aqara_items(data: Any) -> list[dict[str, Any]]:
    raw_result = data.get("result", []) if isinstance(data, dict) else data
    if isinstance(raw_result, list):
        return [item for item in raw_result if isinstance(item, dict)]
    if isinstance(raw_result, dict):
        for key in ("data", "items", "list", "devices", "result"):
            maybe = raw_result.get(key)
            if isinstance(maybe, list):
                return [item for item in maybe if isinstance(item, dict)]
        if raw_result:
            return [raw_result]
    return []


def _normalize_child_device(
    raw: dict[str, Any],
    fallback_parent_did: str | None = None,
    *,
    allow_missing_parent: bool = False,
) -> dict[str, Any] | None:
    did = str(_first_aqara_value(raw, ("did", "deviceId", "subjectId")) or "").strip()
    parent_did = str(_first_aqara_value(raw, ("parentDid", "parentDeviceId", "gatewayDid")) or fallback_parent_did or "").strip()
    model = str(_first_aqara_value(raw, ("model", "modelId", "modelID", "deviceModel", "modelName")) or "").strip()
    if not did or (not parent_did and not allow_missing_parent):
        _LOGGER.debug("Ignoring Aqara child device with missing identifiers")
        return None
    if did == parent_did:
        _LOGGER.debug("Ignoring Aqara child device with matching child and parent identifiers")
        return None

    device_name = str(
        _first_aqara_value(raw, ("deviceName", "name", "nickName", "nickname", "displayName")) or model or did
    ).strip()
    normalized = {
        "did": did,
        "parentDid": parent_did,
        "modelType": raw.get("modelType"),
        "state": raw.get("state"),
        "model": model,
        "deviceName": device_name,
        "firmwareVersion": raw.get("firmwareVersion"),
        "positionId": raw.get("positionId"),
    }
    for key, value in raw.items():
        normalized.setdefault(key, value)
    return normalized


def _merge_child_device(existing: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    if existing is None:
        return new
    merged = dict(existing)
    for key, value in new.items():
        if key in {"did", "parentDid", "model"}:
            if not _has_aqara_value(merged.get(key)) and _has_aqara_value(value):
                merged[key] = value
            continue
        if _has_aqara_value(value) or not _has_aqara_value(merged.get(key)):
            merged[key] = value
    return merged


async def _discover_child_devices(api, parent_devices: list[dict[str, Any]], all_devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    children_by_did: dict[str, dict[str, Any]] = {}
    parent_dids = {str(device.get("did") or "").strip() for device in parent_devices if device.get("did")}

    for device in all_devices:
        parent_did = str(_first_aqara_value(device, ("parentDid", "parentDeviceId", "gatewayDid")) or "").strip()
        if not parent_did or parent_did not in parent_dids:
            continue
        child = _normalize_child_device(device)
        if child is not None:
            children_by_did[child["did"]] = _merge_child_device(children_by_did.get(child["did"]), child)

    for parent in parent_devices:
        parent_did = str(parent.get("did") or "").strip()
        if not parent_did:
            continue
        try:
            data = await api.query_device_sub_info(parent_did)
        except Exception:
            _LOGGER.debug("Failed to query Aqara child devices")
            continue
        if not isinstance(data, dict) or str(data.get("code")) != "0":
            _LOGGER.debug("Aqara child device query failed")
            continue
        for raw_child in _flatten_aqara_items(data):
            child = _normalize_child_device(raw_child, parent_did)
            if child is not None:
                children_by_did[child["did"]] = _merge_child_device(children_by_did.get(child["did"]), child)

    # The account-level device list can identify supported models even when
    # the Aqara child query is incomplete or unavailable.
    for device in all_devices:
        model = str(_first_aqara_value(device, ("model", "modelId", "modelID", "deviceModel", "modelName")) or "").strip()
        if model not in MONITORING_RESOURCES or model == M1S_CN_MODEL:
            continue
        child = _normalize_child_device(device, allow_missing_parent=True)
        if child is not None:
            children_by_did.setdefault(child["did"], child)

    return list(children_by_did.values())


async def _query_child_resource_info(api, child_devices: list[dict[str, Any]]) -> dict[str, Any]:
    resource_info: dict[str, Any] = {}
    models = {str(device.get("model") or "").strip() for device in child_devices}
    models -= MONITORING_RESOURCES.keys() | {"", VIRTUAL_CURTAIN_MODEL}
    for model in sorted(models):
        try:
            data = await api.query_resource_info(model)
        except Exception:
            _LOGGER.debug("Failed to query Aqara child resource info for model %s", model)
            continue
        if not isinstance(data, dict) or str(data.get("code")) != "0":
            _LOGGER.debug("Aqara resource catalog unavailable for model %s", model)
            continue
        resource_info[model] = data.get("result")
    return resource_info


def _group_child_devices_by_parent(child_devices: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for child in child_devices:
        if parent_did := child.get("parentDid"):
            grouped.setdefault(str(parent_did), []).append(child)
    return grouped


def _register_child_devices(
    hass: HomeAssistant,
    entry: ConfigEntry,
    child_devices: list[dict[str, Any]],
    independently_supported_dids: set[str],
) -> None:
    from .device_info import build_child_device_info, device_parent_fields

    device_registry = dr.async_get(hass)
    for child in child_devices:
        did = str(child.get("did") or "").strip()
        parent_did = str(child.get("parentDid") or "").strip()
        if not did or not parent_did or child.get("model") == VIRTUAL_CURTAIN_MODEL:
            continue

        parent_fields = device_parent_fields(device_registry, entry.entry_id, parent_did)
        if did in independently_supported_dids:
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, did)},
                **parent_fields,
            )
            continue

        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            **build_child_device_info(
                did, "", str(child.get("deviceName") or did),
                str(child.get("model") or ""),
                None if child.get("firmwareVersion") is None else str(child["firmwareVersion"]),
            ),
            **parent_fields,
        )


def _enabled_unique_ids_for_entry(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    entity_registry = er.async_get(hass)
    return {
        str(registry_entry.unique_id)
        for registry_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if registry_entry.unique_id and registry_entry.disabled_by is None
    }


def _known_unique_ids_for_entry(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    entity_registry = er.async_get(hass)
    return {
        str(registry_entry.unique_id)
        for registry_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if registry_entry.unique_id
    }


async def _async_start_bridge_with_retry(entry: ConfigEntry, bridge_manager) -> None:
    from .api import AqaraAuthError

    delay = BRIDGE_START_RETRY_INITIAL_SECONDS
    attempt = 1
    while True:
        try:
            _LOGGER.info("Aqara bridge startup attempt %s for %s", attempt, entry.title)
            await bridge_manager.async_start()
        except asyncio.CancelledError:
            raise
        except AqaraAuthError as err:
            _LOGGER.error("Aqara bridge startup stopped because authentication failed: %s", err)
            return
        except Exception as err:
            await bridge_manager.async_stop()
            _LOGGER.warning(
                "Aqara bridge is not ready (%s); retrying in %s seconds",
                type(err).__name__,
                delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, BRIDGE_START_RETRY_MAX_SECONDS)
            attempt += 1
            continue

        _LOGGER.info("Aqara bridge started for %s", entry.title)
        return


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    from homeassistant.helpers.storage import Store

    from .api import AqaraApi, AqaraAuthError
    from .bridge_specs import (
        A100_PRO_STATE_SPECS,
        ACN002_STATE_SPECS,
        G2H_PRO_STATE_SPECS,
        G410_STATE_SPECS,
        G4_STATE_SPECS,
        G3_STATE_SPECS,
        M100_STATE_SPECS,
        M200_STATE_SPECS,
        M3_STATE_SPECS,
        build_active_subscriptions,
        g410_state_specs_for_model,
    )
    from .camera_config import build_camera_candidates
    from .monitored import MonitoredCoordinator
    from .polling import GroupedPoller
    from .push import AqaraBridgePushManager
    from .usage import UsageCounters

    usage_store = Store(hass, 1, f"{DOMAIN}.usage.{entry.entry_id}", private=True)
    usage = UsageCounters(usage_store, await usage_store.async_load())
    session = aiohttp_client.async_get_clientsession(hass)

    def _persist_auth(auth: dict[str, Any]) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, **auth})

    api = AqaraApi(
        entry.data["area"],
        session,
        app_id=entry.data.get(CONF_APP_ID, ""),
        app_key=entry.data.get(CONF_APP_KEY, ""),
        key_id=entry.data.get(CONF_KEY_ID, ""),
        access_token=entry.data.get("access_token"),
        refresh_token=entry.data.get("refresh_token"),
        open_id=entry.data.get("open_id"),
        expires_at=entry.data.get("expires_at"),
        auth_updated_callback=_persist_auth,
        usage=usage,
    )

    try:
        if not entry.data.get(CONF_APP_ID) or not entry.data.get(CONF_APP_KEY) or not entry.data.get(CONF_KEY_ID):
            raise ConfigEntryAuthFailed(
                "Aqara developer credentials are missing. Reconfigure the integration with app_id, app_key, and key_id."
            )
        if not entry.data.get("access_token") or not entry.data.get("refresh_token"):
            raise ConfigEntryAuthFailed(
                "Aqara Open API tokens missing. Reconfigure the integration with the new authorization-code flow."
            )
        await api.ensure_valid_access_token(TOKEN_REFRESH_STARTUP_MARGIN_SECONDS)
        devices = await api.get_devices()

        cameras = [device for device in devices if device.get("model") in G3_MODELS]
        g2h_pro_cameras = [device for device in devices if device.get("model") in G2H_PRO_MODELS]
        g410_doorbells = [device for device in devices if device.get("model") in G410_MODELS]
        g4_doorbells = [device for device in devices if device.get("model") in G4_MODELS]
        hubs_m3 = [device for device in devices if device.get("model") in M3_MODELS]
        hubs_m100 = [device for device in devices if device.get("model") in M100_MODELS]
        hubs_m1s = [device for device in devices if device.get("model") == M1S_CN_MODEL and device.get("did")]
        hubs_m200 = [device for device in devices if device.get("model") in M200_MODELS]
        a100_pro_locks = [device for device in devices if device.get("model") in A100_PRO_MODELS]
        acn002_locks = [device for device in devices if device.get("model") in ACN002_MODELS]
        presence_devices = [device for device in devices if device.get("model") in PRESENCE_MODELS]
        u200_locks = [device for device in devices if device.get("model") in U200_MODELS]
        camera_candidates = build_camera_candidates(
            cameras,
            g2h_pro_cameras,
            g410_doorbells,
            g4_doorbells,
        )
        remove_obsolete_g410_entities(hass, entry.entry_id, g410_doorbells)

        hub_parent_devices = [
            *cameras,
            *g2h_pro_cameras,
            *hubs_m3,
            *hubs_m100,
            *hubs_m200,
            *hubs_m1s,
        ]
        child_devices = await _discover_child_devices(api, hub_parent_devices, devices)
        child_devices_by_parent = _group_child_devices_by_parent(child_devices)
        supported_dids = {
            str(device.get("did") or "")
            for device in (
                cameras
                + g2h_pro_cameras
                + g410_doorbells
                + g4_doorbells
                + hubs_m3
                + hubs_m100
                + hubs_m200
                + hubs_m1s
                + a100_pro_locks
                + acn002_locks
                + presence_devices
                + u200_locks
            )
            if device.get("did")
        }
        generic_devices = [
            device for device in child_devices if device["did"] not in supported_dids
        ]
        monitored_devices = [*generic_devices, *hubs_m1s]
        child_resource_info = await _query_child_resource_info(api, generic_devices)
        child_entity_specs = build_child_entity_specs(monitored_devices, child_resource_info)
        child_resource_specs = child_resource_spec_maps(child_entity_specs)

        if (
            not cameras
            and not g2h_pro_cameras
            and not g410_doorbells
            and not g4_doorbells
            and not hubs_m3
            and not hubs_m100
            and not hubs_m200
            and not hubs_m1s
            and not a100_pro_locks
            and not acn002_locks
            and not presence_devices
            and not u200_locks
            and not child_entity_specs
        ):
            raise ConfigEntryNotReady(
                "No Aqara G2H Pro, G3, G410, G4, M3, M100, M200, M1S China, A100, A100 Pro, ACN002, FP2, FP300, or U200 devices found"
            )

    except Exception as err:
        await usage.async_flush()
        if isinstance(err, AqaraAuthError):
            raise ConfigEntryAuthFailed(str(err)) from err
        if isinstance(err, (ConfigEntryAuthFailed, ConfigEntryNotReady)):
            raise
        raise ConfigEntryNotReady(f"Aqara setup not ready ({type(err).__name__})") from None

    bridge_url = _entry_bridge_value(entry, CONF_BRIDGE_URL, DEFAULT_BRIDGE_URL)
    bridge_token = _entry_bridge_value(entry, CONF_BRIDGE_TOKEN)
    if not bridge_url or not bridge_token:
        await usage.async_flush()
        raise ConfigEntryNotReady("Aqara bridge configuration missing. Update the integration options.")

    from pathlib import Path

    from homeassistant.util.file import write_utf8_file_atomic

    from .child_devices import LEAK_MODEL
    from .safety import CONF_TRANSPORT, LEGACY, RELIABLE, SafetyFile, binding

    mode = entry.options.get(CONF_TRANSPORT, LEGACY)
    try:
        if mode not in (LEGACY, RELIABLE):
            raise ValueError
        owner = binding(bridge_url, entry.data) if mode == RELIABLE else None
    except ValueError:
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="bridge_configuration") from None
    leak_store = SafetyFile(
        Path(hass.config.path(".storage", f"{DOMAIN}.leaks.{entry.entry_id}")),
        hass.async_add_executor_job, write_utf8_file_atomic,
    )
    try:
        leak_journal = await leak_store.async_load(
            owner, [device["did"] for device in monitored_devices if device.get("model") == LEAK_MODEL],
        )
    except Exception:  # noqa: BLE001 - do not start any platform with unverifiable incident state
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="bridge_storage") from None

    camera_coordinators = _setup_device_state_coordinators(hass, api, cameras, "camera-state", G3_STATE_SPECS)
    g2h_pro_coordinators = _setup_device_state_coordinators(
        hass,
        api,
        g2h_pro_cameras,
        "g2h-pro-state",
        G2H_PRO_STATE_SPECS,
    )
    g410_coordinators = _setup_device_state_coordinators(
        hass,
        api,
        g410_doorbells,
        "g410-state",
        G410_STATE_SPECS,
        g410_state_specs_for_model,
    )
    g4_coordinators = _setup_device_state_coordinators(
        hass,
        api,
        g4_doorbells,
        "g4-state",
        G4_STATE_SPECS,
    )
    m3_coordinators = _setup_device_state_coordinators(hass, api, hubs_m3, "hub-m3-state", M3_STATE_SPECS)
    m100_coordinators = _setup_device_state_coordinators(hass, api, hubs_m100, "hub-m100-state", M100_STATE_SPECS)
    m200_coordinators = _setup_device_state_coordinators(hass, api, hubs_m200, "hub-m200-state", M200_STATE_SPECS)
    a100_pro_coordinators = _setup_device_state_coordinators(
        hass,
        api,
        [device for device in a100_pro_locks if device["model"] != A100_PRO_MODEL],
        "a100-pro-state",
        A100_PRO_STATE_SPECS,
    )
    for device in a100_pro_locks:
        if device["model"] != A100_PRO_MODEL:
            continue
        did = device["did"]
        specs = [
            {
                "resource_id": spec["api"],
                "state_key": spec["inApp"],
                "value_bounds": spec.get("value_bounds", (0, 2**32 - 1)),
                "model": A100_PRO_MODEL,
            }
            for spec in A100_PRO_STATE_SPECS
            if spec.get("api") and spec.get("queryable", True)
        ]
        a100_pro_coordinators[did] = MonitoredCoordinator(
            hass, _LOGGER, f"{DOMAIN}-a100-pro-state", api, did,
            [spec["resource_id"] for spec in specs], specs, entry=entry,
        )
    acn002_coordinators = _setup_device_state_coordinators(
        hass,
        api,
        acn002_locks,
        "acn002-state",
        ACN002_STATE_SPECS,
    )
    presence_coordinators = _setup_presence_coordinators(hass, api, presence_devices)
    u200_coordinators = _setup_u200_coordinators(hass, api, u200_locks)
    enabled_unique_ids = _enabled_unique_ids_for_entry(hass, entry)
    known_unique_ids = _known_unique_ids_for_entry(hass, entry)
    child_coordinators, child_coordinator_resources = _setup_child_coordinators(
        hass,
        entry,
        api,
        child_entity_specs,
        enabled_unique_ids,
        known_unique_ids,
        leak_journal,
    )

    from .actuators import CAPABILITIES, SETTINGS, AqaraActuator

    actuators = {
        device["did"]: AqaraActuator(api, device, entry, child_coordinators[device["did"]])
        for device in monitored_devices
        if device.get("model") in CAPABILITIES and device["did"] in child_coordinators
    }
    monitored = [
        coordinator for group in (child_coordinators, a100_pro_coordinators)
        for coordinator in group.values() if getattr(coordinator, "independent_polling", False)
    ]
    for coordinator in monitored:
        if coordinator.leak_journal is not None:
            leak_journal.listen(coordinator.subject_id, coordinator.async_update_listeners)
    poller = GroupedPoller(
        api, monitored, entry.options, start_reauth=lambda: entry.async_start_reauth(hass), journal=leak_journal,
    )
    entry_data = {
        "api": api,
        "usage": usage,
        "actuators": actuators,
        "leak_journal": leak_journal,
        "cameras": cameras,
        "g2h_pro_cameras": g2h_pro_cameras,
        "g410_doorbells": g410_doorbells,
        "g4_doorbells": g4_doorbells,
        DATA_CAMERA_CANDIDATES: camera_candidates,
        "hubs_m3": hubs_m3,
        "hubs_m100": hubs_m100,
        "hubs_m200": hubs_m200,
        "hubs_m1s": hubs_m1s,
        "a100_pro_locks": a100_pro_locks,
        "acn002_locks": acn002_locks,
        "presence_devices": presence_devices,
        "u200_locks": u200_locks,
        "child_devices": child_devices,
        "child_devices_by_parent": child_devices_by_parent,
        "child_resource_info": child_resource_info,
        "child_entity_specs": child_entity_specs,
        "child_resource_specs": child_resource_specs,
        "child_coordinators": child_coordinators,
        "child_coordinator_resources": child_coordinator_resources,
        "camera_coordinators": camera_coordinators,
        "g2h_pro_coordinators": g2h_pro_coordinators,
        "g410_coordinators": g410_coordinators,
        "g4_coordinators": g4_coordinators,
        "m3_coordinators": m3_coordinators,
        "m100_coordinators": m100_coordinators,
        "m200_coordinators": m200_coordinators,
        "a100_pro_coordinators": a100_pro_coordinators,
        "acn002_coordinators": acn002_coordinators,
        "presence_coordinators": presence_coordinators,
        "u200_coordinators": u200_coordinators,
        "bridge_manager": None,
        "bridge_task": None,
        "warmup_tasks": [],
        "poll_task": None,
        "active_subscriptions": [],
    }
    hass.data[DOMAIN][entry.entry_id] = entry_data

    @callback
    def _handle_entity_registry_update(event) -> None:
        if event.data.get("action") != "update":
            return

        changes = event.data.get("changes") or {}
        if "disabled_by" not in changes:
            return

        entity_id = event.data.get("entity_id")
        if not entity_id:
            return

        registry_entry = er.async_get(hass).async_get(entity_id)
        if registry_entry is None or registry_entry.config_entry_id != entry.entry_id:
            return

        change_label = "enabled" if changes["disabled_by"] is None else "disabled"
        _LOGGER.info("An Aqara entity was %s; scheduling integration reload", change_label)
        hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _handle_entity_registry_update))

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await usage.async_flush()
        raise

    _register_child_devices(hass, entry, child_devices, supported_dids)

    enabled_unique_ids = _enabled_unique_ids_for_entry(hass, entry)
    known_unique_ids = _known_unique_ids_for_entry(hass, entry)
    _sync_child_coordinator_resources(
        child_entity_specs,
        enabled_unique_ids,
        known_unique_ids,
        child_coordinator_resources,
    )
    for did, actuator in actuators.items():
        resources = child_coordinator_resources[did]
        for key, setting in SETTINGS[actuator.model].items():
            if actuator.enabled(key) and setting.resource_id not in resources:
                resources.append(setting.resource_id)

    active_subscriptions = build_active_subscriptions(
        enabled_unique_ids,
        cameras,
        g2h_pro_cameras,
        g410_doorbells,
        g4_doorbells,
        hubs_m3,
        hubs_m100,
        hubs_m200,
        a100_pro_locks,
        acn002_locks,
        presence_devices,
    )
    active_subscriptions.extend(
        build_child_active_subscriptions(
            enabled_unique_ids,
            child_entity_specs,
            known_unique_ids=known_unique_ids,
        )
    )
    child_polling_dids = child_polling_required_dids(
        enabled_unique_ids,
        child_entity_specs,
        known_unique_ids=known_unique_ids,
    )
    entry_data["active_subscriptions"] = active_subscriptions

    bridge_manager = AqaraBridgePushManager(
        hass,
        session,
        api,
        bridge_url,
        bridge_token,
        cameras,
        g2h_pro_cameras,
        g410_doorbells,
        g4_doorbells,
        hubs_m3,
        hubs_m100,
        hubs_m200,
        a100_pro_locks,
        acn002_locks,
        presence_devices,
        monitored_devices,
        camera_coordinators,
        g2h_pro_coordinators,
        g410_coordinators,
        g4_coordinators,
        m3_coordinators,
        m100_coordinators,
        m200_coordinators,
        a100_pro_coordinators,
        acn002_coordinators,
        presence_coordinators,
        child_coordinators,
        child_resource_specs,
        child_polling_dids,
        active_subscriptions,
        usage=usage, journal=leak_journal, owner=owner, poller=poller,
    )

    entry_data["bridge_manager"] = bridge_manager
    if hubs_m1s:
        from .scene_notifications import SceneNotifications
        from .scene_registry import SceneRegistry, registry_scope

        scope = registry_scope(entry.data)
        registry = SceneRegistry(
            Path(hass.config.path(".storage", f"{DOMAIN}.notification_scenes.{entry.entry_id}.{scope}")),
            scope or "unconfigured", hass.async_add_executor_job,
        )
        if scope is not None:
            await registry.async_load()
        entry_data["scene_notifications"] = SceneNotifications(
            api, entry, registry, actuators, bridge_manager, child_devices, child_coordinators, leak_journal,
        )
    if monitored:
        entry_data["poll_task"] = hass.async_create_background_task(
            poller.async_run(), f"{DOMAIN} grouped state polling"
        )
    entry_data["bridge_task"] = hass.async_create_background_task(
        _async_start_bridge_with_retry(entry, bridge_manager),
        f"{DOMAIN} bridge startup",
    )
    if acn002_coordinators:
        entry_data["warmup_tasks"].append(
            hass.async_create_background_task(
                _async_refresh_coordinators_after_setup(
                    "acn002-state",
                    list(acn002_coordinators.values()),
                ),
                f"{DOMAIN} ACN002 delayed refresh",
            )
        )

    total_resources = sum(len(subscription["resourceIds"]) for subscription in active_subscriptions)
    _LOGGER.info(
        "Aqara bridge subscriptions built for %s device(s), %s active resource(s)",
        len(active_subscriptions),
        total_resources,
    )
    _LOGGER.debug(
        "Aqara child devices with continuing polling: %s",
        len(child_polling_dids),
    )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    domain_data = hass.data.get(DOMAIN, {})
    entry_data = domain_data.get(entry.entry_id)

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False

    if entry_data is not None and (notifications := entry_data.get("scene_notifications")) is not None:
        await notifications.async_stop()
    bridge_task = None if entry_data is None else entry_data.get("bridge_task")
    if bridge_task is not None:
        bridge_task.cancel()
        with suppress(asyncio.CancelledError):
            await bridge_task
    warmup_tasks = [] if entry_data is None else entry_data.get("warmup_tasks", [])
    poll_task = None if entry_data is None else entry_data.get("poll_task")
    tasks = [*warmup_tasks]
    if poll_task is not None:
        tasks.append(poll_task)
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    bridge_manager = None if entry_data is None else entry_data.get("bridge_manager")
    if bridge_manager is not None:
        await bridge_manager.async_stop()

    if entry_data is not None:
        if (journal := entry_data.get("leak_journal")) is not None:
            await journal.async_flush()
        if (usage := entry_data.get("usage")) is not None:
            await usage.async_flush()
    domain_data.pop(entry.entry_id, None)
    return True
