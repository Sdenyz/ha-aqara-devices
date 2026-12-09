"""Local counts persist across reload without exporting message identities."""

import asyncio
import importlib.util
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

spec = importlib.util.spec_from_file_location(
    "ha08_usage", Path(__file__).resolve().parents[1] / "custom_components/ha_aqara_devices/usage.py"
)
usage_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage_module)


def test_usage_persisted_with_periods_and_duplicate_messages():
    store = Mock(async_save=AsyncMock())
    with patch.object(usage_module, "_day", return_value="2030-01-31"):
        ledger = usage_module.UsageCounters(store)
        req = ledger.begin_http("query.resource.value")
        ledger.finish_http(req, "query.resource.value", succeeded=True, rate_limited=False)
        ledger.record_bridge_reports([
            {"subjectId": "fixture-a", "resourceId": "r1", "msgId": "fixture-message-1"},
            {"subjectId": "fixture-a", "resourceId": "r2", "msgId": "fixture-message-1"},
            {"subjectId": "fixture-b", "resourceId": "r1"},
            {"subjectId": "fixture-b", "msgId": "not-a-resource"},
        ])
        pending = ledger.begin_http("query.scene.detail")
        store.async_delay_save.assert_called_once()
        asyncio.run(ledger.async_flush())
        snapshot = store.async_save.await_args.args[0]

    with patch.object(usage_module, "_day", return_value="2030-02-01"):
        restored = usage_module.UsageCounters(store, snapshot)
        restored.finish_http(pending, "query.scene.detail", succeeded=False, rate_limited=True)
        restored.record_bridge_reports([
            {"subjectId": "fixture-a", "resourceId": "r1", "msgId": "fixture-message-1"},
            {"subjectId": "fixture-b", "resourceId": "r2", "msgId": "fixture-message-2"},
        ])
        data = restored.diagnostics()
        assert data["today"]["http_attempted"] == 0
        assert data["today"]["bridge_unique_messages"] == 1
        assert data["today"]["bridge_resource_reports"] == 2
        january = data["monthly"]["2030-01"]
        assert january["http_attempted"] == 2
        assert january["http_succeeded"] == january["http_failed"] == january["http_rate_limited"] == 1
        assert january["bridge_unique_messages"] == 1
        assert january["bridge_resource_reports"] == 3
        assert january["by_intent"]["query.scene.detail"]["http_failed"] == 1
        assert "fixture-message" not in json.dumps(snapshot)
        assert "bridge_window" not in json.dumps(data)
        assert "fixture-a" not in json.dumps(data)
