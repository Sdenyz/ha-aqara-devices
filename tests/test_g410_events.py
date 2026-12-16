from __future__ import annotations

import importlib
import asyncio
from datetime import UTC, datetime, timedelta
from enum import IntFlag
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "custom_components.ha_aqara_devices"


class _EnumLikeMeta(type):
    def __getattr__(cls, name):
        return name.lower()

    def __call__(cls, value):
        return value


class _EnumLike(metaclass=_EnumLikeMeta):
    pass


class _CoverFeature(IntFlag):
    OPEN = 1
    CLOSE = 2
    SET_POSITION = 4
    STOP = 8


class _SirenFeature(IntFlag):
    TURN_ON = 1
    TURN_OFF = 2
    TONES = 4
    VOLUME_SET = 8
    DURATION = 16


class _Entity:
    def async_write_ha_state(self):
        self._write_count = getattr(self, "_write_count", 0) + 1


class _EventEntity(_Entity):
    def _trigger_event(self, event_type, event_attributes=None):
        events = getattr(self, "_triggered_events", [])
        events.append((event_type, event_attributes or {}))
        self._triggered_events = events


class _CoordinatorEntity(_Entity):
    def __init__(self, coordinator):
        self.coordinator = coordinator

    available = True

    async def async_added_to_hass(self):
        return None

    async def async_will_remove_from_hass(self):
        return None

    def _handle_coordinator_update(self):
        return None


def _module(name: str, **attributes):
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


class _Coordinator:
    name = "g410-state"
    update_interval = None

    def __init__(self, *args, name=None):
        self.name = name or self.name
        self.last_update_success = True
        self.data = {}
        self.updates = []
        self.refresh_requests = 0

    def async_set_updated_data(self, data):
        self.data = data
        self.updates.append(data)

    async def async_request_refresh(self):
        self.refresh_requests += 1


class _HomeAssistantError(RuntimeError):
    def __init__(self, *args, translation_domain=None, translation_key=None):
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key



def _import_test_modules():
    stubs = {}

    def stub(name: str, **attributes):
        module = _module(name, **attributes)
        stubs[name] = module
        return module

    custom_components = stub("custom_components")
    custom_components.__path__ = [str(ROOT / "custom_components")]
    package = stub(PACKAGE)
    package.__path__ = [str(ROOT / "custom_components" / "ha_aqara_devices")]

    stub("aiohttp", ClientSession=object, ClientTimeout=object, ClientError=type("ClientError", (Exception,), {}))
    stub("homeassistant")
    stub("homeassistant.components")
    stub(
        "homeassistant.components.binary_sensor",
        BinarySensorDeviceClass=_EnumLike,
        BinarySensorEntity=_Entity,
    )
    stub(
        "homeassistant.components.sensor",
        SensorDeviceClass=_EnumLike,
        SensorEntity=_Entity,
        SensorStateClass=_EnumLike,
    )
    stub("homeassistant.components.event", EventEntity=_EventEntity)
    stub("homeassistant.components.cover", CoverDeviceClass=_EnumLike,
         CoverEntity=_Entity, CoverEntityFeature=_CoverFeature, ATTR_POSITION="position")
    stub("homeassistant.components.siren", SirenEntity=_Entity, SirenEntityFeature=_SirenFeature,
         ATTR_DURATION="duration", ATTR_VOLUME_LEVEL="volume_level", ATTR_TONE="tone")
    stub("homeassistant.components.light", LightEntity=_Entity, ColorMode=_EnumLike,
         ATTR_BRIGHTNESS="brightness", ATTR_RGB_COLOR="rgb_color")
    stub("homeassistant.exceptions", HomeAssistantError=_HomeAssistantError, ConfigEntryAuthFailed=RuntimeError)
    stub("homeassistant.config_entries", ConfigEntry=object)
    stub(
        "homeassistant.const",
        PERCENTAGE="%",
        UnitOfTemperature=_EnumLike,
        EntityCategory=SimpleNamespace(DIAGNOSTIC="diagnostic"),
    )
    stub("homeassistant.core", HomeAssistant=object, callback=lambda func: func)
    helpers = stub("homeassistant.helpers")
    entity_registry = stub(
        "homeassistant.helpers.entity_registry",
        async_entries_for_config_entry=lambda *args: [],
        async_get=lambda *args: None,
    )
    helpers.entity_registry = entity_registry
    stub("homeassistant.helpers.event", async_call_later=lambda *args: lambda: None)
    stub(
        "homeassistant.helpers.update_coordinator",
        CoordinatorEntity=_CoordinatorEntity,
        DataUpdateCoordinator=_Coordinator,
        UpdateFailed=RuntimeError,
    )

    class AqaraAuthError(RuntimeError):
        pass

    stub(
        f"{PACKAGE}.api", AqaraApi=object, AqaraAuthError=AqaraAuthError,
        AqaraRateLimitError=type("AqaraRateLimitError", (RuntimeError,), {}),
        ResourceQueryRejected=type("ResourceQueryRejected", (RuntimeError,), {}),
    )
    stub(
        f"{PACKAGE}.device_info",
        build_child_device_info=lambda *args: {},
        build_device_info=lambda *args: {},
    )
    stub(f"{PACKAGE}.u200", U200_BINARY_SENSORS_DEF=[], U200_SENSORS_DEF=[])

    with patch.dict(sys.modules, stubs):
        for name in tuple(sys.modules):
            if name.startswith(f"{PACKAGE}.") and name not in stubs:
                sys.modules.pop(name)
        modules = (
            importlib.import_module(f"{PACKAGE}.bridge_specs"),
            importlib.import_module(f"{PACKAGE}.binary_sensor"),
            importlib.import_module(f"{PACKAGE}.push"),
            importlib.import_module(f"{PACKAGE}.sensor"),
            importlib.import_module(f"{PACKAGE}.event"),
            importlib.import_module(f"{PACKAGE}.binary_sensors"),
            importlib.import_module(f"{PACKAGE}.sensors"),
            importlib.import_module(f"{PACKAGE}.events"),
            importlib.import_module(f"{PACKAGE}.entity_migration"),
            importlib.import_module(f"{PACKAGE}.cover"),
            importlib.import_module(f"{PACKAGE}.child_devices"),
            importlib.import_module(f"{PACKAGE}.light"),
            importlib.import_module(f"{PACKAGE}.monitored"),
            importlib.import_module(f"{PACKAGE}.polling"),
            importlib.import_module(f"{PACKAGE}.observations"),
            importlib.import_module(f"{PACKAGE}.audio"),
            importlib.import_module(f"{PACKAGE}.scenes"),
            importlib.import_module(f"{PACKAGE}.actuators"),
            importlib.import_module(f"{PACKAGE}.siren"),
            importlib.import_module(f"{PACKAGE}.diagnostics"),
            importlib.import_module(f"{PACKAGE}.leaks"),
            importlib.import_module(f"{PACKAGE}.scene_notifications"),
            importlib.import_module(f"{PACKAGE}.scene_registry"),
            importlib.import_module(f"{PACKAGE}.notification_scenes"),
            importlib.import_module(f"{PACKAGE}.reliable_protocol"),
            importlib.import_module(f"{PACKAGE}.safety"),
            importlib.import_module(f"{PACKAGE}.reliable"),
        )
    return modules


(
    bridge_specs,
    binary_sensor_module,
    push_module,
    sensor_module,
    event_module,
    binary_sensors,
    sensors,
    events,
    entity_migration,
    cover_module,
    child_devices_module,
    light_module,
    monitored_module,
    polling_module,
    observations_module,
    audio_module,
    scenes_module,
    actuators_module,
    siren_module,
    diagnostics_module,
    leaks_module,
    scene_notifications_module,
    scene_registry_module,
    notification_scenes_module,
    protocol_module,
    safety_module,
    reliable_module,
) = _import_test_modules()




class _Hass:
    @staticmethod
    def async_create_task(coro):
        asyncio.run(coro)


def _manager(coordinator: _Coordinator, model: str = "lumi.camera.agl006"):
    manager = push_module.AqaraBridgePushManager.__new__(push_module.AqaraBridgePushManager)
    manager._event_id = 0
    manager._seen_event_ids = {}
    manager._monitoring_event_times = {}
    manager._live_events_after_ms = 0
    manager._cameras = {}
    manager._g2h_pro_cameras = {}
    manager._g410_doorbells = {"g410": {"did": "g410", "model": model}}
    manager._g4_doorbells = {}
    manager._hubs_m3 = {}
    manager._hubs_m100 = {}
    manager._hubs_m200 = {}
    manager._a100_pro_locks = {}
    manager._acn002_locks = {}
    manager._presence_devices = {}
    manager._g410_coordinators = {"g410": coordinator}
    manager._g410_state = {"g410": {}}
    return manager


class FP2CountingTests(unittest.TestCase):
    def test_counting_labels_preserve_entity_identity_and_measurement_type(self):
        expected = {
            "0.60.85": ("people_counting", "people_counting", "People Counting"),
            "0.61.85": (
                "people_counting_by_mins",
                "people_counting_per_minute",
                "Maximum People Count (1 min)",
            ),
            "13.120.85": (
                "all_zone_statistics",
                "whole_area_entries_30min",
                "Whole Area Entries (30 min)",
            ),
        }
        for resource_id, (key, translation_key, name) in expected.items():
            with self.subTest(resource_id=resource_id):
                spec = bridge_specs.FP2_GROUP_SPEC_MAPS["medium"][resource_id]
                sensor = sensor_module.AqaraFP2Sensor(
                    _Coordinator(), "fp2", "FP2", spec, "lumi.motion.agl001", "FP2"
                )
                self.assertEqual(f"fp2_fp2_sensor_{key}", sensor._attr_unique_id)
                self.assertEqual(translation_key, sensor._attr_translation_key)
                self.assertEqual(name, spec["name"])
                self.assertEqual("measurement", spec["state_class"])

    def test_translations_include_corrected_counting_labels(self):
        translations = ROOT / "custom_components" / "ha_aqara_devices" / "translations"
        for path in sorted(translations.glob("*.json")):
            with self.subTest(language=path.stem):
                sensors = json.loads(path.read_text())["entity"]["sensor"]
                self.assertTrue(sensors["people_counting_per_minute"]["name"])
                self.assertTrue(sensors["whole_area_entries_30min"]["name"])
                self.assertNotIn("whole_area_people_count_10s", sensors)
                # Aqara has not confirmed zone reporting behavior.
                self.assertIn("zone_people_count_10s", sensors)

    def test_counting_resources_are_subscribed_only_for_enabled_entities(self):
        for enabled_keys, expected_resources in (
            ([], []),
            (["people_counting_by_mins"], ["0.61.85"]),
            (["all_zone_statistics"], ["13.120.85"]),
            (["people_counting_by_mins", "all_zone_statistics"], ["0.61.85", "13.120.85"]),
        ):
            with self.subTest(enabled_keys=enabled_keys):
                subscriptions = bridge_specs.build_active_subscriptions(
                    enabled_unique_ids={f"fp2_fp2_sensor_{key}" for key in enabled_keys},
                    cameras=[],
                    g2h_pro_cameras=[],
                    g410_doorbells=[],
                    g4_doorbells=[],
                    hubs_m3=[],
                    hubs_m100=[],
                    hubs_m200=[],
                    a100_pro_locks=[],
                    acn002_locks=[],
                    presence_devices=[{"did": "fp2", "model": "lumi.motion.agl001"}],
                )
                self.assertEqual(
                    [{"subjectId": "fp2", "resourceIds": expected_resources}]
                    if expected_resources else [],
                    subscriptions,
                )

    def test_push_statistics_merge_with_existing_count_and_allow_decreases(self):
        coordinator = _Coordinator()
        coordinator.data = {"people_counting": 3.0}
        manager = _manager(_Coordinator())
        manager._presence_devices = {"fp2": {"model": "lumi.motion.agl001"}}
        manager._presence_coordinators = {"fp2": {"medium": coordinator}}
        manager._presence_state = {"fp2": {"medium": {}}}
        # The shared push router must not mistake this device for a hub child.
        manager._child_devices = {}
        manager._child_resource_specs = {}

        for payload_type in ("snapshot", "batch"):
            with self.subTest(payload_type=payload_type):
                for minute_maximum, entries in ((4, 7), (1, 0)):
                    manager._apply_events(payload_type, [
                        {"subjectId": "fp2", "resourceId": "0.61.85", "value": str(minute_maximum)},
                        {"subjectId": "fp2", "resourceId": "13.120.85", "value": str(entries)},
                    ])
                    self.assertEqual({
                        "people_counting": 3.0,
                        "people_counting_by_mins": float(minute_maximum),
                        "all_zone_statistics": entries,
                    }, coordinator.data)


class PushPollingTests(unittest.TestCase):
    def test_sse_only_keeps_polling_for_non_reportable_children(self):
        manager = push_module.AqaraBridgePushManager.__new__(push_module.AqaraBridgePushManager)
        standard = _Coordinator()
        polled_child = _Coordinator()
        pushed_child = _Coordinator()
        manager._camera_coordinators = {"standard": standard}
        manager._g2h_pro_coordinators = {}
        manager._g410_coordinators = {}
        manager._g4_coordinators = {}
        manager._m3_coordinators = {}
        manager._m100_coordinators = {}
        manager._m200_coordinators = {}
        manager._a100_pro_coordinators = {}
        manager._acn002_coordinators = {}
        manager._presence_coordinators = {}
        manager._child_coordinators = {
            "polled": polled_child,
            "pushed": pushed_child,
        }
        manager._child_polling_dids = {"polled"}
        manager._sse_connected = None
        manager._hass = _Hass()

        manager._set_sse_connected(True)

        self.assertIsNone(standard.update_interval)
        self.assertEqual(polled_child.update_interval.total_seconds(), 300)
        self.assertIsNone(pushed_child.update_interval)

        manager._set_sse_connected(False)

        self.assertEqual(standard.update_interval.total_seconds(), 300)
        self.assertEqual(pushed_child.update_interval.total_seconds(), 300)
        self.assertEqual(standard.refresh_requests, 1)
        self.assertEqual(pushed_child.refresh_requests, 1)

    def test_subscription_normalization_preserves_attach(self):
        subscriptions = push_module.AqaraBridgePushManager._normalize_subscriptions(
            [
                {
                    "subjectId": "child.did",
                    "resourceIds": ["3.1.85"],
                    "attach": "ha_aqara_devices",
                },
                {
                    "subjectId": "child.did",
                    "resourceIds": ["4.1.85"],
                },
            ]
        )

        self.assertEqual(
            subscriptions,
            [
                {
                    "subjectId": "child.did",
                    "resourceIds": ["3.1.85", "4.1.85"],
                    "attach": "ha_aqara_devices",
                }
            ],
        )

    def test_push_merges_into_latest_polled_coordinator_state(self):
        manager = push_module.AqaraBridgePushManager.__new__(push_module.AqaraBridgePushManager)
        coordinator = _Coordinator()
        coordinator.data = {"reported": "old", "polled": "current"}

        state = manager._base_state(
            "batch",
            ("device", "child.did", coordinator.name),
            {"reported": "old", "polled": "stale"},
            coordinator,
            {},
        )

        self.assertEqual(state, {"reported": "old", "polled": "current"})

    def test_push_preserves_cached_state_omitted_from_partial_poll(self):
        manager = push_module.AqaraBridgePushManager.__new__(push_module.AqaraBridgePushManager)
        coordinator = _Coordinator()
        coordinator.data = {"polled": "current"}

        state = manager._base_state(
            "batch",
            ("device", "child.did", coordinator.name),
            {"reported": "cached", "polled": "stale"},
            coordinator,
            {},
        )

        self.assertEqual(state, {"reported": "cached", "polled": "current"})


class PushLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_listener_shutdown_does_not_restart_polling(self):
        manager = push_module.AqaraBridgePushManager.__new__(push_module.AqaraBridgePushManager)
        manager._stop_event = asyncio.Event()
        manager._connected_event = asyncio.Event()
        manager._set_sse_connected = Mock()

        async def _stop_stream():
            manager._stop_event.set()

        manager._stream_events = _stop_stream

        await manager._listen_loop()

        manager._set_sse_connected.assert_not_called()


def _event(resource_id: str, value: str, **metadata):
    event = {
        "subjectId": "g410",
        "resourceId": resource_id,
        "value": value,
        "statusCode": 0,
    }
    event.update(metadata)
    return event


def _ring_entity(coordinator: _Coordinator, *, mock_schedule: bool = True):
    entity = binary_sensor_module.AqaraBinarySensor(
        coordinator,
        "g410",
        "Doorbell",
        None,
        binary_sensors.G410_DOORBELL_RING,
        "lumi.camera.agl006",
        "Aqara G410",
    )
    if mock_schedule:
        entity._schedule_event_clear = Mock()
    return entity


def _face_entity(coordinator: _Coordinator):
    return sensor_module.AqaraSensor(
        coordinator,
        "g410",
        "Doorbell",
        sensors.G410_FACE_RECOGNITION_EVENT,
        "lumi.camera.agl006",
        "Aqara G410",
    )


def _face_event_entity(coordinator: _Coordinator):
    return event_module.AqaraG410Event(
        coordinator,
        "g410",
        "Doorbell",
        "lumi.camera.agl006",
        events.G410_FACE_RECOGNITION_EVENT,
    )


def _child_voltage_entity(coordinator: _Coordinator):
    return sensor_module.AqaraGenericChildSensor(
        coordinator,
        {
            "did": "smoke.did",
            "parent_did": "hub.did",
            "model": "lumi.sensor_smoke.acn03",
            "device_name": "Smoke detector",
            "resource_id": "8.0.2008",
            "unique_id": "smoke.did_child_8.0.2008",
            "name": "Battery voltage",
            "translation_key": "battery_voltage",
            "unit": "V",
            "value_type": "float",
            "scale": 0.001,
            "device_class": "voltage",
            "state_class": "measurement",
            "suggested_display_precision": 3,
        },
    )


class GenericChildSensorTests(unittest.TestCase):
    def test_battery_voltage_is_converted_to_volts(self):
        coordinator = _Coordinator()
        entity = _child_voltage_entity(coordinator)

        for raw in (2915, "2915"):
            with self.subTest(raw=raw):
                coordinator.data = {"8.0.2008": raw}
                self.assertEqual(entity.native_value, 2.915)

        self.assertEqual(entity._attr_native_unit_of_measurement, "V")
        self.assertEqual(entity._attr_device_class, "voltage")
        self.assertEqual(entity._attr_state_class, "measurement")
        self.assertEqual(entity._attr_suggested_display_precision, 3)

    def test_battery_voltage_handles_missing_and_invalid_values(self):
        coordinator = _Coordinator()
        entity = _child_voltage_entity(coordinator)

        self.assertIsNone(entity.native_value)

        coordinator.data = {"8.0.2008": "unknown"}
        self.assertIsNone(entity.native_value)


class G410EventTests(unittest.TestCase):
    def test_real_ring_activates_once_and_refresh_does_not_extend_it(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _ring_entity(coordinator, mock_schedule=False)
        entity.hass = object()
        clock = Mock(return_value=100.0)
        schedule = Mock(return_value=lambda: None)

        with (
            patch.object(binary_sensor_module.time, "time", clock),
            patch.object(binary_sensor_module, "async_call_later", schedule),
        ):
            manager._apply_events("batch", [_event("13.12.85", "1")])
            entity._handle_coordinator_update()
            self.assertTrue(entity.is_on)
            self.assertEqual(110.0, entity._event_active_until)

            clock.return_value = 105.0
            entity._handle_coordinator_update()
            self.assertEqual(110.0, entity._event_active_until)

            clock.return_value = 111.0
            self.assertFalse(entity.is_on)

        self.assertGreater(coordinator.data["bell_ring"], 0)
        schedule.assert_called_once()

    def test_face_after_old_ring_does_not_reactivate_ring(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _ring_entity(coordinator)
        manager._apply_events("batch", [_event("13.12.85", "1")])
        entity._handle_coordinator_update()

        manager._apply_events("batch", [_event("13.95.85", "member-7")])
        entity._handle_coordinator_update()

        entity._schedule_event_clear.assert_called_once_with()
        self.assertEqual("member-7", coordinator.data["detect_face_event"])

    def test_snapshot_with_historical_ring_is_ignored(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)

        manager._apply_events("snapshot", [_event("13.12.85", "1")])

        self.assertEqual([], coordinator.updates)
        self.assertNotIn("bell_ring", manager._g410_state["g410"])

    def test_two_ring_pushes_get_two_occurrence_ids(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _ring_entity(coordinator)

        manager._apply_events("batch", [_event("13.12.85", "1")])
        first_id = coordinator.data["bell_ring"]
        entity._handle_coordinator_update()
        manager._apply_events("batch", [_event("13.12.85", "1")])
        second_id = coordinator.data["bell_ring"]
        entity._handle_coordinator_update()

        self.assertNotEqual(first_id, second_id)
        self.assertEqual(2, entity._schedule_event_clear.call_count)

    def test_two_ring_events_in_one_batch_are_published_separately(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)

        manager._apply_events(
            "batch",
            [_event("13.12.85", "1"), _event("13.12.85", "1")],
        )

        self.assertEqual(2, len(coordinator.updates))
        self.assertNotEqual(
            coordinator.updates[0]["bell_ring"],
            coordinator.updates[1]["bell_ring"],
        )

    def test_two_identical_face_recognitions_are_both_represented(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_entity(coordinator)

        manager._apply_events("batch", [_event("13.95.85", "member-7")])
        entity._handle_coordinator_update()
        first_event_id = entity._attr_extra_state_attributes["event_id"]
        manager._apply_events("batch", [_event("13.95.85", "member-7")])
        entity._handle_coordinator_update()
        second_event_id = entity._attr_extra_state_attributes["event_id"]

        self.assertEqual("member-7", entity._attr_native_value)
        self.assertNotEqual(first_event_id, second_event_id)
        self.assertEqual(2, entity._write_count)

    def test_two_identical_face_recognitions_trigger_two_events(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_event_entity(coordinator)

        manager._apply_events(
            "batch",
            [_event("13.95.85", "member-7", msgId="first", time=1710000000000)],
        )
        entity._handle_coordinator_update()
        manager._apply_events(
            "batch",
            [_event("13.95.85", "member-7", msgId="second", time=1710000001000)],
        )
        entity._handle_coordinator_update()

        self.assertEqual(
            [
                ("recognized", {"member_id": "member-7", "time": 1710000000000}),
                ("recognized", {"member_id": "member-7", "time": 1710000001000}),
            ],
            entity._triggered_events,
        )

    def test_face_recognitions_without_msg_id_get_unique_events(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_event_entity(coordinator)

        for _ in range(2):
            manager._apply_events(
                "batch",
                [_event("13.95.85", "member-7", time=1710000000000)],
            )
            entity._handle_coordinator_update()

        self.assertEqual(2, len(entity._triggered_events))

    def test_different_members_without_msg_id_get_unique_events(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_event_entity(coordinator)

        for member_id in ("member-7", "member-8"):
            manager._apply_events(
                "batch",
                [_event("13.95.85", member_id, time=1710000000000)],
            )
            entity._handle_coordinator_update()

        self.assertEqual(
            ["member-7", "member-8"],
            [event_data["member_id"] for _, event_data in entity._triggered_events],
        )

    def test_replayed_msg_id_is_handled_once(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_event_entity(coordinator)
        payload = _event(
            "13.95.85",
            "member-7",
            msgId="same-message",
            time=1710000000000,
        )

        for _ in range(2):
            manager._apply_events("batch", [payload])
            entity._handle_coordinator_update()

        self.assertEqual(1, len(entity._triggered_events))

    def test_delayed_replayed_msg_id_is_handled_once(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_event_entity(coordinator)
        first = _event(
            "13.95.85",
            "member-7",
            msgId="first-message",
            time=1710000000000,
        )
        second = _event(
            "13.95.85",
            "member-8",
            msgId="second-message",
            time=1710000001000,
        )

        for payload in (first, second, first):
            manager._apply_events("batch", [payload])
            entity._handle_coordinator_update()

        self.assertEqual(
            ["member-7", "member-8"],
            [event_data["member_id"] for _, event_data in entity._triggered_events],
        )

    def test_face_event_without_time_does_not_reuse_previous_time(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)
        entity = _face_event_entity(coordinator)

        manager._apply_events(
            "batch",
            [_event("13.95.85", "member-7", msgId="first", time=1710000000000)],
        )
        entity._handle_coordinator_update()
        manager._apply_events(
            "batch",
            [_event("13.95.85", "member-7", msgId="second")],
        )
        entity._handle_coordinator_update()

        self.assertEqual(
            ("recognized", {"member_id": "member-7"}),
            entity._triggered_events[-1],
        )

    def test_known_g410_log_omits_member_and_device_identifiers(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)

        with self.assertLogs(push_module._LOGGER, level="DEBUG") as logs:
            manager._apply_events(
                "batch",
                [_event("13.95.85", "private-member-id", msgId="first", time=1710000000000)],
            )

        self.assertTrue(any("Received supported G410" in line for line in logs.output))
        self.assertNotIn("subjectId=", "\n".join(logs.output))
        self.assertFalse(any("private-member-id" in line for line in logs.output))

    def test_event_resources_are_not_queryable(self):
        self.assertFalse(binary_sensors.G410_DOORBELL_RING["queryable"])
        self.assertFalse(sensors.G410_FACE_RECOGNITION_EVENT["queryable"])

    def test_g410_resources_are_filtered_by_model(self):
        acn017_resources = set(
            bridge_specs.g410_resource_spec_map_for_model("lumi.camera.acn017")
        )
        agl006_resources = set(
            bridge_specs.g410_resource_spec_map_for_model("lumi.camera.agl006")
        )

        common_resources = {
            "8.0.2001",
            "14.11.85",
            "4.67.85",
            "4.55.85",
            "14.1.85",
            "14.110.85",
            "13.95.85",
            "13.12.85",
            "14.1.111",
            "14.1.1000",
            "14.65.85",
            "4.8.85",
            "4.66.85",
            "4.54.85",
            "4.68.85",
        }
        agl006_only_resources = {
            "14.75.85",
        }
        acn017_only_resources = {
            "14.68.85",
            "14.125.85",
            "13.108.85",
            "8.0.2032",
            "4.154.85",
            "4.138.85",
        }

        self.assertEqual(common_resources | agl006_only_resources, agl006_resources)
        self.assertEqual(common_resources | acn017_only_resources, acn017_resources)

    def test_agl006_face_detection_switch_uses_documented_payload(self):
        specs = bridge_specs.g410_state_specs_for_model("lumi.camera.agl006")
        face_detection = next(
            spec for spec in specs if spec.get("inApp") == "face_detect_enable"
        )

        self.assertEqual("14.75.85", face_detection["api"])
        self.assertEqual({"14.75.85": 1}, face_detection["on_data"])
        self.assertEqual({"14.75.85": 0}, face_detection["off_data"])
        self.assertNotIn(
            "14.75.85",
            bridge_specs.g410_resource_spec_map_for_model("lumi.camera.acn017"),
        )

    def test_stranger_face_resource_is_subscribed_only_for_acn017(self):
        enabled_unique_ids = {"g410_detect_stranger_face_event"}
        acn017_subscriptions = bridge_specs.build_active_subscriptions(
            enabled_unique_ids=enabled_unique_ids,
            cameras=[],
            g2h_pro_cameras=[],
            g410_doorbells=[{"did": "g410", "model": "lumi.camera.acn017"}],
            g4_doorbells=[],
            hubs_m3=[],
            hubs_m100=[],
            hubs_m200=[],
            a100_pro_locks=[],
            acn002_locks=[],
            presence_devices=[],
        )
        agl006_subscriptions = bridge_specs.build_active_subscriptions(
            enabled_unique_ids=enabled_unique_ids,
            cameras=[],
            g2h_pro_cameras=[],
            g410_doorbells=[{"did": "g410", "model": "lumi.camera.agl006"}],
            g4_doorbells=[],
            hubs_m3=[],
            hubs_m100=[],
            hubs_m200=[],
            a100_pro_locks=[],
            acn002_locks=[],
            presence_devices=[],
        )
        g4_subscriptions = bridge_specs.build_active_subscriptions(
            enabled_unique_ids={"g4_detect_stranger_face_event"},
            cameras=[],
            g2h_pro_cameras=[],
            g410_doorbells=[],
            g4_doorbells=[{"did": "g4"}],
            hubs_m3=[],
            hubs_m100=[],
            hubs_m200=[],
            a100_pro_locks=[],
            acn002_locks=[],
            presence_devices=[],
        )

        self.assertIn("13.108.85", bridge_specs.G4_RESOURCE_SPEC_MAP)
        self.assertEqual(
            [{"subjectId": "g410", "resourceIds": ["13.108.85"]}],
            acn017_subscriptions,
        )
        self.assertEqual([], agl006_subscriptions)
        self.assertEqual(
            [{"subjectId": "g4", "resourceIds": ["13.108.85"]}],
            g4_subscriptions,
        )

    def test_registry_cleanup_keeps_acn017_and_removes_agl006_entity(self):
        registry = SimpleNamespace(async_remove=Mock())
        obsolete_keys = {
            "detect_stranger_face_event",
            "time_sleep_enable",
            "device_night_tip_light",
            "doorbell_push_enable",
            "doorbell_record_enable",
            "image_flip",
            "restart_device",
            "restart_coordinator",
        }
        entries = [
            SimpleNamespace(
                entity_id="sensor.acn017_stranger_face",
                unique_id="acn017_detect_stranger_face_event",
            ),
            SimpleNamespace(
                entity_id="sensor.g4_stranger_face",
                unique_id="g4_detect_stranger_face_event",
            ),
            *[
                SimpleNamespace(
                    entity_id=f"test.agl006_{key}",
                    unique_id=f"agl006_{key}",
                )
                for key in obsolete_keys
            ],
        ]

        with (
            patch.object(entity_migration.er, "async_get", return_value=registry),
            patch.object(
                entity_migration.er,
                "async_entries_for_config_entry",
                return_value=entries,
            ),
        ):
            entity_migration.remove_obsolete_g410_entities(
                object(),
                "entry-id",
                [
                    {"did": "acn017", "model": "lumi.camera.acn017"},
                    {"did": "agl006", "model": "lumi.camera.agl006"},
                ],
            )

        self.assertEqual(
            {f"test.agl006_{key}" for key in obsolete_keys},
            {call.args[0] for call in registry.async_remove.call_args_list},
        )

    def test_stranger_face_push_is_accepted_for_acn017(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator, "lumi.camera.acn017")

        manager._apply_events(
            "batch",
            [_event("13.108.85", "0", msgId="stranger", time=1710000000000)],
        )

        self.assertEqual("0", coordinator.data["detect_stranger_face_event"])
        self.assertEqual(1, len(coordinator.updates))

    def test_unknown_g410_resource_is_logged_without_state_update(self):
        coordinator = _Coordinator()
        manager = _manager(coordinator)

        with self.assertLogs(push_module._LOGGER, level="DEBUG") as logs:
            manager._apply_events("batch", [_event("13.108.85", "Lingerer")])

        self.assertEqual([], coordinator.updates)
        self.assertTrue(
            any(
                "Ignoring unknown G410 resource" in line
                for line in logs.output
            )
        )
        self.assertFalse(any("Lingerer" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()


def light_coordinator(api, did="fixture-hub"):
    device = {"did": did, "model": "lumi.gateway.acn004"}
    specs = child_devices_module.build_child_entity_specs([device], {})
    return monitored_module.MonitoredCoordinator(
        None, None, "light", api, did, list(actuators_module.LIGHT_BOUNDS), specs,
    )


def light_rows(values, *, did="fixture-hub", age=0, timestamp=None):
    received = datetime.now(UTC)
    if timestamp is None:
        timestamp = int((received - timedelta(seconds=age)).timestamp() * 1000)
    return {did: {
        rid: observations_module.ResourceObservation(did, rid, value, timestamp, received, observations_module.ObservationSource.POLL)
        for rid, value in values.items()
    }}


async def accept_light_write(_payload, *, retry_on_auth, before_send):
    before_send()
    return {"code": 0}


class ExtendedDeviceEntityTests(unittest.IsolatedAsyncioTestCase):
    async def test_m1s_light_uses_reported_state_and_checks_write_readback(self):
        did = "fixture-hub"
        api = SimpleNamespace(
            res_write=AsyncMock(side_effect=accept_light_write),
            get_resource_observations=AsyncMock(),
        )
        coordinator = light_coordinator(api)
        coordinator.data = {light_module.STATUS: "0", light_module.BRIGHTNESS: 42}
        light = light_module.AqaraM1SNightLight(actuators_module.AqaraActuator(
            api, {"did": did, "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator
        ))
        light.available = True
        api.res_write.assert_not_awaited()
        self.assertFalse(light.is_on)

        argb = (50 << 24) | (1 << 16) | (2 << 8) | 255
        values = {light_module.STATUS: 1, light_module.BRIGHTNESS: 50, light_module.ARGB: argb}
        replies = iter(({light_module.STATUS: 0}, values))
        api.get_resource_observations.side_effect = lambda requested: light_rows(next(replies), age=1 if api.get_resource_observations.await_count == 1 else 0)
        await light.async_turn_on(brightness=128, rgb_color=(1, 2, 255))
        api.res_write.assert_awaited_once()
        self.assertEqual(api.res_write.await_args.args, ({"subjectId": did, "data": values},))
        self.assertFalse(api.res_write.await_args.kwargs["retry_on_auth"])
        self.assertTrue(light.is_on)
        self.assertEqual(light.rgb_color, (1, 2, 255))
        self.assertEqual(light.brightness, 128)

        api.get_resource_observations.side_effect = [light_rows({light_module.STATUS: 1}), {}, {}, {}]
        with patch.object(actuators_module, "LIGHT_VERIFY_DELAYS", (0, 0, 0)):
            with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                await light.async_turn_off()
        self.assertTrue(light.is_on)

    async def test_m1s_light_preserves_smart_mode_and_validates_rgb(self):
        coordinator = _Coordinator()
        coordinator.data = {light_module.STATUS: 3, light_module.BRIGHTNESS: 25}
        api = SimpleNamespace(res_write=AsyncMock())
        light = light_module.AqaraM1SNightLight(actuators_module.AqaraActuator(
            api, {"did": "fixture-hub", "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator
        ))
        light.available = True
        self.assertIsNone(light.is_on)
        self.assertTrue(light.extra_state_attributes["smart_night_light"])
        with self.assertRaisesRegex(RuntimeError, "controlled by Aqara"):
            await light.async_turn_off()
        coordinator.data[light_module.STATUS] = 2
        self.assertIsNone(light.is_on)
        coordinator.data[light_module.STATUS] = 1
        with self.assertRaisesRegex(RuntimeError, "invalid.*RGB|Invalid.*RGB"):
            await light.async_turn_on(rgb_color=(0, 0, 256))
        api.res_write.assert_not_awaited()

    async def test_m1s_light_does_not_retry_partial_or_uncertain_commands(self):
        api = SimpleNamespace(
            res_write=AsyncMock(),
            get_resource_observations=AsyncMock(return_value=light_rows({light_module.STATUS: 0})),
        )
        coordinator = light_coordinator(api)
        coordinator.data = {light_module.STATUS: 0}
        light = light_module.AqaraM1SNightLight(actuators_module.AqaraActuator(
            api, {"did": "fixture-hub", "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator
        ))
        light.available = True
        api.res_write.return_value = {"code": 0, "result": [{"statusCode": 1}]}
        with self.assertRaisesRegex(RuntimeError, "partial"):
            await light.async_turn_on()
        api.res_write.assert_awaited_once()

        api.res_write.reset_mock()
        api.res_write.side_effect = TimeoutError
        with self.assertRaisesRegex(RuntimeError, "outcome is unknown"):
            await light.async_turn_on()
        api.res_write.assert_awaited_once()
        self.assertFalse(light.is_on)

    async def test_m1s_light_confirmed_by_delayed_readback_without_repeating_write(self):
        status = light_module.STATUS
        rgb = light_module.ARGB
        brightness = light_module.BRIGHTNESS
        desired = {status: 1, brightness: 25, rgb: (25 << 24) | 0x345678}
        replies = iter(({status: 0}, {status: 0}, {status: 1, brightness: 25}, {rgb: 0x345678}))
        api = SimpleNamespace(res_write=AsyncMock(side_effect=accept_light_write))
        api.get_resource_observations = AsyncMock(side_effect=lambda requested: light_rows(
            next(replies), age=1 if api.get_resource_observations.await_count <= 2 else 0,
        ))
        coordinator = light_coordinator(api)
        actuator = actuators_module.AqaraActuator(
            api, {"did": "fixture-hub", "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator,
        )
        with patch.object(actuators_module, "LIGHT_VERIFY_DELAYS", (0, 0, 0)):
            await actuator.set_light(desired)
        self.assertEqual(actuator.command_outcome, "confirmed_readback")
        self.assertEqual(coordinator.data[brightness], 25)
        self.assertEqual(coordinator.data[rgb] & 0xFFFFFF, 0x345678)
        self.assertEqual(api.get_resource_observations.await_count, 4)
        api.res_write.assert_awaited_once()

    async def test_m1s_light_ordered_push_during_stale_poll_confirms_same_tick_transition(self):
        status = light_module.STATUS
        timestamp = int(datetime.now(UTC).timestamp() * 1000)
        baseline = light_rows({status: 0}, timestamp=timestamp)
        api = SimpleNamespace(res_write=AsyncMock(side_effect=accept_light_write))
        coordinator = light_coordinator(api)
        coordinator.record_push(status, 0, timestamp, "fixture-light-off")

        async def read(_request):
            if api.get_resource_observations.await_count == 2:
                coordinator.record_push(status, 1, timestamp, "fixture-light-on")
                coordinator.async_set_updated_data({status: 1})
            return baseline

        api.get_resource_observations = AsyncMock(side_effect=read)
        actuator = actuators_module.AqaraActuator(
            api, {"did": "fixture-hub", "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator,
        )
        await actuator.set_light({status: 1})
        self.assertEqual(actuator.command_outcome, "confirmed_push")
        coordinator.apply_poll((status,), baseline["fixture-hub"], coordinator.begin_poll())
        self.assertEqual(coordinator.data[status], 1)
        self.assertEqual(api.get_resource_observations.await_count, 2)
        api.res_write.assert_awaited_once()

    async def test_m1s_light_equal_timestamp_cloud_conflict_cannot_confirm(self):
        status = light_module.STATUS
        timestamp = int(datetime.now(UTC).timestamp() * 1000)
        api = SimpleNamespace(res_write=AsyncMock(side_effect=accept_light_write))
        api.get_resource_observations = AsyncMock(side_effect=lambda requested: light_rows(
            {status: int(api.get_resource_observations.await_count > 1)}, timestamp=timestamp,
        ))
        coordinator = light_coordinator(api)
        coordinator.record_push(status, 0, timestamp, "fixture-reported-off")
        actuator = actuators_module.AqaraActuator(
            api, {"did": "fixture-hub", "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator,
        )
        with patch.object(actuators_module, "LIGHT_VERIFY_DELAYS", (0, 0, 0)):
            with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                await actuator.set_light({status: 1})
        self.assertEqual(actuator.command_outcome, "accepted_unconfirmed")
        self.assertEqual(coordinator.latest_observation(status).value, 0)
        api.res_write.assert_awaited_once()

    async def test_m1s_light_idempotent_confirmation_and_smart_mode_race(self):
        status = light_module.STATUS
        api = SimpleNamespace(res_write=AsyncMock(side_effect=accept_light_write),
                              get_resource_observations=AsyncMock(return_value=light_rows({status: 0}, age=1)))
        coordinator = light_coordinator(api)
        actuator = actuators_module.AqaraActuator(
            api, {"did": "fixture-hub", "model": "lumi.gateway.acn004"}, SimpleNamespace(options={}), coordinator,
        )
        await actuator.set_light({status: 0})
        self.assertEqual(actuator.command_outcome, "confirmed_existing")
        api.res_write.assert_not_awaited()

        async def activate_smart_mode(_payload, **kwargs):
            coordinator.record_push(status, 3, int(datetime.now(UTC).timestamp() * 1000), "fixture-smart-mode")
            kwargs["before_send"]()
            raise AssertionError("A write would hit Smart mode")

        api.res_write.side_effect = activate_smart_mode
        with self.assertRaisesRegex(RuntimeError, "controlled by Aqara"):
            await actuator.set_light({status: 1})
        self.assertEqual(actuator.command_outcome, "blocked")

    def test_curtain_reports_position_and_obstacle_without_commands(self):
        coordinator = _Coordinator()
        cover = cover_module.AqaraC3Cover(
            coordinator, {"did": "fixture-curtain", "parentDid": "fixture-hub"}
        )
        self.assertEqual(cover._attr_supported_features, 0)
        self.assertIsNone(cover.is_closed)
        self.assertIsNone(cover.extra_state_attributes["obstacle_detected"])
        coordinator.data = {"1.1.85": "28", "13.4.85": "3"}
        self.assertEqual(cover.current_cover_position, 28)
        self.assertFalse(cover.is_closed)
        self.assertFalse(cover.is_opening)
        self.assertTrue(cover.extra_state_attributes["obstacle_detected"])


class ExtendedPushTests(unittest.IsolatedAsyncioTestCase):
    async def test_scene_safety_does_not_credit_an_explicitly_rejected_leak_subscription(self):
        manager = _manager(_Coordinator())
        manager._subscriptions = [{"subjectId": "fixture-leak", "resourceIds": ["3.1.85", "8.0.2008"]}]
        manager._api = SimpleNamespace(subscribe_resources=AsyncMock(return_value={"code": 0, "result": [
            {"subjectId": "fixture-leak", "resourceId": "3.1.85", "statusCode": 302},
        ]}))
        await manager._subscribe_all_resources()
        self.assertFalse(manager.has_active_subscription("fixture-leak", "3.1.85"))
        self.assertTrue(manager.has_active_subscription("fixture-leak", "8.0.2008"))

    async def test_bad_json_does_not_drop_connection(self):
        manager = _manager(_Coordinator())
        await manager._dispatch_sse_event("batch", ["{"])

    def test_leak_ignores_malformed_stale_and_snapshot_updates(self):
        manager = _manager(_Coordinator())
        did = "fixture-leak"
        resource_id = "3.1.85"
        child = {"did": did, "parentDid": "fixture-hub", "model": "lumi.sensor_wleak.aq1"}
        specs = child_devices_module.build_child_entity_specs([child], {})
        coordinator = monitored_module.MonitoredCoordinator(None, None, "leak", None, did, [resource_id], specs)
        manager._child_devices = {did: child}
        manager._child_coordinators = {did: coordinator}
        manager._child_resource_specs = {did: {spec["resource_id"]: spec for spec in specs}}
        manager._child_state = {}

        def send(value, timestamp, kind="batch"):
            manager._apply_events(kind, [{
                "subjectId": did, "resourceId": resource_id, "time": timestamp, "value": value,
            }])

        send("0", 1)
        send("1", 3)
        for value in (None, "", "unknown", 2, True):
            send(value, 4)
        send("0", 2)
        send("0", 5, "snapshot")
        self.assertEqual(coordinator.data[resource_id], 1)
        send("0", 6)
        self.assertEqual(coordinator.data[resource_id], 0)

    async def test_a100_live_events_deduplicate_without_changing_sensors(self):
        coordinator = _Coordinator()
        manager = _manager(_Coordinator())
        did = "fixture-lock"
        model = "aqara.lock.acn001"
        lock = {"did": did, "deviceName": "Fixture lock", "model": model}
        manager._a100_pro_locks = {did: lock}
        manager._a100_pro_coordinators = {did: coordinator}
        manager._a100_pro_state = {}
        entity = event_module.AqaraA100ProDoorEvent(coordinator, lock)
        await entity.async_added_to_hass()

        def send(message_id, timestamp, kind="batch"):
            manager._apply_events(kind, [{
                "subjectId": did, "resourceId": "13.17.85", "value": "3",
                "time": timestamp, "msgId": message_id,
            }])
            entity._handle_coordinator_update()

        manager._live_events_after_ms = 1_709_999_997_000
        with patch.object(push_module.time, "time_ns", return_value=1_710_000_000_000_000_000):
            send("replay-before-connect", 1_709_999_996_000)
            send("snapshot", 1_710_000_000_000, "snapshot")
            send("stale", 1_709_999_930_000)
            send("first", 1_709_999_999_000)
            send("first", 1_709_999_999_000)
            send("out-of-order", 1_709_999_998_000)
            send("second", 1_710_000_000_000)
        self.assertEqual(entity._triggered_events, [("knock_on_the_door", {}), ("knock_on_the_door", {})])
        self.assertEqual(coordinator.data["door_event"], 3)


class ExtendedRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_checks_health_and_restores_subscriptions(self):
        manager = _manager(_Coordinator())
        manager._stop_event = asyncio.Event()
        manager._connected_event = asyncio.Event()
        manager._set_sse_connected = Mock()
        operations = []

        async def stream():
            operations.append("stream")
            if operations.count("stream") == 2:
                manager._stop_event.set()

        async def check_health():
            operations.append("health")

        async def subscribe():
            operations.append("subscribe")

        manager._stream_events = stream
        manager._check_health = check_health
        manager._subscribe_all_resources = subscribe
        with patch.object(push_module.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await manager._listen_loop()
        self.assertEqual(operations, ["stream", "health", "subscribe", "stream"])
        manager._set_sse_connected.assert_called_once_with(False)
        sleep.assert_awaited_once_with(1)

    def test_live_lock_event_alone_subscribes_to_its_resource(self):
        self.assertEqual(bridge_specs._collect_a100_pro_resources({"lock_live_door_event"}, "lock"), ["13.17.85"])

    def test_leak_entity_state_and_voltage_conversion(self):
        coordinator = _Coordinator()
        specs = child_devices_module.build_child_entity_specs([
            {"did": "fixture-leak", "parentDid": "fixture-hub", "model": "lumi.sensor_wleak.aq1"}
        ], {})
        specs = {spec["resource_id"]: spec for spec in specs}
        leak = binary_sensor_module.AqaraGenericChildBinarySensor(coordinator, specs["3.1.85"])
        voltage = sensor_module.AqaraGenericChildSensor(coordinator, specs["8.0.2008"])
        battery = binary_sensor_module.AqaraGenericChildBinarySensor(coordinator, specs["8.0.9001"])
        self.assertIsNone(leak.is_on)
        self.assertIsNone(voltage.native_value)
        self.assertIsNone(battery.is_on)
        coordinator.data = {"3.1.85": "1", "8.0.2008": "3045", "8.0.9001": "1"}
        self.assertTrue(leak.is_on)
        self.assertTrue(battery.is_on)
        self.assertAlmostEqual(voltage.native_value, 3.045)
        coordinator.data = {"3.1.85": "invalid"}
        self.assertIsNone(leak.is_on)
        coordinator.data = {"3.1.85": "0"}
        self.assertFalse(leak.is_on)


class LeakReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setup_leak(self, api=None):
        did = "fixture-leak"
        child = {"did": did, "parentDid": "fixture-hub", "model": "lumi.sensor_wleak.aq1"}
        specs = child_devices_module.build_child_entity_specs([child], {})
        coordinator = monitored_module.MonitoredCoordinator(
            None, None, "leak", api, did, ["3.1.85", "8.0.2008"], specs
        )
        manager = _manager(_Coordinator())
        manager._child_devices = {did: child}
        manager._child_coordinators = {did: coordinator}
        manager._child_resource_specs = {did: {spec["resource_id"]: spec for spec in specs}}
        manager._child_state = {}
        return coordinator, manager

    def test_wet_then_dry_are_published_separately_even_if_times_match(self):
        coordinator, manager = self.setup_leak()
        manager._apply_events("batch", [
            {"subjectId": "fixture-leak", "resourceId": "3.1.85", "value": value, "time": 100}
            for value in (1, 0)
        ])
        self.assertEqual([data["3.1.85"] for data in coordinator.updates], [1, 0])

    async def test_poll_does_not_replace_newer_push_but_updates_other_resources(self):
        reading = asyncio.Event()
        complete = asyncio.Event()

        async def read(*_args):
            reading.set()
            await complete.wait()
            return {"3.1.85": 0, "8.0.2008": "3045"}

        coordinator, manager = self.setup_leak(SimpleNamespace(get_resource_values=read))
        pending = asyncio.create_task(coordinator._async_update_data())
        await reading.wait()
        manager._apply_events("batch", [
            {"subjectId": "fixture-leak", "resourceId": "3.1.85", "value": 1, "time": 100}
        ])
        complete.set()
        state = await pending
        self.assertEqual(state["3.1.85"], 1)
        self.assertEqual(state["8.0.2008"], 3045)
        diagnostics = coordinator.diagnostics()
        self.assertTrue(diagnostics["last_cloud_read_ok"])
        self.assertEqual(diagnostics["physical_device_freshness"], "unknown")
        self.assertIsNotNone(diagnostics["last_valid_push_received"])

    async def test_missing_leak_value_preserves_wet_and_failure_is_separate(self):
        api = SimpleNamespace(get_resource_values=AsyncMock(return_value={"3.1.85": "invalid", "8.0.2008": 3045}))
        coordinator, _manager_instance = self.setup_leak(api)
        self.assertNotIn("3.1.85", await coordinator._async_update_data())
        coordinator.data = {"3.1.85": 1}
        state = await coordinator._async_update_data()
        self.assertEqual(state["3.1.85"], 1)
        api.get_resource_values.return_value = {"3.1.85": "invalid"}
        with self.assertRaises(RuntimeError):
            await coordinator._async_update_data()
        self.assertFalse(coordinator.diagnostics()["last_cloud_read_ok"])
        self.assertEqual(coordinator.data["3.1.85"], 1)

    async def test_independent_scheduler_polls_despite_push_during_wait(self):
        coordinator, manager = self.setup_leak()
        api = SimpleNamespace(
            get_resource_observations=AsyncMock(return_value={
                "fixture-leak": {"8.0.2008": poll_observation("fixture-leak", "8.0.2008", 3045)}
            }), rate_limited=False,
        )
        poller = polling_module.GroupedPoller(api, [coordinator], {})
        await poller.poll_due(1000)
        manager._apply_events("batch", [
            {"subjectId": "fixture-leak", "resourceId": "3.1.85", "value": 1}
        ])
        await poller.poll_due(1299)
        api.get_resource_observations.assert_awaited_once()
        await poller.poll_due(1300)
        self.assertEqual(api.get_resource_observations.await_count, 2)
        self.assertIsNone(coordinator.update_interval)


class CommissionedActuatorTests(unittest.IsolatedAsyncioTestCase):
    def actuator(self, model, *capabilities):
        did = "fixture-actuator"
        options = {
            actuators_module.CONF_COMMISSIONED_ACTUATORS: {
                did: {"model": model, "capabilities": list(capabilities)}
            }
        }
        api = SimpleNamespace(
            res_write=AsyncMock(return_value={"code": 0}),
            get_resource_values=AsyncMock(),
        )
        device = {"did": did, "model": model, "parentDid": "fixture-parent"}
        actuator = actuators_module.AqaraActuator(api, device, SimpleNamespace(options=options), _Coordinator())
        return actuator, api

    async def test_default_setup_and_ungranted_actions_send_no_commands(self):
        hub, api = self.actuator(actuators_module.M1S_CN_MODEL)
        entry = SimpleNamespace(entry_id="entry")
        hass = SimpleNamespace(data={siren_module.DOMAIN: {"entry": {"actuators": {hub.did: hub}}}})
        add = Mock()
        await siren_module.async_setup_entry(hass, entry, add)
        add.assert_called_once_with([])
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            await hub.play("alarm")

        curtain, curtain_api = self.actuator(actuators_module.C3_MODEL)
        cover = cover_module.AqaraC3Cover(curtain.coordinator, curtain.device, curtain)
        self.assertEqual(cover._attr_supported_features, 0)
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            await cover.async_open_cover()
        for mock_api in (api, curtain_api):
            mock_api.res_write.assert_not_awaited()
            mock_api.get_resource_values.assert_not_awaited()

    async def test_siren_validates_tone_volume_duration_and_never_exposes_off(self):
        hub, api = self.actuator(
            actuators_module.M1S_CN_MODEL, "alarm_play", "alarm_tone", "alarm_volume", "alarm_duration"
        )
        siren = siren_module.AqaraM1SSiren(hub)
        self.assertTrue(siren._attr_supported_features & _SirenFeature.TURN_ON)
        self.assertFalse(siren._attr_supported_features & _SirenFeature.TURN_OFF)
        for invalid in (
            {"tone": 21}, {"volume_level": float("nan")}, {"volume_level": 1.01},
            {"duration": -1}, {"duration": 0}, {"duration": 11},
        ):
            with self.assertRaises(RuntimeError):
                await siren.async_turn_on(**invalid)
        with self.assertRaisesRegex(RuntimeError, "ownership"):
            await siren.async_turn_off()
        api.res_write.assert_not_awaited()
        api.get_resource_values.assert_not_awaited()

    async def test_siren_checks_settings_and_rechecks_native_alarm_before_start(self):
        hub, api = self.actuator(actuators_module.M1S_CN_MODEL, "alarm_play", "alarm_duration")
        idle = {channel.status: 0 for channel in actuators_module.SOUND_CHANNELS.values()}
        settings = {"14.1.85": 0, "14.1.1000": 10, "14.1.113": 1}
        api.get_resource_values.side_effect = [
            {**settings, **idle},
            {**settings, **idle, "14.1.113": 2, "14.1.111": 1},
        ]
        with self.assertRaisesRegex(RuntimeError, "active or its status is unknown"):
            await hub.play("alarm", duration=2)
        api.res_write.assert_awaited_once_with(
            {"subjectId": hub.did, "data": {"14.1.113": 2}}, retry_on_auth=False
        )

    async def test_playback_starts_only_requested_channel_after_validated_idle_check(self):
        for prefix, channel, tone in (("14.1", "alarm", 0), ("14.2", "doorbell", 0), ("14.3", "music", 10)):
            with self.subTest(channel=channel):
                hub, api = self.actuator(actuators_module.M1S_CN_MODEL, f"{channel}_play")
                idle = {item.status: 0 for item in actuators_module.SOUND_CHANNELS.values()}
                params = {f"{prefix}.85": tone, f"{prefix}.1000": 5, f"{prefix}.113": "2"}
                api.get_resource_values.return_value = {**params, **idle}
                await hub.play(channel)
                api.res_write.assert_awaited_once_with(
                    {"subjectId": hub.did, "data": {f"{prefix}.111": 1}}, retry_on_auth=False
                )

    async def test_curtain_features_and_payloads_require_individual_grants(self):
        model = actuators_module.C3_MODEL
        curtain, api = self.actuator(model, "cover_open", "cover_close", "cover_stop", "cover_position")
        cover = cover_module.AqaraC3Cover(curtain.coordinator, curtain.device, curtain)
        self.assertEqual(cover._attr_supported_features, 15)
        api.get_resource_values.return_value = {"13.4.85": 2, "4.1.85": 1}
        await cover.async_open_cover()
        await cover.async_close_cover()
        await cover.async_set_cover_position(position=45)
        await cover.async_stop_cover()
        self.assertEqual([call.args[0]["data"] for call in api.res_write.await_args_list],
                         [{"14.2.85": 0}, {"14.2.85": 1}, {"1.1.85": 45}, {"14.2.85": 2}])
        self.assertEqual(api.get_resource_values.await_count, 3)
        api.get_resource_values.return_value = {"13.4.85": 3, "4.1.85": 1}
        with self.assertRaisesRegex(RuntimeError, "obstructed"):
            await cover.async_open_cover()
        with self.assertRaisesRegex(RuntimeError, "integer"):
            await cover.async_set_cover_position(position=True)
        self.assertEqual(api.res_write.await_count, 4)

    async def test_setting_requires_supported_range_and_readback(self):
        curtain, api = self.actuator(actuators_module.C3_MODEL, "curtain_speed")
        with self.assertRaisesRegex(RuntimeError, "Invalid"):
            await curtain.set_setting("curtain_speed", 101)
        api.get_resource_values.side_effect = [{"13.4.85": 2, "4.1.85": 1}, {"1.35.85": 35}]
        await curtain.set_setting("curtain_speed", 35.0)
        self.assertEqual(curtain.coordinator.refresh_requests, 1)
        api.res_write.assert_awaited_once_with(
            {"subjectId": curtain.did, "data": {"1.35.85": 35}}, retry_on_auth=False
        )

    async def test_partial_or_uncertain_motion_is_not_retried(self):
        curtain, api = self.actuator(actuators_module.C3_MODEL, "cover_stop")
        api.res_write.return_value = {"code": 0, "result": [{"resources": [{"statusCode": 42}]}]}
        with self.assertRaisesRegex(RuntimeError, "complete command"):
            await curtain.move_curtain("cover_stop")
        api.res_write.assert_awaited_once()
        api.res_write.reset_mock()
        api.res_write.side_effect = TimeoutError
        with self.assertRaisesRegex(RuntimeError, "outcome is unknown"):
            await curtain.move_curtain("cover_stop")
        api.res_write.assert_awaited_once()

    async def test_diagnostics_share_no_credentials_or_device_identifier(self):
        coordinator, manager = LeakReconciliationTests().setup_leak()
        manager.diagnostics = Mock(return_value={"sse_connected": True})
        entry = SimpleNamespace(entry_id="entry", data={"secret": "fixture-token"})
        data = {"bridge_manager": manager, "child_coordinators": {"fixture-leak": coordinator}}
        hass = SimpleNamespace(data={siren_module.DOMAIN: {"entry": data}})
        reported = await diagnostics_module.async_get_config_entry_diagnostics(hass, entry)
        self.assertTrue(reported["bridge"]["sse_connected"])
        self.assertIsNone(reported["monitored_devices"][0]["last_cloud_read_ok"])
        self.assertNotIn("fixture", json.dumps(reported))

    async def test_grant_is_bound_to_model_and_rechecked_before_write(self):
        curtain, api = self.actuator(actuators_module.C3_MODEL, "cover_open")
        profile = curtain._entry.options[actuators_module.CONF_COMMISSIONED_ACTUATORS][curtain.did]
        profile["model"] = actuators_module.M1S_CN_MODEL
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            await curtain.move_curtain("cover_open")
        api.get_resource_values.assert_not_awaited()

        profile["model"] = actuators_module.C3_MODEL

        async def read(*_args):
            profile["capabilities"] = []
            return {"13.4.85": 2, "4.1.85": 1}

        api.get_resource_values.side_effect = read
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            await curtain.move_curtain("cover_open")
        api.res_write.assert_not_awaited()


class ProductionReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_poll_sweep_isolates_an_unexpected_device_failure(self):
        failed = poll_target("failed")
        healthy = poll_target("healthy")
        failed.apply_poll.side_effect = ValueError("fixture")
        api = SimpleNamespace(
            get_resource_observations=AsyncMock(return_value={
                "failed": {"r": poll_observation("failed", "r", 1)},
                "healthy": {"r": poll_observation("healthy", "r", 2)},
            }), rate_limited=False,
        )
        poller = polling_module.GroupedPoller(api, [failed, healthy], {})
        await poller.poll_due(1000)
        failed.apply_poll.assert_called_once()
        healthy.apply_poll.assert_called_once()

    async def test_heartbeat_only_stream_has_read_timeout_and_discards_partial_eof(self):
        from contextlib import asynccontextmanager

        manager = _manager(_Coordinator())
        manager._bridge_url = "http://fixture.invalid"
        manager._bridge_token = "fixture"
        manager._stop_event = asyncio.Event()
        manager._connected_event = asyncio.Event()
        manager._set_sse_connected = Mock()
        manager._apply_events = Mock()

        async def content():
            for frame in (b': keepalive\n', b'event: heartbeat\n', b'\n',
                          b'event: batch\n', b'data: {"events": []}\n'):
                yield frame

        @asynccontextmanager
        async def get(_url, **kwargs):
            self.assertEqual(kwargs["timeout"].sock_read, 90)
            yield SimpleNamespace(status=200, content=content())

        manager._session = SimpleNamespace(get=get)
        with patch.object(push_module, "ClientTimeout", side_effect=SimpleNamespace):
            await manager._stream_events()
        self.assertIsNotNone(manager._last_stream_frame)
        manager._apply_events.assert_not_called()

    async def test_cached_cloud_dry_after_wet_does_not_close_alarm(self):
        api = SimpleNamespace(get_resource_values=AsyncMock(return_value={"3.1.85": 0, "8.0.2008": 3045}))
        coordinator, manager = LeakReconciliationTests().setup_leak(api)
        coordinator.leak_journal = leaks_module.LeakJournal(Mock())
        manager._apply_events("batch", [
            {"subjectId": "fixture-leak", "resourceId": "3.1.85", "value": 1}
        ])
        state = await coordinator._async_update_data()
        self.assertEqual(state["3.1.85"], 1)
        self.assertTrue(coordinator.leak_journal.unresolved("fixture-leak"))
        coordinator.data = {}
        restored = await coordinator._async_update_data()
        self.assertNotIn("3.1.85", restored)
        self.assertTrue(coordinator.leak_journal.unresolved("fixture-leak"))

    async def test_light_and_playback_share_one_device_transaction(self):
        controller, api = CommissionedActuatorTests().actuator(
            actuators_module.M1S_CN_MODEL, "alarm_play"
        )
        sent_light = asyncio.Event()
        release_light = asyncio.Event()
        status = actuators_module.LIGHT_STATUS
        controller.coordinator = light_coordinator(api, controller.did)

        async def read(_did, resources):
            return {"14.1.85": 0, "14.1.1000": 5, "14.1.113": 1, "14.1.111": 0, "14.2.111": 0, "14.3.111": 0}

        async def write(payload, **kwargs):
            if status in payload["data"]:
                kwargs["before_send"]()
                sent_light.set()
                await release_light.wait()
            return {"code": 0}

        api.get_resource_values.side_effect = read
        api.get_resource_observations = AsyncMock(side_effect=lambda requested: light_rows(
            {status: int(release_light.is_set())}, did=controller.did, age=0 if release_light.is_set() else 1,
        ))
        api.res_write.side_effect = write
        light = asyncio.create_task(controller.set_light({status: 1}))
        await sent_light.wait()
        alarm = asyncio.create_task(controller.play("alarm"))
        await asyncio.sleep(0)
        api.res_write.assert_awaited_once()
        release_light.set()
        await asyncio.gather(light, alarm)
        self.assertEqual([call.args[0]["data"] for call in api.res_write.await_args_list], [{status: 1}, {"14.1.111": 1}])
        self.assertEqual(controller.command_outcome, "accepted_unconfirmed")



def poll_observation(did, rid, value, timestamp=None):
    from datetime import UTC, datetime

    return observations_module.ResourceObservation(
        did, rid, value, timestamp, datetime.now(UTC), observations_module.ObservationSource.POLL
    )


def poll_target(did, model="lumi.gateway.acn004"):
    return SimpleNamespace(subject_id=did, model=model, resource_ids=["r"], begin_poll=Mock(return_value={}), apply_poll=Mock())


class GroupedResourceTests(unittest.IsolatedAsyncioTestCase):
    def test_batch_limits_slice_one_device_and_keep_every_pair(self):
        pairs = {"hub": ["r1", "r2", "r3"], "leak": ["r1"], "curtain": ["r2"]}
        actual = list(polling_module.resource_batches(pairs, 2, 2))
        self.assertEqual(actual, [{"hub": ["r1", "r2"]}, {"hub": ["r3"], "leak": ["r1"]}, {"curtain": ["r2"]}])

    async def test_batch_partial_success_isolated_fallback_is_bounded(self):
        missing = [poll_target(did) for did in ("a", "b", "c")]
        healthy = poll_target("d", "lumi.sensor_wleak.aq1")
        api = SimpleNamespace(rate_limited=False, get_resource_observations=AsyncMock())
        api.get_resource_observations.side_effect = [
            {}, {"d": {"r": poll_observation("d", "r", 1)}}, {}, {},
            {}, {"d": {"r": poll_observation("d", "r", 2)}}, {},
        ]
        poller = polling_module.GroupedPoller(api, [*missing, healthy], {})
        await poller.poll_due(1000)
        self.assertEqual(api.get_resource_observations.await_count, 4)
        self.assertEqual(healthy.apply_poll.call_args.args[1]["r"].value, 1)
        self.assertTrue(all(not item.apply_poll.call_args.args[1] for item in missing))
        await poller.poll_due(1300)
        self.assertEqual(api.get_resource_observations.await_count, 7)
        api.get_resource_observations.assert_awaited_with({"c": ["r"]})

    async def test_grouped_timed_response_does_not_replace_newer_push(self):
        coordinator, manager = LeakReconciliationTests().setup_leak()
        before = coordinator.begin_poll()
        rid = "3.1.85"
        manager._apply_events("batch", [
            {"subjectId": "fixture-leak", "resourceId": rid, "value": 1, "time": 200}
        ])
        observations = {
            rid: poll_observation("fixture-leak", rid, 0, 199),
            "8.0.2008": poll_observation("fixture-leak", "8.0.2008", 3045, 300),
        }
        coordinator.apply_poll(tuple(coordinator.resource_ids), observations, before)
        self.assertEqual(coordinator.data[rid], 1)
        self.assertEqual(coordinator.data["8.0.2008"], 3045)
        self.assertEqual(coordinator.latest_observation(rid).source_timestamp, 200)

    async def test_a100_grouped_poll_keeps_reported_state_apart_from_live_occurrences(self):
        did = "fixture-lock"
        rid = "13.17.85"
        device = {"did": did, "deviceName": "Fixture lock", "model": "aqara.lock.acn001"}
        coordinator = monitored_module.MonitoredCoordinator(
            None, None, "lock", None, did, [rid], [{
                "model": device["model"], "resource_id": rid, "state_key": "door_event", "value_bounds": (0, 5)
            }]
        )
        manager = _manager(_Coordinator())
        manager._a100_pro_locks = {did: device}
        manager._a100_pro_coordinators = {did: coordinator}
        manager._a100_pro_state = {}
        entity = event_module.AqaraA100ProDoorEvent(coordinator, device)
        await entity.async_added_to_hass()
        now = 1_710_000_000_000
        manager._live_events_after_ms = now - 500
        with patch.object(push_module.time, "time_ns", return_value=now * 1_000_000):
            for identity in ("fixture-1", "fixture-1", "fixture-2"):
                manager._apply_events("batch", [
                    {"subjectId": did, "resourceId": rid, "msgId": identity, "value": "3", "time": now}
                ])
                entity._handle_coordinator_update()
        coordinator.apply_poll((rid,), {rid: poll_observation(did, rid, 1, now - 100)}, coordinator.begin_poll())
        entity._handle_coordinator_update()
        self.assertEqual(coordinator.data["door_event"], 3)
        self.assertEqual(len(entity._triggered_events), 2)
        coordinator.apply_poll((rid,), {rid: poll_observation(did, rid, 1, now + 100)}, coordinator.begin_poll())
        entity._handle_coordinator_update()
        self.assertEqual(coordinator.data["door_event"], 1)
        self.assertEqual(len(entity._triggered_events), 2)

    async def test_group_omission_does_not_reset_last_observation_or_mark_cloud_ok(self):
        coordinator, manager = LeakReconciliationTests().setup_leak()
        coordinator.async_set_update_error = Mock()
        manager._apply_events("batch", [{"subjectId": "fixture-leak", "resourceId": "3.1.85", "value": 1}])
        coordinator.apply_poll(tuple(coordinator.resource_ids), {}, coordinator.begin_poll())
        self.assertEqual(coordinator.data["3.1.85"], 1)
        self.assertFalse(coordinator.last_cloud_read_ok)
        self.assertEqual(coordinator.last_poll_coverage, (0, 2))
        coordinator.async_set_update_error.assert_called_once()


class M1SNotificationTests(unittest.IsolatedAsyncioTestCase):
    def controller(self, *additional_grants):
        controller, api = CommissionedActuatorTests().actuator(
            actuators_module.M1S_CN_MODEL, audio_module.NOTIFICATION_CAPABILITY, *additional_grants
        )
        controller.coordinator.latest_observation = Mock(return_value=None)
        api.get_resource_observations = AsyncMock()
        return controller, api

    def observations(self, did, *, tone=22, volume=10, duration=0, alarm=0, music=0, age=2000):
        from time import time_ns

        ts = time_ns() // 1_000_000 - age
        values = {
            audio_module.MUSIC_DURATION: duration,
            audio_module.MUSIC_TONE: tone,
            audio_module.MUSIC_VOLUME: volume,
            audio_module.ALARM_STATUS: alarm,
            audio_module.MUSIC_STATUS: music,
        }
        return {did: {rid: poll_observation(did, rid, value, ts) for rid, value in values.items()}}

    def test_all_catalog_ringtones_and_both_locale_selectors(self):
        official = {0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15,
                    20, 21, 22, 23, 24, 25, 26, 27, 28, 29}
        self.assertEqual(set(audio_module.BUILTIN_RINGTONES), official)
        for rid in official:
            self.assertEqual(audio_module.notification_tone(str(rid), None, {}), rid)
        for rid in (False, 9, 16, 101, 130):
            with self.assertRaises(RuntimeError):
                audio_module.notification_tone(rid, None, {})
        for lang in ("en", "ru"):
            path = ROOT / "custom_components" / "ha_aqara_devices" / "translations" / f"{lang}.json"
            options = json.loads(path.read_text())["selector"]["m1s_builtin_ringtone"]["options"]
            self.assertEqual(set(map(int, options)), official)

    def test_custom_slots_require_explicit_installed_names_and_max_five(self):
        slots = audio_module.parse_custom_ringtones("101=Entry tape\n109=Уведомление")
        self.assertEqual(audio_module.notification_tone(None, "101", slots), 101)
        self.assertEqual(audio_module.notification_tone(None, "уведомление", slots), 109)
        with self.assertRaisesRegex(RuntimeError, "not configured"):
            audio_module.notification_tone(None, 130, slots)
        for invalid in ("100=Other", "131=Other", "101=Same\n120=same", "101=109",
                        "\n".join(f"{n}=sound {n}" for n in range(101, 107))):
            with self.assertRaises(ValueError):
                audio_module.parse_custom_ringtones(invalid)

    async def test_stale_active_status_allows_only_isolated_commissioning_with_fresh_idle_guard(self):
        controller, api = self.controller()
        api.get_resource_observations.return_value = self.observations(
            controller.did, alarm=1, music=1, age=24 * 24 * 60 * 60 * 1000,
        )
        with self.assertRaisesRegex(RuntimeError, "historical"):
            await controller.play_notification(ringtone=22, volume=10)
        api.res_write.assert_not_awaited()
        result = await controller.play_notification(ringtone=22, volume=10, isolated_check=True)
        self.assertEqual(result["outcome"], "accepted_unconfirmed")
        api.res_write.assert_awaited_once_with(
            {"subjectId": controller.did, "data": {audio_module.MUSIC_STATUS: 1}}, retry_on_auth=False
        )

        api.res_write.reset_mock()
        api.get_resource_observations.return_value = self.observations(controller.did, alarm=1)
        with self.assertRaisesRegex(RuntimeError, "recent active"):
            await controller.play_notification(ringtone=22, volume=10, isolated_check=True)
        api.res_write.assert_not_awaited()

    async def test_prepares_one_shot_parameters_separately_and_plays_custom_voice(self):
        controller, api = self.controller()
        controller._entry.options[audio_module.CONF_CUSTOM_RINGTONES] = {controller.did: {"101": "Entry tape"}}
        api.get_resource_observations.side_effect = [
            self.observations(controller.did, tone=10, duration=10, volume=40),
            self.observations(controller.did, tone=101, volume=12, age=0),
        ]
        result = await controller.play_notification(custom="Entry tape", volume=12)
        self.assertEqual(result, {"outcome": "accepted_unconfirmed", "ringtone_id": 101, "one_shot": True})
        self.assertEqual([call.args[0]["data"] for call in api.res_write.await_args_list], [
            {audio_module.MUSIC_DURATION: 0},
            {audio_module.MUSIC_TONE: 101},
            {audio_module.MUSIC_VOLUME: 12},
            {audio_module.MUSIC_STATUS: 1},
        ])
        self.assertTrue(all(call.kwargs == {"retry_on_auth": False} for call in api.res_write.await_args_list))

    async def test_cached_confirmation_and_missing_status_never_start_playback(self):
        controller, api = self.controller()
        previous = self.observations(controller.did, duration=1)
        cached = self.observations(controller.did)
        cached[controller.did][audio_module.MUSIC_DURATION] = poll_observation(
            controller.did, audio_module.MUSIC_DURATION, 0,
            previous[controller.did][audio_module.MUSIC_DURATION].source_timestamp,
        )
        api.get_resource_observations.side_effect = [previous, cached]
        with self.assertRaisesRegex(RuntimeError, "cached Music parameters"):
            await controller.play_notification(ringtone=22, volume=10)
        api.res_write.assert_awaited_once_with(
            {"subjectId": controller.did, "data": {audio_module.MUSIC_DURATION: 0}}, retry_on_auth=False
        )

        api.res_write.reset_mock()
        api.get_resource_observations.side_effect = None
        del cached[controller.did][audio_module.ALARM_STATUS]
        api.get_resource_observations.return_value = cached
        with self.assertRaisesRegex(RuntimeError, "requires reported Alarm"):
            await controller.play_notification(ringtone=22, volume=10, isolated_check=True)
        api.res_write.assert_not_awaited()

    async def test_seconds_sized_alarm_time_cannot_be_acknowledged_as_historical(self):
        controller, api = self.controller()
        reports = self.observations(controller.did)
        alarm = audio_module.ALARM_STATUS
        reports[controller.did][alarm] = poll_observation(controller.did, alarm, 1, 1700000000)
        api.get_resource_observations.return_value = reports
        with self.assertRaisesRegex(RuntimeError, "no usable value or sample time"):
            await controller.play_notification(ringtone=22, volume=10, isolated_check=True)
        api.res_write.assert_not_awaited()

    async def test_uncertain_start_is_not_resent(self):
        controller, api = self.controller()
        api.get_resource_observations.return_value = self.observations(controller.did)
        api.res_write.side_effect = TimeoutError
        with self.assertRaisesRegex(RuntimeError, "outcome is unknown"):
            await controller.play_notification(ringtone=22, volume=10)
        self.assertEqual(controller.command_outcome, "uncertain")
        api.res_write.assert_awaited_once()

    async def test_newer_recent_alarm_push_blocks_cloud_idle(self):
        controller, api = self.controller()
        api.get_resource_observations.return_value = self.observations(controller.did)
        controller.coordinator.latest_observation.side_effect = (
            lambda resource: self.observations(controller.did, alarm=1, age=0)[controller.did][resource]
            if resource == audio_module.ALARM_STATUS else None
        )
        with self.assertRaisesRegex(RuntimeError, "recent active"):
            await controller.play_notification(ringtone=22, volume=10, isolated_check=True)
        api.res_write.assert_not_awaited()


class SceneMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_708_keeps_only_listed_metadata(self):
        api = SimpleNamespace(
            query_scenes_by_subject=AsyncMock(return_value={"code": 0, "result": [
                {"sceneId": "fixture-scene", "sceneName": "Тест", "openId": "fixture-private"}
            ]}),
            query_scene_detail=AsyncMock(return_value={"code": 708, "msgDetails": "Permission denied"}),
        )
        response = await scenes_module.read_scene_metadata(api, "fixture-hub", "fixture-scene")
        self.assertEqual(response, {
            "scene": {"scene_id": "fixture-scene", "name": "Тест"},
            "detail_status": "deleted_or_not_authorized",
        })
        api.query_scene_detail.assert_awaited_once_with("fixture-scene")
        with self.assertRaisesRegex(RuntimeError, "not visible"):
            await scenes_module.read_scene_metadata(api, "fixture-hub", "some-other-scene")
        api.query_scene_detail.assert_awaited_once()
