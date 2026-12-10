from __future__ import annotations

import math
import signal
import threading
import time
from pathlib import Path
from typing import Any

from ..vendor.fcm_receiver.fcm_client import FCMClient
from .blink_account import BlinkAccountError, associate_fcm_token
from .capture import MessageCapture
from .fcm_registration import (
    RegistrationError,
    RENEWAL_FAILED_AT_KEY,
    RENEWAL_STARTED_AT_KEY,
    renew_fcm,
)
from .ha_delivery import (
    initialize_delivery_checkpoint,
    run_delivery_worker,
    webhook_url_from_environment,
)
from .state import atomic_json, read_json


RENEWAL_RETRY_WINDOW_SECONDS = 15 * 60
RENEWAL_RETRY_INITIAL_SECONDS = 5
RENEWAL_RETRY_MAX_SECONDS = 60


def _renewal_started_at(state: dict[str, Any]) -> float | None:
    value = state.get(RENEWAL_STARTED_AT_KEY)
    if value is None:
        return None
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        raise RuntimeError("FCM renewal state is invalid; run register-fcm") from None
    if not math.isfinite(timestamp) or timestamp <= 0:
        raise RuntimeError("FCM renewal state is invalid; run register-fcm")
    return timestamp


def _mark_renewal_failed(fcm_state_path: Path) -> None:
    state = read_json(fcm_state_path)
    state[RENEWAL_FAILED_AT_KEY] = time.time()
    atomic_json(fcm_state_path, state)


def _renew_registration(data_dir: Path) -> None:
    """Replace a rejected FCM identity and point the Blink client at it."""
    renew_fcm(data_dir)
    associate_fcm_token(data_dir, interactive=False)


def _renewal_failure(error: Exception) -> RuntimeError:
    if isinstance(error, BlinkAccountError) and error.reason == "sign_in_required":
        return RuntimeError(
            "FCM transport login rejected and the receiver's FCM identity was renewed, "
            "but Blink needs a new sign-in to use it; run register-blink"
        )
    return RuntimeError(
        f"FCM transport login rejected and automatic renewal failed ({error}); "
        "run register-fcm and register-blink"
    )


def listen(data_dir: Path, heartbeat_seconds: int = 600) -> None:
    fcm_state_path = data_dir / "fcm-state.json"
    auth_state_path = data_dir / "blink-auth.json"
    fcm_state = read_json(fcm_state_path)
    if fcm_state.get("status") != "ready":
        raise RuntimeError("FCM registration is not ready; run register-fcm first")
    if fcm_state.get(RENEWAL_FAILED_AT_KEY):
        raise RuntimeError(
            "FCM login still fails after automatic renewal; run register-fcm and register-blink"
        )
    renewal_started_at = _renewal_started_at(fcm_state)
    if (
        renewal_started_at is not None
        and max(0, time.time() - renewal_started_at) >= RENEWAL_RETRY_WINDOW_SECONDS
    ):
        _mark_renewal_failed(fcm_state_path)
        raise RuntimeError(
            "FCM login still fails after automatic renewal; run register-fcm and register-blink"
        )
    auth_state = read_json(auth_state_path)
    if not all(auth_state.get(key) for key in ("tier", "account_id", "client_id")):
        raise RuntimeError("Blink account association is incomplete; run register-blink first")

    webhook_url = webhook_url_from_environment()
    delivery_wake = threading.Event()
    capture = MessageCapture(data_dir, on_event=delivery_wake.set if webhook_url else None)

    login_failed = threading.Event()
    connected = threading.Event()
    stop_requested = threading.Event()
    current: dict[str, Any] = {"client": None}

    def request_stop(_signum: int, _frame: Any) -> None:
        stop_requested.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    delivery_thread = None
    if webhook_url:
        if initialize_delivery_checkpoint(data_dir):
            print("Existing Blink events will not be replayed to Home Assistant", flush=True)
        delivery_thread = threading.Thread(
            target=run_delivery_worker,
            args=(data_dir, webhook_url, stop_requested, delivery_wake),
            name="home-assistant-webhook-delivery",
            daemon=True,
        )
        delivery_thread.start()
    else:
        print("Home Assistant webhook forwarding is not configured", flush=True)

    def on_raw_message(message: Any, _identifier: str) -> None:
        capture.handle(message, current["client"])

    def on_status(status: str, _identifier: str) -> None:
        if status == "connected":
            connected.set()
            print("FCM transport connected; waiting for Blink pushes", flush=True)
        elif status == "login_failed":
            login_failed.set()
            print("FCM transport login rejected", flush=True)
        elif status == "reconnecting":
            print("FCM transport reconnecting", flush=True)
        elif status == "disconnected":
            print("FCM transport disconnected", flush=True)

    def start_client() -> None:
        state = read_json(fcm_state_path)
        client = FCMClient()
        client.android_id = int(state["android_id"])
        client.security_token = int(state["security_token"])
        client.persistent_ids = list(state.get("received_persistent_ids", []))[-1000:]
        client.project_id = str(state.get("project_id", ""))
        client.heartbeat_interval_sec = heartbeat_seconds
        client.on_raw_message = on_raw_message
        client.on_connection_status = on_status
        current["client"] = client
        login_failed.clear()
        connected.clear()
        client.start_listening()

    retry_attempt = 0
    start_client()
    try:
        while True:
            if connected.is_set():
                connected.clear()
                if renewal_started_at is not None:
                    state = read_json(fcm_state_path)
                    state.pop(RENEWAL_STARTED_AT_KEY, None)
                    state.pop(RENEWAL_FAILED_AT_KEY, None)
                    atomic_json(fcm_state_path, state)
                    renewal_started_at = None
                    retry_attempt = 0
                continue
            if login_failed.is_set():
                current["client"].close()
                state = read_json(fcm_state_path)
                if renewal_started_at is None:
                    renewal_started_at = _renewal_started_at(state)
                if renewal_started_at is None:
                    if state.get(RENEWAL_FAILED_AT_KEY):
                        raise RuntimeError(
                            "FCM login still fails after automatic renewal; "
                            "run register-fcm and register-blink"
                        )
                    print("Renewing the receiver's FCM identity", flush=True)
                    try:
                        _renew_registration(data_dir)
                    except (RegistrationError, BlinkAccountError) as error:
                        raise _renewal_failure(error) from None
                    state = read_json(fcm_state_path)
                    renewal_started_at = _renewal_started_at(state)
                    if renewal_started_at is None:
                        raise RuntimeError("FCM renewal did not save its retry state")
                    print(
                        "FCM identity renewed and associated with Blink; retrying the connection",
                        flush=True,
                    )
                age = max(0, time.time() - renewal_started_at)
                remaining = RENEWAL_RETRY_WINDOW_SECONDS - age
                if remaining <= 0:
                    _mark_renewal_failed(fcm_state_path)
                    raise RuntimeError(
                        "FCM login still fails after automatic renewal; "
                        "run register-fcm and register-blink"
                    )
                delay = min(
                    RENEWAL_RETRY_INITIAL_SECONDS * (2 ** min(retry_attempt, 10)),
                    RENEWAL_RETRY_MAX_SECONDS,
                    remaining,
                )
                retry_attempt += 1
                print(
                    f"FCM login rejected; retrying the same identity in {int(delay)} seconds",
                    flush=True,
                )
                if stop_requested.wait(delay):
                    break
                if max(0, time.time() - renewal_started_at) >= RENEWAL_RETRY_WINDOW_SECONDS:
                    _mark_renewal_failed(fcm_state_path)
                    raise RuntimeError(
                        "FCM login still fails after automatic renewal; "
                        "run register-fcm and register-blink"
                    )
                start_client()
                continue
            if stop_requested.wait(1):
                break
        print("Stopping Blink Live Events receiver", flush=True)
    finally:
        stop_requested.set()
        delivery_wake.set()
        if current["client"] is not None:
            current["client"].close()
        if delivery_thread is not None:
            delivery_thread.join(timeout=3)
