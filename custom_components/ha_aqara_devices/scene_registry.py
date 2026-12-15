"""Private notification scene records and durable mutation reservations."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from .notification_scenes import MAX_SCENE_LIMIT, NotificationSound, aqara_id, digest

REGISTRY_VERSION = 1
_OWNERSHIP = {"pending", "owned", "adopted", "recovered"}
_STATES = {"pending_create", "unvalidated", "valid", "invalid", "unavailable", "pending_delete"}


class SceneRegistryError(RuntimeError):
    """A private registry could not be read or durably committed."""


class SceneLimitError(SceneRegistryError):
    """The configured record or scene limit prevents an additional registration."""


def registry_scope(data) -> str | None:
    """Bind scenes to an Aqara account, developer application and region."""
    identity = data.get("open_id") or data.get("account")
    parts = (data.get("area"), data.get("app_id"), identity)
    if all(isinstance(value, str) and value.strip() for value in parts):
        return digest([parts[0].strip().upper(), parts[1].strip(), identity.strip()])
    return None


@dataclass(frozen=True, slots=True)
class SceneRecord:
    hub_id: str
    position_id: str
    sound: NotificationSound
    fingerprint: str
    scene_id: str | None
    creation_name: str | None
    ownership: str
    state: str
    last_validated: str | None = None

    def __post_init__(self) -> None:
        if (
            aqara_id(self.hub_id) is None or aqara_id(self.position_id) is None
            or self.fingerprint != self.sound.fingerprint(self.hub_id)
            or self.state not in _STATES or self.ownership not in _OWNERSHIP
            or (self.last_validated is not None and not isinstance(self.last_validated, str))
            or (self.ownership != "adopted" and aqara_id(self.creation_name) is None)
        ):
            raise ValueError("Invalid notification scene record")
        if self.ownership == "pending":
            if self.state != "pending_create" or self.scene_id is not None:
                raise ValueError("Invalid scene creation reservation")
        elif self.state == "pending_create" or aqara_id(self.scene_id) is None or (
            self.state == "pending_delete" and self.ownership != "owned"
        ):
            raise ValueError("Invalid registered scene")

    @property
    def key(self) -> tuple[str, str, NotificationSound]:
        return self.hub_id, self.position_id, self.sound

    def public_metadata(self) -> dict:
        return {
            "scene_id": self.scene_id, "creation_name": self.creation_name,
            "audio_type": self.sound.kind, "ringtone_id": self.sound.audio_id, "volume": self.sound.volume,
            "ownership": self.ownership, "state": self.state, "last_validated": self.last_validated,
        }


def _read_registry(path: Path, scope: str) -> dict:
    try:
        with path.open(encoding="utf-8") as file:
            document = json.load(file)
    except FileNotFoundError:
        # dev.4 has no scene registry. Grant migration is deliberately independent.
        return {}
    if not isinstance(document, dict) or document.get("version") != REGISTRY_VERSION or document.get("scope") != scope:
        raise ValueError("Unsupported scene registry")
    raw_records = document.get("records")
    if not isinstance(raw_records, list) or len(raw_records) > MAX_SCENE_LIMIT:
        raise ValueError("Invalid scene registry size")
    records = {}
    scene_ids = set()
    for row in raw_records:
        fields = dict(row)
        fields["sound"] = NotificationSound(**fields["sound"])
        record = SceneRecord(**fields)
        if record.key in records or record.scene_id in scene_ids:
            raise ValueError("Duplicate scene registry identity")
        records[record.key] = record
        if record.scene_id is not None:
            scene_ids.add(record.scene_id)
    return records


def _write_registry(path: Path, scope: str, records: dict) -> None:
    """Propagate write errors before a scene mutation can be dispatched."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump({"version": REGISTRY_VERSION, "scope": scope, "records": [asdict(row) for row in records.values()]}, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class SceneRegistry:
    """Serialize narrow updates and persist them atomically before remote mutations."""

    def __init__(self, path: Path, scope: str, executor) -> None:
        self._path = path
        self.scope = scope
        self._executor = executor
        self._lock = asyncio.Lock()
        self._records: dict[tuple[str, str, NotificationSound], SceneRecord] = {}
        self.available = False

    async def async_load(self) -> None:
        try:
            self._records = await self._executor(_read_registry, self._path, self.scope)
        except (OSError, ValueError, TypeError, KeyError):
            return
        self.available = True

    def get(self, key: tuple[str, str, NotificationSound]) -> SceneRecord | None:
        return self._records.get(key)

    def records(self) -> tuple[SceneRecord, ...]:
        return tuple(self._records.values())

    async def async_update(self, previous: SceneRecord | None, replacement: SceneRecord | None, *, limit: int) -> None:
        """Finish the disk transaction even if the service caller disconnects."""
        task = asyncio.create_task(self._async_update(previous, replacement, limit))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def _async_update(self, previous: SceneRecord | None, replacement: SceneRecord | None, limit: int) -> None:
        record = replacement or previous
        if record is None or (previous is not None and previous.key != record.key):
            raise SceneRegistryError("Invalid notification registry update")
        async with self._lock:
            if not self.available or self._records.get(record.key) != previous:
                raise SceneRegistryError("Notification scene registry is unavailable or has changed")
            if previous is None and len(self._records) >= limit:
                raise SceneLimitError("The notification scene limit has been reached")
            updated = self._records.copy()
            if replacement is None:
                updated.pop(record.key)
            else:
                if replacement.scene_id is not None and any(
                    row.scene_id == replacement.scene_id for key, row in updated.items() if key != record.key
                ):
                    raise SceneRegistryError("Aqara scene is already registered")
                updated[record.key] = replacement
            try:
                await self._executor(_write_registry, self._path, self.scope, updated)
            except (OSError, ValueError, TypeError):
                raise SceneRegistryError("Could not save the notification scene registry") from None
            self._records = updated
