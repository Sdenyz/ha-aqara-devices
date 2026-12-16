"""Opt-in reliable transport. One response reader and one serialized commit path."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import replace
from datetime import UTC, datetime

from aiohttp import ClientTimeout

from .reliable_protocol import (
    GENERATION,
    MAX_FRAME,
    REENROLL,
    Checkpoint,
    ProtocolError,
    Session,
    health,
    read_frame,
    require,
)
from .safety import WINDOW, StorageFailure, digest

_LOGGER = logging.getLogger(__name__)
_READ_TIMEOUT = 45
_HEALTH_INTERVAL = 60


def now_ms():
    return time.time_ns() // 1_000_000


def _fresh(row, start):
    now = now_ms()
    return row["retries"] == 0 and all(
        value >= start and -5000 <= now - value <= 60_000
        for value in (row["receivedAt"], row["event"]["time"])
    )


class TransportFault(RuntimeError):
    """Allowlisted reason for diagnostics."""


def _check_response(response, media_type):
    if response.status in (401, 403):
        raise TransportFault("authentication")
    if response.status == 404:
        raise TransportFault("missing_endpoint")
    if response.status != 200:
        raise TransportFault("transport_error")
    require(response.content_type == media_type)


class ReliableTransport:
    def __init__(self, bridge, journal, owner, poller):
        self.bridge = bridge
        self.journal = journal
        self.owner = owner
        self.poller = poller
        self.wake = asyncio.Event()
        self.broker = self.writable = False
        self._health_ready = False
        self._checking_health = False
        self._last_frame = 0.0
        self._subscribe_after = 0.0
        self.cut = self.latest = self.position = 0
        self.frames = self.unique = self.replays = self.duplicates = self.retries = 0
        self.lag_ms = None
        self.ready_since = None
        self.fault = None

    @property
    def caught_up(self):
        return (self.ready_since is not None and self.broker and self.writable and not self._checking_health
                and self.position == self.latest and time.monotonic() - self._last_frame < _READ_TIMEOUT)

    def diagnostics(self):
        return {
            "broker_ready": self.broker, "journal_healthy": self.writable,
            "frames": self.frames, "unique_occurrences": self.unique, "replayed_occurrences": self.replays,
            "duplicate_reports": self.duplicates, "broker_retries": self.retries,
            "replay_remaining": max(0, self.cut - self.position),
            "delivery_lag_rows": max(0, self.latest - self.position),
            "last_delivery_lag_ms": self.lag_ms, "transport_failure": self.fault,
        }

    def _get(self, endpoint, accept, after=None):
        headers = {
            "Authorization": f"Bearer {self.bridge._bridge_token}", "Accept": accept, "Accept-Encoding": "identity",
        }
        if after is not None:
            headers["Last-Event-ID"] = after
        return self.bridge._session.get(
            f"{self.bridge._bridge_url}/v2/{endpoint}", headers=headers, allow_redirects=False,
            timeout=ClientTimeout(total=10 if endpoint == "health" else None, connect=10, sock_read=_READ_TIMEOUT),
            read_bufsize=MAX_FRAME // 2, auto_decompress=False,
        )

    async def _health(self, *, opening=False):
        self.bridge._last_bridge_health_attempt = datetime.now(UTC).isoformat()
        async with self._get("health", "application/json") as response:
            _check_response(response, "application/json")
            body = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                require(len(body) + len(chunk) <= MAX_FRAME)
                body.extend(chunk)
            self._health_ready, available, writable = health(body)
        self.writable = available and writable
        if not self.writable:
            self._health_ready = self.bridge._bridge_health_ok = False
            if opening and writable:
                # EventJournal.read clears a transient readFailed flag only on a
                # valid read. Permit a handshake, then require another health probe.
                await self._interrupt("journal_unavailable")
                return
            raise TransportFault("journal_unavailable")
        self.bridge._bridge_health_ok = self._health_ready
        if self._health_ready:
            self.bridge._last_bridge_health_ok = datetime.now(UTC).isoformat()
        else:
            self.broker = False
            self.ready_since = None
            await self._interrupt("broker_unavailable")

    async def _subscribe(self):
        # Resuming a reader does not require an Aqara request for every attempt.
        if time.monotonic() < self._subscribe_after:
            if not self.bridge._subscribed:
                raise TransportFault("subscription")
            return
        self._subscribe_after = time.monotonic() + 60
        self.bridge._subscribed = False
        try:
            await self.bridge._subscribe_all_resources()
        except Exception:  # noqa: BLE001 - redact provider failures at the transport boundary
            raise TransportFault("subscription") from None

    async def _interrupt(self, reason):
        self.ready_since = None
        self.fault = reason
        async with self.journal.lock:
            current = self.journal.delivery
            if not current.pending:
                await self.journal.commit(replace(
                    current, reason=reason, gaps=current.gaps + int(current.reason != reason),
                ))

    async def run(self):
        delay = 1
        while not self.bridge._stop_event.is_set():
            started = time.monotonic()
            try:
                if self.journal.failed:
                    async with self.journal.lock:
                        await self.journal.commit()
                if self.journal.delivery.pending:
                    self.wake.clear()
                    await self.wake.wait()
                    continue
                await self._health(opening=True)
                await self._subscribe()
                await self._stream()
                reason = None  # Terminal gap already committed.
            except asyncio.CancelledError:
                raise
            except StorageFailure:
                reason = "storage_failure"
            except TransportFault as exc:
                reason = str(exc)
            except TimeoutError:
                reason = "timeout"
            except EOFError:
                reason = "eof"
            except (ValueError, KeyError, TypeError, RecursionError):
                reason = "protocol_error"
            except Exception as exc:  # noqa: BLE001 - keep the sole reader alive after handler failures
                _LOGGER.warning("Aqara v2 reader interrupted (%s)", type(exc).__name__)
                reason = "transport_error"
            finally:
                self.broker = False
                self.ready_since = None
                self.bridge._initial_connection_pending = False
                self.bridge._connected_event.clear()
                self.bridge._set_sse_connected(False)
                self.bridge._bridge_health_ok = False

            if reason:
                try:
                    await self._interrupt(reason)
                except StorageFailure:
                    self.fault = "storage_failure"
                self.poller.request_reconciliation()
            if time.monotonic() - started >= _READ_TIMEOUT:
                delay = 1
            # Jitter only. No security decision relies on the random generator.
            await asyncio.sleep(random.uniform(delay * 0.75, delay))  # nosec B311
            delay = min(30, delay * 2)

    async def _stream(self):
        session = Session(self.journal.delivery.request_id)
        async with self._get("events", "text/event-stream", session.after) as response:
            _check_response(response, "text/event-stream")
            self.bridge._live_events_after_ms = now_ms()
            next_health = time.monotonic() + _HEALTH_INTERVAL
            while True:
                event = await read_frame(response.content, _READ_TIMEOUT)
                self.frames += 1
                self.bridge._last_stream_frame = datetime.now(UTC).isoformat()
                frame = session.accept(*event)
                if (not self.writable or time.monotonic() >= next_health) and frame.kind != "gap":
                    # A newly received wet or gap must block dispatch even while
                    # the periodic health request is in flight.
                    self._checking_health = True
                    try:
                        await self._health()
                    finally:
                        self._checking_health = False
                    next_health = time.monotonic() + _HEALTH_INTERVAL
                await self.process(frame)
                if frame.kind == "gap":
                    # This is terminal. No subsequent bytes can enter processing.
                    return

    async def process(self, frame):
        if frame.kind == "gap":
            self.ready_since = None
            self.fault = frame.reason
            if frame.reason == "journal_unavailable":
                self.writable = False
            async with self.journal.lock:
                old = self.journal.delivery
                manual = frame.reason in REENROLL or frame.reason == "retention"
                await self.journal.commit(replace(
                    old, reason=frame.reason, gaps=old.gaps + 1, offered=frame.resume if manual else None,
                ))
                if frame.reason in GENERATION:
                    # The parser proved exact prefix continuity. Persist the gap first.
                    await self.journal.commit(replace(self.journal.delivery, resume=frame.resume))
            self.poller.request_reconciliation()
            return

        self._last_frame = time.monotonic()
        self.broker = frame.ready and self._health_ready
        self.latest = frame.latest
        if not self.broker or (frame.warning and frame.reason != "bootstrap"):
            await self._interrupt("broker_unavailable" if not self.broker else "recovery_required")
        else:
            self.fault = None
        async with self.journal.transaction():
            if self.journal.failed:
                raise StorageFailure
            if frame.kind == "hello":
                if frame.reason == "bootstrap":
                    # Enrollment uncertainty was persisted before opening the request.
                    await self.journal.commit(replace(self.journal.delivery, reason="bootstrap", resume=frame.resume))
                self.cut = frame.cut
                self.position = Checkpoint.parse(frame.resume).cursor
                self.bridge._connected_event.set()
                self.bridge._set_sse_connected(True)
            elif frame.duplicate:
                self.duplicates += len(frame.rows)
            elif frame.rows:
                await self._page(frame)
            if self.broker and self.writable and not self.fault and self.position == self.latest:
                if self.ready_since is None:
                    self.ready_since = datetime.now(UTC)
                    self.poller.request_reconciliation()
            else:
                self.ready_since = None

    async def _page(self, frame):
        """Batch adjacent passive reports. Commit every moisture transition separately."""
        start = 0
        has_wet = any(self.bridge.is_leak(row["event"]) and row["event"]["value"] in ("1", 1) for row in frame.rows)
        effects = []
        for end, row in enumerate(frame.rows, 1):
            if end == len(frame.rows) or self.bridge.is_leak(row["event"]):
                effects.extend(await self._commit_rows(frame, frame.rows[start:end], has_wet))
                start = end
        # All sibling dispositions are durable. A crash may suppress effects,
        # but cannot cause an uncertain effect to be dispatched again.
        for row, key in effects:
            if (self.caught_up and not self.journal.incidents and self.bridge._reconciled()
                    and _fresh(row, self.bridge._live_events_after_ms)):
                self.bridge._apply_events("live_effect", [{**row["event"], "msgId": key}])

    async def _commit_rows(self, frame, rows, has_wet):
        bridge = self.bridge
        state = self.journal.delivery
        seen = dict.fromkeys(state.seen)
        effects = []
        live = (frame.kind == "live" and self.broker and not frame.warning and not state.reason
                and self.ready_since is not None and frame.rows[-1]["cursor"] == frame.latest)
        for row in rows:
            event = row["event"]
            if event["redacted"]:
                continue
            if bridge.is_leak(event):
                value = event["value"]
                if type(value) not in (str, int) or str(value) not in ("0", "1"):
                    raise ProtocolError("Invalid moisture report")
                # A typed trait with the same path can raise an incident.
                # Only the documented resource mapping can auto-resolve one.
                historical = event["type"] != "resource_report" or not live or not _fresh(
                    row, bridge._live_events_after_ms,
                )
                bridge.apply_reliable_state(row, historical=historical)
                continue
            if bridge._is_event_occurrence(event):
                if not event.get("msgId"):
                    continue
                # Source evidence suppresses effects even after a new broker commit.
                key = digest([event["subjectId"], event["resourceId"], event["msgId"], row["item"]])[:32]
                if key in seen:
                    self.duplicates += 1
                    continue
                seen[key] = None
                if len(seen) > WINDOW:
                    seen.pop(next(iter(seen)))
                if live and not has_wet and _fresh(row, bridge._live_events_after_ms):
                    effects.append((row, key))
            elif frame.kind == "live" and not row["retries"]:
                did = event["subjectId"]
                lock = did in bridge._a100_pro_locks or did in bridge._acn002_locks
                if lock and (not live or not _fresh(row, bridge._live_events_after_ms)):
                    continue
                bridge.apply_reliable_state(row, historical=False)

        last = rows[-1]
        await self.journal.commit(replace(
            state, checkpoint=last["checkpoint"], resume=None, processed_at=now_ms(), seen=tuple(seen),
        ))
        self.position = last["cursor"]
        self.lag_ms = max(0, now_ms() - last["receivedAt"])
        self.unique += len(rows)
        self.replays += len(rows) if frame.kind == "replay" else 0
        self.retries += sum(row["retries"] > 0 for row in rows)
        bridge._last_stream_event = datetime.now(UTC).isoformat()
        return effects
