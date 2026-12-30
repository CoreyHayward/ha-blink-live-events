"""Auto-resetting binary sensors for Blink camera motion and doorbell presses."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import BlinkLiveEventsConfigEntry
from .const import (
    BINARY_SENSOR_AUTO_OFF_SECONDS,
    CLASSIFICATION_DOORBELL,
    CLASSIFICATION_MOTION,
    CONF_CAMERA_ID,
    DOMAIN,
    SIGNAL_CAMERA_EVENT,
)


class BlinkCameraBinarySensor(BinarySensorEntity):
    """Auto-resetting binary sensor for a specific Blink camera or doorbell."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        camera_info: dict[str, Any],
        classification: str,
    ) -> None:
        """Initialize the per-camera binary sensor."""
        self._camera_id = camera_info["camera_id"]
        self._classification = classification
        self._attr_is_on = False
        self._attr_extra_state_attributes: dict[str, Any] = {}
        self._unsub_reset: CALLBACK_TYPE | None = None
        self._attr_unique_id = f"{self._camera_id}_{classification}_binary"

        if classification == CLASSIFICATION_DOORBELL:
            # A press is a short pulse, not an occupancy measurement.
            self._attr_translation_key = "doorbell"
        else:
            self._attr_device_class = BinarySensorDeviceClass.MOTION
            self._attr_translation_key = "camera_motion"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._camera_id)},
            name=camera_info.get("name") or f"Blink Camera {self._camera_id}",
            manufacturer="Blink",
            model="Video Doorbell" if camera_info.get("is_doorbell") else "Camera",
        )

    pending: dict[str, Any] | None = None
    ready = False

    async def async_added_to_hass(self) -> None:
        """Deliver an event that arrived while the sensor was being added."""
        await super().async_added_to_hass()
        self.ready = True
        if self.pending is not None:
            self.handle_push(self.pending)
            self.pending = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel any pending auto-off timer on removal."""
        self.ready = False
        if self._unsub_reset is not None:
            self._unsub_reset()
            self._unsub_reset = None
        await super().async_will_remove_from_hass()

    @callback
    def handle_push(self, event_data: dict[str, Any]) -> None:
        """Turn on the sensor and schedule auto-off reset."""
        if event_data.get("classification") != self._classification:
            return

        if self._unsub_reset is not None:
            self._unsub_reset()
            self._unsub_reset = None

        self._attr_is_on = True
        self._attr_extra_state_attributes = {
            key: value
            for key, value in event_data.items()
            if key not in {"ha_event_type", "schema_version", "source"}
        }
        self.async_write_ha_state()

        @callback
        def _turn_off(_now: datetime) -> None:
            self._unsub_reset = None
            self._attr_is_on = False
            self.async_write_ha_state()

        self._unsub_reset = async_call_later(
            self.hass, BINARY_SENSOR_AUTO_OFF_SECONDS, _turn_off
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BlinkLiveEventsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors for one added camera."""
    camera_id = entry.data[CONF_CAMERA_ID]
    sensors: dict[str, BlinkCameraBinarySensor] = {}

    @callback
    def _add_missing() -> None:
        wanted = [CLASSIFICATION_MOTION]
        if entry.data.get("is_doorbell"):
            wanted.append(CLASSIFICATION_DOORBELL)
        new = {
            c: BlinkCameraBinarySensor(dict(entry.data), c)
            for c in wanted
            if c not in sensors
        }
        if new:
            sensors.update(new)
            async_add_entities(new.values())

    @callback
    def _on_camera_event(event_data: dict[str, Any]) -> None:
        _add_missing()
        sensor = sensors.get(event_data["classification"])
        if sensor is None:
            return
        if not sensor.ready:
            # Just created: deliver this first event once it has been added.
            sensor.pending = event_data
        else:
            sensor.handle_push(event_data)

    _add_missing()
    entry.async_on_unload(
        async_dispatcher_connect(
            hass, f"{SIGNAL_CAMERA_EVENT}_{camera_id}", _on_camera_event
        )
    )
