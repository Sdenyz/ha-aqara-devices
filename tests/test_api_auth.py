from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]
INTEGRATION_PATH = ROOT / "custom_components" / "ha_aqara_devices"
PACKAGE = "api_auth_test_package"


def _load_api_module():
    package = ModuleType(PACKAGE)
    package.__path__ = [str(INTEGRATION_PATH)]
    aiohttp = ModuleType("aiohttp")
    aiohttp.ClientSession = object
    u200 = ModuleType(f"{PACKAGE}.u200")
    u200.U200_LOCK_ENDPOINT_ID = 1
    u200.U200_LOCK_FUNCTION = "lock"
    u200.U200_LOCK_STATE_LOCKED = "locked"
    u200.U200_STATE_TRAITS = []
    u200.U200_TRAIT_SPEC_MAP = {}
    u200.u200_trait_request = lambda *args: {}
    spec = importlib.util.spec_from_file_location(f"{PACKAGE}.api", INTEGRATION_PATH / "api.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = package
    sys.modules[u200.__name__] = u200
    sys.modules[spec.name] = module
    previous_aiohttp = sys.modules.get("aiohttp")
    sys.modules["aiohttp"] = aiohttp
    try:
        spec.loader.exec_module(module)
    finally:
        if previous_aiohttp is None:
            sys.modules.pop("aiohttp", None)
        else:
            sys.modules["aiohttp"] = previous_aiohttp
    return module


api_module = _load_api_module()


class _Response:
    status = 200

    def __init__(self, data):
        self._data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def text(self):
        return json.dumps(self._data)


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def post(self, url, *, data, headers):
        self.requests.append({"url": url, "data": json.loads(data), "headers": headers})
        return _Response(self.responses.pop(0))


class AqaraAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_code_108_refreshes_retries_and_persists_auth(self):
        session = _Session(
            [
                {"code": 108, "message": "Request failed", "messageDetail": "AccessToken expired"},
                {"code": 0, "result": {"accessToken": "new-access", "expiresIn": "3600"}},
                {"code": 0, "result": {"data": []}},
            ]
        )
        auth_updates = []
        api = api_module.AqaraApi(
            "EU",
            session,
            app_id="app-id",
            app_key="app-key",
            key_id="key-id",
            access_token="old-access",
            refresh_token="refresh-token",
            open_id="open-id",
            auth_updated_callback=auth_updates.append,
        )

        result = await api._open_request("query.device.info", {}, authenticated=True)

        self.assertEqual(result["code"], 0)
        self.assertEqual([request["data"]["intent"] for request in session.requests], [
            "query.device.info",
            "config.auth.refreshToken",
            "query.device.info",
        ])
        self.assertEqual(session.requests[-1]["headers"]["Accesstoken"], "new-access")
        self.assertEqual(auth_updates[-1]["access_token"], "new-access")
        self.assertEqual(auth_updates[-1]["refresh_token"], "refresh-token")
        self.assertEqual(auth_updates[-1]["open_id"], "open-id")

    async def test_simultaneous_rejections_renew_one_token(self):
        session = _Session([
            {"code": 0, "result": {"accessToken": "new-access", "expiresIn": "3600"}},
        ])
        api = api_module.AqaraApi(
            "EU", session, app_id="app-id", app_key="app-key", key_id="key-id",
            access_token="old-access", refresh_token="refresh-token",
        )
        await asyncio.gather(*(
            api.refresh_access_token(force=True, rejected_token="old-access") for _ in range(4)
        ))
        self.assertEqual(len(session.requests), 1)

    async def test_mutation_is_not_replayed_after_auth_error(self):
        session = _Session([{"code": 108}])
        api = api_module.AqaraApi(
            "EU", session, app_id="app-id", app_key="app-key", key_id="key-id",
            access_token="old-access", refresh_token="refresh-token",
        )
        with self.assertRaises(api_module.AqaraAuthError):
            await api.res_write({"subjectId": "fixture", "data": {"fixture-resource": 1}})
        self.assertEqual(len(session.requests), 1)

    async def test_code_108_from_refresh_requires_reauthentication(self):
        session = _Session(
            [
                {"code": 108, "messageDetail": "AccessToken expired"},
                {"code": 108, "messageDetail": "RefreshToken expired"},
            ]
        )
        api = api_module.AqaraApi(
            "EU",
            session,
            app_id="app-id",
            app_key="app-key",
            key_id="key-id",
            access_token="old-access",
            refresh_token="expired-refresh",
        )

        with self.assertRaises(api_module.AqaraAuthError):
            await api._open_request("query.device.info", {}, authenticated=True)

    async def test_unrecognized_refresh_failure_requires_reauthentication(self):
        session = _Session([{"code": 500, "message": "Internal service error"}])
        api = api_module.AqaraApi(
            "EU",
            session,
            app_id="app-id",
            app_key="app-key",
            key_id="key-id",
            access_token="old-access",
            refresh_token="refresh-token",
        )

        with self.assertRaises(api_module.AqaraAuthError):
            await api.refresh_access_token(force=True)


if __name__ == "__main__":
    unittest.main()


class ResourceApiTests(unittest.IsolatedAsyncioTestCase):
    def api(self, session):
        return api_module.AqaraApi(
            "CN", session, app_id="fixture-app", app_key="fixture-key", key_id="fixture-key-id",
            access_token="fixture-token", refresh_token="fixture-refresh",
        )

    async def test_resource_query_sends_empty_and_explicit_id(self):
        session = _Session([{"code": 0}, {"code": 0}])
        api = self.api(session)
        model = "lumi.sensor_wleak.aq1"
        await api.query_resource_info(model)
        await api.query_resource_info(model, "3.1.85")
        self.assertEqual([request["data"] for request in session.requests], [
            {"intent": "query.resource.info", "data": {"model": model, "resourceId": ""}},
            {"intent": "query.resource.info", "data": {"model": model, "resourceId": "3.1.85"}},
        ])

    async def test_resource_values_filter_partial_errors_and_wrong_subject(self):
        api = self.api(_Session([]))
        api.res_query = AsyncMock(return_value={"code": "0", "result": [
            {"resourceId": "wrong", "subjectId": "wrong", "value": 0},
            {"resourceId": "failed", "value": 0, "statusCode": 1},
            {"resourceId": "missing", "value": {"value": None}},
            {"resourceId": "ok", "value": "1"},
        ]})
        self.assertEqual(await api.get_resource_values("fixture", ["wrong", "failed", "missing", "ok"]), {"ok": "1"})

    async def test_http_rate_limit_applies_cooldown_and_recovery(self):
        session = _Session([{"code": 0}])
        api = self.api(session)
        limited = _Response({})
        limited.status = 429
        limited.headers = {"Retry-After": "90"}
        with patch.object(api_module.time, "monotonic", return_value=100), patch.object(session, "post", return_value=limited) as post:
            with self.assertRaisesRegex(RuntimeError, "rate limit"):
                await api.query_resource_info("model")
            with self.assertRaisesRegex(RuntimeError, "cooldown"):
                await api.query_resource_info("model")
            post.assert_called_once()
        with patch.object(api_module.time, "monotonic", return_value=191):
            self.assertEqual(await api.query_resource_info("model"), {"code": 0})
