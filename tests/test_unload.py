from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]
INTEGRATION_PATH = ROOT / "custom_components" / "ha_aqara_devices"
PACKAGE = "unload_test_package"


def _module(name: str, **attributes):
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def _load_integration_module():
    stubs = {
        "voluptuous": _module(
            "voluptuous",
            Required=lambda value: value,
            Schema=lambda value: value,
        ),
        "homeassistant": _module("homeassistant"),
        "homeassistant.config_entries": _module("homeassistant.config_entries", ConfigEntry=object),
        "homeassistant.core": _module(
            "homeassistant.core",
            HomeAssistant=object,
            ServiceCall=object,
            callback=lambda func: func,
        ),
        "homeassistant.exceptions": _module(
            "homeassistant.exceptions",
            ConfigEntryAuthFailed=RuntimeError,
            ConfigEntryNotReady=RuntimeError,
            HomeAssistantError=RuntimeError,
        ),
        "homeassistant.helpers": _module(
            "homeassistant.helpers",
            aiohttp_client=SimpleNamespace(),
            config_validation=SimpleNamespace(
                config_entry_only_config_schema=lambda domain: {},
                string=str,
            ),
            device_registry=SimpleNamespace(),
            entity_registry=SimpleNamespace(),
        ),
        "homeassistant.helpers.update_coordinator": _module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=object,
            UpdateFailed=RuntimeError,
        ),
        "homeassistant.helpers.typing": _module(
            "homeassistant.helpers.typing",
            ConfigType=dict,
        ),
        f"{PACKAGE}.entity_migration": _module(
            f"{PACKAGE}.entity_migration",
            remove_obsolete_g410_entities=lambda *args: None,
        ),
    }
    spec = importlib.util.spec_from_file_location(
        PACKAGE,
        INTEGRATION_PATH / "__init__.py",
        submodule_search_locations=[str(INTEGRATION_PATH)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    stubs[PACKAGE] = module
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


integration = _load_integration_module()


class _ConfigEntries:
    def __init__(self, unload_result: bool, calls: list[str]):
        self._unload_result = unload_result
        self._calls = calls

    async def async_unload_platforms(self, entry, platforms):
        self._calls.append("platforms")
        return self._unload_result


class _BridgeManager:
    def __init__(self, calls: list[str]):
        self._calls = calls

    async def async_stop(self):
        self._calls.append("bridge")


class UnloadLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_platform_unload_keeps_bridge_running(self):
        calls: list[str] = []
        entry = SimpleNamespace(entry_id="entry")
        manager = _BridgeManager(calls)
        hass = SimpleNamespace(
            config_entries=_ConfigEntries(False, calls),
            data={integration.DOMAIN: {entry.entry_id: {"bridge_manager": manager}}},
        )

        result = await integration.async_unload_entry(hass, entry)

        self.assertFalse(result)
        self.assertEqual(calls, ["platforms"])
        self.assertIn(entry.entry_id, hass.data[integration.DOMAIN])

    async def test_successful_platform_unload_stops_bridge_afterward(self):
        calls: list[str] = []
        entry = SimpleNamespace(entry_id="entry")
        manager = _BridgeManager(calls)
        hass = SimpleNamespace(
            config_entries=_ConfigEntries(True, calls),
            data={integration.DOMAIN: {entry.entry_id: {"bridge_manager": manager}}},
        )

        result = await integration.async_unload_entry(hass, entry)

        self.assertTrue(result)
        self.assertEqual(calls, ["platforms", "bridge"])
        self.assertNotIn(entry.entry_id, hass.data[integration.DOMAIN])


if __name__ == "__main__":
    unittest.main()


class ExtendedDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_merges_twelve_physical_devices_without_generic_lock_or_group(self):
        hub = {"did": "fixture-hub", "model": integration.M1S_CN_MODEL}
        children = [
            {"did": f"fixture-leak-{index}", "model": "lumi.sensor_wleak.aq1"} for index in range(8)
        ] + [
            {"did": f"fixture-curtain-{index}", "model": "lumi.curtain.acn04"} for index in range(2)
        ]
        lock = {"did": "fixture-lock", "model": "aqara.lock.acn001"}
        group = {"did": "fixture-group", "model": "app.group.curtain"}
        all_children = [*children, lock, group]
        api = SimpleNamespace(
            query_device_sub_info=AsyncMock(return_value={"code": 0, "result": all_children}),
            query_resource_info=AsyncMock(),
        )
        discovered = await integration._discover_child_devices(
            api, [hub], [hub, *[{**child, "gatewayDid": hub["did"]} for child in all_children]]
        )
        self.assertEqual(len(discovered), 12)  # 11 physical children and one group.
        self.assertTrue(all(child["parentDid"] == hub["did"] for child in discovered))
        generic = [child for child in discovered if child["did"] != lock["did"]]
        catalogs = await integration._query_child_resource_info(api, generic)
        api.query_resource_info.assert_not_awaited()
        specs = integration.build_child_entity_specs([hub, *generic], catalogs)
        self.assertEqual({spec["did"] for spec in specs}, {hub["did"], *[child["did"] for child in children]})
        self.assertEqual(len({spec["unique_id"] for spec in specs}), len(specs))
        enabled_leak_specs = [spec for spec in specs if spec["model"] == "lumi.sensor_wleak.aq1" and spec["enabled_default"]]
        self.assertEqual(len(enabled_leak_specs), 8 * 4)
        self.assertTrue(all(not spec["writable"] for spec in enabled_leak_specs))
        self.assertEqual(integration.child_polling_required_dids(set(), specs, known_unique_ids=set()),
                         {spec["did"] for spec in specs})

    async def test_partial_poll_preserves_unknown_and_records_cloud_read(self):
        child = {"did": "fixture-leak", "model": "lumi.sensor_wleak.aq1", "parentDid": "fixture-hub"}
        specs = integration.build_child_entity_specs([child], {})
        api = SimpleNamespace(get_resource_values=AsyncMock(return_value={"3.1.85": "garbage", "8.0.2008": "3045"}))
        resources = ["3.1.85", "8.0.2008"]
        state = await integration._fetch_child_state(api, child["did"], resources, specs)
        self.assertNotIn("3.1.85", state)
        self.assertEqual(state["8.0.2008"], 3045)
        self.assertTrue(state["last_successful_cloud_read"].endswith("+00:00"))
        api.get_resource_values.return_value = {"3.1.85": None}
        with self.assertRaisesRegex(RuntimeError, "no valid monitored values"):
            await integration._fetch_child_state(api, child["did"], resources, specs)

    async def test_monitoring_survives_missing_child_topology(self):
        hub = {"did": "fixture-hub", "model": integration.M1S_CN_MODEL}
        leak = {"did": "fixture-leak", "model": "lumi.sensor_wleak.aq1"}
        api = SimpleNamespace(query_device_sub_info=AsyncMock(return_value={"code": 302}))
        children = await integration._discover_child_devices(api, [hub], [hub, leak])
        self.assertEqual([child["did"] for child in children], [leak["did"]])
        self.assertEqual(integration._group_child_devices_by_parent(children), {})
        self.assertEqual(len(integration.build_child_entity_specs(children, {})), 5)
