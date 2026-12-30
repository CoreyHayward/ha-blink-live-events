"""Event entities for Blink doorbell presses and camera motion."""

from __future__ import annotations

from typing import Any, ClassVar

from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BlinkLiveEventsConfigEntry
from .const import (
    CLASSIFICATION_DOORBELL,
    CLASSIFICATION_MOTION,
    CONF_CAMERA_ID,
    DOMAIN,
    EVENT_TYPE,
    SIGNAL_CAMERA_EVENT,
)


def _entity_event_attributes(data: dict[str, Any]) -> dict[str, Any]:
    """Expose stable event details without replacing HA's event_type field."""
    attributes = {
        key: value
        for key, value in data.items()
        if key not in {"event_type", "ha_event_type", "schema_version", "source"}
    }
    if "event_type" in data:
        attributes["blink_event_type"] = data["event_type"]
    return attributes


class BlinkLiveEvent(EventEntity):
    """Global bridge event entity that listens for one receiver classification."""

    _classification: str
    _ha_event_type: str

    def __init__(self, entry_id: str, classification: str) -> None:
        """Initialize a bridge event entity."""
        self._classification = classification
        self._attr_unique_id = f"{entry_id}_{classification}"
        self._attr_has_entity_name = True
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Blink Live Events",
            manufacturer="Blink Live Events community project",
            model="FCM event bridge",
        )

    async def async_added_to_hass(self) -> None:
        """Listen for receiver events after the entity is added."""
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_TYPE, self._handle_receiver_event)
        )

    @callback
    def _handle_receiver_event(self, event: Event) -> None:
        """Publish the matching Blink event to this HA event entity."""
        data = event.data
        if data.get("classification") != self._classification:
            return

        self._trigger_event(
            self._ha_event_type,
            _entity_event_attributes(data),
        )
        self.async_write_ha_state()


class BlinkDoorbellEvent(BlinkLiveEvent):
    """Global doorbell presses from Blink doorbells."""

    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types: ClassVar[list[str]] = [DoorbellEventType.RING]
    _attr_translation_key = "doorbell"
    _classification = CLASSIFICATION_DOORBELL
    _ha_event_type = DoorbellEventType.RING


class BlinkMotionEvent(BlinkLiveEvent):
    """Global motion events from Blink cameras."""

    _attr_device_class = EventDeviceClass.MOTION
    _attr_event_types: ClassVar[list[str]] = ["motion"]
    _attr_translation_key = "camera_motion"
    _classification = CLASSIFICATION_MOTION
    _ha_event_type = "motion"


class BlinkCameraEventEntity(EventEntity):
    """Per-camera event entity attached to a dedicated Blink camera device."""

    def __init__(
        self,
        camera_info: dict[str, Any],
        classification: str,
    ) -> None:
        """Initialize a per-camera event entity."""
        self._camera_id = camera_info["camera_id"]
        self._classification = classification
        self._attr_has_entity_name = True
        self._attr_unique_id = f"{self._camera_id}_{classification}"

        if classification == CLASSIFICATION_DOORBELL:
            self._attr_device_class = EventDeviceClass.DOORBELL
            self._attr_event_types = [DoorbellEventType.RING]
            self._attr_translation_key = "doorbell"
            self._ha_event_type = DoorbellEventType.RING
        else:
            self._attr_device_class = EventDeviceClass.MOTION
            self._attr_event_types = ["motion"]
            self._attr_translation_key = "camera_motion"
            self._ha_event_type = "motion"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._camera_id)},
            name=camera_info.get("name") or f"Blink Camera {self._camera_id}",
            manufacturer="Blink",
            model="Video Doorbell" if camera_info.get("is_doorbell") else "Camera",
        )

    pending: dict[str, Any] | None = None
    ready = False

    async def async_added_to_hass(self) -> None:
        """Deliver an event that arrived while the entity was being added."""
        await super().async_added_to_hass()
        self.ready = True
        if self.pending is not None:
            self.handle_push(self.pending)
            self.pending = None

    async def async_will_remove_from_hass(self) -> None:
        """Stop writing state when the entity is removed."""
        self.ready = False
        await super().async_will_remove_from_hass()

    @callback
    def handle_push(self, event_data: dict[str, Any]) -> None:
        """Trigger this entity when a matching event arrives for this camera."""
        if event_data.get("classification") != self._classification:
            return
        self._trigger_event(
            self._ha_event_type,
            _entity_event_attributes(event_data),
        )
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BlinkLiveEventsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the combined events, or the events for one camera."""
    if CONF_CAMERA_ID not in entry.data:
        async_add_entities(
            [
                BlinkDoorbellEvent(entry.entry_id, CLASSIFICATION_DOORBELL),
                BlinkMotionEvent(entry.entry_id, CLASSIFICATION_MOTION),
            ]
        )
        return

    camera_id = entry.data[CONF_CAMERA_ID]
    entities: dict[str, BlinkCameraEventEntity] = {}

    @callback
    def _add_missing() -> None:
        wanted = [CLASSIFICATION_MOTION]
        if entry.data.get("is_doorbell"):
            wanted.append(CLASSIFICATION_DOORBELL)
        new = {
            c: BlinkCameraEventEntity(dict(entry.data), c)
            for c in wanted
            if c not in entities
        }
        if new:
            entities.update(new)
            async_add_entities(new.values())

    @callback
    def _on_camera_event(event_data: dict[str, Any]) -> None:
        _add_missing()
        entity = entities.get(event_data["classification"])
        if entity is None:
            return
        if not entity.ready:
            # Just created: deliver this first event once it has been added.
            entity.pending = event_data
        else:
            entity.handle_push(event_data)

    _add_missing()
    entry.async_on_unload(
        async_dispatcher_connect(
            hass, f"{SIGNAL_CAMERA_EVENT}_{camera_id}", _on_camera_event
        )
    )
