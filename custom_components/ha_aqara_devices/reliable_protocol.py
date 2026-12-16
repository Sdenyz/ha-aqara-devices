"""BRIDGE-001 wire validation. A session position is never a durable receipt."""
from __future__ import annotations

import asyncio
import json
import math
import re
from dataclasses import dataclass
from typing import NamedTuple

MAX_FRAME = 256 * 1024
MAX_LONG = 2**63 - 1
GENERATION = frozenset({
    "bridge_start", "readiness_lost", "invalid_payload", "partial_message",
    "ingestion_failure", "journal_failure",
})
REENROLL = frozenset({"invalid_cursor", "wrong_stream", "future_cursor", "history_changed"})
GAPS = GENERATION | REENROLL | {"retention", "journal_unavailable"}
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_REDACT = {"13.42.85", "13.43.85", "13.44.85", "13.45.85", "13.46.85"}


class ProtocolError(ValueError):
    """No payload or endpoint information in errors."""


def require(condition):
    if not condition:
        raise ProtocolError("Invalid Bridge v2 message")


def number(value, maximum=MAX_LONG):
    require(type(value) is int and 0 <= value <= maximum)
    return value


def _uuid(value):
    require(isinstance(value, str) and _UUID.fullmatch(value))
    return value


class Checkpoint(NamedTuple):
    stream: str
    generation: str
    cursor: int
    witness: str

    @classmethod
    def parse(cls, raw):
        require(isinstance(raw, str) and len(raw) <= 130)
        fields = raw.split(":")
        require(len(fields) == 4)
        stream, generation, cursor, witness = fields
        require(re.fullmatch(r"0|[1-9][0-9]{0,18}", cursor))
        return cls(_uuid(stream), _uuid(generation), number(int(cursor)), _uuid(witness))


def _object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _finite(value):
    result = float(value)
    require(math.isfinite(result))
    return result


def decode(raw):
    require(len(raw) <= MAX_FRAME)
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_float=_finite, parse_constant=_finite)
    require(isinstance(obj, dict) and number(obj.get("version")) == 2)
    return obj


def health(raw):
    obj = decode(raw)
    bridge, journal = obj.get("bridge"), obj.get("journal")
    require(isinstance(bridge, dict) and isinstance(journal, dict))
    for record, key in ((bridge, "rocketmqStarted"), (obj, "connected"), (journal, "available"),
                        (journal, "writable"), (obj, "degraded")):
        require(type(record.get(key)) is bool)
    return (
        bridge["rocketmqStarted"] and obj["connected"] and bridge.get("status") == "up" and not obj["degraded"],
        journal["available"], journal["writable"],
    )


async def read_frame(content, timeout):
    """Bound the entire frame, even if a peer trickles bytes or comment lines."""
    fields = {}
    size = 0
    async with asyncio.timeout(timeout):
        async for line in content:
            size += len(line)
            require(size <= MAX_FRAME and line.endswith(b"\n"))
            line = line[:-1].removesuffix(b"\r")
            if not line:
                require("event" in fields and "data" in fields)
                return fields["event"].decode("ascii"), fields.get("id", b"").decode("ascii"), decode(fields["data"])
            field, sep, value = line.partition(b":")
            key = field.decode("ascii")
            require(sep and key in ("event", "id", "data") and key not in fields and b"\r" not in value)
            value = value.removeprefix(b" ")
            require(value)
            fields[key] = value
    if size:
        raise ProtocolError("Truncated Bridge frame")
    raise EOFError


def _text(value):
    require(isinstance(value, str) and value.strip() and len(value.encode("utf-16-le")) <= 512)


def _report(report):
    require(isinstance(report, dict) and report.get("type") in ("resource_report", "spec_report"))
    require(set(report) <= {"type", "subjectId", "resourceId", "value", "time", "msgId", "redacted"})
    _text(report.get("subjectId"))
    _text(report.get("resourceId"))
    if report.get("msgId") is not None:
        _text(report["msgId"])
    number(report.get("time"))
    rid = report["resourceId"].lower()
    sensitive = rid in _REDACT or any(s in rid for s in ("credential", "password", "userid", "pincode", "fingerprint"))
    require(report.get("redacted") is sensitive)
    value = report.get("value")
    if sensitive:
        require(value is None)
    elif report["type"] == "resource_report":
        require(isinstance(value, str) and value.strip())
    else:
        require(value is not None)
    # Reject lone surrogate escapes in any projected string, including traits.
    require(len(json.dumps(report, ensure_ascii=False).encode()) <= 16_384)


@dataclass(frozen=True)
class Frame:
    kind: str
    ready: bool
    warning: bool
    latest: int
    cut: int | None
    reason: str | None
    resume: str | None
    rows: tuple
    duplicate: bool = False


class Session:
    """One HTTP response with one fixed inclusive replay cut."""

    def __init__(self, requested: str | None):
        self.after = requested
        self.cut = None
        self.latest = 0
        self.oldest = 1
        self.terminal = False
        self.last_page = None

    def accept(self, kind, event_id, obj) -> Frame:
        require(not self.terminal and kind in ("hello", "heartbeat", "gap", "replay", "live"))
        require(isinstance(obj, dict) and number(obj.get("version")) == 2)
        ready, warning = obj.get("brokerReady"), obj.get("recoveryRequired")
        require(type(ready) is bool and type(warning) is bool and (ready or warning))
        journal, cut = obj.get("journal"), obj.get("replayThrough")
        reason, resume = obj.get("reason"), obj.get("resumeFrom")
        data = kind in ("replay", "live")
        require(bool(event_id) == data and ("events" in obj) == data)
        require(set(obj) <= {"version", "brokerReady", "recoveryRequired", "journal",
                             "replayThrough", "reason", "resumeFrom", "events"})
        if cut is not None:
            number(cut)
        if kind == "gap" and reason == "journal_unavailable":
            require(warning and resume is None and cut == self.cut)
            self.terminal = True
            return Frame(kind, ready, True, self.latest, cut, reason, None, ())
        require(isinstance(journal, dict))
        identity = (_uuid(journal.get("streamId")), _uuid(journal.get("generation")))
        latest = number(journal.get("latest"))
        oldest = number(journal.get("oldest"))
        require(1 <= oldest <= latest + 1)
        prior = Checkpoint.parse(self.after) if self.after else None

        if kind == "gap":
            require(warning and isinstance(reason, str) and reason in GAPS and cut == self.cut)
            offered = Checkpoint.parse(resume)
            require(offered[:2] == identity and oldest - 1 <= offered.cursor <= latest)
            if reason in GENERATION:
                require(prior and offered.stream == prior.stream and offered.generation != prior.generation
                        and offered.cursor == prior.cursor and offered.witness == prior.witness)
            else:
                require(offered.cursor == oldest - 1)
                if reason == "retention":
                    require(oldest > 1 and (prior is None or (
                        prior.stream == offered.stream and prior.cursor < offered.cursor)))
                else:
                    require(prior is not None)
                    if reason == "wrong_stream":
                        require(prior.stream != offered.stream)
                    if reason == "future_cursor":
                        require(prior.stream == offered.stream and prior.cursor > latest)
                    if reason == "history_changed":
                        require(prior.stream == offered.stream and oldest - 1 <= prior.cursor <= latest)
                        require(prior.cursor != offered.cursor or prior.witness != offered.witness)
            self.terminal = True
            return Frame(kind, ready, warning, latest, cut, reason, resume, ())

        require(latest >= self.latest and oldest >= self.oldest)
        self.latest, self.oldest = latest, oldest
        if kind == "hello":
            require(self.cut is None and cut == latest)
            boundary = Checkpoint.parse(resume)
            require(boundary[:2] == identity and oldest - 1 <= boundary.cursor <= latest)
            if prior is None:
                require(reason == "bootstrap" and warning and boundary.cursor == 0)
            else:
                require(reason is None and resume == self.after)
            self.cut, self.after = cut, resume
            return Frame(kind, ready, warning, latest, cut, reason, resume, ())

        require(self.cut is not None and cut == self.cut and prior and prior[:2] == identity)
        require(reason is None and resume is None and prior.cursor >= oldest - 1)
        if kind == "heartbeat":
            require(prior.cursor == latest)
            return Frame(kind, ready, warning, latest, cut, None, None, ())

        rows = obj["events"]
        require(isinstance(rows, list) and 1 <= len(rows) <= 16)
        if self.last_page == (kind, event_id, rows):
            return Frame(kind, ready, warning, latest, cut, None, None, tuple(rows), True)
        witnesses = {prior.witness}
        for index, row in enumerate(rows, 1):
            require(isinstance(row, dict) and set(row) == {
                "cursor", "checkpoint", "item", "receivedAt", "retries", "event",
            })
            cursor = number(row["cursor"])
            token = Checkpoint.parse(row["checkpoint"])
            require(token[:2] == identity and token.cursor == cursor == prior.cursor + index <= latest)
            require(token.witness not in witnesses and (cursor <= cut) == (kind == "replay"))
            witnesses.add(token.witness)
            number(row["item"], 255)
            number(row["receivedAt"])
            number(row["retries"], 2**31 - 1)
            _report(row["event"])
        require(event_id == rows[-1]["checkpoint"])
        self.after = event_id
        self.last_page = (kind, event_id, rows)
        return Frame(kind, ready, warning, latest, cut, None, None, tuple(rows))
