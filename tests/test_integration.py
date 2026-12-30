"""Tests for Blink Live Events' Home Assistant event contract."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from homeassistant.core import Event
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.blink_live_events.const import DOMAIN, EVENT_TYPE
from receiver.blink_live_events.capture import MessageCapture
from receiver.blink_live_events.ha_delivery import build_ha_event
from receiver.vendor.fcm_receiver.messages_manual import AppData, DataMessageStanza

WEBHOOK_ID = "blink-live-events-test-secret"


@pytest.fixture
def config_entry(hass):
    """Add the integration config entry to the test instance."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Blink Live Events",
        data={"webhook_id": WEBHOOK_ID},
        unique_id=DOMAIN,
    )
    entry.add_to_hass(hass)
    return entry


async def test_webhook_publishes_sanitized_event_and_updates_entities(
    hass, hass_client, config_entry
):
    """Valid pushes reach the bus and native event entities."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entities = {
        entity.unique_id: entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, config_entry.entry_id)
    }
    doorbell_entity = entities[f"{config_entry.entry_id}_doorbell_press"]
    motion_entity = entities[f"{config_entry.entry_id}_camera_motion"]

    received: list[Event] = []
    hass.bus.async_listen(EVENT_TYPE, received.append)
    client = await hass_client()
    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={
            "schema_version": 1,
            "source": "blink_live_events",
            "event_id": "safe-event-hash",
            "classification": "doorbell_press",
            "category": "media",
            "event_type": "button_press",
            "provider_timestamp": "2026-01-01T12:00:00.000Z",
            "received_at": "2026-01-01T12:00:00.040Z",
            "title": "Unrelated title",
            "description": "Unrelated text",
            "account_id": "must-not-be-forwarded",
            "raw_payload": {"private": "must-not-be-forwarded"},
        },
    )
    await hass.async_block_till_done()

    assert response.status == 204
    assert len(received) == 1
    assert received[0].data == {
        "schema_version": 1,
        "source": DOMAIN,
        "event_id": "safe-event-hash",
        "classification": "doorbell_press",
        "category": "media",
        "event_type": "button_press",
        "provider_timestamp": "2026-01-01T12:00:00.000Z",
        "received_at": "2026-01-01T12:00:00.040Z",
        "ha_event_type": "ring",
    }
    assert "account_id" not in received[0].data
    assert "raw_payload" not in received[0].data

    doorbell_state = hass.states.get(doorbell_entity)
    assert doorbell_state is not None
    assert doorbell_state.attributes["event_type"] == "ring"
    assert doorbell_state.attributes["classification"] == "doorbell_press"
    assert doorbell_state.attributes["blink_event_type"] == "button_press"

    motion_response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={
            "event_id": "safe-motion-hash",
            "classification": "camera_motion",
            "category": "motion",
            "event_type": "cam2sm_motion",
            "camera_name": "Test camera",
            "received_at": "2026-01-01T12:02:00.040Z",
        },
    )
    await hass.async_block_till_done()

    assert motion_response.status == 204
    assert len(received) == 2
    motion_state = hass.states.get(motion_entity)
    assert motion_state is not None
    assert motion_state.attributes["event_type"] == "motion"
    assert motion_state.attributes["camera_name"] == "Test camera"
    assert motion_state.attributes["blink_event_type"] == "cam2sm_motion"


async def test_webhook_rejects_unrecognized_or_incomplete_events(
    hass, hass_client, config_entry
):
    """The webhook rejects unexpected event classes and missing event IDs."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    client = await hass_client()
    received: list[Event] = []
    hass.bus.async_listen(EVENT_TYPE, received.append)

    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={"event_id": "x", "classification": "unknown"},
    )
    incomplete_response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={"classification": "camera_motion"},
    )
    unsupported_version_response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={
            "schema_version": 2,
            "event_id": "future-event",
            "classification": "camera_motion",
        },
    )
    missing_generic_type_response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={"event_id": "generic-without-type", "classification": "other"},
    )
    await hass.async_block_till_done()

    assert response.status == 400
    assert incomplete_response.status == 400
    assert unsupported_version_response.status == 400
    assert missing_generic_type_response.status == 400
    assert received == []


async def test_webhook_accepts_new_event_types_without_creating_native_entity(
    hass, hass_client, config_entry
):
    """New Blink events reach the bus without needing a device allowlist."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, config_entry.entry_id)
    received: list[Event] = []
    hass.bus.async_listen(EVENT_TYPE, received.append)
    client = await hass_client()
    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={
            "event_id": "new-event-hash",
            "classification": "other",
            "category": "future_category",
            "event_type": "new_sensor_activity",
            "camera_name": "Unlisted camera model",
        },
    )
    minimal_response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={
            "event_id": "minimal-new-event-hash",
            "classification": "other",
            "event_type": "new_sensor_activity",
        },
    )
    await hass.async_block_till_done()

    assert response.status == 204
    assert minimal_response.status == 204
    assert len(received) == 2
    assert received[0].data == {
        "schema_version": 1,
        "source": DOMAIN,
        "event_id": "new-event-hash",
        "classification": "other",
        "category": "future_category",
        "event_type": "new_sensor_activity",
        "camera_name": "Unlisted camera model",
    }
    assert received[1].data == {
        "schema_version": 1,
        "source": DOMAIN,
        "event_id": "minimal-new-event-hash",
        "classification": "other",
        "event_type": "new_sensor_activity",
    }
    assert len(entities) == 2


@pytest.mark.parametrize(
    ("category", "event_type"),
    [
        ("motion", "cam2sm_motion"),
        ("motion", "cloud_motion"),
        ("media", "pir"),
        ("media", "cv_motion"),
    ],
)
async def test_receiver_generated_motion_event_reaches_ha(
    hass, hass_client, config_entry, tmp_path, category, event_type
):
    """Received motion pushes trigger the HA motion entity."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entities = {
        entity.unique_id: entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, config_entry.entry_id)
    }
    motion_entity = entities[f"{config_entry.entry_id}_camera_motion"]
    received: list[Event] = []
    hass.bus.async_listen(EVENT_TYPE, received.append)
    client = await hass_client()

    capture = MessageCapture(tmp_path)
    capture.state_path.write_text("{}", encoding="utf-8")
    capture.handle(
        DataMessageStanza(
            id="private-message-id",
            persistent_id="private-fcm-id",
            sent=1767268800200,
            category=category,
            app_data=[
                AppData("event_type", event_type),
                AppData("camera_name", "Test camera"),
                AppData("unique_id", "private-blink-transaction-id"),
            ],
        ),
        SimpleNamespace(persistent_ids=[]),
    )
    record = json.loads(capture.events_path.read_text().splitlines()[0])
    receiver_payload = build_ha_event(record)
    response = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=receiver_payload)
    await hass.async_block_till_done()

    assert response.status == 204
    assert len(received) == 1
    assert received[0].data["schema_version"] == 1
    assert received[0].data["source"] == DOMAIN
    assert received[0].data["event_id"] == receiver_payload["event_id"]
    assert received[0].data["classification"] == "camera_motion"
    assert received[0].data["category"] == category
    assert received[0].data["event_type"] == event_type
    assert received[0].data["ha_event_type"] == "motion"
    assert received[0].data["provider_timestamp"] == "2026-01-01T12:00:00.200Z"
    assert "private-fcm-id" not in str(received[0].data)
    assert "private-message-id" not in str(received[0].data)
    assert "private-blink-transaction-id" not in str(received[0].data)

    motion_state = hass.states.get(motion_entity)
    assert motion_state is not None
    assert motion_state.attributes["event_type"] == "motion"
    assert motion_state.attributes["camera_name"] == "Test camera"
    assert motion_state.attributes["blink_event_type"] == event_type


async def test_setup_generates_a_private_webhook_id(hass):
    """The config flow stores a newly generated webhook identifier."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "form"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] == "create_entry"
    webhook_id = result["data"]["webhook_id"]
    assert isinstance(webhook_id, str)
    assert len(webhook_id) >= 48
    assert webhook_id != WEBHOOK_ID


async def test_options_show_and_rotate_receiver_url(hass, hass_client, config_entry):
    """The options flow exposes the URL and switches to a new secret on rotation."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    flow = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert flow["type"] == "menu"
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={"next_step_id": "webhook"}
    )
    assert flow["type"] == "form"
    assert (
        f"/api/webhook/{WEBHOOK_ID}" in flow["description_placeholders"]["webhook_url"]
    )
    await hass.config_entries.options.async_configure(flow["flow_id"], user_input={})

    flow = await hass.config_entries.options.async_init(config_entry.entry_id)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={"next_step_id": "rotate_webhook"}
    )
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={}
    )
    await hass.async_block_till_done()

    assert result["type"] == "create_entry"
    new_webhook_id = config_entry.options["webhook_id"]
    assert new_webhook_id != WEBHOOK_ID
    client = await hass_client()
    response = await client.post(
        f"/api/webhook/{new_webhook_id}",
        json={
            "event_id": "rotated-secret-test",
            "classification": "doorbell_press",
        },
    )
    assert response.status == 204


@pytest.mark.parametrize(
    ("event_type", "message", "title", "expected"),
    [
        (
            "smart_video_description",
            "A person is walking on the porch.",
            "Person at Doorbell",
            {
                "description": "A person is walking on the porch.",
                "title": "Person at Doorbell",
            },
        ),
        ("smart_video_description", None, None, {}),
        ("smart_video_description", None, "Title only", {"title": "Title only"}),
        ("smart_video_description", "   ", "   ", {}),
        ("smart_video_description", {"private": "unexpected value"}, 42, {}),
        (
            "smart_video_description",
            "x" * 1025,
            "t" * 161,
            {"description": "x" * 1024, "title": "t" * 160},
        ),
        ("new_sensor_activity", "Unrelated text", "Unrelated title", {}),
    ],
)
async def test_receiver_video_description_fields_reach_ha(
    hass, hass_client, config_entry, event_type, message, title, expected
):
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    received: list[Event] = []
    hass.bus.async_listen(EVENT_TYPE, received.append)

    payload = {"event_type": event_type, "camera_name": "Doorbell"}
    if message is not None:
        payload["message"] = message
    if title is not None:
        payload["title"] = title
    event = build_ha_event({"classification": "other", "payload": payload})
    client = await hass_client()
    response = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=event)
    await hass.async_block_till_done()

    assert response.status == 204
    assert len(received) == 1
    assert received[0].data["event_type"] == event_type
    fields = {"title", "description"}
    assert {key: event[key] for key in fields & event.keys()} == expected
    delivered = received[0].data
    assert {key: delivered[key] for key in fields & delivered.keys()} == expected
    assert "message" not in received[0].data


async def _push_camera(
    hass,
    client,
    camera_id,
    *,
    classification="camera_motion",
    name=None,
    event_id="camera-event",
):
    """Simulate a sanitized receiver push through the real webhook."""
    payload = {
        "event_id": event_id,
        "classification": classification,
        "event_type": "button_press" if classification == "doorbell_press" else "pir",
        "camera_id": camera_id,
    }
    if name is not None:
        payload["camera_name"] = name
    response = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=payload)
    assert response.status == 204
    await hass.async_block_till_done()


async def _accept_discovery(hass, camera_id):
    """Confirm the discovery flow and return its entry."""
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    matching = [
        flow
        for flow in flows
        if flow["context"].get("unique_id") == f"camera_{camera_id}"
    ]
    assert len(matching) == 1
    result = await hass.config_entries.flow.async_configure(
        matching[0]["flow_id"], user_input={}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    return result["result"]


def _camera_entities(hass, entry):
    return {
        entity.unique_id: entity.entity_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }


async def test_camera_discovery_routing_and_doorbell_upgrade(
    hass, hass_client, config_entry
):
    """Discover each camera only once; keep old events and route by camera ID."""
    from homeassistant.helpers import device_registry as dr

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    global_entities = _camera_entities(hass, config_entry)
    received = []
    hass.bus.async_listen(EVENT_TYPE, received.append)
    client = await hass_client()

    # Discover two devices and suppress duplicate pending discovery.
    await _push_camera(hass, client, "100", event_id="motion-first")
    await _push_camera(hass, client, "100", event_id="motion-repeat")
    await _push_camera(hass, client, "200", name="Garden")
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 2
    assert len(received) == 3

    first = await _accept_discovery(hass, "100")
    second = await _accept_discovery(hass, "200")
    assert first.title == "Blink Camera 100"
    assert second.title == "Garden"
    assert len(_camera_entities(hass, first)) == 2
    assert len(_camera_entities(hass, second)) == 2
    assert _camera_entities(hass, config_entry) == global_entities

    await _push_camera(hass, client, "100", name="Front door", event_id="motion-named")
    assert first.title == "Front door"
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "100"), first.entry_id
    )
    assert device is not None
    assert device.name == "Front door"
    first_entities = _camera_entities(hass, first)
    second_entities = _camera_entities(hass, second)
    assert hass.states.get(first_entities["100_camera_motion_binary"]).state == "on"
    assert hass.states.get(second_entities["200_camera_motion_binary"]).state == "off"
    state = hass.states.get(first_entities["100_camera_motion"])
    assert state.attributes["event_id"] == "motion-named"

    # A press creates the extra entities dynamically and is not lost.
    await _push_camera(
        hass, client, "100", classification="doorbell_press", event_id="first-press"
    )
    first_entities = _camera_entities(hass, first)
    assert len(first_entities) == 4
    assert len(_camera_entities(hass, second)) == 2
    assert (
        hass.states.get(first_entities["100_doorbell_press"]).attributes["event_id"]
        == "first-press"
    )
    press_sensor = hass.states.get(first_entities["100_doorbell_press_binary"])
    assert press_sensor.state == "on"
    assert "device_class" not in press_sensor.attributes
    assert (
        dr.async_get(hass)
        .async_get_device_by_identifier((DOMAIN, "100"), first.entry_id)
        .model
        == "Video Doorbell"
    )
    assert (
        hass.states.get(
            global_entities[f"{config_entry.entry_id}_doorbell_press"]
        ).attributes["event_id"]
        == "first-press"
    )
    assert len(received) == 5

    # Unloading a camera removes only its own entities, never the hub webhook.
    await hass.config_entries.async_unload(first.entry_id)
    await hass.async_block_till_done()
    assert (
        hass.states.get(first_entities["100_doorbell_press_binary"]).state
        == "unavailable"
    )
    await _push_camera(hass, client, "200", event_id="garden-motion")
    assert hass.states.get(second_entities["200_camera_motion_binary"]).state == "on"
    assert len(received) == 6


async def test_ignored_camera_keeps_combined_events(hass, hass_client, config_entry):
    """Ignored camera entries don't get rediscovered or individual entities."""
    ignored = MockConfigEntry(
        domain=DOMAIN,
        title="Ignored",
        data={},
        unique_id="camera_ignored",
        source="ignore",
    )
    ignored.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    received = []
    hass.bus.async_listen(EVENT_TYPE, received.append)
    client = await hass_client()
    await _push_camera(hass, client, "ignored")
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert not _camera_entities(hass, ignored)
    assert len(received) == 1
    motion = _camera_entities(hass, config_entry)[
        f"{config_entry.entry_id}_camera_motion"
    ]
    assert hass.states.get(motion).attributes["camera_id"] == "ignored"


async def test_camera_routing_failure_preserves_legacy_events(
    hass, hass_client, config_entry, monkeypatch, caplog
):
    """A failed discovery must never reject a valid receiver push."""
    import custom_components.blink_live_events as integration

    def fail_route(*args):
        raise RuntimeError("test discovery failure")

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    monkeypatch.setattr(integration, "_async_route_to_camera", fail_route)
    received = []
    hass.bus.async_listen(EVENT_TYPE, received.append)
    client = await hass_client()
    await _push_camera(hass, client, "failure")
    assert len(received) == 1
    motion = _camera_entities(hass, config_entry)[
        f"{config_entry.entry_id}_camera_motion"
    ]
    assert hass.states.get(motion).attributes["camera_id"] == "failure"
    assert "Failed to route Blink event to its camera" in caplog.text


async def test_camera_binary_sensor_resets_after_latest_push(
    hass, hass_client, config_entry, freezer
):
    """A second push extends the reset window; unload cancels the timer."""
    from datetime import timedelta
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    await _push_camera(hass, client, "timer", name="Timer")
    camera = await _accept_discovery(hass, "timer")
    sensor = _camera_entities(hass, camera)["timer_camera_motion_binary"]
    await _push_camera(hass, client, "timer", event_id="first")
    assert hass.states.get(sensor).state == "on"

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    await _push_camera(hass, client, "timer", event_id="second")
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "on"

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "off"

    await _push_camera(hass, client, "timer", event_id="third")
    assert hass.states.get(sensor).state == "on"
    assert await hass.config_entries.async_unload(camera.entry_id)
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "unavailable"


async def test_doorbell_discovered_before_motion_and_reloaded(
    hass, hass_client, config_entry
):
    """A nameless first press discovers a doorbell and reload preserves identity."""
    from homeassistant.helpers import device_registry as dr
    from custom_components.blink_live_events.config_flow import (
        BlinkLiveEventsConfigFlow,
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    await _push_camera(hass, client, "bell", classification="doorbell_press")
    camera = await _accept_discovery(hass, "bell")
    assert camera.data["is_doorbell"] is True
    assert camera.title == "Blink Camera bell"
    assert not BlinkLiveEventsConfigFlow.async_supports_options_flow(camera)
    assert BlinkLiveEventsConfigFlow.async_supports_options_flow(config_entry)
    entities = _camera_entities(hass, camera)
    assert len(entities) == 4
    await _push_camera(hass, client, "bell", name="Porch")
    assert camera.title == "Porch"
    device_id = (
        dr.async_get(hass)
        .async_get_device_by_identifier((DOMAIN, "bell"), camera.entry_id)
        .id
    )
    assert await hass.config_entries.async_reload(camera.entry_id)
    await hass.async_block_till_done()
    assert _camera_entities(hass, camera) == entities
    assert (
        dr.async_get(hass)
        .async_get_device_by_identifier((DOMAIN, "bell"), camera.entry_id)
        .id
        == device_id
    )
    await _push_camera(
        hass,
        client,
        "bell",
        classification="doorbell_press",
        event_id="press-after-reload",
    )
    assert (
        hass.states.get(entities["bell_doorbell_press"]).attributes["event_id"]
        == "press-after-reload"
    )
    assert hass.states.get(entities["bell_doorbell_press_binary"]).state == "on"
