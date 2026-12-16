"""Explicit M1S scene provisioning and serialized, leak-guarded execution."""

from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

from aiohttp import ClientError
from homeassistant.exceptions import HomeAssistantError

from .api import AqaraAuthError, AqaraRateLimitError
from .audio import ALARM_STATUS, IDLE_VALIDITY_MS, custom_ringtones, notification_tone, notification_volume
from .child_devices import LEAK_MODEL, LEAK_STATUS, parse_monitoring_value
from .const import DOMAIN, M1S_CN_MODEL
from .notification_scenes import (
    CONF_SCENE_CACHE_LIMIT,
    CONF_SCENE_VALIDATION_SECONDS,
    DEFAULT_SCENE_LIMIT,
    DEFAULT_VALIDATION_SECONDS,
    DELETED_OR_DENIED_CODES,
    MAX_SCENE_LIMIT,
    MAX_VALIDATION_SECONDS,
    SCENE_NOTIFICATION_CAPABILITY,
    NotificationSound,
    aqara_id,
    catalog_has_action,
    response_code,
    result_rows,
    scene_option,
)
from .scene_registry import SceneLimitError, SceneRecord, SceneRegistryError, registry_scope

RUN_INTERVAL_SECONDS = 5
VALIDATED_DISPATCH_SECONDS = 15
_PAGE_SIZE = 50
_MAX_PAGES = 4
_KNOWN_ABSENT = {"716", "1202"}
_CREATE_REJECTED = {"302", "303", "304", "305", "306"}
_SAFETY_STATES = {
    "notification_safety_initializing": "initializing",
    "notification_safety_bridge_disconnected": "bridge_disconnected",
    "notification_safety_unknown": "missing_reliable_leak_observation",
    "notification_delivery": "delivery_recovery",
    "notification_wet": "active_leak",
    "notification_unresolved_leak": "unresolved_leak",
    "notification_alarm_reported": "recent_native_alarm",
}
_MESSAGES = {
    "invalid_notification": "Select one catalog tone or configured recording and an integer volume from 0 to 100.",
    "invalid_notification_hub": "Select a China M1S hub loaded by Aqara Devices Extended.",
    "notification_admin": "This Aqara action requires a Home Assistant administrator.",
    "notification_disabled": "Native M1S scene notifications are disabled for this hub. Enable the separate scene grant.",
    "notification_legacy_option": "The isolated manual check belongs to the experimental direct Music action.",
    "notification_busy": "The M1S already has a command in progress. This notification was discarded.",
    "notification_throttled": "The M1S notification rate limit is active. This notification was discarded.",
    "notification_auth": "Aqara rejected scene authentication. Check the integration's authorization.",
    "notification_rate_limited": "Aqara has rate-limited requests. Wait for its cooldown before trying again.",
    "notification_wet": "An associated Aqara leak sensor reports wet. The notification was blocked.",
    "notification_unresolved_leak": "An associated Aqara leak alarm is unresolved. The notification was blocked.",
    "notification_safety_initializing": "Aqara Bridge is initializing. Wait for leak monitoring to become ready before sending a new notification.",
    "notification_safety_bridge_disconnected": "Aqara Bridge is disconnected or unhealthy. The notification was blocked.",
    "notification_safety_unknown": "Aqara Bridge is connected, but at least one leak sensor lacks a reliable observation. The notification was blocked.",
    "notification_delivery": "Check Bridge delivery, storage and leak recovery in diagnostics before playback.",
    "notification_safety_changed": "Aqara leak safety changed during this request. The notification was discarded.",
    "notification_alarm_reported": "The M1S recently reported active Alarm status. The notification was blocked.",
    "scene_registry_unavailable": "The notification scene registry could not be verified or saved for this Aqara account.",
    "notification_scene_limit": "The configured notification scene limit has been reached.",
    "notification_scene_missing": "No scene is registered for this tone at the selected volume. Use Manage M1S notification scenes to prepare or adopt this exact tone and volume.",
    "notification_scene_already_registered": "This scene is already registered for this hub, tone and volume. Use Prepare to revalidate it.",
    "notification_scene_invalid": "The scene does not match one immediate Music action for this hub, position, tone and volume.",
    "notification_scene_unavailable": "Aqara could not provide the requested scene. It may have been removed or access may have changed.",
    "notification_scene_unvalidated": "Aqara did not independently confirm this scene in the selected position.",
    "notification_scene_validation_expired": "The scene validation expired before dispatch. Start the operation again to revalidate the scene.",
    "notification_scene_rejected": "Aqara rejected the requested scene operation.",
    "notification_position_unknown": "Aqara did not confirm the position assigned to this hub.",
    "notification_catalog_missing": "Aqara did not advertise the requested Music action for this M1S model.",
    "notification_create_uncertain": "Scene creation is unresolved. Reconcile it before creating another scene for this definition.",
    "notification_run_uncertain": "Aqara's execution outcome is unknown. Check the hub before repeating the notification.",
    "notification_delete_uncertain": "Aqara's deletion outcome is unknown. Reconcile the registered scene before retrying.",
    "notification_manage_input": "Select a supported management operation and supply its matching scene or sound fields.",
    "notification_delete_denied": "Deletion requires a scene created by this integration and confirmation of its exact scene ID.",
    "notification_detach_denied": "Detaching requires an adopted or recovered scene and confirmation of its exact scene ID.",
}


class SceneNotificationError(HomeAssistantError):
    """A localized result that carries no provider identifiers or error payloads."""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(_MESSAGES[key], translation_domain=DOMAIN, translation_key=key)


class SceneNotifications:
    """An account-scoped registry with one transaction at a time per M1S."""

    def __init__(self, api, entry, registry, actuators, bridge, child_devices, child_coordinators, leak_journal):
        self._api = api
        self._entry = entry
        self._registry = registry
        self._hubs = {did: actuator for did, actuator in actuators.items() if actuator.model == M1S_CN_MODEL}
        self._bridge = bridge
        self._journal = leak_journal
        self._leaks = {
            hub_id: {
                device["did"]: child_coordinators.get(device["did"])
                for device in child_devices
                if device["model"] == LEAK_MODEL and device.get("parentDid") in (None, "", hub_id)
            }
            for hub_id in self._hubs
        }
        self._validated_at: dict[str, float] = {}
        self._last_run_started: dict[str, float] = {}
        self._last_outcome: str | None = None
        self._safety_blocked = 0
        self._closed = False
        self._busy_hubs: set[str] = set()

    def parse_sound(self, hub_id: str, data) -> NotificationSound:
        try:
            custom = data.get("custom_ringtone")
            tone = notification_tone(data.get("ringtone"), custom, custom_ringtones(self._entry.options, hub_id))
            return NotificationSound("custom" if custom is not None else "builtin", tone, notification_volume(data.get("volume")))
        except (HomeAssistantError, ValueError):
            raise SceneNotificationError("invalid_notification") from None

    def _require_scope(self) -> None:
        if self._closed or not self._registry.available or registry_scope(self._entry.data) != self._registry.scope:
            raise SceneNotificationError("scene_registry_unavailable")

    def _require_enabled(self, hub, sound: NotificationSound) -> None:
        self._require_scope()
        if not hub.enabled(SCENE_NOTIFICATION_CAPABILITY):
            raise SceneNotificationError("notification_disabled")
        if sound.kind == "custom" and str(sound.audio_id) not in custom_ringtones(self._entry.options, hub.did):
            raise SceneNotificationError("invalid_notification")

    def _position(self, hub) -> str:
        if (position := aqara_id(hub.device.get("positionId"))) is None:
            raise SceneNotificationError("notification_position_unknown")
        return position

    def _limit(self) -> int:
        return scene_option(self._entry.options, CONF_SCENE_CACHE_LIMIT, DEFAULT_SCENE_LIMIT, 1, MAX_SCENE_LIMIT)

    async def _update(self, previous: SceneRecord | None, replacement: SceneRecord | None) -> None:
        try:
            await self._registry.async_update(previous, replacement, limit=self._limit())
        except SceneLimitError:
            raise SceneNotificationError("notification_scene_limit") from None
        except SceneRegistryError:
            raise SceneNotificationError("scene_registry_unavailable") from None

    @asynccontextmanager
    async def _transaction(self, hub_id: str):
        self._require_scope()
        hub = self._hubs.get(hub_id)
        if hub is None:
            raise SceneNotificationError("invalid_notification_hub")
        if hub.command_lock.locked():
            raise SceneNotificationError("notification_busy")
        async with hub.command_lock:
            self._require_scope()
            self._busy_hubs.add(hub_id)
            try:
                yield hub
            finally:
                self._busy_hubs.discard(hub_id)

    def _safety(self, hub) -> tuple:
        leaks = self._leaks[hub.did]
        for did, coordinator in leaks.items():
            observation = coordinator.latest_observation(LEAK_STATUS) if coordinator is not None else None
            if observation is not None and parse_monitoring_value(observation.value, (0, 1)) == 1:
                raise SceneNotificationError("notification_wet")
            if self._journal.unresolved(did):
                raise SceneNotificationError("notification_unresolved_leak")

        connected_since = self._bridge.safety_connection_started
        if connected_since is None:
            if self._bridge.safety_connection_initializing:
                raise SceneNotificationError("notification_safety_initializing")
            raise SceneNotificationError("notification_safety_bridge_disconnected")
        if getattr(self._bridge, "delivery_blocked", False):
            raise SceneNotificationError("notification_delivery")
        if any(
            coordinator is None
            or not self._bridge.has_active_subscription(did, LEAK_STATUS)
            or not coordinator.observation_reliable(LEAK_STATUS, connected_since)
            or parse_monitoring_value(coordinator.latest_observation(LEAK_STATUS).value, (0, 1)) != 0
            for did, coordinator in leaks.items()
        ):
            raise SceneNotificationError("notification_safety_unknown")

        # A recently reported Alarm can justify waiting. Historic latched values
        # and Music status carry no evidence about the current sound output.
        alarm = hub.coordinator.latest_observation(ALARM_STATUS)
        if alarm is not None and parse_monitoring_value(alarm.value, (0, 1)) == 1:
            reported_at = alarm.timestamp_ms
            if reported_at is not None and datetime.now(UTC).timestamp() * 1000 - reported_at <= IDLE_VALIDITY_MS:
                raise SceneNotificationError("notification_alarm_reported")
        return connected_since, tuple(self._journal.wet_revision(did) for did in leaks)

    def direct_guard(self, hub_id):
        """Apply the same safety evidence to the experimental direct action."""
        hub = self._hubs[hub_id]
        safety = self._safety(hub)

        def guard():
            if self._closed or self._safety(hub) != safety:
                raise SceneNotificationError("notification_safety_changed")

        return guard

    def _check_dispatch(self, hub, sound: NotificationSound, safety: tuple) -> None:
        self._require_enabled(hub, sound)
        if self._safety(hub) != safety:
            raise SceneNotificationError("notification_safety_changed")

    async def _read(self, method, *args) -> dict:
        self._require_scope()
        try:
            response = await method(*args)
        except AqaraAuthError:
            raise SceneNotificationError("notification_auth") from None
        except AqaraRateLimitError:
            raise SceneNotificationError("notification_rate_limited") from None
        except (ClientError, OSError, TimeoutError, RuntimeError):
            raise SceneNotificationError("notification_scene_unavailable") from None
        self._require_scope()
        if not isinstance(response, dict):
            raise SceneNotificationError("notification_scene_unavailable")
        return response

    async def _write(self, method, *args, guard, uncertain: str) -> dict:
        try:
            response = await method(*args, before_send=guard)
        except AqaraAuthError:
            raise SceneNotificationError("notification_auth") from None
        except AqaraRateLimitError:
            raise SceneNotificationError("notification_rate_limited") from None
        except SceneNotificationError:
            raise
        except (ClientError, OSError, TimeoutError, RuntimeError):
            raise SceneNotificationError(uncertain) from None
        if not response_code(response):
            raise SceneNotificationError(uncertain)
        return response

    async def _position_exists(self, position: str) -> None:
        for page in range(1, _MAX_PAGES + 1):
            response = await self._read(self._api.query_positions, page, _PAGE_SIZE)
            rows = result_rows(response)
            if response_code(response) != "0" or rows is None:
                break
            if any(isinstance(row, dict) and row.get("positionId") == position for row in rows):
                return
            if len(rows) < _PAGE_SIZE:
                break
        # Some catalogs list homes first. The hub's own inventory supplies the
        # exact room identifier for this narrow fallback.
        detail = await self._read(self._api.query_position_detail, position)
        rows = result_rows(detail)
        if rows is None:
            rows = [detail.get("result")]
        if response_code(detail) != "0" or not any(
            isinstance(row, dict) and row.get("positionId") == position for row in rows
        ):
            raise SceneNotificationError("notification_position_unknown")

    async def _read_position_scenes(self, position: str) -> list[dict] | None:
        """Read a bounded, complete position listing for validation or recovery."""
        scenes = []
        received = 0
        for page in range(1, _MAX_PAGES + 1):
            response = await self._read(self._api.query_scenes_by_position, position, page, _PAGE_SIZE)
            rows = result_rows(response)
            if response_code(response) != "0" or rows is None:
                return None
            scenes.extend(row for row in rows if isinstance(row, dict))
            received += len(rows)
            result = response.get("result")
            raw_total = result.get("totalCount") if isinstance(result, dict) else None
            total = parse_monitoring_value(raw_total, (0, None))
            if raw_total is not None and total is None:
                break
            if total == received or (total is None and len(rows) < _PAGE_SIZE):
                return scenes
            if not rows or (total is not None and total < received):
                break
        return None

    async def _detail(
        self, record: SceneRecord, *, require_current_position: bool = False, position_rows: list[dict] | None = None,
    ) -> tuple[str, str, float]:
        response = await self._read(self._api.query_scene_detail, record.scene_id)
        checked_at = monotonic()
        code = response_code(response)
        if code != "0":
            return "unavailable", code, checked_at
        detail = response.get("result")
        if not record.sound.matches_detail(
            detail, record.hub_id, record.position_id, record.scene_id, creation_name=record.creation_name,
        ):
            return "invalid", code, checked_at

        # A creation receipt binds the ID to the persisted request. That is enough
        # to run this exact notification, while deletion needs current position evidence.
        needs_position = "positionId" not in detail and (require_current_position or record.ownership != "owned")
        if needs_position and position_rows is None:
            position_rows = await self._read_position_scenes(record.position_id)
        reported_positions = [
            row["positionId"] for row in position_rows or ()
            if row.get("sceneId") == record.scene_id and "positionId" in row
        ]
        if any(position != record.position_id for position in reported_positions):
            return "invalid", code, checked_at
        if needs_position and not reported_positions:
            return "unvalidated", code, checked_at
        return "valid", code, checked_at

    def _cache_valid_until(self, record: SceneRecord) -> float:
        # Adopted or recovered scenes are validated on each use. The creator of
        # those scenes and any parallel editing access are outside HA's control.
        seconds = scene_option(
            self._entry.options, CONF_SCENE_VALIDATION_SECONDS, DEFAULT_VALIDATION_SECONDS, 0, MAX_VALIDATION_SECONDS,
        )
        validated = self._validated_at.get(record.scene_id)
        if record.ownership == "owned" and record.state == "valid" and seconds and validated is not None:
            return validated + seconds
        return 0

    async def _validate(self, record: SceneRecord) -> SceneRecord:
        self._validated_at.pop(record.scene_id, None)
        state, _, checked_at = await self._detail(record)
        updated = replace(record, state=state, last_validated=datetime.now(UTC).isoformat())
        await self._update(record, updated)
        self._require_valid(state)
        self._validated_at[record.scene_id] = checked_at
        return updated

    @staticmethod
    def _require_valid(state: str) -> None:
        if state != "valid":
            raise SceneNotificationError(f"notification_scene_{state}")

    async def play(self, hub_id: str, sound: NotificationSound) -> dict:
        try:
            async with self._transaction(hub_id) as hub:
                self._require_enabled(hub, sound)
                safety = self._safety(hub)
                last_started = self._last_run_started.get(hub_id)
                if last_started is not None and monotonic() < last_started + RUN_INTERVAL_SECONDS:
                    raise SceneNotificationError("notification_throttled")
                self._last_run_started[hub_id] = monotonic()
                record = self._registry.get((hub_id, self._position(hub), sound))
                if record is None:
                    raise SceneNotificationError("notification_scene_missing")
                if record.state == "pending_create":
                    raise SceneNotificationError("notification_create_uncertain")
                if record.state == "pending_delete":
                    raise SceneNotificationError("notification_delete_uncertain")
                if record.state == "invalid":
                    raise SceneNotificationError("notification_scene_invalid")
                valid_through = self._cache_valid_until(record)
                if not valid_through or valid_through <= monotonic():
                    record = await self._validate(record)
                    valid_through = self._validated_at[record.scene_id] + VALIDATED_DISPATCH_SECONDS

                def guard() -> None:
                    self._check_dispatch(hub, sound, safety)
                    if monotonic() >= valid_through:
                        raise SceneNotificationError("notification_scene_validation_expired")
                    self._last_run_started[hub_id] = monotonic()

                guard()
                response = await self._write(
                    self._api.run_notification_scene, record.scene_id, guard=guard, uncertain="notification_run_uncertain",
                )
                code = response_code(response)
                if code in DELETED_OR_DENIED_CODES:
                    self._validated_at.pop(record.scene_id, None)
                    await self._update(record, replace(record, state="unavailable"))
                    raise SceneNotificationError("notification_scene_unavailable")
                if code != "0":
                    self._validated_at.pop(record.scene_id, None)
                    raise SceneNotificationError("notification_scene_rejected")
        except SceneNotificationError as error:
            self._last_outcome = error.key
            if error.key in _SAFETY_STATES or error.key == "notification_safety_changed":
                self._safety_blocked += 1
            raise
        except asyncio.CancelledError:
            self._last_outcome = "cancelled_outcome_unknown"
            raise
        self._last_outcome = "accepted_unconfirmed"
        return {"outcome": self._last_outcome, "ringtone_id": sound.audio_id, "one_shot": True}

    async def _create(self, hub, position: str, sound: NotificationSound) -> SceneRecord:
        self._require_enabled(hub, sound)
        safety = self._safety(hub)
        records = self._registry.records()
        if any(record.hub_id == hub.did and record.state == "pending_create" for record in records):
            raise SceneNotificationError("notification_create_uncertain")
        if len(records) >= self._limit():
            raise SceneNotificationError("notification_scene_limit")
        await self._position_exists(position)
        catalog = await self._read(self._api.query_action_catalog, hub.model)
        if response_code(catalog) != "0" or not catalog_has_action(catalog.get("result"), hub.model, sound.action_id):
            raise SceneNotificationError("notification_catalog_missing")
        self._check_dispatch(hub, sound, safety)
        pending = SceneRecord(
            hub.did, position, sound, sound.fingerprint(hub.did), None,
            f"HA08 M1S {uuid4().hex[:20]}", "pending", "pending_create",
        )
        await self._update(None, pending)

        def guard() -> None:
            self._check_dispatch(hub, sound, safety)

        try:
            response = await self._write(
                self._api.create_notification_scene, position, pending.creation_name, sound.action(hub.did),
                guard=guard, uncertain="notification_create_uncertain",
            )
        except SceneNotificationError as error:
            if error.key != "notification_create_uncertain":
                # The guard runs before send. Explicit auth and rate-limit rejections
                # also establish that the API did not accept this request.
                await self._update(pending, None)
            raise
        result = response.get("result")
        code = response_code(response)
        if code in _CREATE_REJECTED:
            await self._update(pending, None)
            raise SceneNotificationError("notification_scene_rejected")
        scene_id = aqara_id(result.get("sceneId")) if isinstance(result, dict) else None
        if code != "0" or scene_id is None or result.get("positionId", position) != position:
            raise SceneNotificationError("notification_create_uncertain")
        owned = replace(pending, scene_id=scene_id, ownership="owned", state="unvalidated")
        await self._update(pending, owned)
        return await self._validate(owned)

    async def _adopt(
        self, candidate: SceneRecord, previous: SceneRecord | None, *, position_rows: list[dict] | None = None,
    ) -> SceneRecord:
        state, _, _ = await self._detail(candidate, position_rows=position_rows)
        self._require_valid(state)
        candidate = replace(candidate, state=state, last_validated=datetime.now(UTC).isoformat())
        await self._update(previous, candidate)
        return candidate

    async def _reconcile_create(self, pending: SceneRecord) -> SceneRecord:
        position_rows = await self._read_position_scenes(pending.position_id)
        if position_rows is None:
            raise SceneNotificationError("notification_create_uncertain")
        subject = await self._read(self._api.query_scenes_by_subject, pending.hub_id)
        subject_rows = result_rows(subject)
        if response_code(subject) != "0" or subject_rows is None:
            raise SceneNotificationError("notification_create_uncertain")
        ids = {
            scene_id for row in (*position_rows, *subject_rows)
            if isinstance(row, dict) and (row.get("name") or row.get("sceneName")) == pending.creation_name
            and (scene_id := aqara_id(row.get("sceneId"))) is not None
        }
        if len(ids) != 1:
            raise SceneNotificationError("notification_create_uncertain")
        scene_id = next(iter(ids))
        if any(
            isinstance(row, dict) and row.get("sceneId") == scene_id
            and row.get("positionId", pending.position_id) != pending.position_id for row in subject_rows
        ):
            raise SceneNotificationError("notification_scene_invalid")
        candidate = replace(pending, scene_id=scene_id, ownership="recovered", state="unvalidated")
        return await self._adopt(candidate, pending, position_rows=position_rows)

    async def _delete(self, record: SceneRecord, confirmation: str | None) -> dict:
        if record.ownership != "owned" or confirmation != record.scene_id:
            raise SceneNotificationError("notification_delete_denied")
        self._validated_at.pop(record.scene_id, None)
        state, code, checked_at = await self._detail(record, require_current_position=True)
        if code in _KNOWN_ABSENT:
            await self._update(record, None)
            return {"outcome": "confirmed_absent"}
        if state == "invalid" and record.state not in {"invalid", "pending_delete"}:
            await self._update(record, replace(record, state=state, last_validated=datetime.now(UTC).isoformat()))
        self._require_valid(state)
        valid_through = checked_at + VALIDATED_DISPATCH_SECONDS

        def guard() -> None:
            self._require_scope()
            if monotonic() >= valid_through:
                raise SceneNotificationError("notification_scene_validation_expired")

        guard()
        reserved = replace(record, state="pending_delete")
        await self._update(record, reserved)
        response = await self._write(
            self._api.delete_notification_scene, record.scene_id,
            guard=guard, uncertain="notification_delete_uncertain",
        )
        if response_code(response) not in ({"0"} | _KNOWN_ABSENT):
            raise SceneNotificationError("notification_delete_uncertain")
        await self._update(reserved, None)
        return {"outcome": "deletion_accepted"}

    async def manage(self, hub_id: str, operation: str, *, sound=None, scene_id=None, confirmation=None) -> dict:
        async with self._transaction(hub_id) as hub:
            if operation == "list":
                return {"scenes": [row.public_metadata() for row in self._registry.records() if row.hub_id == hub_id]}
            position = self._position(hub)
            if operation in {"delete", "detach"}:
                record = next((row for row in self._registry.records() if (
                    row.hub_id == hub_id and row.position_id == position and row.scene_id is not None and row.scene_id == scene_id
                )), None)
                if operation == "delete":
                    if record is None:
                        raise SceneNotificationError("notification_delete_denied")
                    return await self._delete(record, confirmation)
                if record is None or record.ownership not in {"adopted", "recovered"} or confirmation != record.scene_id:
                    raise SceneNotificationError("notification_detach_denied")
                self._validated_at.pop(record.scene_id, None)
                await self._update(record, None)
                return {"outcome": "detached"}
            if not isinstance(sound, NotificationSound):
                raise SceneNotificationError("notification_manage_input")
            record = self._registry.get((hub_id, position, sound))
            if operation == "prepare":
                if record is None:
                    record = await self._create(hub, position, sound)
                elif record.state == "pending_create":
                    record = await self._reconcile_create(record)
                elif record.state == "pending_delete":
                    raise SceneNotificationError("notification_delete_uncertain")
                else:
                    record = await self._validate(record)
            elif operation == "adopt" and aqara_id(scene_id) is not None:
                if record is not None and (record.state != "pending_create" or record.scene_id is not None):
                    if record.scene_id == scene_id and record.state != "pending_delete":
                        raise SceneNotificationError("notification_scene_already_registered")
                    raise SceneNotificationError("notification_manage_input")
                if record is None and len(self._registry.records()) >= self._limit():
                    raise SceneNotificationError("notification_scene_limit")
                await self._position_exists(position)
                candidate = SceneRecord(
                    hub_id, position, sound, sound.fingerprint(hub_id), scene_id,
                    record.creation_name if record else None, "recovered" if record else "adopted", "unvalidated",
                )
                record = await self._adopt(candidate, record)
            else:
                raise SceneNotificationError("notification_manage_input")
            return {"scene": record.public_metadata()}

    def diagnostics(self) -> dict:
        records = self._registry.records()
        safety_states: Counter[str] = Counter()
        for hub in self._hubs.values():
            try:
                self._safety(hub)
            except SceneNotificationError as error:
                safety_states[_SAFETY_STATES[error.key]] += 1
            else:
                safety_states["ready"] += 1
        return {
            "registry_available": self._registry.available,
            "registry_size": len(records),
            "unresolved_mutations": sum(row.state in {"pending_create", "pending_delete"} for row in records),
            "last_scene_validation": max((row.last_validated for row in records if row.last_validated), default=None),
            "last_notification_outcome": self._last_outcome,
            "safety_blocked_notifications": self._safety_blocked,
            "safety_states": dict(safety_states),
            "authentication_health": self._api.authentication_health,
        }

    async def async_stop(self) -> None:
        self._closed = True
        for hub_id in tuple(self._busy_hubs):
            async with self._hubs[hub_id].command_lock:
                pass
