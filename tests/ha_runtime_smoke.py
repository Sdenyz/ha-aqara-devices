"""Check HA integration contracts offline without configuring real devices."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

from awesomeversion import AwesomeVersion
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from homeassistant.components.siren import SirenEntityFeature
from homeassistant.components.cover import CoverEntityFeature

from custom_components.ha_aqara_devices.actuators import (
    C3_MODEL, CONF_COMMISSIONED_ACTUATORS, M1S_CN_MODEL, AqaraActuator,
)
from custom_components.ha_aqara_devices.button import AqaraPlaybackButton
from custom_components.ha_aqara_devices.child_devices import build_child_entity_specs
from custom_components.ha_aqara_devices.cover import AqaraC3Cover
from custom_components.ha_aqara_devices.monitored import MonitoredCoordinator
from custom_components.ha_aqara_devices.number import AqaraCommissionedNumber
from custom_components.ha_aqara_devices.options_flow import OptionsFlowHandler
from custom_components.ha_aqara_devices.select import AqaraCommissionedTone
from custom_components.ha_aqara_devices.siren import AqaraM1SSiren

async def main():
    logger = logging.getLogger(__name__)
    hass = HomeAssistant("/tmp")
    api = SimpleNamespace(get_resource_values=AsyncMock(return_value={"1.1.85": 30}), res_write=AsyncMock())
    curtain = {"did": "curtain", "model": C3_MODEL, "parentDid": "hub"}
    specs = build_child_entity_specs([curtain], {})
    coordinator = MonitoredCoordinator(hass, logger, "curtain", api, "curtain", ["1.1.85"], specs)
    curtain_caps = {"curtain": {"model": C3_MODEL, "capabilities": ["cover_stop", "curtain_speed"]}}
    entry = SimpleNamespace(options={CONF_COMMISSIONED_ACTUATORS: curtain_caps})
    controller = AqaraActuator(api, curtain, entry, coordinator)
    cover = AqaraC3Cover(coordinator, curtain, controller)
    assert cover.supported_features == CoverEntityFeature.STOP
    assert AqaraCommissionedNumber(controller, "curtain_speed").native_max_value == 100
    await coordinator.async_refresh()
    assert coordinator.update_interval is None and cover.current_cover_position == 30

    device = {"did": "hub", "model": M1S_CN_MODEL}
    hub_caps = {"hub": {"model": M1S_CN_MODEL, "capabilities": ["alarm_play", "alarm_tone", "music_play"]}}
    entry = SimpleNamespace(options={CONF_COMMISSIONED_ACTUATORS: hub_caps})
    controller = AqaraActuator(api, device, entry, coordinator)
    siren = AqaraM1SSiren(controller)
    assert siren.supported_features == SirenEntityFeature.TURN_ON | SirenEntityFeature.TONES
    assert list(siren.available_tones) == list(range(9))
    assert AqaraCommissionedTone(controller, "alarm_tone").options == list("012345678")
    assert AqaraPlaybackButton(controller, "music").unique_id.endswith("_ha08_music_play")
    selector = SelectSelector(SelectSelectorConfig(
        options=[{"value": "cover_stop", "label": "Stop"}], multiple=True,
    ))
    assert selector(["cover_stop"]) == ["cover_stop"]
    assert OptionsFlowHandler()
    assert AwesomeVersion("1.5.3-dev.4") > AwesomeVersion("1.5.3-dev.3")
    api.res_write.assert_not_awaited()
    print(f"Home Assistant {__version__}: platform features, poll, options validation and no startup writes passed")

asyncio.run(main())
