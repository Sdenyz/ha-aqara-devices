"""Exercise production setup and platform loading in an offline HA runtime."""
import asyncio
import json
import logging
import os
from inspect import signature
from pathlib import Path
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import __version__
from homeassistant.helpers import device_registry, entity_registry, service

from custom_components import ha_aqara_devices as integration
from custom_components.ha_aqara_devices import api as api_module
from custom_components.ha_aqara_devices.observations import ObservationSource, ResourceObservation


FIXTURES = Path(__file__).parent / "fixtures"
HUB = "lumi1.fixture-hub"
POSITION = "real2.fixture-room"


def device(did, model, parent=None):
    return {"did": did, "model": model, "deviceName": did, "positionId": POSITION, **({"parentDid": parent} if parent else {})}


DEVICES = [
    device(HUB, "lumi.gateway.acn004"),
    *(device(f"fixture-leak-{i}", "lumi.sensor_wleak.aq1", HUB) for i in range(8)),
    *(device(f"fixture-curtain-{i}", "lumi.curtain.acn04", HUB) for i in range(2)),
    device("fixture-lock", "aqara.lock.acn001"),
    device("fixture-group", "app.group.curtain", HUB),
]


class Bridge:
    def __init__(self):
        self.connect = asyncio.Event()

    @asynccontextmanager
    async def get(self, url, **_kwargs):
        if url.endswith("/events"):
            await self.connect.wait()

        async def frames():
            yield b'event: heartbeat\n'
            yield b': keepalive\n'
            yield b'\n'
            await asyncio.Future()

        yield SimpleNamespace(
            status=200, content=frames(),
            json=AsyncMock(return_value={"status": "up", "rocketmqStarted": True}),
        )


async def grouped_fixture(requested):
    received = datetime.now(UTC)
    return {
        did: {
            rid: ResourceObservation(
                did, rid, 4 if rid == "13.88.85" else 0,
                int(received.timestamp() * 1000), received, ObservationSource.POLL,
            )
            for rid in resources
        }
        for did, resources in requested.items()
    }


async def deliver_legacy(runtime, events):
    """Exercise the real dispatch and commit barrier, including listener refresh."""
    await runtime["bridge_manager"]._dispatch_sse_event("batch", [json.dumps({"events": events})])


async def until(condition):
    async with asyncio.timeout(20):
        while not condition():
            await asyncio.sleep(0.02)


async def main():
    logging.basicConfig(level=logging.WARNING)
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "custom_components").symlink_to(
            Path(__file__).resolve().parents[1] / "custom_components", target_is_directory=True
        )
        hass = HomeAssistant(directory)
        hass.config.skip_pip = True
        loader.async_setup(hass)
        await async_from_config_dict({}, hass)
        captured = json.loads((FIXTURES / "aqara_m1s_scene_detail.json").read_text())
        custom = json.loads((FIXTURES / "aqara_m1s_custom_scene_detail.json").read_text())["result"]
        scenes = {custom["sceneId"]: custom}

        def create_scene(position, name, action, *, before_send):
            before_send()
            assert position == POSITION
            detail = captured["result"]
            scene_id = detail["sceneId"]
            scenes[scene_id] = {**detail, "name": name, "action": [{**detail["action"][0], **action}]}
            return {"code": 0, "result": {"sceneId": scene_id}}

        def run_scene(scene_id, *, before_send):
            before_send()
            assert scene_id in scenes
            return {"code": 0}

        records = SimpleNamespace(
            ensure_valid_access_token=AsyncMock(),
            get_devices=AsyncMock(return_value=DEVICES),
            query_device_sub_info=AsyncMock(return_value={"code": 0, "result": DEVICES[1:-2]}),
            get_resource_values=AsyncMock(side_effect=lambda _did, resources: {key: 0 for key in resources}),
            get_resource_observations=AsyncMock(side_effect=grouped_fixture),
            get_device_states=AsyncMock(return_value={"door_event": 1, "lock_status": 1}),
            subscribe_resources=AsyncMock(return_value={"code": 0}),
            unsubscribe_resources=AsyncMock(return_value={"code": 0}),
            res_write=AsyncMock(), last_request_ok=True, rate_limited=False, authentication_health="accepted",
            query_positions=AsyncMock(return_value={"code": 0, "result": {"data": [{"positionId": POSITION}]}}),
            query_action_catalog=AsyncMock(return_value={"code": 0, "result": [{"actionDefinitionId": "AD.lumi.gateway.music"}]}),
            create_notification_scene=AsyncMock(side_effect=create_scene),
            query_scene_detail=AsyncMock(side_effect=lambda scene_id: {**captured, "result": scenes[scene_id]}),
            run_notification_scene=AsyncMock(side_effect=run_scene),
            delete_notification_scene=AsyncMock(),
        )
        data = dict.fromkeys(("app_id", "app_key", "key_id", "access_token", "refresh_token", "bridge_token"), "synthetic")
        data.update(area="CN", app_id="fixture-app", bridge_url="http://bridge.invalid", open_id="fixture-account")
        fields = dict(version=1, minor_version=1, domain=integration.DOMAIN, title="Fixture",
                      data=data, options={}, source="user", unique_id="fixture-discovery",
                      discovery_keys={}, subentries_data=[])
        entry = ConfigEntry(**{key: value for key, value in fields.items() if key in signature(ConfigEntry).parameters})
        legacy = (FIXTURES / "m1s_scene_registry_dev6.json").read_bytes()
        legacy_document = json.loads(legacy)
        scope = legacy_document["scope"]
        legacy_path = Path(directory) / ".storage" / f"{integration.DOMAIN}.notification_scenes.{entry.entry_id}.{scope}"
        legacy_path.parent.mkdir(exist_ok=True)
        legacy_path.write_bytes(legacy)
        bridge = Bridge()
        with patch.object(api_module, "AqaraApi", return_value=records), patch.object(
            integration, "aiohttp_client", SimpleNamespace(async_get_clientsession=lambda _hass: bridge)
        ):
            await hass.config_entries.async_add(entry)
            if entry.state is ConfigEntryState.NOT_LOADED:
                assert await hass.config_entries.async_setup(entry.entry_id)
            assert entry.state is ConfigEntryState.LOADED, (entry.state, getattr(entry, "reason", None))
            flow = await hass.config_entries.options.async_init(entry.entry_id)
            assert "bridge_transport" in flow["menu_options"]
            form = await hass.config_entries.options.async_configure(
                flow["flow_id"], {"next_step_id": "bridge_transport"},
            )
            assert form["data_schema"]({})["bridge_transport"] == "legacy"
            hass.config_entries.options.async_abort(flow["flow_id"])
            registry = device_registry.async_get(hass)
            entries = entity_registry.async_get(hass)
            registered = device_registry.async_entries_for_config_entry(registry, entry.entry_id)
            assert len(registered) == 12
            by_did = {
                did: row for row in registered for domain, did in row.identifiers if domain == integration.DOMAIN
            }
            leak_id = entries.async_get_entity_id("binary_sensor", integration.DOMAIN, "fixture-leak-0_child_3.1.85")
            alert_id = entries.async_get_entity_id("binary_sensor", integration.DOMAIN, "fixture-leak-0_child_3.1.85_unresolved")
            assert leak_id and alert_id
            hub = by_did[HUB]
            leak = by_did["fixture-leak-0"]
            assert leak.via_device_id == hub.id
            lock = by_did["fixture-lock"]
            lock_ids = {row.unique_id for row in entity_registry.async_entries_for_device(entries, lock.id)}
            assert "fixture-lock_door_event" in lock_ids
            assert entries.async_get_entity_id("siren", integration.DOMAIN, f"{HUB}_ha08_alarm_play") is None
            assert hass.services.has_service(integration.DOMAIN, "play_notification")
            assert hass.services.has_service(integration.DOMAIN, "play_notification_direct")
            assert hass.services.has_service(integration.DOMAIN, "manage_notification_scene")
            assert hass.services.has_service(integration.DOMAIN, "discover_scenes")
            assert not hass.services.has_service(integration.DOMAIN, "unlock")
            descriptions = await service.async_get_all_descriptions(hass)
            hub_selector = descriptions[integration.DOMAIN]["play_notification"]["fields"]["device_id"]["selector"]
            assert hub_selector["device"]["filter"][0]["model"] == "lumi.gateway.acn004", hub_selector
            notification = {"device_id": hub.id, "ringtone": "22", "volume": 10}
            try:
                await hass.services.async_call(integration.DOMAIN, "play_notification", notification,
                                               blocking=True, return_response=True)
            except HomeAssistantError as err:
                assert err.translation_key == "notification_disabled", str(err)
            else:
                raise AssertionError("Notification write was allowed without a grant")
            runtime = hass.data[integration.DOMAIN][entry.entry_id]
            diagnostics = runtime["scene_notifications"].diagnostics()
            assert diagnostics["registry_available"] and diagnostics["registry_size"] == 4
            assert diagnostics["safety_states"] == {"initializing": 1}
            assert legacy_path.read_bytes() == legacy
            bridge.connect.set()
            await until(lambda: runtime["bridge_manager"].diagnostics()["sse_connected"])
            await until(lambda: len(records.get_resource_observations.await_args_list) >= 6)
            assert any(len(call.args[0]) == 2 for call in records.get_resource_observations.await_args_list)
            assert any("fixture-lock" in call.args[0] for call in records.get_resource_observations.await_args_list)
            records.get_device_states.assert_not_awaited()
            records.create_notification_scene.assert_not_awaited()
            records.run_notification_scene.assert_not_awaited()
            await deliver_legacy(runtime, [
                {"subjectId": "fixture-leak-0", "resourceId": "3.1.85",
                 "value": 1, "time": time.time_ns() // 1_000_000, "msgId": "fixture-bridge-message"},
            ])
            await until(lambda: hass.states.is_state(alert_id, "on"))

            hass.config_entries.async_update_entry(entry, options={
                "commissioned_actuators": {
                    HUB: {"model": "lumi.gateway.acn004", "capabilities": ["alarm_play", "scene_notification"]},
                },
                "custom_ringtones": {HUB: {"101": "Fixture recording"}},
                "scene_validation_seconds": 60,
            })
            assert await hass.config_entries.async_reload(entry.entry_id)
            await until(lambda: entry.state is ConfigEntryState.LOADED)
            await until(lambda: hass.states.is_state(alert_id, "on"))
            assert entries.async_get_entity_id("siren", integration.DOMAIN, f"{HUB}_ha08_alarm_play")
            runtime = hass.data[integration.DOMAIN][entry.entry_id]
            await until(lambda: runtime["bridge_manager"].safety_connection_started is not None)
            try:
                await hass.services.async_call(integration.DOMAIN, "play_notification", notification,
                                               blocking=True, return_response=True)
            except HomeAssistantError as err:
                assert err.translation_key in {"notification_wet", "notification_unresolved_leak"}, str(err)
            else:
                raise AssertionError("Notification was allowed with an unresolved leak")

            timestamp = time.time_ns() // 1_000_000 + 2
            await deliver_legacy(runtime, [
                {"subjectId": f"fixture-leak-{index}", "resourceId": "3.1.85", "value": 0,
                 "time": timestamp, "msgId": f"fixture-dry-{index}"}
                for index in range(8)
            ])
            await until(lambda: hass.states.is_state(alert_id, "off"))
            owner = await hass.auth.async_create_user("Fixture admin", group_ids=[GROUP_ID_ADMIN])
            context = Context(user_id=owner.id)
            custom_notification = {"device_id": hub.id, "custom_ringtone": "101", "volume": 10}
            prepared = await hass.services.async_call(
                integration.DOMAIN, "manage_notification_scene", {**custom_notification, "operation": "prepare"},
                blocking=True, return_response=True, context=context,
            )
            assert prepared["scene"]["ownership"] == "owned"
            assert prepared["scene"]["state"] == "valid"
            assert prepared["scene"]["scene_id"] == custom["sceneId"]
            assert records.query_scene_detail.await_count == 1
            records.create_notification_scene.assert_not_awaited()
            records.delete_notification_scene.assert_not_awaited()
            outcome = await hass.services.async_call(
                integration.DOMAIN, "play_notification", custom_notification, blocking=True, return_response=True,
            )
            assert outcome["outcome"] == "accepted_unconfirmed"
            assert records.query_scene_detail.await_count == 1
            records.run_notification_scene.assert_awaited_once()
            prepared = await hass.services.async_call(
                integration.DOMAIN, "manage_notification_scene", {**notification, "operation": "prepare"},
                blocking=True, return_response=True, context=context,
            )
            assert prepared["scene"]["ownership"] == "owned"
            assert records.query_scene_detail.await_count == 2
            await deliver_legacy(runtime, [
                {"subjectId": "fixture-leak-0", "resourceId": "3.1.85", "value": 1,
                 "time": max(timestamp + 1, time.time_ns() // 1_000_000), "msgId": "fixture-leak-before-restart"},
            ])
            await until(lambda: hass.states.is_state(alert_id, "on"))

            hass.config_entries.async_update_entry(entry, options={})
            assert await hass.config_entries.async_reload(entry.entry_id)
            await until(lambda: entry.state is ConfigEntryState.LOADED)
            siren_id = entries.async_get_entity_id("siren", integration.DOMAIN, f"{HUB}_ha08_alarm_play")
            assert hass.states.get(siren_id) is None or hass.states.is_state(siren_id, "unavailable")
            assert await hass.config_entries.async_unload(entry.entry_id)
            assert entry.entry_id not in hass.data[integration.DOMAIN]
            await hass.async_stop(force=True)
            restarted = HomeAssistant(directory)
            restarted.config.skip_pip = True
            loader.async_setup(restarted)
            await async_from_config_dict({}, restarted)
            persisted = restarted.config_entries.async_get_entry(entry.entry_id)
            assert persisted is not None
            if persisted.state is ConfigEntryState.NOT_LOADED:
                assert await restarted.config_entries.async_setup(entry.entry_id)
            await until(lambda: restarted.states.is_state(alert_id, "on"))
            assert not restarted.states.is_state(leak_id, "on")
            restarted_runtime = restarted.data[integration.DOMAIN][entry.entry_id]
            assert restarted_runtime["usage"].summary()["today"]["bridge_unique_messages"] == 10
            assert restarted_runtime["scene_notifications"].diagnostics()["registry_size"] == 5
            restored = await restarted.services.async_call(
                integration.DOMAIN, "manage_notification_scene", {"device_id": hub.id, "operation": "list"},
                blocking=True, return_response=True, context=context,
            )
            restored_scenes = {row["scene_id"]: row for row in restored["scenes"]}
            assert restored_scenes[custom["sceneId"]]["state"] == "valid"
            assert restored_scenes["AL.fixture-doorbell"]["ownership"] == "adopted"
            assert restored_scenes["AL.fixture-pending-delete"]["state"] == "pending_delete"
            assert legacy_document["records"][2] in json.loads(legacy_path.read_bytes())["records"]
            if classes := os.environ.get("HA08_BRIDGE_CLASSES"):
                from bridge_wire_smoke import verify

                await verify(classes, directory, integration, restarted, persisted, context, alert_id, until, records)
            else:
                await restarted.async_stop(force=True)
            records.res_write.assert_not_awaited()
            records.create_notification_scene.assert_awaited_once()
            records.run_notification_scene.assert_awaited_once()
            records.delete_notification_scene.assert_not_awaited()
        print(f"Home Assistant {__version__}: offline setup, 12 devices, dev.6 registry upgrade, native notification lifecycle, reload, unload and restart passed")


asyncio.run(main())
