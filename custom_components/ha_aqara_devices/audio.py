"""Catalog and validation for the China M1S music notification profile."""

from __future__ import annotations

from typing import Any

from homeassistant.exceptions import HomeAssistantError

from .child_devices import parse_monitoring_value

NOTIFICATION_CAPABILITY = "music_notification"
CONF_CUSTOM_RINGTONES = "custom_ringtones"
BUILTIN_RINGTONES = (
    *range(9), *range(10, 16), *range(20, 30),
)
CUSTOM_RINGTONES = range(101, 131)
MAX_CUSTOM_RINGTONES = 5
MUSIC_TONE = "14.3.85"
MUSIC_VOLUME = "14.3.1000"
MUSIC_DURATION = "14.3.113"
MUSIC_STATUS = "14.3.111"
ALARM_STATUS = "14.1.111"
NOTIFICATION_RESOURCES = (MUSIC_DURATION, MUSIC_TONE, MUSIC_VOLUME, ALARM_STATUS, MUSIC_STATUS)
IDLE_VALIDITY_MS = 60_000
# Aqara reports epoch milliseconds. A seconds-sized value cannot establish status age.
MIN_NOTIFICATION_TIMESTAMP_MS = 1_000_000_000_000


def parse_custom_ringtones(text: str) -> dict[str, str]:
    """Parse local aliases for installed slots only, with no key or path fields."""
    result: dict[str, str] = {}
    names: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        raw, separator, label = line.partition("=")
        number = parse_monitoring_value(raw.strip(), (101, 130))
        label = label.strip()
        if (
            not separator or number not in CUSTOM_RINGTONES or not label or len(label) > 60
            or not label.isprintable() or label.isdecimal() or str(number) in result
            or label.casefold() in names or len(result) >= MAX_CUSTOM_RINGTONES
        ):
            raise ValueError("Invalid installed ringtone slot or name")
        result[str(number)] = label
        names.add(label.casefold())
    return result


def custom_ringtones(options, did: str) -> dict[str, str]:
    by_device = options.get(CONF_CUSTOM_RINGTONES)
    saved = by_device.get(did) if isinstance(by_device, dict) else None
    if not isinstance(saved, dict) or not all(isinstance(name, str) and "\n" not in name and "\r" not in name for name in saved.values()):
        return {}
    try:
        return parse_custom_ringtones("\n".join(f"{slot}={label}" for slot, label in saved.items()))
    except ValueError:
        return {}


def notification_tone(ringtone: Any, custom: Any, installed: dict[str, str]) -> int:
    if (ringtone is None) == (custom is None):
        raise HomeAssistantError("Select exactly one built-in ringtone or one configured custom ringtone")
    if ringtone is not None:
        value = parse_monitoring_value(ringtone, (0, 29))
        if value not in BUILTIN_RINGTONES:
            raise HomeAssistantError("That built-in ringtone is not in the M1S catalog")
        return value
    raw = str(custom).strip()
    slot = str(parse_monitoring_value(raw, (101, 130)))
    if slot in installed:
        return int(slot)
    for slot, name in installed.items():
        if name.casefold() == raw.casefold():
            return int(slot)
    raise HomeAssistantError("The custom ringtone slot or name is not configured on this hub")


def notification_volume(raw: Any) -> int:
    if type(raw) is float and raw.is_integer():
        raw = int(raw)
    value = parse_monitoring_value(raw, (0, 100))
    if value is None:
        raise HomeAssistantError("Notification volume must be an integer from 0 to 100")
    return value
