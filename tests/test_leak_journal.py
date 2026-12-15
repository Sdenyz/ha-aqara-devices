"""Historical leak alarms cannot be cleared by unsequenced observations."""
import asyncio
import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

spec = importlib.util.spec_from_file_location(
    "ha08_leaks", Path(__file__).resolve().parents[1] / "custom_components/ha_aqara_devices/leaks.py"
)
leaks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leaks)


def test_restart_and_delayed_dry_cannot_clear_historical_alarm():
    now = 1_800_000_000_000
    store = Mock(async_save=AsyncMock())
    with patch.object(leaks.time, "time_ns", return_value=now * 1_000_000):
        journal = leaks.LeakJournal(store)
        assert journal.observe("fixture", 1, now - 1000)
        asyncio.run(journal.async_flush())
        restored = leaks.LeakJournal(store, store.async_save.await_args.args[0])
        assert restored.unresolved("fixture")
        assert not restored.observe("fixture", 0)
        assert not restored.observe("fixture", 0, now - 1001)
        assert not restored.observe("fixture", 0, now - 1000)
        assert restored.observe("fixture", 0, now - 999)
        assert not restored.unresolved("fixture")
        assert not restored.observe("fixture", 1, now - 1000)


def test_future_or_stale_dry_keeps_alarm_raised():
    now = 1_800_000_000_000
    store = Mock()
    with patch.object(leaks.time, "time_ns", return_value=now * 1_000_000):
        journal = leaks.LeakJournal(store)
        assert journal.observe("fixture", 1)
        assert not journal.observe("fixture", 0, now + 5001)
        assert not journal.observe("fixture", 0, now - 60001)
        assert journal.observe("fixture", 0, now + 1)
