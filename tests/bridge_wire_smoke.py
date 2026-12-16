"""Optional loopback test included in ha_lifecycle_smoke when HA08_BRIDGE_CLASSES is set."""
import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession
from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry
from homeassistant.helpers.storage import Store

from custom_components.ha_aqara_devices.diagnostics import (
    async_get_config_entry_diagnostics,
)


@asynccontextmanager
async def java_fixture(classes, directory, launcher="BridgeFixture.java"):
    root = Path(classes).resolve()
    fixture = Path(__file__).with_name(launcher).resolve()
    proc = await asyncio.create_subprocess_exec(
        "java", "-cp", f"{root}/classes:{root}/lib/*", str(fixture), str(Path(directory) / "journal"),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, cwd=directory,
    )

    async def wait_for(prefix):
        async with asyncio.timeout(35):
            while line := await proc.stdout.readline():
                if line.startswith(prefix):
                    return line.decode().strip().split()[-1]
            raise AssertionError("Bridge launcher exited before the expected response")

    async def send(body):
        proc.stdin.write((body + "\n").encode())
        await proc.stdin.drain()
        await wait_for(b"STORED")

    try:
        yield f"http://127.0.0.1:{await wait_for(b'PORT ')}", send
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 12)
        except TimeoutError:
            proc.terminate()
            await proc.wait()


def report(identity, values):
    return json.dumps({
        "msgType": "resource_report", "msgId": identity,
        "data": [{"subjectId": did, "resourceId": rid, "statusCode": 0, "value": value,
                  "time": time.time_ns() // 1_000_000} for did, rid, value in values],
    })


async def verify(classes, directory, integration, hass, entry, admin, alert_id, until, api):
    domain = integration.DOMAIN
    did = "fixture-leak-0"
    wet, dry = (did, "3.1.85", "1"), (did, "3.1.85", "0")
    knock = ("fixture-lock", "13.17.85", "3")
    selector = {"config_entry_id": entry.entry_id, "operation": "acknowledge", "confirm": True}

    def identities(core):
        registry = entity_registry.async_get(core)
        return {(e.unique_id, e.entity_id) for e in entity_registry.async_entries_for_config_entry(registry, entry.entry_id)}

    original_entities = identities(hass)

    def runtime():
        return hass.data[domain][entry.entry_id]

    async def acknowledge(ctx):
        await hass.services.async_call(domain, "recover_bridge", selector, blocking=True, context=ctx)

    if legacy := os.environ.get("HA08_LEGACY_CLASSES"):
        async with java_fixture(legacy, directory, "LegacyFixture.java") as (url, send), ClientSession() as client:
            await send(report("snapshot", [dry]))
            with patch.object(integration.aiohttp_client, "async_get_clientsession", return_value=client):
                hass.config_entries.async_update_entry(entry, data={**entry.data, "bridge_url": url})
                assert await hass.config_entries.async_reload(entry.entry_id)
                legacy_bridge = runtime()["bridge_manager"]
                await until(lambda: legacy_bridge.diagnostics()["last_stream_event_received"])
                assert legacy_bridge.diagnostics()["effective_transport"] == "legacy"
                assert hass.states.is_state(alert_id, "on")
                await send(report("legacy-dry", [dry]))
                await until(lambda: hass.states.is_state(alert_id, "off"))
                await send(report("legacy-wet", [wet]))
                await until(lambda: hass.states.is_state(alert_id, "on"))
                assert await hass.config_entries.async_unload(entry.entry_id)
                print("Bridge 1.1.2 loopback passed with snapshot, live dry and wet")

    async with java_fixture(classes, directory) as (url, send), ClientSession() as client:
        await send(report("history", [wet, dry, knock, ("fixture-lock", "13.42.85", "123")]))
        async with client.get(f"{url}/v2/health") as response:
            assert response.status == 401
        # Use the actual integration setup and shared aiohttp interface. Only Aqara is mocked.
        with patch.object(integration.aiohttp_client, "async_get_clientsession", return_value=client):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, "bridge_url": url}, options={**entry.options, "bridge_transport": "v2"},
            )
            assert await hass.config_entries.async_reload(entry.entry_id)
            bridge = runtime()["bridge_manager"]
            await until(lambda: bridge.diagnostics()["replayed_occurrences"] == 4)
            await until(lambda: bridge.diagnostics()["frames"] >= 3)
            assert bridge.diagnostics()["recovery_reason"] == "bootstrap" and hass.states.is_state(alert_id, "on")
            assert "live_door_event" not in runtime()["a100_pro_coordinators"]["fixture-lock"].data
            assert runtime()["scene_notifications"].diagnostics()["registry_size"] == 5
            assert runtime()["usage"].summary()["today"]["bridge_unique_messages"] == (12 if legacy else 10)
            for context in (Context(), Context(user_id=admin.user_id, parent_id="synthetic")):
                try:
                    await acknowledge(context)
                except HomeAssistantError:
                    pass
                else:
                    raise AssertionError("Recovery accepted without direct administrator context")
            # Fast-forward a scheduled sweep in the fixture. No real provider request.
            poller = bridge._poller
            await poller.poll_due(time.monotonic() + 3600)
            assert bridge.diagnostics()["reconciled"]
            await acknowledge(admin)
            await until(lambda: hass.states.is_state(alert_id, "off"))
            assert not bridge.delivery_blocked
            lock = runtime()["a100_pro_coordinators"]["fixture-lock"]
            tokens = set()
            remove = lock.async_add_listener(lambda: tokens.add(lock.data.get("live_door_event")))
            await send(report("live", [knock, knock]))
            await until(lambda: bridge.diagnostics()["unique_occurrences"] == 6)
            remove()
            assert len(tokens - {None}) == 2
            await send(report("live-wet", [wet]))
            await until(lambda: hass.states.is_state(alert_id, "on"))
            await until(lambda: bridge.diagnostics()["unique_occurrences"] == 7)
            await send("gap")
            await until(lambda: bridge.diagnostics()["recovery_reason"] == "readiness_lost")
            await send(report("offline", [dry]))
            await until(lambda: bridge.diagnostics()["replayed_occurrences"] == 5)
            assert bridge.delivery_blocked and hass.states.is_state(alert_id, "on")
            await hass.config_entries.async_reload(entry.entry_id)
            current = runtime()["bridge_manager"]
            await until(lambda: current.diagnostics()["sse_connected"])
            assert current.diagnostics()["replayed_occurrences"] == 0
            assert current.diagnostics()["unresolved_incidents"] == 1
            assert current.diagnostics()["configured_transport"] == "v2"
            assert bridge._listen_task is None and current._listen_task is not None
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_stop(force=True)
            await send(report("core-offline", [dry]))
            core = HomeAssistant(directory)
            core.config.skip_pip = True
            loader.async_setup(core)
            await async_from_config_dict({}, core)
            saved = core.config_entries.async_get_entry(entry.entry_id)
            if saved.state is ConfigEntryState.NOT_LOADED:
                assert await core.config_entries.async_setup(saved.entry_id)
            after = core.data[domain][entry.entry_id]["bridge_manager"]
            await until(lambda: after.diagnostics()["replayed_occurrences"] == 1)
            assert after.diagnostics()["unresolved_incidents"] == 1 and after.delivery_blocked
            assert core.states.is_state(alert_id, "on")
            assert identities(core) == original_entities
            exported = json.dumps(await async_get_config_entry_diagnostics(core, saved))
            assert not any(item in exported for item in (did, "fixture-lock", url, after._journal.delivery.checkpoint,
                                                        after._bridge_token, entry.entry_id))
            assert await core.config_entries.async_unload(saved.entry_id)
            # Exercise the dev.7 Store reader against the extended file without writing.
            old = await Store(core, 1, f"{domain}.leaks.{saved.entry_id}", private=True).async_load()
            assert old[did]["wet"] is True and old[did]["watermark"] > 0
            await core.async_stop(force=True)
            api.res_write.assert_not_awaited()
            print("BRIDGE-001 loopback passed with authenticated SSE, replay, heartbeat, live, gap, resume and reload")
