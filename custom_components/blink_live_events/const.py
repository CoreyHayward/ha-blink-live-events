"""Constants for the Blink Live Events integration."""

DOMAIN = "blink_live_events"
EVENT_TYPE = "blink_live_events_event"

CLASSIFICATION_DOORBELL = "doorbell_press"
CLASSIFICATION_MOTION = "camera_motion"
CLASSIFICATION_OTHER = "other"
CLASSIFICATIONS = {
    CLASSIFICATION_DOORBELL,
    CLASSIFICATION_MOTION,
    CLASSIFICATION_OTHER,
}

CONF_CAMERA_ID = "camera_id"
SIGNAL_CAMERA_EVENT = f"{DOMAIN}_camera_event"
BINARY_SENSOR_AUTO_OFF_SECONDS = 15
