from __future__ import annotations

import math
import signal
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from ..vendor.fcm_receiver.fcm_client import FCMClient
from .blink_account import (
    BlinkAccountError,
    associate_fcm_token,
    associated_fcm_token,
    forget_sign_in,
    is_signed_in,
)
from .capture import MessageCapture
from .fcm_registration import (
    RegistrationError,
    RENEWAL_FAILED_AT_KEY,
    RENEWAL_STARTED_AT_KEY,
    register_fcm,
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
# How long run() waits after a renewed identity was also rejected before it
# registers another one.
RENEWAL_COOLDOWN_SECONDS = 6 * 60 * 60

FCM = "fcm"
BLINK = "blink"
_RENEW_MESSAGE = "FCM login still fails after automatic renewal; run register-fcm and register-blink"


class SetupRequired(RuntimeError):
    """The listener cannot go on until the receiver is registered again.

    ``needs`` names what has to be redone, matching the standalone commands
    the message mentions: ``"fcm"`` (register-fcm) and ``"blink"``
    (register-blink).
    """

    def __init__(self, message: str, needs: Iterable[str]) -> None:
        super().__init__(message)
        self.needs = frozenset(needs)


def _renewal_started_at(state: dict[str, Any]) -> float | None:
    value = state.get(RENEWAL_STARTED_AT_KEY)
    if value is None:
        return None
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        raise SetupRequired("FCM renewal state is invalid; run register-fcm", {FCM}) from None
    if not math.isfinite(timestamp) or timestamp <= 0:
        raise SetupRequired("FCM renewal state is invalid; run register-fcm", {FCM})
    return timestamp


def _mark_renewal_failed(fcm_state_path: Path) -> None:
    state = read_json(fcm_state_path)
    state[RENEWAL_FAILED_AT_KEY] = time.time()
    atomic_json(fcm_state_path, state)


def _renew_registration(data_dir: Path) -> None:
    """Replace a rejected FCM identity and point the Blink client at it."""
    renew_fcm(data_dir)
    associate_fcm_token(data_dir, interactive=False)


def _renewal_failure(error: Exception) -> SetupRequired:
    if isinstance(error, BlinkAccountError) and error.reason == "sign_in_required":
        return SetupRequired(
            "FCM transport login rejected and the receiver's FCM identity was renewed, "
            "but Blink needs a new sign-in to use it; run register-blink",
            {BLINK},
        )
    return SetupRequired(
        f"FCM transport login rejected and automatic renewal failed ({error}); "
        "run register-fcm and register-blink",
        {FCM, BLINK},
    )


def listen(data_dir: Path, heartbeat_seconds: int = 600) -> None:
    fcm_state_path = data_dir / "fcm-state.json"
    fcm_state = read_json(fcm_state_path)
    if fcm_state.get("status") != "ready":
        raise SetupRequired("FCM registration is not ready; run register-fcm first", {FCM})
    if fcm_state.get(RENEWAL_FAILED_AT_KEY):
        raise SetupRequired(_RENEW_MESSAGE, {FCM, BLINK})
    renewal_started_at = _renewal_started_at(fcm_state)
    if (
        renewal_started_at is not None
        and max(0, time.time() - renewal_started_at) >= RENEWAL_RETRY_WINDOW_SECONDS
    ):
        _mark_renewal_failed(fcm_state_path)
        raise SetupRequired(_RENEW_MESSAGE, {FCM, BLINK})
    if not is_signed_in(data_dir):
        raise SetupRequired(
            "Blink account association is incomplete; run register-blink first", {BLINK}
        )

    webhook_url = webhook_url_from_environment()
    delivery_wake = threading.Event()
    capture = MessageCapture(data_dir, on_event=delivery_wake.set if webhook_url else None)

    login_failed = threading.Event()
    connected = threading.Event()
    stop_requested = threading.Event()
    current: dict[str, Any] = {"client": None}

    def request_stop(_signum: int, _frame: Any) -> None:
        stop_requested.set()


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
    previous_handlers = {
        signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)
    }
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    try:
        start_client()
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
                        raise SetupRequired(_RENEW_MESSAGE, {FCM, BLINK})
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
                    raise SetupRequired(_RENEW_MESSAGE, {FCM, BLINK})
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
                    raise SetupRequired(_RENEW_MESSAGE, {FCM, BLINK})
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
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def _restart_renewal_window(data_dir: Path) -> None:
    """Give a renewed identity that has not failed a fresh retry window.

    A sign-in, or a restart after downtime, can come long after the renewal;
    without this the listener would find the window over before it tried.
    """
    state_path = data_dir / "fcm-state.json"
    if not state_path.exists():
        return
    state = read_json(state_path)
    if state.get(RENEWAL_STARTED_AT_KEY) is not None and not state.get(RENEWAL_FAILED_AT_KEY):
        state[RENEWAL_STARTED_AT_KEY] = time.time()
        atomic_json(state_path, state)


def _recent_renewal_failure(data_dir: Path) -> float | None:
    """When a renewed identity was last rejected, if within the cooldown."""
    state_path = data_dir / "fcm-state.json"
    if not state_path.exists():
        return None
    try:
        failed_at = float(read_json(state_path).get(RENEWAL_FAILED_AT_KEY) or 0)
    except (TypeError, ValueError):
        return None
    if failed_at and time.time() - failed_at < RENEWAL_COOLDOWN_SECONDS:
        return failed_at
    return None


def _point_blink_at_current_identity(data_dir: Path) -> None:
    """Associate the current FCM token unless Blink already has it.

    Covers a new identity whose association failed or was interrupted, so a
    later start does not listen on a token Blink never sends to. A session
    that can no longer be refreshed is dropped, which asks for a sign-in.
    """
    token = read_json(data_dir / "fcm-state.json").get("fcm_token")
    if associated_fcm_token(data_dir) == token:
        return
    print("Pointing the Blink session at the receiver's FCM identity", flush=True)
    try:
        associate_fcm_token(data_dir, interactive=False)
    except BlinkAccountError as error:
        if error.reason != "sign_in_required":
            raise
        forget_sign_in(data_dir)


def run(
    data_dir: Path,
    sign_in: Callable[[Path], None],
    heartbeat_seconds: int = 600,
    on_listening: Callable[[], None] | None = None,
) -> None:
    """Register as needed, listen, and recover without a person where possible.

    Does what someone running the standalone commands would do: register-fcm
    when there is no usable identity, a new identity when the listener asks
    for register-fcm, pointing Blink at the current identity whenever it may
    not have it, and a Blink sign-in only when Blink requires one. ``sign_in``
    is called for that sign-in and must complete it (for example with
    ``associate_fcm_token(data_dir, callback_url=...)``) before returning.
    ``on_listening`` is called each time the listener starts.

    Returns when the listener is stopped by a signal. Other errors are
    raised. When the listener asks for register-fcm, this first starts over
    with the identity it has (an association that failed is retried), then
    registers one new identity, then raises. Once a renewed identity has been
    rejected, no further identity is registered for RENEWAL_COOLDOWN_SECONDS,
    whoever calls this.
    """
    renew = False
    fcm_attempts = 0
    # A renewed identity the listener has not finished trying gets a full
    # retry window: time spent stopped is not time spent failing to connect.
    _restart_renewal_window(data_dir)
    while True:
        failed_at = _recent_renewal_failure(data_dir)
        if failed_at is not None:
            retry_at = time.strftime(
                "%Y-%m-%d %H:%M UTC", time.gmtime(failed_at + RENEWAL_COOLDOWN_SECONDS)
            )
            raise SetupRequired(
                "FCM login still fails after automatic renewal; a new identity is "
                f"registered after {retry_at}, or now with register-fcm and register-blink",
                {FCM, BLINK},
            )
        if renew:
            renew = False
            print("Registering a new FCM identity", flush=True)
            renew_fcm(data_dir)
        else:
            # Creates, resumes or replaces the identity as needed.
            register_fcm(None, data_dir)

        if is_signed_in(data_dir):
            _point_blink_at_current_identity(data_dir)
        if not is_signed_in(data_dir):
            print("Blink sign-in needed", flush=True)
            sign_in(data_dir)
            if not is_signed_in(data_dir):
                raise RuntimeError("Blink sign-in did not complete")
            _restart_renewal_window(data_dir)
            continue

        if on_listening is not None:
            on_listening()
        try:
            listen(data_dir, heartbeat_seconds)
            return
        except SetupRequired as error:
            if FCM in error.needs:
                fcm_attempts += 1
                if fcm_attempts > 2:
                    raise
                print(f"Receiver stopped: {error}", flush=True)
                renew = fcm_attempts == 2
            else:
                print(f"Receiver stopped: {error}", flush=True)
                forget_sign_in(data_dir)
