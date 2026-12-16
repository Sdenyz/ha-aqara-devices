from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_g410_events import (
    actuators_module,
    child_devices_module,
    diagnostics_module,
    leaks_module,
    light_coordinator,
    monitored_module,
    notification_scenes_module as protocol,
    observations_module,
    scene_notifications_module as notifications,
    scene_registry_module as registry_module,
)

HUB = "lumi1.fixture-hub"
LEAK = "fixture-leak"
POSITION = "real2.fixture-room"
BUILTIN = protocol.NotificationSound("builtin", 10, 10)
CUSTOM = protocol.NotificationSound("custom", 101, 10)
STATUS = child_devices_module.LEAK_STATUS
FIXTURES = Path(__file__).parent / "fixtures"
CAPTURED_DETAIL = json.loads((FIXTURES / "aqara_m1s_scene_detail.json").read_text())
CAPTURED_CUSTOM = json.loads((FIXTURES / "aqara_m1s_custom_scene_detail.json").read_text())
CAPTURED_ROOM_LIST = json.loads((FIXTURES / "aqara_m1s_room_scene_list.json").read_text())


class SceneDetailTests(unittest.TestCase):
    def matches_capture(self, detail):
        return BUILTIN.matches_detail(
            detail, "lumi1.fixture", POSITION, "AL.fixture", creation_name="HA08 Test Doorbell",
        )

    def test_real_m1s_detail_accepts_metadata_and_omitted_position(self):
        self.assertNotIn("positionId", CAPTURED_DETAIL["result"])
        self.assertTrue(self.matches_capture(CAPTURED_DETAIL["result"]))

    def test_real_detail_rejects_changed_scene_metadata_with_security_meaning(self):
        replacements = {
            "sceneId": "AL.unrelated", "name": "Copied marker", "positionId": "another-space",
            "extension": {"type": "schedule"},
        }
        for key, value in replacements.items():
            with self.subTest(field=key):
                self.assertFalse(self.matches_capture({**CAPTURED_DETAIL["result"], key: value}))
        no_id = dict(CAPTURED_DETAIL["result"])
        no_id.pop("sceneId")
        self.assertFalse(self.matches_capture(no_id))
        self.assertFalse(self.matches_capture({**CAPTURED_DETAIL["result"], "positionId": None}))

    def test_real_detail_rejects_changed_action_or_unrecognized_metadata(self):
        replacements = {
            "model": "lumi.gateway.aeu01", "actionName": {"action": "unexpected"},
            "subjectId": "lumi1.other", "actionDefinitionId": "AD.customize_music",
            "delayTime": "1", "delayTimeUnit": ["1"], "unknown": "unverified",
        }
        for key, value in replacements.items():
            with self.subTest(field=key):
                detail = deepcopy(CAPTURED_DETAIL["result"])
                detail["action"][0][key] = value
                self.assertFalse(self.matches_capture(detail))
        detail = deepcopy(CAPTURED_DETAIL["result"])
        detail["action"].append(deepcopy(detail["action"][0]))
        self.assertFalse(self.matches_capture(detail))

    def test_real_detail_rejects_changed_tone_volume_and_parameter_format(self):
        for index, key, value in ((0, "value", "22"), (1, "value", "11"), (1, "paramUnit", "dB"),
                                  (0, "paramType", "1"), (1, "paramId", "PD.musicIndex")):
            with self.subTest(parameter=index, field=key):
                detail = deepcopy(CAPTURED_DETAIL["result"])
                detail["action"][0]["params"][index][key] = value
                self.assertFalse(self.matches_capture(detail))

    def test_builtin_volume_rejects_the_custom_detail_type(self):
        detail = deepcopy(CAPTURED_DETAIL["result"])
        detail["action"][0]["params"][1]["paramType"] = "0"
        self.assertFalse(self.matches_capture(detail))

    def matches_custom_capture(self, detail):
        return CUSTOM.matches_detail(
            detail, HUB, POSITION, "AL.fixture-custom", creation_name="HA08 M1S fixture-marker",
        )

    def test_captured_custom_detail_reads_type_zero_and_still_creates_with_type_one(self):
        self.assertTrue(self.matches_custom_capture(CAPTURED_CUSTOM["result"]))
        self.assertEqual(CUSTOM.action(HUB)["params"][1]["paramType"], "1")

    def test_custom_detail_rejects_other_volume_types_and_invalid_parameters(self):
        for index, key, value in (
            (1, "paramType", "1"), (1, "paramType", "2"), (1, "paramType", False),
            (1, "paramUnit", ""), (1, "value", "11"), (0, "paramType", "1"),
            (0, "paramId", "PD.musicIndex"), (0, "value", "102"),
        ):
            with self.subTest(parameter=index, field=key, value=value):
                detail = deepcopy(CAPTURED_CUSTOM["result"])
                detail["action"][0]["params"][index][key] = value
                self.assertFalse(self.matches_custom_capture(detail))
        for key, value in (("delayTime", "1"), ("subjectId", "lumi1.other"), ("model", "lumi.gateway.aeu01")):
            with self.subTest(action_field=key):
                detail = deepcopy(CAPTURED_CUSTOM["result"])
                detail["action"][0][key] = value
                self.assertFalse(self.matches_custom_capture(detail))


class SceneAPI:
    """A synthetic vendor account with independently editable scene details."""

    def __init__(self):
        self.rows = {}
        self.positions = {}
        self.run_ids = []
        self.create_bodies = []
        self.authentication_health = "accepted"
        self.query_positions = AsyncMock(return_value={"code": 0, "result": {"data": [{"positionId": POSITION}]}})
        self.query_position_detail = AsyncMock(return_value={"code": 0, "result": [{"positionId": POSITION}]})
        self.query_action_catalog = AsyncMock(return_value={"code": 0, "result": [{
            "model": "lumi.gateway.acn004",
            "actions": [{"actionDefinitionId": BUILTIN.action_id}, {"actionDefinitionId": CUSTOM.action_id}],
        }]})
        self.query_scenes_by_position = AsyncMock(side_effect=self.list_position_scenes)
        self.query_scenes_by_subject = AsyncMock(side_effect=self.list_subject_scenes)
        self.query_scene_detail = AsyncMock(side_effect=self.detail)
        self.create_notification_scene = AsyncMock(side_effect=self.create)
        self.run_notification_scene = AsyncMock(side_effect=self.run)
        self.delete_notification_scene = AsyncMock(side_effect=self.delete)
        self.res_write = AsyncMock(side_effect=AssertionError("Native notification attempted a resource write"))

    def list_position_scenes(self, position, page, size):
        # Synthetic membership evidence. The captured scene detail omits it.
        rows = [
            {"sceneId": scene_id, "name": result["name"], "positionId": position}
            for scene_id, result in self.rows.items() if self.positions.get(scene_id) == position
        ]
        return {"code": 0, "result": {"data": rows[(page - 1) * size:page * size], "totalCount": len(rows)}}

    def list_subject_scenes(self, hub_id):
        rows = [
            {"sceneId": scene_id, "name": result["name"]}
            for scene_id, result in self.rows.items()
            if any(action["subjectId"] == hub_id for action in result["action"])
        ]
        return {"code": 0, "result": rows}

    def detail(self, scene_id):
        if scene_id in self.rows:
            return {**CAPTURED_DETAIL, "result": deepcopy(self.rows[scene_id])}
        return {"code": 708, "message": "Unauthorized for this scene"}

    def create(self, position, name, action, *, before_send):
        before_send()
        self.create_bodies.append((position, name, action))
        scene_id = f"fixture-scene-{len(self.rows) + 1}"
        custom = action["actionDefinitionId"] == "AD.customize_music"
        captured = (CAPTURED_CUSTOM if custom else CAPTURED_DETAIL)["result"]
        reported = {**captured["action"][0], **deepcopy(action)}
        if custom:
            reported["params"][1]["paramType"] = "0"
        self.rows[scene_id] = {**captured, "sceneId": scene_id, "name": name, "action": [reported]}
        self.positions[scene_id] = position
        return {"code": 0, "result": {"sceneId": scene_id}}

    def run(self, scene_id, *, before_send):
        before_send()
        self.run_ids.append(scene_id)
        return {"code": 0} if scene_id in self.rows else {"code": 708}

    def delete(self, scene_id, *, before_send):
        before_send()
        self.rows.pop(scene_id)
        self.positions.pop(scene_id, None)
        return {"code": 0}


class SceneNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "notifications.json"
        self.entry = SimpleNamespace(data={"open_id": "fixture-account", "app_id": "fixture-app", "area": "CN"}, options={
            "commissioned_actuators": {HUB: {"model": "lumi.gateway.acn004", "capabilities": ["scene_notification"]}},
            "custom_ringtones": {HUB: {"101": "Fixture announcement"}},
            "scene_validation_seconds": 60,
        })
        self.api = SceneAPI()
        self.time = 100.0
        clock = patch.object(notifications, "monotonic", side_effect=lambda: self.time)
        clock.start()
        self.addCleanup(clock.stop)
        self.journal = leaks_module.LeakJournal(Mock())
        device = {"did": LEAK, "parentDid": HUB, "model": child_devices_module.LEAK_MODEL}
        self.devices = [device]
        specs = child_devices_module.build_child_entity_specs(self.devices, {})
        self.coordinator = monitored_module.MonitoredCoordinator(
            None, None, "leak", self.api, LEAK, [STATUS], specs, leak_journal=self.journal,
        )
        self.hub = actuators_module.AqaraActuator(
            self.api, {"did": HUB, "model": "lumi.gateway.acn004", "positionId": POSITION},
            self.entry, light_coordinator(self.api, HUB),
        )
        self.bridge = SimpleNamespace(
            safety_connection_started=datetime.now(UTC) - timedelta(seconds=1),
            safety_connection_initializing=False,
            has_active_subscription=Mock(return_value=True),
        )
        self.report_dry()
        self.engine = await self.load_engine()

    async def load_engine(self):
        scope = registry_module.registry_scope(self.entry.data)
        registry = registry_module.SceneRegistry(self.path, scope, asyncio.to_thread)
        await registry.async_load()
        self.registry = registry
        return notifications.SceneNotifications(
            self.api, self.entry, registry, {HUB: self.hub}, self.bridge, self.devices,
            {LEAK: self.coordinator}, self.journal,
        )

    def report_dry(self):
        # A sleeping sensor's source time can be old while the current cloud read
        # explicitly returns the last-known dry state for this connection.
        now = datetime.now(UTC)
        timestamp = int((now - timedelta(days=85)).timestamp() * 1000)
        row = observations_module.ResourceObservation(
            LEAK, STATUS, 0, timestamp, now, observations_module.ObservationSource.POLL,
        )
        self.coordinator.apply_poll((STATUS,), {STATUS: row}, self.coordinator.begin_poll())

    def live(self, wet, *, offset=0):
        timestamp = int(datetime.now(UTC).timestamp() * 1000) + offset
        return self.coordinator.record_push(STATUS, int(wet), timestamp, f"fixture-message-{timestamp}-{wet}")

    async def prepare(self, sound=BUILTIN):
        return (await self.engine.manage(HUB, "prepare", sound=sound))["scene"]

    async def assert_error(self, key, coroutine):
        with self.assertRaises(notifications.SceneNotificationError) as raised:
            await coroutine
        self.assertEqual(raised.exception.translation_key, key)

    def mock_captured_room_scene(self):
        row = CAPTURED_ROOM_LIST["result"]["data"][0]
        detail = deepcopy(CAPTURED_DETAIL["result"])
        detail.update(sceneId=row["sceneId"], name=row["name"])
        detail["action"][0]["subjectId"] = HUB
        self.api.rows[row["sceneId"]] = detail
        self.api.query_scenes_by_position.side_effect = None
        self.api.query_scenes_by_position.return_value = deepcopy(CAPTURED_ROOM_LIST)
        return row["sceneId"]

    async def test_adopt_captured_room_scene_and_distinguish_duplicate_from_collision(self):
        scene_id = self.mock_captured_room_scene()
        adopted = await self.engine.manage(HUB, "adopt", sound=BUILTIN, scene_id=scene_id)
        self.assertEqual(adopted["scene"]["ownership"], "adopted")
        self.api.query_scenes_by_position.assert_awaited_once_with(POSITION, 1, 50)
        stored = self.path.read_bytes()
        await self.assert_error("notification_scene_already_registered", self.engine.manage(
            HUB, "adopt", sound=BUILTIN, scene_id=scene_id,
        ))
        await self.assert_error("notification_manage_input", self.engine.manage(
            HUB, "adopt", sound=BUILTIN, scene_id="AL.other-scene",
        ))
        self.assertEqual(self.path.read_bytes(), stored)
        self.api.query_scene_detail.assert_awaited_once_with(scene_id)
        self.api.create_notification_scene.assert_not_awaited()

    async def test_dev6_registry_repairs_custom_in_place_and_preserves_all_other_records(self):
        old_registry = (FIXTURES / "m1s_scene_registry_dev6.json").read_bytes()
        self.path.write_bytes(old_registry)
        original = json.loads(old_registry)
        self.engine = await self.load_engine()
        self.assertTrue(self.registry.available)
        self.assertEqual(self.path.read_bytes(), old_registry)
        self.assertEqual(self.engine.diagnostics()["unresolved_mutations"], 2)

        builtin_id = self.mock_captured_room_scene()
        custom_detail = deepcopy(CAPTURED_CUSTOM["result"])
        custom_id = custom_detail["sceneId"]
        self.api.rows[custom_id] = custom_detail
        await self.assert_error("notification_scene_invalid", self.engine.play(HUB, CUSTOM))
        repaired = await self.prepare(CUSTOM)
        self.assertEqual((repaired["scene_id"], repaired["ownership"], repaired["state"]), (custom_id, "owned", "valid"))
        saved = json.loads(self.path.read_bytes())
        expected = original["records"][1]
        expected.update(state="valid", last_validated=repaired["last_validated"])
        self.assertEqual(saved, original)

        await self.engine.async_stop()
        self.engine = await self.load_engine()
        self.assertEqual(len(self.registry.records()), 4)
        self.assertEqual(self.registry.get((HUB, POSITION, CUSTOM)).fingerprint, expected["fingerprint"])
        self.assertEqual(self.engine.diagnostics()["unresolved_mutations"], 2)
        await self.engine.play(HUB, CUSTOM)
        self.time += notifications.RUN_INTERVAL_SECONDS
        await self.engine.play(HUB, BUILTIN)
        self.assertEqual(self.api.run_ids, [custom_id, builtin_id])
        self.api.create_notification_scene.assert_not_awaited()
        self.api.delete_notification_scene.assert_not_awaited()
        self.api.res_write.assert_not_awaited()

    async def test_unprepared_volume_requires_an_exact_scene(self):
        await self.prepare()
        self.api.create_notification_scene.reset_mock()
        await self.assert_error("notification_scene_missing", self.engine.play(
            HUB, protocol.NotificationSound("builtin", 10, 11),
        ))
        self.api.create_notification_scene.assert_not_awaited()
        self.api.run_notification_scene.assert_not_awaited()

    async def test_prepares_both_wire_profiles_and_durable_intent_before_create(self):
        def create(*args, **kwargs):
            stored = json.loads(self.path.read_text())
            self.assertTrue(any(row["state"] == "pending_create" for row in stored["records"]))
            return self.api.create(*args, **kwargs)

        self.api.create_notification_scene.side_effect = create
        for sound, definition, param in (
            (BUILTIN, "AD.lumi.gateway.music", "PD.musicIndex"),
            (CUSTOM, "AD.customize_music", "PD.CustomizeMusic"),
        ):
            prepared = await self.prepare(sound)
            self.assertEqual(prepared["ownership"], "owned")
            position, name, action = self.api.create_bodies[-1]
            self.assertEqual(position, POSITION)
            self.assertEqual(name, prepared["creation_name"])
            self.assertEqual(action, {"subjectId": HUB, "actionDefinitionId": definition, "params": [
                {"paramId": param, "paramType": "0", "paramUnit": "", "value": str(sound.audio_id)},
                {"paramId": "PD.vol", "paramType": "1", "paramUnit": "%", "value": "10"},
            ]})
            result = await self.engine.play(HUB, sound)
            self.assertEqual(result, {"outcome": "accepted_unconfirmed", "ringtone_id": sound.audio_id, "one_shot": True})
            self.time += notifications.RUN_INTERVAL_SECONDS
        self.api.query_scenes_by_position.assert_not_awaited()
        self.api.res_write.assert_not_awaited()
        self.assertEqual(self.engine.diagnostics()["registry_size"], 2)

    async def test_warm_owned_scene_runs_once_and_restart_revalidates(self):
        prepared = await self.prepare()
        self.api.query_scene_detail.reset_mock()
        await self.engine.play(HUB, BUILTIN)
        self.api.query_scene_detail.assert_not_awaited()
        self.api.run_notification_scene.assert_awaited_once()
        self.engine = await self.load_engine()
        self.assertEqual(self.registry.records()[0].scene_id, prepared["scene_id"])
        await self.engine.play(HUB, BUILTIN)
        self.api.query_scene_detail.assert_awaited_once_with(prepared["scene_id"])
        self.api.create_notification_scene.assert_awaited_once()
        self.api.query_scenes_by_position.assert_not_awaited()

    async def test_explicit_prepare_revalidates_an_existing_invalid_owned_record(self):
        created = await self.prepare()
        record = self.registry.records()[0]
        await self.registry.async_update(record, replace(record, state="invalid"), limit=8)
        self.engine = await self.load_engine()
        repaired = await self.prepare()
        self.assertEqual((repaired["scene_id"], repaired["state"]), (created["scene_id"], "valid"))
        self.api.create_notification_scene.assert_awaited_once()
        self.api.query_scenes_by_position.assert_not_awaited()

    async def test_explicit_create_receipt_position_mismatch_cannot_establish_ownership(self):
        def create(*args, **kwargs):
            response = self.api.create(*args, **kwargs)
            response["result"]["positionId"] = "unexpected-room"
            return response

        self.api.create_notification_scene.side_effect = create
        await self.assert_error("notification_create_uncertain", self.prepare())
        self.assertEqual(self.registry.records()[0].ownership, "pending")
        self.api.run_notification_scene.assert_not_awaited()

    async def test_dev4_grant_does_not_migrate_and_startup_is_read_only(self):
        self.entry.options["commissioned_actuators"][HUB]["capabilities"] = ["music_notification"]
        self.assertEqual(await self.engine.manage(HUB, "list"), {"scenes": []})
        await self.assert_error("notification_disabled", self.engine.play(HUB, BUILTIN))
        await self.assert_error("notification_disabled", self.prepare())
        self.assertFalse(self.path.exists())
        self.api.create_notification_scene.assert_not_awaited()
        self.api.run_notification_scene.assert_not_awaited()

    async def test_scope_and_sound_validation(self):
        with self.assertRaises(ValueError):
            protocol.NotificationSound("builtin", 9, 10)
        with self.assertRaises(ValueError):
            protocol.NotificationSound("custom", 101, True)
        with self.assertRaises(notifications.SceneNotificationError):
            self.engine.parse_sound(HUB, {"custom_ringtone": 102, "volume": 10})
        self.assertEqual(self.engine.parse_sound(HUB, {"custom_ringtone": "fixture announcement", "volume": 10}), CUSTOM)
        await self.assert_error("invalid_notification_hub", self.engine.play("fixture-curtain", BUILTIN))
        await self.prepare()
        self.entry.data["open_id"] = "different-fixture-account"
        await self.assert_error("scene_registry_unavailable", self.engine.play(HUB, BUILTIN))
        self.api.run_notification_scene.assert_not_awaited()

    async def test_concurrent_create_has_no_queue_or_duplicate(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def create(*args, **kwargs):
            entered.set()
            await release.wait()
            return self.api.create(*args, **kwargs)

        self.api.create_notification_scene.side_effect = create
        first = asyncio.create_task(self.prepare())
        await asyncio.wait_for(entered.wait(), 2)
        await self.assert_error("notification_busy", self.prepare())
        release.set()
        await first
        await self.prepare()
        self.api.create_notification_scene.assert_awaited_once()

    async def test_timeout_after_creation_reconciles_without_claiming_ownership(self):
        def create_then_timeout(*args, **kwargs):
            self.api.create(*args, **kwargs)
            raise TimeoutError

        self.api.create_notification_scene.side_effect = create_then_timeout
        await self.assert_error("notification_create_uncertain", self.prepare())
        self.engine = await self.load_engine()
        await self.assert_error("notification_create_uncertain", self.engine.play(HUB, BUILTIN))
        repaired = await self.prepare()
        self.api.query_scenes_by_position.assert_awaited_once_with(POSITION, 1, 50)
        self.api.query_scenes_by_subject.assert_awaited_once_with(HUB)
        self.assertEqual(repaired["ownership"], "recovered")
        await self.assert_error("notification_delete_denied", self.engine.manage(
            HUB, "delete", scene_id=repaired["scene_id"], confirmation=repaired["scene_id"],
        ))
        self.api.create_notification_scene.assert_awaited_once()
        self.api.delete_notification_scene.assert_not_awaited()

    async def test_subject_list_and_matching_marker_cannot_recover_a_positionless_scene(self):
        def create_then_timeout(*args, **kwargs):
            self.api.create(*args, **kwargs)
            self.api.positions.clear()
            raise TimeoutError

        self.api.create_notification_scene.side_effect = create_then_timeout
        await self.assert_error("notification_create_uncertain", self.prepare())
        await self.assert_error("notification_scene_unvalidated", self.prepare())
        scene_id = next(iter(self.api.rows))
        await self.assert_error("notification_scene_unvalidated", self.engine.manage(
            HUB, "adopt", sound=BUILTIN, scene_id=scene_id,
        ))
        self.assertEqual(self.registry.records()[0].state, "pending_create")
        self.api.create_notification_scene.assert_awaited_once()
        self.api.run_notification_scene.assert_not_awaited()

    async def test_empty_lists_do_not_discard_ambiguous_creation(self):
        self.api.create_notification_scene.side_effect = TimeoutError
        await self.assert_error("notification_create_uncertain", self.prepare())
        await self.assert_error("notification_create_uncertain", self.prepare(CUSTOM))
        await self.assert_error("notification_create_uncertain", self.prepare())
        self.api.create_notification_scene.assert_awaited_once()
        self.assertEqual(self.engine.diagnostics()["unresolved_mutations"], 1)

    async def test_cancelled_create_preserves_reservation(self):
        entered = asyncio.Event()

        async def create(*args, **kwargs):
            kwargs["before_send"]()
            entered.set()
            await asyncio.Future()

        self.api.create_notification_scene.side_effect = create
        attempt = asyncio.create_task(self.prepare())
        await asyncio.wait_for(entered.wait(), 2)
        attempt.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await attempt
        self.engine = await self.load_engine()
        self.assertEqual(self.registry.records()[0].state, "pending_create")

    async def test_failed_registry_write_prevents_scene_creation(self):
        with patch.object(registry_module, "_write_registry", side_effect=OSError):
            await self.assert_error("scene_registry_unavailable", self.prepare())
        self.assertEqual(self.registry.records(), ())
        self.api.create_notification_scene.assert_not_awaited()

    async def test_cache_limit_bounds_volume_combinations_without_eviction(self):
        self.entry.options["scene_cache_limit"] = 1
        await self.prepare()
        await self.assert_error("notification_scene_limit", self.prepare(protocol.NotificationSound("builtin", 10, 20)))
        self.api.create_notification_scene.assert_awaited_once()
        self.api.delete_notification_scene.assert_not_awaited()
        self.assertEqual(len(self.registry.records()), 1)

    async def test_concurrent_registry_reservations_respect_entry_limit(self):
        def reservation(did):
            return registry_module.SceneRecord(
                did, POSITION, BUILTIN, BUILTIN.fingerprint(did), None, "Fixture marker", "pending", "pending_create",
            )

        results = await asyncio.gather(*(
            self.registry.async_update(None, reservation(did), limit=1) for did in (HUB, "fixture-other-hub")
        ), return_exceptions=True)
        self.assertEqual(sum(result is None for result in results), 1)
        self.assertEqual(sum(isinstance(result, registry_module.SceneLimitError) for result in results), 1)
        self.assertEqual(len(self.registry.records()), 1)

    async def test_modified_action_rejected_after_cache_expires(self):
        scene_id = (await self.prepare())["scene_id"]
        self.time += 61
        self.api.rows[scene_id]["action"][0]["params"][1]["value"] = "100"
        await self.assert_error("notification_scene_invalid", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.registry.records()[0].state, "invalid")
        self.api.run_notification_scene.assert_not_awaited()

    async def test_default_policy_revalidates_even_immediately_after_creation(self):
        self.entry.options.pop("scene_validation_seconds")
        scene_id = (await self.prepare())["scene_id"]
        self.api.rows[scene_id]["action"].append(BUILTIN.action("unrelated-hub"))
        await self.assert_error("notification_scene_invalid", self.engine.play(HUB, BUILTIN))
        self.api.run_notification_scene.assert_not_awaited()

    async def test_adoption_checks_hub_position_extra_effects_delay_and_parameters(self):
        scene_id = "fixture-adopted"
        base = {"sceneId": scene_id, "name": "Fixture scene", "positionId": POSITION, "action": [BUILTIN.action(HUB)]}
        bad_details = [
            {**base, "positionId": "another-space"},
            {**base, "action": [BUILTIN.action("other-hub")]},
            {**base, "action": [BUILTIN.action(HUB), BUILTIN.action(HUB)]},
            {**base, "action": [{**BUILTIN.action(HUB), "delayTime": "10"}]},
            {**base, "action": [{**BUILTIN.action(HUB), "params": [BUILTIN.action(HUB)["params"][0]] * 2}]},
            {**base, "actions": [BUILTIN.action("other-hub")]},
        ]
        for detail in bad_details:
            self.api.rows[scene_id] = detail
            await self.assert_error("notification_scene_invalid", self.engine.manage(HUB, "adopt", sound=BUILTIN, scene_id=scene_id))
        self.api.rows[scene_id] = base
        adopted = await self.engine.manage(HUB, "adopt", sound=BUILTIN, scene_id=scene_id)
        self.assertEqual(adopted["scene"]["ownership"], "adopted")
        self.api.query_scene_detail.reset_mock()
        await self.engine.play(HUB, BUILTIN)
        self.api.query_scene_detail.assert_awaited_once_with(scene_id)
        self.api.create_notification_scene.assert_not_awaited()
        await self.assert_error("notification_delete_denied", self.engine.manage(
            HUB, "delete", scene_id=scene_id, confirmation=scene_id,
        ))
        response = await self.engine.manage(HUB, "detach", scene_id=scene_id, confirmation=scene_id)
        self.assertEqual(response, {"outcome": "detached"})
        self.assertIn(scene_id, self.api.rows)

    def add_positionless_scene(self):
        detail = deepcopy(CAPTURED_DETAIL["result"])
        detail["action"][0]["subjectId"] = HUB
        scene_id = detail["sceneId"]
        self.api.rows[scene_id] = detail
        return scene_id

    async def test_adopted_positionless_scene_checks_scoped_membership_again_before_run(self):
        scene_id = self.add_positionless_scene()
        self.api.positions[scene_id] = POSITION
        adopted = await self.engine.manage(HUB, "adopt", sound=BUILTIN, scene_id=scene_id)
        self.assertEqual(adopted["scene"]["ownership"], "adopted")
        await self.engine.play(HUB, BUILTIN)
        self.time += notifications.RUN_INTERVAL_SECONDS
        self.api.positions[scene_id] = "another-space"
        await self.assert_error("notification_scene_unvalidated", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.api.query_scenes_by_position.await_count, 3)
        self.api.run_notification_scene.assert_awaited_once()

    async def test_adoption_rejects_missing_and_conflicting_position_evidence(self):
        scene_id = self.add_positionless_scene()
        for rows, expected in (
            ([], "notification_scene_unvalidated"),
            ([{"sceneId": scene_id}], "notification_scene_unvalidated"),
            ([{"sceneId": "AL.other", "positionId": POSITION}], "notification_scene_unvalidated"),
            ([{"sceneId": scene_id, "positionId": "another-space"}], "notification_scene_invalid"),
            ([{"sceneId": scene_id, "positionId": POSITION}, {"sceneId": scene_id, "positionId": "another-space"}],
             "notification_scene_invalid"),
        ):
            with self.subTest(rows=rows):
                self.api.query_scenes_by_position.side_effect = None
                self.api.query_scenes_by_position.return_value = {"code": 0, "result": {"data": rows}}
                await self.assert_error(expected, self.engine.manage(HUB, "adopt", sound=BUILTIN, scene_id=scene_id))
                self.assertFalse(self.registry.records())
        self.api.run_notification_scene.assert_not_awaited()

    async def test_adoption_reads_position_membership_from_a_later_page(self):
        scene_id = self.add_positionless_scene()
        self.api.query_scenes_by_position.side_effect = [
            {"code": 0, "result": {"data": [{"sceneId": "AL.other", "positionId": POSITION}], "totalCount": "2"}},
            {"code": 0, "result": {"data": [{"sceneId": scene_id, "positionId": POSITION}], "totalCount": "2"}},
        ]
        result = await self.engine.manage(HUB, "adopt", sound=BUILTIN, scene_id=scene_id)
        self.assertEqual(result["scene"]["scene_id"], scene_id)
        self.assertEqual([call.args for call in self.api.query_scenes_by_position.await_args_list], [
            (POSITION, 1, 50), (POSITION, 2, 50),
        ])

    async def test_deleted_warm_scene_reports_visibility_and_is_not_recreated(self):
        scene_id = (await self.prepare())["scene_id"]
        del self.api.rows[scene_id]
        await self.assert_error("notification_scene_unavailable", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.registry.records()[0].state, "unavailable")
        self.api.run_notification_scene.assert_awaited_once()
        self.api.create_notification_scene.assert_awaited_once()

    async def test_only_verified_owned_and_confirmed_scene_can_be_deleted(self):
        scene_id = (await self.prepare())["scene_id"]
        await self.assert_error("notification_delete_denied", self.engine.manage(HUB, "delete", scene_id=scene_id))
        original = deepcopy(self.api.rows[scene_id])
        self.api.rows[scene_id]["name"] = "Renamed fixture"
        await self.assert_error("notification_scene_invalid", self.engine.manage(
            HUB, "delete", scene_id=scene_id, confirmation=scene_id,
        ))
        self.api.delete_notification_scene.assert_not_awaited()
        self.api.rows[scene_id] = original
        result = await self.engine.manage(HUB, "delete", scene_id=scene_id, confirmation=scene_id)
        self.assertEqual(result, {"outcome": "deletion_accepted"})
        self.assertEqual(self.registry.records(), ())
        self.api.delete_notification_scene.assert_awaited_once()

    async def test_owned_creation_receipt_cannot_authorize_deletion_without_current_position(self):
        scene_id = (await self.prepare())["scene_id"]
        self.api.query_scenes_by_position.side_effect = None
        self.api.query_scenes_by_position.return_value = {"code": 0, "result": [{"sceneId": scene_id}]}
        await self.assert_error("notification_scene_unvalidated", self.engine.manage(
            HUB, "delete", scene_id=scene_id, confirmation=scene_id,
        ))
        self.api.delete_notification_scene.assert_not_awaited()
        await self.engine.play(HUB, BUILTIN)
        self.api.run_notification_scene.assert_awaited_once()
        self.api.query_scenes_by_position.assert_awaited_once_with(POSITION, 1, 50)

    async def test_position_lookup_does_not_extend_detail_validation_window_for_delete(self):
        scene_id = (await self.prepare())["scene_id"]

        def slow_position_lookup(*args):
            self.time += notifications.VALIDATED_DISPATCH_SECONDS + 1
            return self.api.list_position_scenes(*args)

        self.api.query_scenes_by_position.side_effect = slow_position_lookup
        await self.assert_error("notification_scene_validation_expired", self.engine.manage(
            HUB, "delete", scene_id=scene_id, confirmation=scene_id,
        ))
        self.api.delete_notification_scene.assert_not_awaited()
        self.assertEqual(self.registry.records()[0].state, "valid")

    async def test_contradictory_position_found_at_delete_blocks_later_play(self):
        scene_id = (await self.prepare())["scene_id"]
        self.api.query_scenes_by_position.side_effect = None
        self.api.query_scenes_by_position.return_value = {"code": 0, "result": [
            {"sceneId": scene_id, "positionId": "another-space"},
        ]}
        await self.assert_error("notification_scene_invalid", self.engine.manage(
            HUB, "delete", scene_id=scene_id, confirmation=scene_id,
        ))
        await self.assert_error("notification_scene_invalid", self.engine.play(HUB, BUILTIN))
        self.api.delete_notification_scene.assert_not_awaited()
        self.api.run_notification_scene.assert_not_awaited()

    async def test_ambiguous_delete_quarantines_playback(self):
        scene_id = (await self.prepare())["scene_id"]
        self.api.delete_notification_scene.side_effect = TimeoutError
        await self.assert_error("notification_delete_uncertain", self.engine.manage(
            HUB, "delete", scene_id=scene_id, confirmation=scene_id,
        ))
        self.engine = await self.load_engine()
        await self.assert_error("notification_delete_uncertain", self.engine.play(HUB, BUILTIN))
        self.api.delete_notification_scene.assert_awaited_once()
        self.api.run_notification_scene.assert_not_awaited()

    async def test_execution_timeout_not_retried_and_rate_limits_discard_calls(self):
        await self.prepare()
        self.api.run_notification_scene.side_effect = TimeoutError
        await self.assert_error("notification_run_uncertain", self.engine.play(HUB, BUILTIN))
        await self.assert_error("notification_throttled", self.engine.play(HUB, BUILTIN))
        self.api.run_notification_scene.assert_awaited_once()
        self.time += notifications.RUN_INTERVAL_SECONDS
        self.api.run_notification_scene.side_effect = notifications.AqaraRateLimitError
        await self.assert_error("notification_rate_limited", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.api.run_notification_scene.await_count, 2)

    async def test_wet_unresolved_unknown_and_disconnected_sensor_block(self):
        await self.prepare()
        self.live(True, offset=-1)
        await self.assert_error("notification_wet", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"active_leak": 1})
        self.coordinator._observations.clear()
        self.coordinator._watermarks.clear()
        await self.assert_error("notification_unresolved_leak", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"unresolved_leak": 1})
        self.live(False, offset=1)
        self.coordinator.last_update_success = False
        await self.assert_error("notification_safety_unknown", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"missing_reliable_leak_observation": 1})
        self.coordinator.last_update_success = True
        self.bridge.safety_connection_started = None
        await self.assert_error("notification_safety_bridge_disconnected", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"bridge_disconnected": 1})
        self.assertEqual(self.engine.diagnostics()["safety_blocked_notifications"], 4)
        self.api.run_notification_scene.assert_not_awaited()

    async def test_startup_alarm_and_ready_diagnostics_are_redacted_and_fail_closed(self):
        await self.prepare()
        self.bridge.safety_connection_started = None
        self.bridge.safety_connection_initializing = True
        await self.assert_error("notification_safety_initializing", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"initializing": 1})

        self.bridge.safety_connection_initializing = False
        self.bridge.safety_connection_started = datetime.now(UTC)
        await self.assert_error("notification_safety_unknown", self.engine.play(HUB, BUILTIN))
        self.report_dry()
        alarm_time = int(datetime.now(UTC).timestamp() * 1000)
        self.assertTrue(self.hub.coordinator.record_push(notifications.ALARM_STATUS, 1, alarm_time, "fixture-alarm"))
        await self.assert_error("notification_alarm_reported", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"recent_native_alarm": 1})
        self.api.run_notification_scene.assert_not_awaited()

        self.hub.coordinator.record_push(notifications.ALARM_STATUS, 0, alarm_time + 1, "fixture-alarm-dismissed")
        self.entry.entry_id = "fixture-entry"
        hass = SimpleNamespace(data={notifications.DOMAIN: {self.entry.entry_id: {"scene_notifications": self.engine}}})
        diagnostics = await diagnostics_module.async_get_config_entry_diagnostics(hass, self.entry)
        self.assertEqual(diagnostics["scene_notifications"]["safety_states"], {"ready": 1})
        self.assertNotIn("fixture", json.dumps(diagnostics))
        await self.engine.play(HUB, BUILTIN)
        self.api.run_notification_scene.assert_awaited_once()

    async def test_partial_poll_and_reconnect_require_a_reliable_moisture_read(self):
        await self.prepare()
        self.bridge.safety_connection_started = datetime.now(UTC)
        await self.assert_error("notification_safety_unknown", self.engine.play(HUB, BUILTIN))
        self.report_dry()
        # Only battery is returned by the next reconciliation.
        battery = observations_module.ResourceObservation(
            LEAK, "8.0.2008", 3000, int(datetime.now(UTC).timestamp() * 1000),
            datetime.now(UTC), observations_module.ObservationSource.POLL,
        )
        self.coordinator.apply_poll((STATUS, "8.0.2008"), {"8.0.2008": battery}, self.coordinator.begin_poll())
        await self.assert_error("notification_safety_unknown", self.engine.play(HUB, BUILTIN))
        self.report_dry()
        await self.engine.play(HUB, BUILTIN)
        self.api.run_notification_scene.assert_awaited_once()

    async def test_delivery_interruption_rechecks_scene_and_direct_before_send(self):
        await self.prepare()
        guard = self.engine.direct_guard(HUB)

        def run(*args, **kwargs):
            self.bridge.delivery_blocked = True
            return self.api.run(*args, **kwargs)

        self.api.run_notification_scene.side_effect = run
        await self.assert_error("notification_delivery", self.engine.play(HUB, BUILTIN))
        self.assertFalse(self.api.run_ids)
        self.assertEqual(self.engine.diagnostics()["safety_states"], {"delivery_recovery": 1})
        with self.assertRaises(notifications.SceneNotificationError):
            guard()

    async def test_wet_then_dry_during_provider_wait_discards_notification(self):
        await self.prepare()

        def run(*args, **kwargs):
            self.live(True, offset=-1)
            self.live(False, offset=1)
            return self.api.run(*args, **kwargs)

        self.api.run_notification_scene.side_effect = run
        await self.assert_error("notification_safety_changed", self.engine.play(HUB, BUILTIN))
        self.assertEqual(self.api.run_ids, [])

    async def test_cached_validation_expiring_before_dispatch_discards_notification(self):
        await self.prepare()

        def run(*args, **kwargs):
            self.time += 61
            return self.api.run(*args, **kwargs)

        self.api.run_notification_scene.side_effect = run
        await self.assert_error("notification_scene_validation_expired", self.engine.play(HUB, BUILTIN))
        self.assertFalse(self.api.run_ids)

    async def test_wet_during_creation_preflight_blocks_and_releases_unsent_reservation(self):
        def create(*args, **kwargs):
            self.live(True)
            return self.api.create(*args, **kwargs)

        self.api.create_notification_scene.side_effect = create
        await self.assert_error("notification_wet", self.prepare())
        self.assertFalse(self.api.create_bodies)
        self.assertFalse(self.registry.records())

    async def test_corrupt_or_unknown_registry_schema_fails_closed(self):
        for data in ('{"records":', '{"version": 2, "records": []}'):
            self.path.write_text(data)
            self.engine = await self.load_engine()
            await self.assert_error("scene_registry_unavailable", self.prepare())
            self.assertEqual(self.path.read_text(), data)
        self.api.create_notification_scene.assert_not_awaited()
