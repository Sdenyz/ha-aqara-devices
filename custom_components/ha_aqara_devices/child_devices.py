from __future__ import annotations

import logging
import re
from typing import Any, Iterable

_LOGGER = logging.getLogger(__name__)

CHILD_SENSOR_PLATFORM = "sensor"
CHILD_BINARY_SENSOR_PLATFORM = "binary_sensor"
CHILD_SUBSCRIPTION_ATTACH = "ha_aqara_devices"
AQARA_ACCESS_FLAGS = {
    1: (True, False, False),
    2: (False, False, True),
    3: (True, False, True),
    4: (False, True, False),
    5: (True, True, False),
    6: (False, True, True),
    7: (True, True, True),
}
SAFE_DEFAULT_NAME_MARKERS = {
    "battery",
    "temperature",
    "humidity",
    "illuminance",
    "illumination",
    "light",
    "lux",
    "voltage",
    "signal",
    "rssi",
    "motion",
    "occupancy",
    "presence",
    "contact",
    "door",
    "window",
    "leak",
    "smoke",
    "gas",
    "co2",
    "pm2",
    "pm10",
}
SMOKE_SENSOR_MODEL = "lumi.sensor_smoke.acn03"
SMOKE_SENSOR_TRANSLATION_KEYS_BY_RESOURCE_ID = {
    "4.12.85": "smoke_manual_mute",
    "4.15.85": "smoke_self_test",
    "8.0.2007": "zigbee_signal_strength",
    "8.0.2008": "battery_voltage",
    "8.0.2232": "smoke_alarm",
    "8.0.2234": "smoke_fault_alarm",
    "8.0.9001": "low_battery_alarm",
}
SMOKE_SENSOR_TRANSLATION_KEYS_BY_NAME = {
    "heartbeat indicator light": "heartbeat_indicator",
    "zigbee信号强度": "zigbee_signal_strength",
    "低电压报警": "low_battery_alarm",
    "故障报警": "smoke_fault_alarm",
    "消音": "smoke_manual_mute",
    "电池电压值": "battery_voltage",
    "自检": "smoke_self_test",
    "设备报警": "smoke_alarm",
}
SMOKE_SENSOR_RESOURCE_SPEC_OVERRIDES = {
    "8.0.2008": {
        "unit": "V",
        "value_type": "float",
        "scale": 0.001,
        "device_class": "voltage",
        "state_class": "measurement",
        "suggested_display_precision": 3,
    },
}


LEAK_MODEL = "lumi.sensor_wleak.aq1"
LEAK_STATUS = "3.1.85"
UNRESOLVED_LEAK_SUFFIX = "_unresolved"


# Confirmed reads for these models do not depend on the dynamic catalog's access flags.
MONITORING_RESOURCES = {
    LEAK_MODEL: {
        LEAK_STATUS: ("water_leak", "binary_sensor", "moisture", True, 0, 1, None, None),
        "8.0.2007": ("zigbee_link_quality", "sensor", None, True, 0, 255, None, None),
        "8.0.2008": ("battery_voltage", "sensor", "voltage", True, 1, None, "V", 0.001),
        "8.0.9001": ("low_battery_alarm", "binary_sensor", "battery", True, 0, 1, None, None),
        "8.0.2041": ("reported_model", "sensor", None, False, None, None, None, None),
    },
    "lumi.gateway.acn004": {
        "14.1.85": ("m1s_alarm_tone", "sensor", None, False, None, None, None, None),
        "14.1.113": ("m1s_alarm_duration", "sensor", None, False, None, None, None, None),
        "14.1.1000": ("m1s_alarm_volume", "sensor", None, False, None, None, None, None),
        "14.1.111": ("alarm_playback", "sensor", None, True, None, None, None, None),
        "14.2.85": ("m1s_doorbell_tone", "sensor", None, False, None, None, None, None),
        "14.2.113": ("m1s_doorbell_duration", "sensor", None, False, None, None, None, None),
        "14.2.1000": ("m1s_doorbell_volume", "sensor", None, False, None, None, None, None),
        "14.2.111": ("doorbell_playback", "sensor", None, True, None, None, None, None),
        "14.3.85": ("m1s_music_tone", "sensor", None, False, None, None, None, None),
        "14.3.113": ("m1s_music_duration", "sensor", None, False, None, None, None, None),
        "14.3.1000": ("m1s_music_volume", "sensor", None, False, None, None, None, None),
        "14.3.111": ("music_playback", "sensor", None, True, None, None, None, None),
        "14.7.111": ("night_light_internal", None, None, True, 0, 3, None, None),
        "14.7.85": ("night_light_internal", None, None, True, 0, 0xFFFFFFFF, None, None),
        "14.7.1006": ("night_light_internal", None, None, True, 0, 100, None, None),
        "14.11.85": ("m1s_system_volume", "sensor", None, False, None, None, None, None),
        "8.0.2026": ("wifi_signal", "sensor", "signal_strength", True, None, 0, "dBm", None),
    },
    "lumi.curtain.acn04": {
        "1.1.85": ("curtain_position", None, None, True, 0, 100, "%", None),
        "13.4.85": ("curtain_operation", "sensor", None, True, 0, 3, None, None),
        "4.1.85": ("curtain_calibrated", "binary_sensor", None, True, 0, 1, None, None),
        "0.1.85": ("curtain_travel_time", "sensor", "duration", True, 0, None, "s", None),
        "8.0.2007": ("zigbee_link_quality", "sensor", None, True, 0, 255, None, None),
        "8.0.8112": ("curtain_opening_side", "sensor", None, True, 1, 3, None, None),
        "4.2.85": ("curtain_polarity", "sensor", None, True, 0, 1, None, None),
        "1.35.85": ("curtain_speed", "sensor", None, True, 1, 100, None, None),
        "4.3.85": ("curtain_hand_pull", "binary_sensor", None, True, 0, 1, None, None),
    },
}
VIRTUAL_CURTAIN_MODEL = "app.group.curtain"


def parse_monitoring_value(raw: Any, bounds: tuple[int | None, int | None]) -> int | None:
    """Parse integral API scalars without interpreting missing data as zero."""
    if type(raw) is int:
        value = raw
    elif isinstance(raw, str):
        try:
            value = int(raw)
        except ValueError:
            return None
    else:
        return None

    minimum, maximum = bounds
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        return None
    return value


def validate_monitoring_values(values: dict[str, Any], specs: list[dict[str, Any]]) -> dict[str, Any]:
    validated = {}
    for spec in specs:
        key = spec["resource_id"]
        raw = values.get(key)
        bounds = spec.get("value_bounds")
        value = parse_monitoring_value(raw, bounds) if bounds is not None else raw
        if value is not None:
            validated[key] = value
    return validated


def _monitoring_spec(child: dict[str, Any], resource_id: str, definition: tuple) -> dict[str, Any]:
    key, platform, device_class, enabled, minimum, maximum, unit, scale = definition
    spec = _resource_to_spec(child, {"resourceId": resource_id, "access": 3})
    assert spec is not None
    spec.update(
        platform=platform,
        internal=platform is None,
        translation_key=key,
        device_class=device_class,
        enabled_default=enabled,
        unit=unit,
        scale=scale,
        diagnostic=key not in {"water_leak", "curtain_position"},
        poll_when_connected=True,
    )
    if key != "reported_model":
        spec["value_bounds"] = (minimum, maximum)
    if key in {"battery_voltage", "wifi_signal", "zigbee_link_quality", "curtain_position"}:
        spec["state_class"] = "measurement"
    if key == "battery_voltage":
        spec["suggested_display_precision"] = 3
    return spec


def _has_value(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def _first_value(data: dict[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        value = data.get(key)
        if _has_value(value):
            return value
    return None


def child_unique_id(did: str, resource_id: str) -> str:
    return f"{did}_child_{resource_id}"


def _flatten_resource_info(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]

    if not isinstance(data, dict):
        return []

    for key in ("resources", "data", "items", "list", "attributes", "properties", "resourceInfos", "resourceInfo"):
        maybe = data.get(key)
        if isinstance(maybe, list):
            return [item for item in maybe if isinstance(item, dict)]

    mapped_items: list[dict[str, Any]] = []
    for key, value in data.items():
        if not isinstance(value, dict):
            continue
        item = dict(value)
        item.setdefault("resourceId", key)
        mapped_items.append(item)
    if mapped_items:
        return mapped_items

    return [data] if data.get("resourceId") else []


def _truthy_access(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    if normalized in {"1", "true", "yes", "on"}:
        return True
    return bool(value)


def _access_flags(resource: dict[str, Any]) -> tuple[bool, bool, bool]:
    access = resource.get("access")
    if access is None:
        access = resource.get("permission") or resource.get("permissions") or resource.get("accessMode")

    if isinstance(access, dict):
        readable = any(_truthy_access(access.get(key)) for key in ("read", "readable", "query", "queryable"))
        writable = any(_truthy_access(access.get(key)) for key in ("write", "writable", "set", "settable"))
        reportable = any(_truthy_access(access.get(key)) for key in ("report", "reportable", "notify", "notifiable"))
        return readable, writable, reportable

    if isinstance(access, list):
        text = " ".join(str(item) for item in access).lower()
    elif access is None:
        return True, False, False
    else:
        text = str(access).lower()

    if text.isdigit():
        return AQARA_ACCESS_FLAGS.get(int(text), (False, False, False))

    tokens = {token for token in re.split(r"[^a-z0-9]+", text) if token}
    readable = bool(tokens & {"r", "read", "readable", "query", "queryable"}) or "read" in text
    writable = bool(tokens & {"w", "write", "writable", "set", "settable"}) or "write" in text
    reportable = bool(tokens & {"report", "reportable", "notify", "notifiable"}) or "report" in text
    if len(tokens) == 1:
        short_access = next(iter(tokens))
        if short_access in {"r", "rw", "wr"}:
            readable = True
        if short_access in {"w", "rw", "wr"}:
            writable = True

    return readable, writable, reportable


def _enum_value_map(enums: Any) -> dict[str, str]:
    if isinstance(enums, dict):
        return {str(key): str(value) for key, value in enums.items()}

    if isinstance(enums, str):
        values: dict[str, str] = {}
        for raw_item in enums.split(","):
            item = raw_item.strip()
            if not item:
                continue
            key, separator, label = item.partition(":")
            if not separator:
                key, separator, label = item.partition("=")
            key = key.strip()
            if key:
                values[key] = label.strip() if separator and label.strip() else key
        return values

    if not isinstance(enums, list):
        return {}

    values: dict[str, str] = {}
    for item in enums:
        if isinstance(item, dict):
            value = _first_value(item, ("value", "key", "code", "id", "enumValue"))
            label = _first_value(item, ("name", "label", "description", "desc", "text"))
            if value is not None:
                values[str(value)] = str(label if label is not None else value)
        elif item is not None:
            values[str(item)] = str(item)
    return values


def _resource_name(resource: dict[str, Any], resource_id: str) -> str:
    name = _first_value(resource, ("name", "resourceName", "displayName", "description", "desc"))
    if name is None:
        return f"Resource {resource_id}"
    return str(name).strip()


def _resource_translation_key(
    model: str,
    resource: dict[str, Any],
    resource_id: str,
) -> str | None:
    if model != SMOKE_SENSOR_MODEL:
        return None

    if translation_key := SMOKE_SENSOR_TRANSLATION_KEYS_BY_RESOURCE_ID.get(resource_id):
        return translation_key

    resource_name = _resource_name(resource, resource_id).casefold()
    return SMOKE_SENSOR_TRANSLATION_KEYS_BY_NAME.get(resource_name)


def _native_unit(resource: dict[str, Any]) -> str | None:
    unit = resource.get("unit")
    if not isinstance(unit, str):
        return None
    normalized = unit.strip()
    return normalized if normalized and not normalized.isdigit() else None


def _enabled_by_default(
    resource: dict[str, Any],
    resource_id: str,
    platform: str,
    *,
    writable: bool,
    reportable: bool,
) -> bool:
    if writable:
        return False

    if platform == CHILD_BINARY_SENSOR_PLATFORM and reportable:
        return True

    if _has_value(resource.get("unit")) and (reportable or platform == CHILD_SENSOR_PLATFORM):
        return True

    haystack = " ".join(
        str(value).lower()
        for value in (
            resource_id,
            resource.get("name"),
            resource.get("resourceName"),
            resource.get("displayName"),
            resource.get("description"),
            resource.get("desc"),
        )
        if _has_value(value)
    )
    return reportable and any(marker in haystack for marker in SAFE_DEFAULT_NAME_MARKERS)


def _resource_id(resource: dict[str, Any]) -> str:
    value = _first_value(resource, ("resourceId", "resourceID", "attr", "attribute", "id"))
    return "" if value is None else str(value).strip()


def _catalog_matches_model(item: dict[str, Any], model: str) -> bool:
    return all(item.get(key) in (None, "", model) for key in ("model", "modelId", "modelID"))


def _resource_to_spec(child: dict[str, Any], resource: dict[str, Any]) -> dict[str, Any] | None:
    resource_id = _resource_id(resource)
    if not resource_id:
        _LOGGER.debug("Ignoring Aqara child resource without resourceId")
        return None

    readable, writable, reportable = _access_flags(resource)
    if not readable:
        _LOGGER.debug(
            "Ignoring unreadable Aqara child resource %s",
            resource_id,
        )
        return None

    enum_map = _enum_value_map(resource.get("enums") or resource.get("enum") or resource.get("values"))
    enum_values = set(enum_map)
    is_binary = enum_values == {"0", "1"}
    platform = CHILD_BINARY_SENSOR_PLATFORM if is_binary else CHILD_SENSOR_PLATFORM
    enabled_default = _enabled_by_default(
        resource,
        resource_id,
        platform,
        writable=writable,
        reportable=reportable,
    )

    model = str(child.get("model") or "")
    spec = {
        "api": resource_id,
        "key": resource_id,
        "inApp": resource_id,
        "unique_id": child_unique_id(str(child["did"]), resource_id),
        "resource_id": resource_id,
        "name": _resource_name(resource, resource_id),
        "description": resource.get("description") or resource.get("desc"),
        "unit": _native_unit(resource),
        "platform": platform,
        "did": str(child["did"]),
        "parent_did": str(child.get("parentDid") or ""),
        "model": model,
        "device_name": str(child.get("deviceName") or child.get("did") or ""),
        "firmware_version": child.get("firmwareVersion"),
        "readable": readable,
        "writable": writable,
        "reportable": reportable,
        "enabled_default": enabled_default,
        "value_type": "bool" if is_binary else "string",
        "value_map": {} if is_binary else enum_map,
        "raw_resource": resource,
    }
    translation_key = _resource_translation_key(model, resource, resource_id)
    if translation_key:
        spec["translation_key"] = translation_key
    if model == SMOKE_SENSOR_MODEL:
        spec.update(SMOKE_SENSOR_RESOURCE_SPEC_OVERRIDES.get(resource_id, {}))
    _LOGGER.debug(
        "Mapped Aqara child resource: resource=%s platform=%s readable=%s writable=%s reportable=%s enabled_default=%s",
        resource_id,
        platform,
        readable,
        writable,
        reportable,
        enabled_default,
    )
    return spec


def build_child_entity_specs(
    child_devices: list[dict[str, Any]],
    resource_info_by_model: dict[str, Any],
    skip_dids: set[str] | None = None,
) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    skip_dids = skip_dids or set()

    for child in child_devices:
        did = str(child.get("did") or "").strip()
        if not did or did in skip_dids:
            continue
        model = str(child.get("model") or "").strip()
        if model == VIRTUAL_CURTAIN_MODEL:
            continue
        if definitions := MONITORING_RESOURCES.get(model):
            specs.extend(
                _monitoring_spec(child, resource_id, definition)
                for resource_id, definition in definitions.items()
            )
            continue

        catalog = resource_info_by_model.get(model)
        if isinstance(catalog, dict) and not _catalog_matches_model(catalog, model):
            continue
        resources = _flatten_resource_info(catalog) if model else []
        if not resources:
            _LOGGER.debug("No Aqara child resource info available for model %s", model)
            continue
        seen = set()
        for resource in resources:
            if not _catalog_matches_model(resource, model):
                continue
            resource_id = _resource_id(resource)
            if resource_id in seen:
                continue
            spec = _resource_to_spec(child, resource)
            if spec is not None:
                seen.add(resource_id)
                specs.append(spec)

    return specs


def child_specs_by_did(child_entity_specs: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for spec in child_entity_specs:
        grouped.setdefault(str(spec["did"]), []).append(spec)
    return grouped


def child_resource_spec_maps(child_entity_specs: Iterable[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    maps: dict[str, dict[str, dict[str, Any]]] = {}
    for spec in child_entity_specs:
        maps.setdefault(str(spec["did"]), {})[str(spec["resource_id"])] = spec
    return maps


def child_enabled_resource_ids(
    enabled_unique_ids: set[str],
    child_entity_specs: Iterable[dict[str, Any]],
    *,
    known_unique_ids: set[str] | None = None,
    reportable: bool | None = None,
) -> list[str]:
    resource_ids: dict[str, None] = {}
    for spec in child_entity_specs:
        if reportable is not None and bool(spec.get("reportable")) != reportable:
            continue
        unique_id = str(spec.get("unique_id") or "")
        alarm_enabled = (
            spec.get("model") == LEAK_MODEL
            and spec.get("resource_id") == LEAK_STATUS
            and f"{unique_id}{UNRESOLVED_LEAK_SUFFIX}" in enabled_unique_ids
        )
        if spec.get("internal") or unique_id in enabled_unique_ids or alarm_enabled or (
            known_unique_ids is not None
            and spec.get("enabled_default", False)
            and unique_id not in known_unique_ids
        ):
            resource_ids[str(spec["resource_id"])] = None
    return list(resource_ids)


def build_child_active_subscriptions(
    enabled_unique_ids: set[str],
    child_entity_specs: Iterable[dict[str, Any]],
    *,
    known_unique_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    specs_by_did = child_specs_by_did(child_entity_specs)
    subscriptions: list[dict[str, Any]] = []
    for did, specs in specs_by_did.items():
        resource_ids = child_enabled_resource_ids(
            enabled_unique_ids,
            specs,
            known_unique_ids=known_unique_ids,
            reportable=True,
        )
        if resource_ids:
            subscriptions.append(
                {
                    "subjectId": did,
                    "resourceIds": resource_ids,
                    "attach": CHILD_SUBSCRIPTION_ATTACH,
                }
            )
    return subscriptions


def child_polling_required_dids(
    enabled_unique_ids: set[str],
    child_entity_specs: Iterable[dict[str, Any]],
    *,
    known_unique_ids: set[str] | None = None,
) -> set[str]:
    required: set[str] = set()
    for did, specs in child_specs_by_did(child_entity_specs).items():
        polling_specs = [spec for spec in specs if spec.get("poll_when_connected") or not spec.get("reportable")]
        if child_enabled_resource_ids(enabled_unique_ids, polling_specs, known_unique_ids=known_unique_ids):
            required.add(did)
    return required
