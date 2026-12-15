"""Permission-bounded Aqara scene metadata, with no mutation or execution path."""

from __future__ import annotations

from homeassistant.exceptions import HomeAssistantError


def _scene_metadata(row) -> dict[str, str] | None:
    if not isinstance(row, dict):
        return None
    scene_id = row.get("sceneId")
    if not isinstance(scene_id, str) or not 0 < len(scene_id) <= 128:
        return None
    name = row.get("sceneName") or row.get("name")
    return {"scene_id": scene_id, "name": name[:160] if isinstance(name, str) else ""}


async def read_scene_metadata(api, did: str, scene_id: str | None = None) -> dict:
    """List a subject's visible scenes, optionally requesting a visible scene's details."""
    try:
        response = await api.query_scenes_by_subject(did)
    except Exception:
        raise HomeAssistantError("Aqara scene discovery did not complete") from None
    if str(response.get("code")) != "0":
        raise HomeAssistantError("Aqara did not authorize or complete scene discovery")
    rows = response.get("result")
    if isinstance(rows, dict):
        rows = next((rows[key] for key in ("data", "scenes", "list") if isinstance(rows.get(key), list)), None)
    if not isinstance(rows, list):
        raise HomeAssistantError("Aqara returned an unrecognized scene list")

    scenes = {}
    for row in rows:
        if (item := _scene_metadata(row)) is not None:
            scenes[item["scene_id"]] = item
    if scene_id is None:
        return {"scenes": list(scenes.values())}
    if scene_id not in scenes:
        raise HomeAssistantError("The selected scene is not visible for this Aqara device")
    try:
        detail = await api.query_scene_detail(scene_id)
    except Exception:
        raise HomeAssistantError("Aqara scene details could not be read") from None
    code = str(detail.get("code"))
    if code == "708":
        return {"scene": scenes[scene_id], "detail_status": "deleted_or_not_authorized"}
    if code != "0":
        raise HomeAssistantError("Aqara did not authorize or complete the scene detail query")
    expanded = _scene_metadata(detail.get("result"))
    return {
        "scene": expanded if expanded and expanded["scene_id"] == scene_id else scenes[scene_id],
        "detail_status": "available",
    }
