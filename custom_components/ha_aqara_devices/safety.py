"""One private HA record. Never use a delayed Store writer for this key."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from .leaks import LeakJournal
from .reliable_protocol import GAPS, REENROLL, Checkpoint, number, require

_LOGGER = logging.getLogger(__name__)
CONF_TRANSPORT = "bridge_transport"
LEGACY = "legacy"
RELIABLE = "v2"
WINDOW = 256
_REASONS = GAPS | {
    "bootstrap", "restart", "configuration_changed", "legacy_selected", "broker_unavailable",
    "transport_error", "authentication", "missing_endpoint", "protocol_error", "timeout",
    "eof", "storage_failure", "subscription", "recovery_required",
}


class StorageFailure(RuntimeError):
    """No new processing boundary can be trusted."""


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def binding(url, data):
    """Bind history to the approved origin, project and account, independent of key rotation."""
    require(isinstance(url, str) and not any(c.isspace() or ord(c) < 32 or c == "\\" for c in url))
    parsed = urlsplit(url)
    require(parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
            and not parsed.query and not parsed.fragment and parsed.port != 0)
    return digest([url.rstrip("/"), data.get("area"), data.get("app_id"), data.get("key_id"),
                   data.get("open_id") or data.get("account")])


@dataclass(frozen=True)
class Delivery:
    version: int = 2
    owner: str | None = None
    checkpoint: str | None = None  # Last processed occurrence only.
    resume: str | None = None      # Accepted input boundary.
    offered: str | None = None     # Requires the administrator's decision.
    previous: str | None = None
    reason: str | None = None
    decision: str | None = None
    gaps: int = 0
    processed_at: int = 0
    seen: tuple[str, ...] = ()
    sensors: tuple[str, ...] = ()

    @property
    def request_id(self):
        return self.resume or self.checkpoint

    @property
    def pending(self):
        if self.reason == "configuration_changed" or self.offered:
            return "accept_retention" if self.reason == "retention" else "reenroll"
        return None

    def validate(self):
        require(number(self.version) == 2)
        number(self.gaps)
        number(self.processed_at)
        require(self.reason is None or self.reason in _REASONS)
        require(self.decision in (None, "reenroll", "accept_retention"))
        require(self.owner is None or re.fullmatch("[0-9a-f]{64}", self.owner))
        for token in (self.checkpoint, self.resume, self.offered, self.previous):
            if token is not None:
                require(self.owner)
                Checkpoint.parse(token)
        require((self.offered is not None) == (self.reason in REENROLL | {"retention"}))
        require(len(self.seen) <= WINDOW and all(re.fullmatch("[0-9a-f]{32}", key) for key in self.seen))
        require(all(isinstance(did, str) and did for did in self.sensors))


def _unique(fields):
    obj = dict(fields)
    require(len(obj) == len(fields))
    return obj


class SafetyFile:
    """Keep dev.7's HA envelope and data map readable on a controlled rollback."""

    def __init__(self, path: Path, executor, write_atomic):
        self.path = path
        self._executor = executor
        self._write = write_atomic
        self._marker = path.with_name(path.name + ".enrolled")
        self._stamp = None

    def _identity(self):
        try:
            stat = self.path.lstat()
        except FileNotFoundError:
            return None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def read(self):
        self._stamp = self._identity()
        require(not self.path.is_symlink())
        try:
            with self.path.open("rb") as stream:
                doc = json.load(stream, object_pairs_hook=_unique)
        except FileNotFoundError:
            require(not self._marker.exists() and not any(self.path.parent.glob(self.path.name + ".corrupt.*")))
            return {}, Delivery()
        require(isinstance(doc, dict) and doc.get("key") == self.path.name and number(doc.get("version")) == 1)
        records = doc["data"]
        require(isinstance(records, dict))
        for did, row in records.items():
            require(did and isinstance(row, dict) and type(row.get("wet")) is bool)
            require(type(row.get("manual", False)) is bool)
            number(row["watermark"])
            number(row.get("last_wet", 0))
            number(row.get("count", 0))
            require(row.get("receipt") is None or re.fullmatch("[0-9a-f]{64}", row["receipt"]))
        if "delivery" not in doc:
            require(not self._marker.exists() and "checksum" not in doc)
            return records, Delivery()
        checksum = doc.pop("checksum")
        require(checksum == digest(doc))
        fields = doc["delivery"]
        require(set(fields) == set(asdict(Delivery())))
        for name in ("seen", "sensors"):
            require(isinstance(fields[name], list))
            fields[name] = tuple(fields[name])
        delivery = Delivery(**fields)
        delivery.validate()
        return records, delivery

    def write(self, records, delivery):
        delivery.validate()
        doc = {"version": 1, "minor_version": 1, "key": self.path.name,
               "data": records, "delivery": asdict(delivery)}
        doc["checksum"] = digest(doc)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        require(self._identity() == self._stamp)
        try:
            self._write(str(self.path), json.dumps(doc, separators=(",", ":")), private=True)
        finally:
            # An error after rename leaves a complete file with an uncertain sync.
            # Retry from the prior in-memory boundary under the same writer lock.
            self._stamp = self._identity()
        # This immutable sentinel detects a missing record or an old writer.
        # It never contains a cursor and is created before first v2 consumption.
        if delivery.owner and not self._marker.exists():
            self._write(str(self._marker), "{}", private=True)

    async def async_save(self, records, delivery):
        await self._executor(self.write, records, delivery)

    async def async_load(self, owner, sensors):
        records, delivery = await self._executor(self.read)
        if owner:
            if delivery.owner and delivery.owner != owner:
                delivery = replace(delivery, reason="configuration_changed", offered=None)
            else:
                delivery = replace(
                    delivery, owner=owner, reason=delivery.reason or ("restart" if delivery.request_id else "bootstrap"),
                    sensors=tuple(sorted(set(delivery.sensors) | set(sensors))),
                )
        elif delivery.owner:
            delivery = replace(delivery, reason="legacy_selected", offered=None)
        journal = SafetyJournal(self, records, delivery)
        if owner or delivery.owner:
            await journal.commit(delivery, force=True)
        return journal


class SafetyJournal(LeakJournal):
    """Single writer shared by the reader, grouped poller and recovery service."""

    def __init__(self, store, records, delivery):
        super().__init__(store, records)
        self.lock = asyncio.Lock()
        self.delivery = delivery
        self.failed = False
        self.closed = False
        self._saved = self._snapshot()
        self._listeners = {}

    def listen(self, did, callback):
        self._listeners[did] = callback

    @property
    def blocked(self):
        return self.closed or self.failed or self.lock.locked() or self.delivery.reason is not None

    def unresolved(self, did):
        # Coordinator listeners can run during projection. Expose new alarms
        # immediately, but never publish a clear until the file is committed.
        return super().unresolved(did) or self._saved.get(did, {}).get("wet") is True

    def _preserve_alarms(self):
        for did, record in self._saved.items():
            if record["wet"] and not super().unresolved(did):
                self._records[did] = record.copy()

    @asynccontextmanager
    async def transaction(self):
        """A handler can fail after projecting a dry, before calling commit."""
        async with self.lock:
            try:
                yield
            except BaseException:
                self._preserve_alarms()
                raise

    def needs_review(self, did):
        return self.delivery.owner is not None or self.delivery.reason is not None or super().needs_review(did)

    def acknowledge(self):
        for did in self.incidents:
            self._resolve(did, self._records[did]["watermark"])

    def observe(self, did, value, timestamp=None, **kwargs):
        if self.delivery.reason or self.failed:
            kwargs["historical"] = True
        return super().observe(did, value, timestamp, **kwargs)

    async def commit(self, candidate=None, *, force=False):
        """Call under lock. Cancellation drains the writer before releasing ownership."""
        if self.closed:
            raise StorageFailure
        candidate = candidate or self.delivery
        if not force and not self.failed and not self._dirty and candidate == self.delivery:
            return
        task = asyncio.create_task(self._save(candidate))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except StorageFailure:
                break
        if cancelled:
            if not task.cancelled():
                task.exception()
            raise asyncio.CancelledError
        task.result()

    async def _save(self, candidate):
        snapshot = self._snapshot()
        changed = {did for did, record in snapshot.items() if self._saved.get(did) != record}
        try:
            await self._store.async_save(snapshot, candidate)
        except Exception:  # noqa: BLE001 - every serialization or I/O failure must block receipt
            # Keep all newly observed wet alarms and undo speculative clears.
            self._preserve_alarms()
            self.failed = True
            if not self.delivery.pending:
                self.delivery = replace(self.delivery, reason="storage_failure")
            _LOGGER.error("Aqara incident storage failed. Delivery and notifications are blocked")
            raise StorageFailure from None
        else:
            self._saved = snapshot
            self.delivery = candidate
            self.failed = self._dirty = False
        finally:
            for did in changed:
                if notify := self._listeners.get(did):
                    notify()

    async def async_flush(self):
        async with self.lock:
            await self.commit()
            self.closed = True
