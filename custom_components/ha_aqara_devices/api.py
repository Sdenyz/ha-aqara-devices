from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
import hashlib
import json
import logging
import time
import uuid
from typing import Any, Callable, Dict, Iterable

from aiohttp import ClientSession

from .child_devices import parse_monitoring_value
from .const import (
    AREAS,
    CONF_APP_ID,
    CONF_APP_KEY,
    CONF_KEY_ID,
    DEFAULT_ACCESS_TOKEN_VALIDITY,
    FP2_MODEL,
    FP2_RESOURCE_IDS,
    FP2_RESOURCE_KEY_MAP,
    FP300_MODEL,
    G3_MODELS,
    OPEN_API_PATH,
    TOKEN_REFRESH_REQUEST_MARGIN_SECONDS,
)
from .observations import ObservationSource, ResourceObservation, latest_by_resource, resource_observations
from .usage import UsageCounters
from .u200 import (
    U200_LOCK_ENDPOINT_ID,
    U200_LOCK_FUNCTION,
    U200_LOCK_STATE_LOCKED,
    U200_STATE_TRAITS,
    U200_TRAIT_SPEC_MAP,
    u200_trait_request,
)
_LOGGER = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _all_device_defs() -> tuple[dict[str, Any], ...]:
    from .binary_sensors import ALL_BINARY_SENSORS_DEF
    from .numbers import ALL_NUMBERS_DEF
    from .switches import ALL_SWITCHES_DEF

    return tuple(ALL_BINARY_SENSORS_DEF + ALL_SWITCHES_DEF + ALL_NUMBERS_DEF)


@lru_cache(maxsize=1)
def _bridge_runtime() -> dict[str, Any]:
    from .bridge_specs import FP2_GROUP_SPEC_MAPS, FP300_GROUP_SPEC_MAPS, coerce_spec_value, spec_state_key

    fp2_fast = list(FP2_GROUP_SPEC_MAPS["fast"])
    fp2_presence = list(FP2_GROUP_SPEC_MAPS["presence"])
    fp2_medium = list(FP2_GROUP_SPEC_MAPS["medium"])
    fp2_slow = list(FP2_GROUP_SPEC_MAPS["slow"])
    fp300_fast = list(FP300_GROUP_SPEC_MAPS["fast"])
    fp300_medium = list(FP300_GROUP_SPEC_MAPS["medium"])
    fp300_slow = list(FP300_GROUP_SPEC_MAPS["slow"])

    return {
        "FP2_GROUP_SPEC_MAPS": FP2_GROUP_SPEC_MAPS,
        "FP300_GROUP_SPEC_MAPS": FP300_GROUP_SPEC_MAPS,
        "coerce_spec_value": coerce_spec_value,
        "spec_state_key": spec_state_key,
        "FP2_FAST_RESOURCE_IDS": fp2_fast,
        "FP2_PRESENCE_RESOURCE_IDS": fp2_presence,
        "FP2_MEDIUM_RESOURCE_IDS": fp2_medium,
        "FP2_SLOW_RESOURCE_IDS": fp2_slow,
        "FP2_STATUS_RESOURCE_IDS": [*fp2_fast, *fp2_medium, *fp2_slow],
        "FP300_FAST_RESOURCE_IDS": fp300_fast,
        "FP300_MEDIUM_RESOURCE_IDS": fp300_medium,
        "FP300_SLOW_RESOURCE_IDS": fp300_slow,
    }


class AqaraAuthError(RuntimeError):
    """Raised when Aqara credentials are missing, expired, or rejected."""


class AqaraRateLimitError(RuntimeError):
    """The provider has rejected a request or its cooldown is still active."""


class ResourceQueryRejected(RuntimeError):
    """An explicit non-success resource query response."""

    def __init__(self, code: Any) -> None:
        self.code = str(code) if str(code).isascii() and str(code).isdecimal() else "unknown"
        super().__init__("Aqara resource query was rejected")


class AqaraApi:
    """Aqara Open API client."""

    def __init__(
        self,
        area: str,
        session: ClientSession,
        *,
        app_id: str,
        app_key: str,
        key_id: str,
        access_token: str | None = None,
        refresh_token: str | None = None,
        open_id: str | None = None,
        expires_at: float | None = None,
        auth_updated_callback: Callable[[dict[str, Any]], None] | None = None,
        usage: UsageCounters | None = None,
    ) -> None:
        area = (area or "OTHER").upper()
        if area not in AREAS:
            area = "OTHER"
        region = AREAS[area]
        if not str(app_id or "").strip() or not str(app_key or "").strip() or not str(key_id or "").strip():
            raise AqaraAuthError(
                f"Aqara developer credentials missing. Configure {CONF_APP_ID}, {CONF_APP_KEY}, and {CONF_KEY_ID}."
            )
        self._area = area
        self._server = region["server"]
        self._appid = str(app_id).strip()
        self._appkey = str(app_key).strip()
        self._keyid = str(key_id).strip()
        self._session = session
        self._usage = usage
        self._rate_limited_until = 0.0
        self._rate_limit_delay = 30
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._open_id = open_id
        self._expires_at = float(expires_at) if expires_at else None
        self._auth_updated_callback = auth_updated_callback
        self._refresh_lock = asyncio.Lock()
        self._request_slots = asyncio.Semaphore(4)
        self.last_request_ok: bool | None = None
        self._last_auth_ok: bool | None = None

    @property
    def access_token(self) -> str | None:
        return self._access_token

    @property
    def refresh_token_value(self) -> str | None:
        return self._refresh_token

    @property
    def open_id(self) -> str | None:
        return self._open_id

    @property
    def expires_at(self) -> float | None:
        return self._expires_at

    def export_auth(self) -> dict[str, Any]:
        return {
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "open_id": self._open_id,
            "expires_at": self._expires_at,
        }

    def set_auth(
        self,
        *,
        access_token: str | None,
        refresh_token: str | None,
        open_id: str | None,
        expires_in: str | int | None = None,
        expires_at: float | None = None,
    ) -> None:
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._open_id = open_id
        self._last_auth_ok = None
        if expires_at is not None:
            self._expires_at = float(expires_at)
        elif expires_in is None:
            self._expires_at = None
        else:
            try:
                self._expires_at = time.time() + int(expires_in)
            except (TypeError, ValueError):
                self._expires_at = None
        if self._auth_updated_callback is not None:
            self._auth_updated_callback(self.export_auth())

    def token_expiring_soon(self, margin_seconds: int = TOKEN_REFRESH_REQUEST_MARGIN_SECONDS) -> bool:
        if not self._access_token:
            return True
        if self._expires_at is None:
            return False
        return time.time() >= (self._expires_at - margin_seconds)

    @property
    def authentication_health(self) -> str:
        if self._last_auth_ok is False:
            return "rejected"
        if self.token_expiring_soon():
            return "refresh_due"
        return "accepted" if self._last_auth_ok else "unverified"

    def _sign(self, headers: dict[str, str]) -> str:
        sign_parts: list[str] = []
        access_token = headers.get("Accesstoken")
        if access_token:
            sign_parts.append(f"Accesstoken={access_token}")
        sign_parts.extend(
            [
                f"Appid={headers['Appid']}",
                f"Keyid={headers['Keyid']}",
                f"Nonce={headers['Nonce']}",
                f"Time={headers['Time']}",
            ]
        )
        source = "&".join(sign_parts) + self._appkey
        return hashlib.md5(source.lower().encode()).hexdigest()

    def _open_headers(self, access_token: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {
            "Appid": self._appid,
            "Keyid": self._keyid,
            "Nonce": uuid.uuid4().hex,
            "Time": str(int(time.time() * 1000)),
            "Lang": "en",
            "Content-Type": "application/json",
        }
        if access_token:
            headers["Accesstoken"] = access_token
        headers["Sign"] = self._sign(headers)
        return headers

    async def _decode_response(self, resp) -> Any:
        text = await resp.text()
        if not text:
            return {"code": resp.status, "message": "Empty response", "result": ""}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise RuntimeError("Aqara returned a non-JSON response") from None

    @staticmethod
    def _is_auth_error(data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        code = str(data.get("code", ""))
        if code in {"0", "708", "716", "1202"}:
            # Scene visibility/deletion errors are not token-expiry signals.
            return False
        if code in {"108", "401", "403", "1005", "1006", "1008", "1013"}:
            return True
        message = str(data.get("message") or "").lower()
        details = str(data.get("msgDetails") or data.get("messageDetail") or "").lower()
        auth_markers = ("token", "auth", "unauthorized", "expired")
        return any(marker in message or marker in details for marker in auth_markers)

    async def ensure_valid_access_token(self, margin_seconds: int = TOKEN_REFRESH_REQUEST_MARGIN_SECONDS) -> None:
        if self.token_expiring_soon(margin_seconds):
            await self.refresh_access_token()

    @staticmethod
    def _retry_after_seconds(value: str) -> float:
        if value.isascii() and value.isdecimal() and len(value) <= 9:
            return int(value)
        try:
            date = parsedate_to_datetime(value)
            return max(0, date.timestamp() - time.time()) if date.tzinfo else 0
        except (ValueError, TypeError, OverflowError):
            return 0

    async def _open_request(
        self,
        intent: str,
        data: Any,
        *,
        authenticated: bool,
        retry_on_auth: bool = True,
        retry_expired_only: bool = False,
        before_send: Callable[[], None] | None = None,
    ) -> Any:
        if self.rate_limited:
            raise AqaraRateLimitError("Aqara API rate-limit cooldown is active")
        access_token = None
        if authenticated:
            try:
                await self.ensure_valid_access_token()
            except AqaraAuthError:
                self._last_auth_ok = False
                raise
            if not self._access_token:
                self._last_auth_ok = False
                raise AqaraAuthError("Aqara access token missing")
            access_token = self._access_token

        body = json.dumps({"intent": intent, "data": data}, separators=(",", ":"))
        url = f"{self._server}{OPEN_API_PATH}"
        _LOGGER.debug(
            "Aqara Open API request: intent=%s authenticated=%s",
            intent,
            authenticated,
        )
        usage = self._usage
        day = None
        issued = False
        succeeded = rate_limited = False
        try:
            async with asyncio.timeout(15), self._request_slots:
                if self.rate_limited:
                    raise AqaraRateLimitError("Aqara API rate-limit cooldown is active")
                if before_send is not None:
                    before_send()
                if usage is not None:
                    day = usage.begin_http(intent)
                issued = True
                async with self._session.post(url, data=body, headers=self._open_headers(access_token)) as resp:
                    rate_limited = resp.status == 429
                    response_data = None if rate_limited else await self._decode_response(resp)
                    if rate_limited or (
                        isinstance(response_data, dict) and str(response_data.get("code")) == "429"
                    ):
                        retry_after = str(getattr(resp, "headers", {}).get("Retry-After", ""))
                        delay = self._retry_after_seconds(retry_after)
                        self._rate_limited_until = max(
                            self._rate_limited_until, time.monotonic() + max(delay, self._rate_limit_delay)
                        )
                        self._rate_limit_delay = min(self._rate_limit_delay * 2, 300)
                        raise AqaraRateLimitError("Aqara API rate limit reached")
                    code_ok = isinstance(response_data, dict) and str(response_data.get("code")) == "0"
                    succeeded = 200 <= resp.status < 300 and code_ok
                    if resp.status >= 500 or (code_ok and not succeeded):
                        raise RuntimeError("Aqara returned an unsuccessful HTTP status")
                    if not self.rate_limited:
                        self._rate_limit_delay = 30
        finally:
            if issued:
                self.last_request_ok = succeeded
            if usage is not None and day is not None:
                usage.finish_http(day, intent, succeeded=succeeded, rate_limited=rate_limited)
        if not isinstance(response_data, dict):
            raise RuntimeError("Aqara API returned an invalid response")
        _LOGGER.debug(
            "Aqara Open API response: intent=%s status=%s",
            intent,
            getattr(resp, "status", "unknown"),
        )

        auth_error = authenticated and self._is_auth_error(response_data)
        if authenticated and succeeded:
            self._last_auth_ok = True
        if auth_error:
            self._last_auth_ok = False
        if auth_error and retry_on_auth and (not retry_expired_only or str(response_data.get("code")) == "108"):
            _LOGGER.debug("Aqara Open API auth retry triggered for intent=%s", intent)
            await self.refresh_access_token(force=True, rejected_token=access_token)
            return await self._open_request(
                intent, data, authenticated=True, retry_on_auth=False, before_send=before_send,
            )

        if auth_error:
            raise AqaraAuthError(f"Aqara authentication failed for {intent}")

        return response_data

    async def request_auth_code(
        self,
        account: str,
        account_type: int = 0,
        access_token_validity: str = DEFAULT_ACCESS_TOKEN_VALIDITY,
    ) -> Any:
        return await self._open_request(
            "config.auth.getAuthCode",
            {
                "account": account,
                "accountType": account_type,
                "accessTokenValidity": access_token_validity,
            },
            authenticated=False,
        )

    async def exchange_auth_code(self, auth_code: str, account: str, account_type: int = 0) -> Any:
        data = await self._open_request(
            "config.auth.getToken",
            {
                "authCode": auth_code,
                "account": account,
                "accountType": account_type,
            },
            authenticated=False,
        )
        if str(data.get("code")) != "0":
            raise RuntimeError("Aqara token exchange failed")
        result = data.get("result") or {}
        self.set_auth(
            access_token=result.get("accessToken"),
            refresh_token=result.get("refreshToken"),
            open_id=result.get("openId"),
            expires_in=result.get("expiresIn"),
        )
        return data

    async def refresh_access_token(self, force: bool = False, *, rejected_token: str | None = None) -> Any:
        async with self._refresh_lock:
            if rejected_token is not None and rejected_token != self._access_token:
                return {"code": 0, "result": self.export_auth()}
            if not force and not self.token_expiring_soon():
                return {"code": 0, "result": self.export_auth()}
            if not self._refresh_token:
                raise AqaraAuthError("Aqara refresh token missing")
            data = await self._open_request(
                "config.auth.refreshToken",
                {"refreshToken": self._refresh_token},
                authenticated=False,
                retry_on_auth=False,
            )
            if str(data.get("code")) != "0":
                raise AqaraAuthError("Aqara refresh token failed")
            result = data.get("result") or {}
            self.set_auth(
                access_token=result.get("accessToken"),
                refresh_token=result.get("refreshToken") or self._refresh_token,
                open_id=result.get("openId") or self._open_id,
                expires_in=result.get("expiresIn"),
            )
            return data

    @property
    def rate_limited(self) -> bool:
        return time.monotonic() < self._rate_limited_until

    async def res_write(self, payload: dict, *, retry_on_auth: bool = False, before_send=None) -> Any:
        subject_id = payload["subjectId"]
        data = [
            {
                "subjectId": subject_id,
                "resources": [
                    {"resourceId": resource_id, "value": str(value)}
                    for resource_id, value in (payload.get("data") or {}).items()
                ],
            }
        ]
        return await self._open_request(
            "write.resource.device", data, authenticated=True, retry_on_auth=retry_on_auth, before_send=before_send,
        )

    async def res_query(self, payload: dict) -> Any:
        resources = []
        for item in payload.get("data") or []:
            resources.append(
                {
                    "subjectId": item["subjectId"],
                    "resourceIds": item.get("options") or item.get("resourceIds") or [],
                }
            )
        response = await self._open_request("query.resource.value", {"resources": resources}, authenticated=True)
        if (
            isinstance(response, dict)
            and str(response.get("code")) == "302"
            and str(response.get("msgDetails") or "").lower() == "all resource not open"
        ):
            fallback = await self._query_resources_individually(resources)
            if fallback is not None:
                return fallback
        return response

    async def _query_resources_individually(self, resources: list[dict[str, Any]]) -> Any | None:
        merged_items: list[dict[str, Any]] = []
        skipped: list[str] = []

        for resource in resources:
            subject_id = resource["subjectId"]
            for resource_id in resource.get("resourceIds") or []:
                single_response = await self._open_request(
                    "query.resource.value",
                    {"resources": [{"subjectId": subject_id, "resourceIds": [resource_id]}]},
                    authenticated=True,
                )
                if str(single_response.get("code")) == "0":
                    merged_items.extend(self._flatten_result_items(single_response))
                else:
                    skipped.append(str(resource_id))

        if not merged_items:
            if skipped:
                _LOGGER.debug("Aqara individual resource fallback skipped all resources: %s", skipped)
            return {
                "code": 0,
                "message": "Success",
                "msgDetails": "No open resources returned",
                "requestId": "fallback-individual-query",
                "result": [],
            }

        if skipped:
            _LOGGER.debug("Aqara individual resource fallback skipped resources: %s", skipped)

        return {
            "code": 0,
            "message": "Success",
            "msgDetails": None if not skipped else f"Skipped unopened resources: {', '.join(skipped)}",
            "requestId": "fallback-individual-query",
            "result": merged_items,
        }

    async def res_history(self, payload: dict) -> Any:
        data = {
            "subjectId": payload["subjectId"],
            "resourceIds": payload.get("resourceIds") or [],
            "startTime": payload.get("startTime", 1514736000000),
            "endTime": payload.get("endTime", int(time.time() * 1000)),
            "size": payload.get("size", 30),
            "scanId": payload.get("scanId", ""),
        }
        return await self._open_request("fetch.resource.history", data, authenticated=True)

    async def res_query_resource(self, payload: dict) -> Any:
        data_items = payload.get("data") or []
        translated = {
            "data": [
                {
                    "subjectId": item["subjectId"],
                    "options": item.get("options") or item.get("resourceIds") or [],
                }
                for item in data_items
            ]
        }
        return await self.res_query(translated)

    async def get_resource_observations(
        self, requested: dict[str, Iterable[str]]
    ) -> dict[str, dict[str, ResourceObservation]]:
        """Read one group without implicit fan-out or inferred cross-device identity."""
        resources = {
            did: list(dict.fromkeys(resource for resource in resource_ids if resource))
            for did, resource_ids in requested.items()
            if did
        }
        query = [
            {"subjectId": did, "resourceIds": resource_ids}
            for did, resource_ids in resources.items()
            if resource_ids
        ]
        if not query:
            return {}
        response = await self._open_request("query.resource.value", {"resources": query}, authenticated=True)
        if str(response.get("code")) != "0":
            raise ResourceQueryRejected(response.get("code"))
        observations = resource_observations(
            self._flatten_result_items(response),
            {did: set(resource_ids) for did, resource_ids in resources.items()},
            datetime.now(UTC),
            ObservationSource.POLL,
        )
        returned = latest_by_resource(observations)
        return {item["subjectId"]: returned.get(item["subjectId"], {}) for item in query}

    async def get_resource_values(self, did: str, resource_ids: Iterable[str]) -> dict[str, Any]:
        """Return scalar values for existing individual-read clients."""
        options = list(dict.fromkeys(str(resource_id) for resource_id in resource_ids if resource_id))
        if not options:
            return {}
        data = await self.res_query({"data": [{"options": options, "subjectId": did}]})
        if not isinstance(data, dict) or str(data.get("code")) != "0":
            raise RuntimeError("Aqara resource value query failed")
        observations = resource_observations(
            self._flatten_result_items(data), {did: set(options)}, datetime.now(UTC),
            ObservationSource.POLL, allow_unlabelled_single=True,
        )
        values = {
            rid: observation.value
            for rid, observation in latest_by_resource(observations).get(did, {}).items()
            if observation.valid
        }
        if not values:
            raise RuntimeError("Aqara resource value query returned no usable values")
        return values

    async def subscribe_resources(self, subscriptions: list[dict[str, Any]]) -> Any:
        data = {"resources": subscriptions}
        return await self._open_request("config.resource.subscribe", data, authenticated=True)

    async def unsubscribe_resources(self, subscriptions: list[dict[str, Any]]) -> Any:
        data = {"resources": subscriptions}
        return await self._open_request("config.resource.unsubscribe", data, authenticated=True)

    async def query_scenes_by_subject(self, did: str) -> dict:
        return await self._open_request(
            "query.scene.listBySubjectId", {"subjectId": did}, authenticated=True,
        )

    async def query_scene_detail(self, scene_id: str) -> dict:
        return await self._open_request(
            "query.scene.detail", {"sceneId": scene_id}, authenticated=True,
        )

    async def query_positions(self, page: int, size: int) -> dict:
        return await self._open_request(
            "query.position.info", {"pageNum": page, "pageSize": size}, authenticated=True,
        )

    async def query_position_detail(self, position_id: str) -> dict:
        return await self._open_request(
            "query.position.detail", {"positionIds": [position_id]}, authenticated=True,
        )

    async def query_action_catalog(self, model: str) -> dict:
        return await self._open_request("query.ifttt.action", {"models": [model]}, authenticated=True)

    async def query_scenes_by_position(self, position_id: str, page: int, size: int) -> dict:
        return await self._open_request(
            "query.scene.listByPositionId", {"positionId": position_id, "pageNum": page, "pageSize": size},
            authenticated=True,
        )

    async def create_notification_scene(self, position_id: str, name: str, action: dict, *, before_send) -> dict:
        return await self._open_request(
            "config.scene.create", {"name": name, "positionId": position_id, "action": [action]},
            authenticated=True, retry_expired_only=True, before_send=before_send,
        )

    async def run_notification_scene(self, scene_id: str, *, before_send) -> dict:
        return await self._open_request(
            "config.scene.run", {"sceneId": scene_id}, authenticated=True,
            retry_expired_only=True, before_send=before_send,
        )

    async def delete_notification_scene(self, scene_id: str, *, before_send) -> dict:
        return await self._open_request(
            "config.scene.delete", {"sceneId": scene_id}, authenticated=True,
            retry_expired_only=True, before_send=before_send,
        )

    async def query_device_sub_info(self, did: str) -> Any:
        return await self._open_request("query.device.subInfo", {"did": did}, authenticated=True)

    async def query_resource_info(self, model: str, resource_id: str | None = None) -> Any:
        data = {"model": model, "resourceId": resource_id if resource_id is not None else ""}
        return await self._open_request("query.resource.info", data, authenticated=True)

    async def query_resource_name(self, subject_ids: Iterable[str]) -> Any:
        return await self._open_request(
            "query.resource.name",
            {"subjectIds": list(subject_ids)},
            authenticated=True,
        )

    async def open_device_connect(self, did: str) -> Any:
        return await self._open_request("write.device.openConnect", {"did": did}, authenticated=True, retry_on_auth=False)

    async def close_device_connect(self, did: str) -> Any:
        return await self._open_request("write.device.closeConnect", {"did": did}, authenticated=True, retry_on_auth=False)

    async def query_device_support_gateway(self, model: str) -> Any:
        return await self._open_request("query.device.supportGateway", {"model": model}, authenticated=True)

    async def query_position_support_gateway(
        self,
        model: str,
        position_id: str | None = None,
        page_num: int = 1,
        page_size: int = 30,
    ) -> Any:
        data: dict[str, Any] = {
            "model": model,
            "pageNum": str(page_num),
            "pageSize": str(page_size),
        }
        if position_id:
            data["positionId"] = position_id
        return await self._open_request("query.position.supportGateway", data, authenticated=True)

    async def query_matter_device_config(self, dids: Iterable[str]) -> Any:
        return await self._open_request("spec.query.specdevice.config", {"dids": list(dids)}, authenticated=True)

    async def query_traits(self, traits: Iterable[dict[str, Any]]) -> Any:
        return await self._open_request("spec.query.trait", {"traits": list(traits)}, authenticated=True)

    async def write_traits(self, traits: Iterable[dict[str, Any]]) -> Any:
        return await self._open_request("spec.write.trait", {"traits": list(traits)}, authenticated=True, retry_on_auth=False)

    @staticmethod
    def _flatten_result_items(data: Any) -> list[dict]:
        raw_result = data.get("result", []) if isinstance(data, dict) else []
        if isinstance(raw_result, list):
            return [item for item in raw_result if isinstance(item, dict)]
        if isinstance(raw_result, dict):
            for key in ("attributes", "data", "list", "items", "result"):
                maybe = raw_result.get(key)
                if isinstance(maybe, list):
                    return [item for item in maybe if isinstance(item, dict)]
        return []

    @staticmethod
    def _attr_value_from_item(item: dict) -> Any:
        value = item.get("value")
        if isinstance(value, dict) and "value" in value:
            return value.get("value")
        return value

    @staticmethod
    def _parse_endpoint_id(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _coerce_u200_trait_value(spec: dict[str, Any], value: Any) -> Any:
        if value is None:
            return spec.get("default")

        value_type = spec.get("value_type")
        if value_type == "bool":
            if isinstance(value, bool):
                return value
            normalized = str(value).strip().lower()
            if normalized in {"1", "true", "on", "yes"}:
                return True
            if normalized in {"0", "false", "off", "no"}:
                return False
            return bool(value)
        if value_type == "float":
            try:
                return float(value)
            except (TypeError, ValueError):
                return spec.get("default")
        if value_type == "int":
            try:
                return int(float(value))
            except (TypeError, ValueError):
                return spec.get("default")
        return str(value)

    @staticmethod
    def _iter_matter_config_traits(data: Any) -> list[dict[str, Any]]:
        result = data.get("result") if isinstance(data, dict) else None
        devices = result.get("data") if isinstance(result, dict) else []
        if not isinstance(devices, list):
            return []

        items: list[dict[str, Any]] = []
        for device in devices:
            if not isinstance(device, dict):
                continue
            device_id = device.get("deviceId")
            for endpoint in device.get("endpoints") or []:
                if not isinstance(endpoint, dict):
                    continue
                endpoint_id = endpoint.get("endpointId")
                for function in endpoint.get("functions") or []:
                    if not isinstance(function, dict):
                        continue
                    function_code = function.get("functionCode")
                    for trait in function.get("traits") or []:
                        if not isinstance(trait, dict):
                            continue
                        items.append(
                            {
                                "deviceId": device_id,
                                "endpointId": endpoint_id,
                                "functionCode": function_code,
                                "traitCode": trait.get("traitCode"),
                                "value": trait.get("value"),
                                "time": trait.get("time"),
                            }
                        )
        return items

    def _map_u200_trait_items(self, did: str, items: Iterable[dict[str, Any]]) -> dict[str, Any]:
        state: dict[str, Any] = {spec["key"]: spec.get("default") for spec in U200_STATE_TRAITS}
        for item in items:
            device_id = item.get("deviceId")
            if device_id is not None and str(device_id) != did:
                continue

            endpoint_id = self._parse_endpoint_id(item.get("endpointId"))
            if endpoint_id is None:
                continue

            function_code = str(item.get("functionCode") or "")
            trait_code = str(item.get("traitCode") or "")
            spec = U200_TRAIT_SPEC_MAP.get((endpoint_id, function_code, trait_code))
            if spec is None:
                continue
            state[spec["key"]] = self._coerce_u200_trait_value(spec, self._attr_value_from_item(item))
        return state

    @staticmethod
    def _trait_write_success(data: Any) -> bool:
        if not isinstance(data, dict) or str(data.get("code")) != "0":
            return False
        items = AqaraApi._flatten_result_items(data)
        if not items:
            return True
        return all(str(item.get("code", 0)) == "0" for item in items)

    async def get_device_states(
        self,
        did: str,
        switch_defs: Iterable[Dict[str, Any]] | None = None,
    ) -> Dict[str, Any]:
        if switch_defs is None:
            switch_defs = _all_device_defs()
        standard_defs = [spec for spec in switch_defs if spec.get("api") and spec.get("queryable", True)]
        history_defs = [spec for spec in switch_defs if spec.get("history_resource")]
        result_map: Dict[str, Any] = {spec["inApp"]: spec.get("default", 0) for spec in switch_defs}

        if standard_defs:
            api_to_spec = {spec["api"]: spec for spec in standard_defs}
            payload = {
                "data": [
                    {
                        "options": list(api_to_spec.keys()),
                        "subjectId": did,
                    }
                ]
            }
            data = await self.res_query(payload)
            if str(data.get("code")) != "0":
                raise RuntimeError("Failed to query Aqara device states")
            _LOGGER.debug(
                "Aqara device states fetched: requested=%d returned=%d",
                len(api_to_spec),
                len(self._flatten_result_items(data)),
            )

            for item in self._flatten_result_items(data):
                key = str(item.get("resourceId") or item.get("attr") or "")
                val = self._attr_value_from_item(item)
                spec = api_to_spec.get(key)
                if not spec or item.get("subjectId") not in (None, "", did):
                    continue
                if str(item.get("statusCode", 0)) != "0":
                    continue
                bounds = spec.get("value_bounds")
                result_map[spec["inApp"]] = (
                    parse_monitoring_value(val, bounds)
                    if bounds is not None
                    else _bridge_runtime()["coerce_spec_value"](spec, val, apply_scale=True)
                )

        if history_defs:
            result_map.update(await self._history_states(did, history_defs))

        return result_map

    async def get_u200_state(self, did: str) -> dict[str, Any]:
        traits = [u200_trait_request(did, spec) for spec in U200_STATE_TRAITS]
        data = await self.query_traits(traits)
        if str(data.get("code")) != "0":
            raise RuntimeError("Failed to query U200 traits")

        items = self._flatten_result_items(data)
        if not items:
            config = await self.query_matter_device_config([did])
            if str(config.get("code")) != "0":
                raise RuntimeError("Failed to query U200 config")
            items = self._iter_matter_config_traits(config)

        return self._map_u200_trait_items(did, items)

    async def set_u200_locked(self, did: str, locked: bool) -> Any:
        lock_state_trait = {
            "endpoint_id": U200_LOCK_ENDPOINT_ID,
            "function_code": U200_LOCK_FUNCTION,
            "trait_code": "LockState",
        }
        target_value = U200_LOCK_STATE_LOCKED if locked else "2"
        response = await self.write_traits([u200_trait_request(did, lock_state_trait, target_value)])
        if self._trait_write_success(response):
            return response

        if not locked:
            remote_unlock_trait = {
                "endpoint_id": U200_LOCK_ENDPOINT_ID,
                "function_code": U200_LOCK_FUNCTION,
                "trait_code": "RemoteUnlock",
            }
            fallback = await self.write_traits([u200_trait_request(did, remote_unlock_trait, True)])
            if self._trait_write_success(fallback):
                return fallback
            raise RuntimeError("Failed to unlock U200")

        raise RuntimeError("Failed to lock U200")

    async def _history_states(self, did: str, specs: Iterable[Dict[str, Any]]) -> Dict[str, float]:
        spec_list = list(specs)
        history_map: Dict[str, float] = {}
        resource_ids = list({spec["history_resource"] for spec in spec_list})
        max_size = max((spec.get("history_size", 10) for spec in spec_list), default=10)
        payload = {
            "resourceIds": resource_ids,
            "scanId": "",
            "size": max_size,
            "startTime": 1514736000000,
            "subjectId": did,
        }

        data = await self.res_history(payload)
        if str(data.get("code")) != "0":
            raise RuntimeError("Failed to query Aqara device history")
        _LOGGER.debug(
            "Aqara history fetched: resources=%s items=%s",
            resource_ids,
            len(self._flatten_result_items(data)),
        )

        grouped: dict[str, list[ResourceObservation]] = {}
        for observation in resource_observations(
            self._flatten_result_items(data), {did: set(resource_ids)}, datetime.now(UTC),
            ObservationSource.HISTORY, allow_unlabelled_single=True,
        ):
            if observation.valid:
                grouped.setdefault(observation.resource_id, []).append(observation)

        for spec in spec_list:
            rid = spec["history_resource"]
            desired = str(spec.get("history_value"))
            for event in grouped.get(rid, []):
                value = str(event.value)
                if value != desired:
                    continue
                ts = event.source_timestamp
                try:
                    ts_val = float(ts)
                except (TypeError, ValueError):
                    _LOGGER.debug("Could not parse Aqara history timestamp for %s", spec["inApp"])
                    break
                if ts_val > 1_000_000_000_000:
                    ts_val = ts_val / 1000.0
                history_map[spec["inApp"]] = ts_val
                break

        return history_map

    async def get_devices(self) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        page_num = 1
        page_size = 50

        while True:
            data = await self._open_request(
                "query.device.info",
                {
                    "positionId": "",
                    "pageNum": page_num,
                    "pageSize": page_size,
                },
                authenticated=True,
            )
            if str(data.get("code")) != "0":
                raise RuntimeError("Failed to fetch Aqara devices")
            result = data.get("result") or {}
            page_devices = result.get("data") or []
            if not isinstance(page_devices, list):
                page_devices = []
            _LOGGER.debug(
                "Aqara devices page fetched: page=%s page_size=%s items=%s total=%s",
                page_num,
                page_size,
                len(page_devices),
                result.get("totalCount"),
            )
            devices.extend(device for device in page_devices if isinstance(device, dict))
            total_count = int(result.get("totalCount") or len(devices) or 0)
            if len(devices) >= total_count or not page_devices:
                break
            page_num += 1

        return devices

    async def get_devices_by_model(self, model: str) -> list[dict[str, Any]]:
        devices = await self.get_devices()
        return [d for d in devices if d.get("model") == model]

    async def get_cameras(self) -> list[dict[str, Any]]:
        devices = await self.get_devices()
        return [d for d in devices if d.get("model") in G3_MODELS]

    async def get_fp2_devices(self) -> list[dict[str, Any]]:
        return await self.get_devices_by_model(FP2_MODEL)

    async def _query_presence_status_attrs(
        self,
        did: str,
        attrs: Iterable[str],
        resource_specs: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        options = list(dict.fromkeys(attrs))
        if not options:
            return {}
        payload = {"data": [{"options": options, "subjectId": did}]}
        data = await self.res_query(payload)
        if str(data.get("code")) != "0":
            raise RuntimeError("Failed to query presence status")
        _LOGGER.debug(
            "Aqara presence status fetched: did=%s requested=%s returned=%s",
            did,
            options,
            [str(item.get("resourceId") or item.get("attr") or "") for item in self._flatten_result_items(data)],
        )
        if resource_specs:
            return self._map_resource_status(data, resource_specs, apply_scale=False)
        status: dict[str, Any] = {}
        for item in self._flatten_result_items(data):
            attr = str(item.get("resourceId") or item.get("attr") or "")
            if not attr:
                continue
            status[attr] = self._attr_value_from_item(item)
        return status

    @staticmethod
    def _merge_states(*parts: dict[str, Any]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for part in parts:
            merged.update(part)
        return merged

    def _map_resource_status(
        self,
        data: Any,
        resource_specs: dict[str, dict[str, Any]],
        *,
        apply_scale: bool,
    ) -> dict[str, Any]:
        runtime = _bridge_runtime()
        status: dict[str, Any] = {}
        for item in self._flatten_result_items(data):
            resource_id = str(item.get("resourceId") or item.get("attr") or "")
            spec = resource_specs.get(resource_id)
            if not spec:
                continue
            key = runtime["spec_state_key"](spec)
            if not key:
                continue
            status[key] = runtime["coerce_spec_value"](spec, self._attr_value_from_item(item), apply_scale=apply_scale)
        return status

    async def get_presence_core_state(self, did: str, model: str) -> dict[str, Any]:
        runtime = _bridge_runtime()
        if model == FP2_MODEL:
            return await self.get_fp2_full_state(did)
        if model == FP300_MODEL:
            return await self._query_presence_status_attrs(
                did,
                [
                    *runtime["FP300_FAST_RESOURCE_IDS"],
                    *runtime["FP300_MEDIUM_RESOURCE_IDS"],
                    *runtime["FP300_SLOW_RESOURCE_IDS"],
                ],
                {
                    **runtime["FP300_GROUP_SPEC_MAPS"]["fast"],
                    **runtime["FP300_GROUP_SPEC_MAPS"]["medium"],
                    **runtime["FP300_GROUP_SPEC_MAPS"]["slow"],
                },
            )
        raise RuntimeError(f"Unsupported presence model: {model}")

    async def get_presence_fast_state(self, did: str, model: str) -> dict[str, Any]:
        runtime = _bridge_runtime()
        if model == FP2_MODEL:
            return await self.get_fp2_status(did, runtime["FP2_FAST_RESOURCE_IDS"])
        if model == FP300_MODEL:
            return await self._query_presence_status_attrs(
                did,
                runtime["FP300_FAST_RESOURCE_IDS"],
                runtime["FP300_GROUP_SPEC_MAPS"]["fast"],
            )
        raise RuntimeError(f"Unsupported presence model: {model}")

    async def get_presence_medium_state(self, did: str, model: str) -> dict[str, Any]:
        runtime = _bridge_runtime()
        if model == FP2_MODEL:
            return await self.get_fp2_status(did, runtime["FP2_MEDIUM_RESOURCE_IDS"])
        if model == FP300_MODEL:
            return await self._query_presence_status_attrs(
                did,
                runtime["FP300_MEDIUM_RESOURCE_IDS"],
                runtime["FP300_GROUP_SPEC_MAPS"]["medium"],
            )
        raise RuntimeError(f"Unsupported presence model: {model}")

    async def get_presence_slow_state(self, did: str, model: str) -> dict[str, Any]:
        runtime = _bridge_runtime()
        if model == FP2_MODEL:
            status, settings = await asyncio.gather(
                self.get_fp2_status(did, runtime["FP2_SLOW_RESOURCE_IDS"]),
                self.get_fp2_settings(did),
            )
            return self._merge_states(status, settings)
        if model == FP300_MODEL:
            return await self._query_presence_status_attrs(
                did,
                runtime["FP300_SLOW_RESOURCE_IDS"],
                runtime["FP300_GROUP_SPEC_MAPS"]["slow"],
            )
        raise RuntimeError(f"Unsupported presence model: {model}")

    async def get_fp2_status(self, did: str, attrs: Iterable[str] | None = None) -> dict[str, Any]:
        runtime = _bridge_runtime()
        options = list(dict.fromkeys(attrs or runtime["FP2_STATUS_RESOURCE_IDS"]))
        resource_specs = {
            **runtime["FP2_GROUP_SPEC_MAPS"]["fast"],
            **runtime["FP2_GROUP_SPEC_MAPS"]["medium"],
            **runtime["FP2_GROUP_SPEC_MAPS"]["slow"],
        }
        return await self._query_presence_status_attrs(did, options, resource_specs)

    async def get_fp2_settings(self, did: str) -> dict[str, Any]:
        payload = {"data": [{"options": FP2_RESOURCE_IDS, "subjectId": did}]}
        data = await self.res_query_resource(payload)
        if str(data.get("code")) != "0":
            raise RuntimeError("Failed to query FP2 settings")
        _LOGGER.debug(
            "Aqara FP2 settings fetched: did=%s resources=%s returned=%s",
            did,
            FP2_RESOURCE_IDS,
            [str(item.get("resourceId") or item.get("attr") or "") for item in self._flatten_result_items(data)],
        )
        settings: dict[str, Any] = {}
        for item in self._flatten_result_items(data):
            rid = str(item.get("resourceId") or item.get("attr") or "")
            key = FP2_RESOURCE_KEY_MAP.get(rid)
            if not key:
                continue
            settings[key] = self._attr_value_from_item(item)
        return settings

    async def get_fp2_presence(self, did: str) -> dict[str, Any]:
        runtime = _bridge_runtime()
        return await self._query_presence_status_attrs(
            did,
            runtime["FP2_PRESENCE_RESOURCE_IDS"],
            runtime["FP2_GROUP_SPEC_MAPS"]["presence"],
        )

    async def get_fp2_full_state(self, did: str) -> dict[str, Any]:
        status, settings, presence = await asyncio.gather(
            self.get_fp2_status(did),
            self.get_fp2_settings(did),
            self.get_fp2_presence(did),
        )
        return self._merge_states(status, settings, presence)

    async def camera_operate(self, did: str, action: str) -> Dict[str, Any]:
        raise NotImplementedError(
            f"Open API camera operate is not implemented yet for {did} ({action})"
        )
