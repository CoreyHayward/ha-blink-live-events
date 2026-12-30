"""Home Assistant integration for Blink Live Events."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from aiohttp import web
from homeassistant.components import webhook
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    CLASSIFICATION_DOORBELL,
    CONF_CAMERA_ID,
    DOMAIN,
    EVENT_TYPE,
    SIGNAL_CAMERA_EVENT,
)
from .event_data import normalize_event

_LOGGER = logging.getLogger(__name__)

# The main entry owns the webhook and the two combined event entities.
# Each added camera has its own entry, device and entities.
HUB_PLATFORMS: tuple[Platform, ...] = (Platform.EVENT,)
CAMERA_PLATFORMS: tuple[Platform, ...] = (Platform.EVENT, Platform.BINARY_SENSOR)


@dataclass
class BlinkLiveEventsRuntimeData:
    """Runtime data for the main (webhook) entry."""

    webhook_id: str


type BlinkLiveEventsConfigEntry = ConfigEntry[BlinkLiveEventsRuntimeData]


@callback
def _async_route_to_camera(hass: HomeAssistant, event_data: dict) -> None:
    """Send an event to its added camera, or offer the camera for discovery."""
    if not (camera_id := event_data.get("camera_id")):
        return

    name = event_data.get("camera_name")
    is_doorbell = event_data["classification"] == CLASSIFICATION_DOORBELL
    entry = hass.config_entries.async_entry_for_domain_unique_id(
        DOMAIN, f"camera_{camera_id}"
    )

    if entry is None:
        discovery_flow.async_create_flow(
            hass,
            DOMAIN,
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data={
                CONF_CAMERA_ID: camera_id,
                "name": name,
                "is_doorbell": is_doorbell,
                "network_id": event_data.get("network_id"),
            },
        )
        return

    if entry.source == "ignore" or entry.disabled_by:
        return

    # Doorbell pushes may carry no name, so learn it from a later motion push.
    data = dict(entry.data)
    if name:
        data["name"] = name
    if is_doorbell:
        data["is_doorbell"] = True
    if data != entry.data:
        renamed = data.get("name") != entry.data.get("name")
        hass.config_entries.async_update_entry(
            entry,
            data=data,
            title=data["name"] if renamed else entry.title,
        )
        if renamed or is_doorbell:
            dev_reg = dr.async_get(hass)
            if device := dev_reg.async_get_device_by_identifier(
                (DOMAIN, camera_id), entry.entry_id
            ):
                dev_reg.async_update_device(
                    device.id,
                    name=data["name"],
                    model="Video Doorbell" if data.get("is_doorbell") else "Camera",
                )

    async_dispatcher_send(hass, f"{SIGNAL_CAMERA_EVENT}_{camera_id}", event_data)


async def _async_handle_webhook(
    hass: HomeAssistant, webhook_id: str, request: web.Request
) -> web.Response:
    """Validate a receiver event, route it to its camera and publish it."""
    try:
        body = await request.json()
    except ValueError:
        return web.Response(
            status=web.HTTPBadRequest.status_code, text="Expected a JSON event"
        )

    if not isinstance(body, dict):
        return web.Response(
            status=web.HTTPBadRequest.status_code, text="Expected a JSON object"
        )

    event_data = normalize_event(body)
    if event_data is None:
        return web.Response(
            status=web.HTTPBadRequest.status_code,
            text="Unsupported or invalid Blink event",
        )

    # Keep the existing event contract independent of optional discovery.
    hass.bus.async_fire(EVENT_TYPE, event_data)
    try:
        _async_route_to_camera(hass, event_data)
    except Exception:
        _LOGGER.exception("Failed to route Blink event to its camera")
    return web.Response(status=web.HTTPNoContent.status_code)


async def async_setup_entry(
    hass: HomeAssistant, entry: BlinkLiveEventsConfigEntry
) -> bool:
    """Set up the main webhook entry or one camera entry."""
    if CONF_CAMERA_ID in entry.data:
        await hass.config_entries.async_forward_entry_setups(entry, CAMERA_PLATFORMS)
        return True

    webhook_id = entry.options.get("webhook_id") or entry.data["webhook_id"]
    entry.runtime_data = BlinkLiveEventsRuntimeData(webhook_id=webhook_id)

    webhook.async_register(
        hass,
        DOMAIN,
        "Blink Live Events",
        webhook_id,
        _async_handle_webhook,
        allowed_methods=["POST"],
        local_only=True,
    )

    try:
        await hass.config_entries.async_forward_entry_setups(entry, HUB_PLATFORMS)
    except Exception:
        webhook.async_unregister(hass, webhook_id)
        raise
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: BlinkLiveEventsConfigEntry
) -> bool:
    """Unload one camera entry, or the main entry and its webhook."""
    if CONF_CAMERA_ID in entry.data:
        return await hass.config_entries.async_unload_platforms(entry, CAMERA_PLATFORMS)

    if not await hass.config_entries.async_unload_platforms(entry, HUB_PLATFORMS):
        return False

    webhook.async_unregister(hass, entry.runtime_data.webhook_id)
    return True


async def async_reload_entry(
    hass: HomeAssistant, entry: BlinkLiveEventsConfigEntry
) -> None:
    """Reload after the receiver URL options change."""
    await hass.config_entries.async_reload(entry.entry_id)
