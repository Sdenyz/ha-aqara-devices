"""BRIDGE-001 session, failure injection and safety invariants without hardware."""

import asyncio
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from test_g410_events import LeakReconciliationTests as LeakFixture
from test_g410_events import (
    event_module,
    monitored_module,
    poll_observation,
    polling_module,
)
from test_g410_events import protocol_module as wire
from test_g410_events import reliable_module as reader
from test_g410_events import safety_module as safety

DID = "fixture-leak"
RID = "3.1.85"
LOCK = "fixture-lock"
DOOR = "13.17.85"
OWNER = safety.digest(["fixture"])
STREAM, GEN, OTHER = (str(UUID(int=n)) for n in (11, 12, 13))
HEALTH = {
    "version": 2, "bridge": {"rocketmqStarted": True, "status": "up"},
    "journal": {"available": True, "writable": True}, "connected": True, "degraded": False,
}


def token(cursor, stream=STREAM, gen=GEN, witness=None):
    return f"{stream}:{gen}:{cursor}:{witness or UUID(int=cursor + 100)}"


def row(cursor, value="1", *, did=DID, rid=RID, time=None, msg=None, item=0, retries=0, gen=GEN):
    now = reader.now_ms()
    return {
        "cursor": cursor, "checkpoint": token(cursor, gen=gen), "receivedAt": now,
        "item": item, "retries": retries,
        "event": {"type": "resource_report", "subjectId": did, "resourceId": rid, "value": value,
                  "time": now if time is None else time, "msgId": msg or f"m-{cursor}", "redacted": False},
    }


def message(kind, latest=0, *, cut=0, rows=None, ready=True, reason=None, resume=None,
            oldest=1, stream=STREAM, gen=GEN):
    obj = {
        "version": 2, "brokerReady": ready, "recoveryRequired": bool(reason) or not ready,
        "journal": {"oldest": oldest, "latest": latest, "streamId": stream, "generation": gen},
    }
    if cut is not None:
        obj["replayThrough"] = cut
    if reason:
        obj["reason"] = reason
    if resume:
        obj["resumeFrom"] = resume
    if rows:
        obj["events"] = rows
    return kind, rows[-1]["checkpoint"] if rows else "", obj


def hello(latest=0, after=None, gen=GEN):
    return message("hello", latest, cut=latest, reason=None if after else "bootstrap",
                   resume=after or token(0, gen=gen), gen=gen)


def sse(event):
    kind, last, obj = event
    return (f"event:{kind}\n" + (f"id:{last}\n" if last else "") + f"data:{json.dumps(obj)}\n\n").encode()


async def lines(raw):
    for line in raw.splitlines(keepends=True):
        yield line


def run(coro):
    return asyncio.run(coro)


def fresh_session(cut=0):
    session = wire.Session(None)
    session.accept(*hello(cut))
    return session


@pytest.mark.parametrize("raw", [
    b"event:hello\ndata:{}\n", b"event:hello\ndata:{\n\n", b"event:hello\n\n", b"data:{}\n\n",
    b"event:hello\nevent:live\ndata:{}\n\n", b"event:hello\ndata:\xff\n\n",
    b'event:hello\ndata:{"version":1,"version":2}\n\n', b"event:hello\ndata:" + b"x" * wire.MAX_FRAME + b"\n\n",
    b'event:hello\nid:\ndata:{"version":2}\n\n', b'event:hello\ndata:{"version":2,"x":NaN}\n\n',
])
def test_incomplete_or_malformed_sse(raw):
    with pytest.raises(ValueError):
        run(wire.read_frame(lines(raw), 1))


@pytest.mark.parametrize("value", [
    token(1).replace(":1:", ":01:"), token(1).upper(), token(1).replace(":1:", ":-1:"),
    token(2**63), "1", token(2) + "\n", token(0).replace(":", ":", 1)[:-1],
])
def test_opaque_checkpoint(value):
    with pytest.raises(ValueError):
        wire.Checkpoint.parse(value)


@pytest.mark.parametrize("bad", [1, "2", True, 2.0, None])
def test_version(bad):
    with pytest.raises(ValueError):
        wire.health(json.dumps({**HEALTH, "version": bad}).encode())


def test_protocol_session_and_rejections():
    frame = message("live", 1, rows=[row(1)])
    assert run(wire.read_frame(lines(sse(frame).replace(b"\n", b"\r\n")), 1)) == frame
    bad = [
        hello(), message("snapshot"), message("live", 2, rows=[row(2)]),
        message("replay", 1, rows=[row(1)]), message("heartbeat", 1),
        message("live", 1, cut=1, rows=[row(1)]), message("live", 1, rows=[row(1, gen=OTHER)]),
        message("live", 1, stream=OTHER, rows=[row(1)]), message("live", 1, gen=OTHER, rows=[row(1)]),
        message("live", 17, rows=[row(n) for n in range(1, 18)]), ("live", token(2), frame[2]),
        ("heartbeat", token(0), message("heartbeat")[2]), message("gap", reason="unknown"),
    ]
    for field, value in (("item", 256), ("cursor", True), ("retries", -1), ("receivedAt", "1"),
                         ("checkpoint", token(1, witness=str(UUID(int=100)))), ("event", {})):
        bad.append(message("live", 1, rows=[{**row(1), field: value}]))
    for field, value in (("subjectId", ""), ("time", True), ("type", "alarm"), ("value", False),
                         ("redacted", True), ("statusCode", 0), ("msgId", "x" * 257)):
        record = row(1)
        record["event"][field] = value
        bad.append(message("live", 1, rows=[record]))
    for event in bad:
        with pytest.raises(ValueError):
            fresh_session().accept(*event)
    with pytest.raises(ValueError):
        wire.Session(None).accept(*frame)
    with pytest.raises(ValueError):
        wire.Session(token(0)).accept(*hello(after=token(0, witness=OTHER)))
    with pytest.raises(ValueError):
        fresh_session(1).accept(*message("replay", 2, cut=1, rows=[row(1), row(2)]))
    session = fresh_session(16)
    rows = [row(n) for n in range(1, 17)]
    rows[0]["event"].update(type="spec_report", value={"typed": [True]})
    assert len(session.accept(*message("replay", 16, cut=16, rows=rows)).rows) == 16
    assert session.accept(*message("heartbeat", 16, cut=16)).kind == "heartbeat"


class Disk:
    """An injected atomic writer with distinct pre/post-replacement failures."""
    def __init__(self, folder):
        self.path = folder / "private"
        self.store = safety.SafetyFile(self.path, asyncio.to_thread, self.write)
        self.crash = None
        self.snapshots = []

    def write(self, path, content, *, private):
        assert private
        if self.crash == "before":
            raise OSError
        Path(path).write_text(content)
        if Path(path) == self.path:
            self.snapshots.append(json.loads(content))
        if self.crash == "after":
            raise OSError


class Harness:
    async def setup(self, disk, *, cut=0, owner=OWNER, connect=True):
        self.disk = disk
        self.journal = await disk.store.async_load(owner, [DID])
        self.leak, b = LeakFixture().setup_leak()
        self.bridge = b
        self.leak.leak_journal = self.journal
        b._journal = self.journal
        b._stop_event, b._connected_event = asyncio.Event(), asyncio.Event()
        b._subscribed = b._bridge_health_ok = True
        b._active_subscription_pairs = {(DID, RID)}
        b._sse_connected = False
        b._initial_connection_pending = True
        b._subscriptions = [{"subjectId": DID, "resourceIds": [RID]}]
        b._bridge_url, b._bridge_token = "http://example.invalid", "private-auth"
        b._api = SimpleNamespace(subscribe_resources=AsyncMock(return_value={"code": 0}),
                                 unsubscribe_resources=AsyncMock(return_value={"code": 0}))
        b._usage = Mock()
        b._last_bridge_health_ok = b._last_bridge_health_attempt = b._last_stream_frame = b._last_stream_event = None
        b._next_fallback = 0
        b._live_events_after_ms = reader.now_ms() - 5000
        b._all_coordinators = lambda: ()
        b._child_polling_dids = set()
        b._poller = Mock()
        device = {"did": LOCK, "model": "aqara.lock.acn001", "deviceName": LOCK}
        self.lock = monitored_module.MonitoredCoordinator(
            None, None, "lock", None, LOCK, [DOOR],
            [{"resource_id": DOOR, "state_key": "door_event", "model": device["model"], "value_bounds": (0, 5)}],
        )
        b._a100_pro_locks = {LOCK: device}
        b._a100_pro_coordinators = {LOCK: self.lock}
        b._a100_pro_state = {}
        self.entity = event_module.AqaraA100ProDoorEvent(self.lock, device)
        await self.entity.async_added_to_hass()
        publish = self.lock.async_set_updated_data

        def update(data):
            publish(data)
            self.entity._handle_coordinator_update()

        self.lock.async_set_updated_data = update
        self.transport = b._reliable = reader.ReliableTransport(b, self.journal, owner, b._poller)
        self.transport._health_ready = self.transport.writable = True
        self.session = wire.Session(self.journal.delivery.request_id)
        if connect:
            await self.send(hello(cut, self.session.after))
        return self

    async def send(self, frame):
        await self.transport.process(self.session.accept(*frame))

    async def page(self, *rows, kind="live", ready=True, latest=None):
        await self.send(message(kind, latest or rows[-1]["cursor"], rows=list(rows),
                                cut=self.session.cut, ready=ready))

    def dry(self):
        self.leak.apply_poll((RID,), {RID: poll_observation(DID, RID, 0, reader.now_ms())}, self.leak.begin_poll())

    async def acknowledge(self):
        self.dry()
        assert await self.bridge.recover("acknowledge")
        assert not self.bridge.delivery_blocked


def test_bootstrap_live_wet_dry_and_delayed_wet(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        assert h.journal.delivery.checkpoint is None and h.journal.delivery.resume == token(0)
        assert not await h.bridge.recover("acknowledge")
        await h.acknowledge()
        now = reader.now_ms()
        await h.page(row(1, time=now+1), row(2, "0", time=now+2))
        assert not h.journal.incidents and h.journal.wet_count == 1
        assert [s["data"][DID]["wet"] for s in h.disk.snapshots[-2:]] == [True, False]
        await h.page(row(3, time=now-20))
        assert h.leak.data[RID] == 0 and h.journal.incidents == {DID}
        await h.page(row(4, "0", time=now+3))
        assert h.journal.unresolved(DID)
        assert not await h.bridge.recover("acknowledge")
        await asyncio.sleep(0.01)
        await h.acknowledge()
        assert h.journal.delivery.checkpoint == token(4)
        assert not h.journal.incidents
        h.bridge._usage.record_bridge_reports.assert_not_called()
    run(scenario())


def test_replay_restart_dry_retries_and_lock_disposition(tmp_path):
    async def scenario():
        disk = Disk(tmp_path)
        h = await Harness().setup(disk, cut=3)
        await h.page(row(1), row(2, "0"), row(3, did=LOCK, rid=DOOR), kind="replay")
        assert h.journal.unresolved(DID) and h.leak.data[RID] == 0 and h.lock.updates == []
        assert h.transport.replays == 3
        assert h.bridge.delivery_blocked
        await asyncio.sleep(0.003)
        await h.acknowledge()
        now = reader.now_ms()

        def knock(cursor, **kwargs):
            return row(cursor, "3", did=LOCK, rid=DOOR, **kwargs)

        first = [knock(i, time=now, msg="pair", item=i-4) for i in (4, 5)]
        await h.page(*first)
        await h.page(*first)
        await h.page(knock(6, time=now, msg="pair"), knock(7, retries=1), knock(8, time=0),
                     knock(9, time=now-60001), knock(10, time=now+8000))
        assert len(h.entity._triggered_events) == 2
        assert h.transport.duplicates == 3 and h.transport.retries == 1
        redacted = row(11, None, did=LOCK, rid="13.42.85")
        redacted["event"]["redacted"] = True
        previous = deepcopy(h.lock.data)
        await h.page(redacted)
        assert h.lock.data == previous
        await h.journal.async_flush()
        restarted = await Harness().setup(disk, cut=11)
        assert restarted.journal.delivery.reason == "restart"
        await restarted.acknowledge()
        await restarted.page(knock(12, msg="pair", time=now))
        assert not restarted.lock.updates
        exported = json.dumps(restarted.bridge.diagnostics())
        assert not any(field in exported for field in (STREAM, "private-auth", LOCK, DID, "pair"))
        assert "pair" not in disk.path.read_text() and LOCK not in disk.path.read_text()
    run(scenario())


@pytest.mark.parametrize("reason", sorted(wire.GENERATION))
def test_generation_keeps_cursor_and_witness_through_repeated_interruptions(reason, tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.page(row(1))
        for gen in (OTHER, GEN):
            resume = token(1, gen=gen)
            await h.send(message("gap", 2, cut=h.session.cut, reason=reason, resume=resume, gen=gen))
            assert h.disk.snapshots[-2]["delivery"]["reason"] == reason
            assert h.journal.delivery.request_id == resume
            assert h.journal.delivery.checkpoint == token(1)
            with pytest.raises(ValueError):
                h.session.accept(*hello())
            h.session = wire.Session(resume)
            await h.send(hello(2, resume, gen))
        await h.page(row(2, "0"), kind="replay")
        assert h.journal.unresolved(DID) and h.journal.delivery.reason == reason
        assert h.journal.delivery.checkpoint == token(2)
    run(scenario())


@pytest.mark.parametrize("reason", [*sorted(wire.REENROLL), "retention", "journal_unavailable"])
def test_lost_history_requires_correct_decision(reason, tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.page(row(1))
        h.session = wire.Session(token(1))
        stream = OTHER if reason == "wrong_stream" else STREAM
        floor = 4 if reason == "retention" else 0
        offered = token(floor, stream=stream) if reason != "journal_unavailable" else None
        event = message("gap", 0 if reason == "future_cursor" else 6, cut=None,
                        stream=stream, oldest=floor+1, reason=reason, resume=offered)
        if not offered:
            event[2].pop("journal")
        await h.send(event)
        assert h.journal.delivery.checkpoint == h.journal.delivery.request_id == token(1)
        assert h.bridge.delivery_blocked
        restored = await Harness().setup(h.disk, connect=False)
        assert restored.journal.delivery.reason == reason
        assert not await restored.bridge.recover("acknowledge")
        if not offered:
            assert not await restored.bridge.recover("reenroll")
            return
        assert not await restored.bridge.recover("reenroll" if reason == "retention" else "accept_retention")
        assert await restored.bridge.recover("accept_retention" if reason == "retention" else "reenroll")
        state = restored.journal.delivery
        assert state.previous == token(1) and state.resume == offered and state.checkpoint is None
        assert restored.journal.unresolved(DID)
    run(scenario())


def test_reject_changed_witness_and_first_enrollment_eviction():
    with pytest.raises(ValueError):
        wire.Session(token(3)).accept(*message("gap", 4, cut=None, gen=OTHER, reason="bridge_start",
                                              resume=token(3, gen=OTHER, witness=OTHER)))
    frame = wire.Session(None).accept(*message("gap", 4, cut=None, oldest=5, reason="retention", resume=token(4)))
    assert frame.reason == "retention"
    assert wire.Session(token(4)).accept(*message("hello", 4, cut=4, oldest=5, resume=token(4))).cut == 4


@pytest.mark.parametrize("when", ["before", "after"])
def test_crash_or_write_failure_has_no_split_receipt(tmp_path, when):
    async def scenario():
        disk = Disk(tmp_path)
        h = await Harness().setup(disk)
        disk.crash = when
        with pytest.raises(safety.StorageFailure):
            await h.page(row(1))
        assert h.bridge.delivery_blocked and h.journal.failed and h.journal.unresolved(DID)
        assert h.journal.delivery.checkpoint is None
        disk.crash = None
        restored = await Harness().setup(disk, cut=1)
        if when == "before":
            assert restored.session.after == token(0)
            await restored.page(row(1), kind="replay")
        assert restored.journal.delivery.checkpoint == token(1)
        assert restored.journal.unresolved(DID)
        assert restored.bridge.delivery_blocked
    run(scenario())


def test_no_ack_over_failed_occurrence_and_no_speculative_clear(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.acknowledge()
        await h.page(row(1))
        h.disk.crash = "before"
        with pytest.raises(safety.StorageFailure):
            await h.page(row(2, "0", time=reader.now_ms()+1), row(3))
        assert h.journal.unresolved(DID) and h.journal.delivery.checkpoint == token(1)
        h.disk.crash = None
        await h.journal.commit()
        assert not h.journal.failed and h.bridge.delivery_blocked
        assert h.disk.store.read()[0][DID]["wet"]
        h = await Harness().setup(h.disk, cut=3)
        with patch.object(h.bridge, "apply_reliable_state", side_effect=RuntimeError), pytest.raises(RuntimeError):
            await h.page(row(2), row(3), kind="replay")
        assert h.journal.delivery.checkpoint == token(1)
    run(scenario())


def test_cancelled_write_blocks_new_poll_and_drain(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        writing, release = asyncio.Event(), asyncio.Event()

        async def slow(fn, *args):
            writing.set()
            await release.wait()
            return fn(*args)

        h.disk.store._executor = slow
        task = asyncio.create_task(h.page(row(1)))
        await writing.wait()
        task.cancel()
        api = SimpleNamespace(rate_limited=False, get_resource_observations=AsyncMock(
            return_value={DID: {RID: poll_observation(DID, RID, 0, reader.now_ms()+10)}}))
        poller = polling_module.GroupedPoller(api, [h.leak], {}, journal=h.journal)
        poll = asyncio.create_task(poller.poll_due(1))
        await asyncio.sleep(0)
        assert h.journal.lock.locked() and h.bridge.delivery_blocked and not task.done() and not poll.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await poll
        assert h.journal.unresolved(DID) and h.journal.delivery.checkpoint == token(1)
        with patch.object(polling_module, "monotonic", return_value=2):
            for _ in range(50):
                poller.request_reconciliation()
            await poller.poll_due(2)
        assert api.get_resource_observations.await_count == 1
        await h.journal.async_flush()
        assert h.journal.closed
    run(scenario())


def test_migration_endpoint_change_downgrade_and_corruption(tmp_path):
    async def scenario():
        disk = Disk(tmp_path)
        old = {"key": "private", "version": 1, "minor_version": 1, "data": {DID: {"wet": True, "watermark": 100}}}
        disk.path.write_text(json.dumps(old))
        h = await Harness().setup(disk)
        assert h.journal.unresolved(DID)
        assert json.loads(disk.path.read_text())["data"] == old["data"]
        changed = await Harness().setup(disk, owner=safety.digest(["different"]), connect=False)
        assert changed.journal.delivery.pending == "reenroll"
        assert await changed.bridge.recover("reenroll")
        assert changed.journal.delivery.previous == token(0) and changed.journal.unresolved(DID)
        legacy = await disk.store.async_load(None, [DID])
        assert legacy.blocked and legacy.unresolved(DID)
        for invalid in ("{", "{}", json.dumps(old), disk.path.read_text().replace('"wet":true', '"wet":false')):
            disk.path.write_text(invalid)
            with pytest.raises((KeyError, ValueError)):
                await disk.store.async_load(OWNER, [DID])
            assert disk.path.read_text() == invalid
        disk.path.unlink()
        with pytest.raises(ValueError):
            disk.store.read()
    run(scenario())


@pytest.mark.parametrize("status,reason", [(401, "authentication"), (403, "authentication"),
                                            (404, "missing_endpoint"), (429, "transport_error")])
def test_health_errors_never_select_legacy(status, reason, tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path), connect=False)

        @asynccontextmanager
        async def get(url, **kwargs):
            assert url.endswith("/v2/health")
            assert kwargs["headers"]["Authorization"] == "Bearer private-auth"
            assert not kwargs["allow_redirects"]
            yield SimpleNamespace(status=status)

        h.bridge._session = SimpleNamespace(get=get)
        with patch.object(reader, "ClientTimeout", SimpleNamespace), pytest.raises(reader.TransportFault, match=reason):
            await h.transport._health()
    run(scenario())


def test_broker_recovery_during_replay_is_latched(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path), cut=2)
        await h.page(row(1), kind="replay", ready=False, latest=2)
        assert not h.transport.caught_up
        await h.page(row(2, "0"), kind="replay")
        await h.send(message("heartbeat", 2, cut=2))
        assert h.transport.caught_up and h.bridge.delivery_blocked
        assert h.journal.delivery.reason == "broker_unavailable"
        assert h.journal.unresolved(DID)
    run(scenario())


def test_pending_wet_retry_keeps_one_incident_receipt(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        h.disk.crash = "before"
        event = row(1)
        with pytest.raises(safety.StorageFailure):
            await h.page(event)
        h.disk.crash = None
        await h.journal.commit()
        assert h.disk.store.read()[0][DID]["wet"]
        assert h.journal.delivery.request_id == token(0)
        restored = await Harness().setup(h.disk, cut=1)
        await restored.page(event, kind="replay")
        assert restored.journal.wet_count == 1 and restored.journal.unresolved(DID)
        assert restored.journal.delivery.checkpoint == token(1)

    run(scenario())


def test_recovery_evidence_cannot_precede_wet_or_missing_sensor(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        before = h.leak.begin_poll()
        await h.page(row(1))
        h.leak.apply_poll((RID,), {RID: poll_observation(DID, RID, 0, reader.now_ms()+1)}, before)
        assert not await h.bridge.recover("acknowledge")
        await asyncio.sleep(0.004)
        h.dry()
        h.bridge._active_subscription_pairs.clear()
        assert not await h.bridge.recover("acknowledge")
        h.bridge._active_subscription_pairs.add((DID, RID))
        h.bridge._child_coordinators.clear()
        assert not await h.bridge.recover("acknowledge")
        assert h.bridge.diagnostics()["missing_enrolled_sensors"] == 1
        assert h.journal.unresolved(DID)

    run(scenario())


@pytest.mark.parametrize("url", ["http://token@bridge", "file:///tmp", "https://bridge?token=s",
                                 "https://bridge#f", "http://a:0", "http://a\rb"])
def test_endpoint_binding_rejects_ambiguous_credentials(url):
    with pytest.raises(ValueError):
        safety.binding(url, {})


def test_live_file_replacement_is_not_overwritten(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        h.disk.path.write_text("broken")
        with pytest.raises(safety.StorageFailure):
            await h.page(row(1))
        assert h.disk.path.read_text() == "broken"
        assert h.bridge.delivery_blocked and h.journal.unresolved(DID)
    run(scenario())


def test_access_publish_failure_after_commit_cannot_retry(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.acknowledge()
        event = row(1, did=LOCK, rid=DOOR)
        with patch.object(h.bridge, "_apply_events", side_effect=RuntimeError), pytest.raises(RuntimeError):
            await h.page(event)
        assert h.disk.store.read()[1].checkpoint == token(1)
        recovered = await Harness().setup(h.disk, cut=1)
        await recovered.acknowledge()
        await recovered.page(row(2, did=LOCK, rid=DOOR, msg="m-1", time=event["event"]["time"]))
        assert not recovered.lock.updates

    run(scenario())


class HealthResponse:
    content_type = "application/json"
    status = 200

    def __init__(self, data):
        self.content = self
        self.data = data

    async def iter_chunked(self, size):
        yield json.dumps(self.data).encode()


def test_probe_transient_read_failure_and_reject_unwritable_journal(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        data = deepcopy(HEALTH)

        @asynccontextmanager
        async def get(url, **kwargs):
            yield HealthResponse(data)

        h.bridge._session = SimpleNamespace(get=get)
        with patch.object(reader, "ClientTimeout", SimpleNamespace):
            data["journal"]["available"] = False
            await h.transport._health(opening=True)
            assert not h.transport.caught_up and h.journal.delivery.reason == "journal_unavailable"
            with pytest.raises(reader.TransportFault):
                await h.transport._health()
            data["journal"]["writable"] = False
            with pytest.raises(reader.TransportFault):
                await h.transport._health(opening=True)
            data["journal"].update(writable=True, available=True)
            await h.transport._health()
            await h.send(message("heartbeat"))
            assert h.transport.caught_up and h.bridge.delivery_blocked

    run(scenario())


@pytest.mark.parametrize("failure,reason", [(EOFError, "eof"), (TimeoutError, "timeout"),
                                             (ValueError, "protocol_error"), (OSError, "transport_error")])
def test_reader_stops_and_persists_transport_fault(failure, reason, tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.acknowledge()
        h.transport._health = AsyncMock()

        async def stream():
            h.bridge._stop_event.set()
            raise failure

        h.transport._stream = stream
        with patch.object(reader.asyncio, "sleep", AsyncMock()) as sleep:
            await h.transport.run()
        assert 0 < sleep.await_args.args[0] <= 1
        assert h.bridge.delivery_blocked and not h.bridge._sse_connected
        assert h.disk.store.read()[1].reason == reason
        assert h.journal.delivery.request_id == token(0)
        assert h.bridge._api.subscribe_resources.await_count == 1

    run(scenario())


def test_idle_deadline_and_no_extra_subscription_during_short_reconnects(tmp_path):
    async def scenario():
        async def stalled():
            yield b"event:hello\n"
            await asyncio.Future()

        with pytest.raises(TimeoutError):
            await wire.read_frame(stalled(), 0.01)
        h = await Harness().setup(Disk(tmp_path))
        for _ in range(30):
            await h.transport._subscribe()
        h.bridge._api.subscribe_resources.assert_awaited_once()

    run(scenario())


def test_full_header_only_after_durable_processing(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.page(row(1))
        calls = []

        @asynccontextmanager
        async def get(url, **kwargs):
            calls.append((url, kwargs))
            yield SimpleNamespace(status=200, content_type="text/event-stream", content=lines(
                sse(hello(1, token(1))) + sse(message("live", 2, cut=1, rows=[row(2)]))[:-1]
            ))

        h.bridge._session = SimpleNamespace(get=get)
        with patch.object(reader, "ClientTimeout", SimpleNamespace), pytest.raises(ValueError):
            await h.transport._stream()
        assert len(calls) == 1 and calls[0][0].endswith("/v2/events")
        assert calls[0][1]["headers"]["Last-Event-ID"] == token(1)
        assert h.journal.delivery.checkpoint == token(1)

    run(scenario())


def test_handler_failure_after_dry_projection_preserves_alarm(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.acknowledge()
        await h.page(row(1))
        apply = h.bridge.apply_reliable_state

        def fail(*args, **kwargs):
            apply(*args, **kwargs)
            assert h.leak.data[RID] == 0
            assert h.journal.unresolved(DID)
            raise RuntimeError

        with patch.object(h.bridge, "apply_reliable_state", fail), pytest.raises(RuntimeError):
            await h.page(row(2, "0", time=reader.now_ms()+1))
        await h.transport._interrupt("transport_error")
        data, delivery = h.disk.store.read()
        assert data[DID]["wet"] and delivery.checkpoint == token(1)
        assert h.bridge.delivery_blocked

    run(scenario())


def test_typed_moisture_trait_cannot_clear_and_bad_item_stops_receipt(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        await h.acknowledge()
        rows = [row(i) for i in (1, 2, 3)]
        for occurrence, value in zip(rows, [1, 0, True], strict=True):
            occurrence["event"].update(type="spec_report", value=value)
        with pytest.raises(wire.ProtocolError):
            await h.page(*rows, row(4, "0"))
        assert h.journal.delivery.checkpoint == token(2)
        assert h.journal.unresolved(DID) and h.journal.wet_count == 1

    run(scenario())


def test_lock_state_requires_fresh_live_after_recovery(tmp_path):
    async def scenario():
        h = await Harness().setup(Disk(tmp_path))
        with patch.object(h.bridge, "apply_reliable_state") as apply:
            def state(cursor, **kw):
                return row(cursor, did=LOCK, rid="13.18.85", **kw)
            await h.page(state(1))
            await h.acknowledge()
            await h.page(state(2, time=0), state(3, retries=1), state(4, time=reader.now_ms()-61000))
            apply.assert_not_called()
            await h.page(state(5))
            apply.assert_called_once()

    run(scenario())
