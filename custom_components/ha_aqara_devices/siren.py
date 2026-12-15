"""Opt-in native siren for explicit, bounded China M1S playback."""

from homeassistant.components.siren import (
    ATTR_DURATION,
    ATTR_TONE,
    ATTR_VOLUME_LEVEL,
    SirenEntity,
    SirenEntityFeature,
)
from homeassistant.exceptions import HomeAssistantError

from .actuators import SOUND_CHANNELS, AqaraActuatorEntity
from .child_devices import parse_monitoring_value
from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        AqaraM1SSiren(actuator)
        for actuator in data["actuators"].values()
        if actuator.enabled("alarm_play")
    ])


class AqaraM1SSiren(AqaraActuatorEntity, SirenEntity):
    def __init__(self, actuator):
        super().__init__(actuator, "alarm_play", "Alarm playback")
        features = SirenEntityFeature.TURN_ON
        for key, feature in (
            ("alarm_tone", SirenEntityFeature.TONES),
            ("alarm_volume", SirenEntityFeature.VOLUME_SET),
            ("alarm_duration", SirenEntityFeature.DURATION),
        ):
            if actuator.enabled(key):
                features |= feature
        self._attr_supported_features = features
        if features & SirenEntityFeature.TONES:
            self._attr_available_tones = {tone: str(tone) for tone in SOUND_CHANNELS["alarm"].tones}

    @property
    def is_on(self) -> bool | None:
        raw = (self.coordinator.data or {}).get(SOUND_CHANNELS["alarm"].status)
        status = parse_monitoring_value(raw, (0, 1))
        return None if status is None else bool(status)

    async def async_turn_on(self, **kwargs) -> None:
        await self.actuator.play(
            "alarm",
            tone=kwargs.get(ATTR_TONE),
            volume_level=kwargs.get(ATTR_VOLUME_LEVEL),
            duration=kwargs.get(ATTR_DURATION),
        )

    async def async_turn_off(self, **kwargs) -> None:
        raise HomeAssistantError("Aqara does not identify ownership of an active native alarm")
