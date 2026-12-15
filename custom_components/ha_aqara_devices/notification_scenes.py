"""Aqara v3 wire format for one immediate M1S ringtone action."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .audio import BUILTIN_RINGTONES, CUSTOM_RINGTONES
from .const import M1S_CN_MODEL

DELETED_OR_DENIED_CODES = {"708", "716", "1202"}
SCENE_NOTIFICATION_CAPABILITY = "scene_notification"
CONF_SCENE_CACHE_LIMIT = "scene_cache_limit"
CONF_SCENE_VALIDATION_SECONDS = "scene_validation_seconds"
DEFAULT_SCENE_LIMIT = 8
MAX_SCENE_LIMIT = 24
DEFAULT_VALIDATION_SECONDS = 0
MAX_VALIDATION_SECONDS = 300

_ACTIONS = {
    "builtin": ("AD.lumi.gateway.music", "PD.musicIndex", BUILTIN_RINGTONES),
    "custom": ("AD.customize_music", "PD.CustomizeMusic", CUSTOM_RINGTONES),
}
_SCENE_FIELDS = {
    "sceneId", "name", "sceneName", "positionId", "action", "localize", "description",
    "createTime", "updateTime", "modifyTime", "icon", "iconUrl",
}
_ACTION_FIELDS = {"subjectId", "actionDefinitionId", "params", "delayTime", "delayTimeUnit"}
_ACTION_METADATA_FIELDS = {"model", "actionName"}
_PARAM_FIELDS = {"paramId", "paramType", "paramUnit", "value"}


def aqara_id(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable() and value.strip() == value:
        return value
    return None


def response_code(response: object) -> str:
    if isinstance(response, dict) and type(value := response.get("code")) in (int, str):
        code = str(value)
        if code.isascii() and code.isdecimal():
            return code
    return ""


def result_rows(response: dict) -> list | None:
    result = response.get("result")
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        return next((result[key] for key in ("data", "scenes", "list") if isinstance(result.get(key), list)), None)
    return None


def digest(parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class NotificationSound:
    """A bounded, canonical notification definition."""

    kind: str
    audio_id: int
    volume: int

    def __post_init__(self) -> None:
        if (
            self.kind not in _ACTIONS or type(self.audio_id) is not int
            or self.audio_id not in _ACTIONS[self.kind][2]
            or type(self.volume) is not int or not 0 <= self.volume <= 100
        ):
            raise ValueError("Invalid notification sound")

    @property
    def action_id(self) -> str:
        return _ACTIONS[self.kind][0]

    def action(self, hub_id: str) -> dict:
        return {
            "subjectId": hub_id,
            "actionDefinitionId": self.action_id,
            "params": [
                {"paramId": _ACTIONS[self.kind][1], "paramType": "0", "paramUnit": "", "value": str(self.audio_id)},
                {"paramId": "PD.vol", "paramType": "1", "paramUnit": "%", "value": str(self.volume)},
            ],
        }

    def fingerprint(self, hub_id: str) -> str:
        return digest(self.action(hub_id))

    def matches_detail(
        self, detail: object, hub_id: str, position_id: str, scene_id: str, *, creation_name: str | None,
    ) -> bool:
        """Match the scene identity and action. The caller handles omitted position evidence."""
        if not isinstance(detail, dict) or detail.keys() - _SCENE_FIELDS:
            return False
        if detail.get("sceneId") != scene_id or detail.get("positionId", position_id) != position_id:
            return False
        if creation_name is not None and any(
            detail.get(field, creation_name) != creation_name for field in ("name", "sceneName")
        ):
            return False
        if creation_name is not None and not ({"name", "sceneName"} & detail.keys()):
            return False
        actions = detail.get("action")
        if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
            return False
        action = actions[0]
        if (
            action.keys() - _ACTION_FIELDS - _ACTION_METADATA_FIELDS
            or action.get("subjectId") != hub_id
            or action.get("actionDefinitionId") != self.action_id
            or action.get("model", M1S_CN_MODEL) != M1S_CN_MODEL
            or not isinstance(action.get("actionName", ""), str)
        ):
            return False
        delay = action.get("delayTime")
        if delay is not None and (type(delay) not in (int, str) or delay not in ("", "0", 0)):
            return False
        unit = action.get("delayTimeUnit")
        if unit is not None and (type(unit) not in (int, str) or (unit != "" and delay not in ("0", 0))):
            return False
        params = action.get("params")
        if not isinstance(params, list) or len(params) != 2:
            return False
        expected = {param["paramId"]: param for param in self.action(hub_id)["params"]}
        if self.kind == "custom":
            # Aqara returns type 0 for custom volume in detail. Creation and
            # the stored action fingerprint use the request's type 1.
            expected["PD.vol"]["paramType"] = "0"
        for param in params:
            if not isinstance(param, dict) or param.keys() != _PARAM_FIELDS:
                return False
            param_id = param.get("paramId")
            if not isinstance(param_id, str) or (required := expected.pop(param_id, None)) is None:
                return False
            # The API has returned numeric scalars in both JSON number and string form.
            for key in ("paramType", "value"):
                if type(param[key]) not in (str, int) or str(param[key]) != required[key]:
                    return False
            if param["paramUnit"] != required["paramUnit"]:
                return False
        return not expected


def catalog_has_action(result: object, model: str, action_id: str) -> bool:
    """Read an advertised definition from the response to a one-model query."""
    pending = [result]
    for _ in range(2048):
        if not pending:
            break
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node[:256]))
        elif isinstance(node, dict) and node.get("model", model) == model:
            if any(node.get(key) == action_id for key in ("actionDefinitionId", "definitionId", "id")):
                return True
            if isinstance(node.get(action_id), dict):
                return True
            pending.extend(value for value in node.values() if isinstance(value, (dict, list)))
    return False


def scene_option(options, key: str, default: int, minimum: int, maximum: int) -> int:
    value = options.get(key)
    return value if type(value) is int and minimum <= value <= maximum else default
