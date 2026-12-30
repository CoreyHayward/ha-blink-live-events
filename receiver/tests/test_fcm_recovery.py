from __future__ import annotations

import json
import signal
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import receiver.blink_live_events.blink_account as blink_account
import receiver.blink_live_events.daemon as daemon
import receiver.blink_live_events.fcm_registration as fcm_registration
from receiver.blink_live_events.blink_account import BlinkAccountError, associate_fcm_token
from receiver.blink_live_events.fcm_registration import RegistrationError, renew_fcm
from receiver.blink_live_events.state import atomic_json, read_json


CONFIG_STATE = {
    "api_key": "state-api-key",
    "app_id": "state-app-id",
    "project_id": "state-project",
    "sender_id": "state-sender",
}


def _ready_state(**extra: Any) -> dict[str, Any]:
    return {
        "format": 1,
        "status": "ready",
        "fcm_token": "old-token",
        "android_id": 1,
        "security_token": 2,
        "fis_auth_token": "old-fis",
        "received_persistent_ids": ["seen-1", "seen-2"],
        **CONFIG_STATE,
        **extra,
    }


FIS = {"authToken": {"token": "new-fis", "expiresIn": "604800s"}, "refreshToken": "fis-refresh"}


class RenewFcmTests(unittest.TestCase):
    def test_renewal_registers_new_identity_with_the_stored_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            (data_dir / "fcm-state.json").write_text(json.dumps(_ready_state()))
            before = socket.getdefaulttimeout()
            with patch.object(fcm_registration, "_create_firebase_installation",
                              return_value=FIS) as fis, \
                    patch.object(fcm_registration, "send_gcm_checkin_request",
                                 return_value=(11, 22)), \
                    patch.object(fcm_registration, "send_gcm_register_request",
                                 return_value="new-token") as register:
                renew_fcm(data_dir)

            state = read_json(data_dir / "fcm-state.json")
            self.assertEqual(fis.call_args.args[0]["project_id"], "state-project")
            self.assertEqual(fis.call_args.args[0]["google_api_key"], "state-api-key")
            self.assertEqual(register.call_args.kwargs["installation_auth_token"], "new-fis")
            self.assertEqual(state["status"], "ready")
            self.assertEqual(state["fcm_token"], "new-token")
            self.assertEqual((state["android_id"], state["security_token"]), (11, 22))
            self.assertEqual(state["received_persistent_ids"], ["seen-1", "seen-2"])
            self.assertGreater(state["renewal_started_at"], 0)
            self.assertEqual(socket.getdefaulttimeout(), before,
                             "the process-wide socket timeout must be restored")

    def test_interrupted_renewal_is_finished_not_restarted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            renewal_started_at = fcm_registration.time.time() - 30
            (data_dir / "fcm-state.json").write_text(json.dumps(
                _ready_state(
                    status="gcm_registration_pending",
                    fcm_token=None,
                    renewal_started_at=renewal_started_at,
                )))
            with patch.object(fcm_registration, "_create_firebase_installation") as fis, \
                    patch.object(fcm_registration, "send_gcm_register_request",
                                 return_value="resumed-token"):
                renew_fcm(data_dir)
            fis.assert_not_called()
            state = read_json(data_dir / "fcm-state.json")
            self.assertEqual(state["fcm_token"], "resumed-token")
            self.assertEqual(state["renewal_started_at"], renewal_started_at)

    def test_register_fcm_replaces_a_failed_recovery_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            (data_dir / "fcm-state.json").write_text(json.dumps(
                _ready_state(renewal_failed_at=123.0)))
            with patch.object(fcm_registration, "_create_firebase_installation",
                              return_value=FIS), \
                    patch.object(fcm_registration, "send_gcm_checkin_request",
                                 return_value=(11, 22)), \
                    patch.object(fcm_registration, "send_gcm_register_request",
                                 return_value="manual-new-token"):
                register_path = fcm_registration.register_fcm(None, data_dir)

            state = read_json(register_path)
            self.assertEqual(state["status"], "ready")
            self.assertEqual(state["fcm_token"], "manual-new-token")
            self.assertEqual(state["received_persistent_ids"], ["seen-1", "seen-2"])
            self.assertNotIn("renewal_failed_at", state)

    def test_failed_renewal_raises_and_restores_socket_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            (data_dir / "fcm-state.json").write_text(json.dumps(_ready_state()))
            before = socket.getdefaulttimeout()
            with patch.object(fcm_registration, "_create_firebase_installation",
                              side_effect=OSError("down")):
                with self.assertRaisesRegex(RegistrationError, "network_error"):
                    renew_fcm(data_dir)
            self.assertEqual(socket.getdefaulttimeout(), before)


class NonInteractiveAssociationTests(unittest.TestCase):
    def _data_dir(self, directory: str, auth: dict[str, Any] | None) -> Path:
        data_dir = Path(directory)
        (data_dir / "fcm-state.json").write_text(json.dumps({"status": "ready", "fcm_token": "t"}))
        if auth is not None:
            (data_dir / "blink-auth.json").write_text(json.dumps(auth))
        return data_dir

    def test_unrefreshable_session_requires_sign_in_instead_of_prompting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = self._data_dir(directory, {
                "oauth_client_id": "android", "hardware_id": "h",
                "refresh_token": "r", "expires_at": 0,
            })
            with patch.object(blink_account, "_request", return_value=(401, {}, b"")), \
                    patch.object(blink_account, "_hosted_android_login") as login:
                with self.assertRaisesRegex(BlinkAccountError, "sign_in_required"):
                    associate_fcm_token(data_dir, interactive=False)
            login.assert_not_called()

    def test_missing_session_requires_sign_in_instead_of_prompting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = self._data_dir(directory, None)
            with patch.object(blink_account, "_hosted_android_login") as login:
                with self.assertRaisesRegex(BlinkAccountError, "sign_in_required"):
                    associate_fcm_token(data_dir, interactive=False)
            login.assert_not_called()


class FakeClient:
    """Stands in for FCMClient; scripted to reject or accept its login."""

    script: list[str] = []
    created: list["FakeClient"] = []
    stop: Any = None

    def __init__(self) -> None:
        self.closed = False
        self.on_connection_status = None
        FakeClient.created.append(self)

    def start_listening(self) -> None:
        outcome = FakeClient.script.pop(0)
        if outcome == "login_failed":
            self.on_connection_status("login_failed", "")
        else:
            self.on_connection_status("connected", "")
            FakeClient.stop(15, None)

    def close(self) -> None:
        self.closed = True


class ListenerRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeClient.script = []
        FakeClient.created = []
        handlers: dict[int, Any] = {}

        def capture_handler(signum: int, handler: Any) -> None:
            handlers[signum] = handler
            FakeClient.stop = handlers.get(15) or handler

        self.patches = [
            patch.object(daemon, "FCMClient", FakeClient),
            patch.object(daemon.signal, "signal", side_effect=capture_handler),
            patch.object(daemon, "webhook_url_from_environment", return_value=""),
        ]
        for p in self.patches:
            p.start()
        self.directory = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.directory.name)
        (self.data_dir / "fcm-state.json").write_text(json.dumps(_ready_state()))
        (self.data_dir / "blink-auth.json").write_text(json.dumps(
            {"tier": "t", "account_id": "1", "client_id": "2"}))

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.directory.cleanup()

    def _mark_renewed(self, data_dir: Path) -> None:
        state_path = data_dir / "fcm-state.json"
        state = read_json(state_path)
        state["renewal_started_at"] = daemon.time.time()
        atomic_json(state_path, state)

    def test_rejected_login_renews_and_reconnects(self) -> None:
        FakeClient.script = ["login_failed", "connected"]
        with patch.object(daemon, "_renew_registration", side_effect=self._mark_renewed) as renew, \
                patch.object(daemon, "RENEWAL_RETRY_INITIAL_SECONDS", 0), \
                redirect_stdout(StringIO()):
            daemon.listen(self.data_dir)
        renew.assert_called_once_with(self.data_dir)
        self.assertEqual(len(FakeClient.created), 2)
        self.assertTrue(FakeClient.created[0].closed)
        self.assertNotIn("renewal_started_at", read_json(self.data_dir / "fcm-state.json"))

    def test_rejected_renewed_identity_retries_the_same_identity(self) -> None:
        FakeClient.script = ["login_failed", "login_failed", "connected"]
        with patch.object(daemon, "_renew_registration", side_effect=self._mark_renewed) as renew, \
                patch.object(daemon, "RENEWAL_RETRY_INITIAL_SECONDS", 0), \
                redirect_stdout(StringIO()):
            daemon.listen(self.data_dir)
        renew.assert_called_once()
        self.assertEqual(len(FakeClient.created), 3)
        self.assertNotIn("renewal_started_at", read_json(self.data_dir / "fcm-state.json"))

    def test_restart_with_recent_renewal_retries_without_registering_again(self) -> None:
        state_path = self.data_dir / "fcm-state.json"
        state = read_json(state_path)
        state["renewal_started_at"] = daemon.time.time() - 30
        atomic_json(state_path, state)
        FakeClient.script = ["login_failed", "connected"]
        with patch.object(daemon, "_renew_registration") as renew, \
                patch.object(daemon, "RENEWAL_RETRY_INITIAL_SECONDS", 0), \
                redirect_stdout(StringIO()):
            daemon.listen(self.data_dir)
        renew.assert_not_called()
        self.assertEqual(len(FakeClient.created), 2)
        self.assertNotIn("renewal_started_at", read_json(state_path))

    def test_expired_renewal_window_stops_without_registering_another_identity(self) -> None:
        state_path = self.data_dir / "fcm-state.json"
        state = read_json(state_path)
        state["renewal_started_at"] = (
            daemon.time.time() - daemon.RENEWAL_RETRY_WINDOW_SECONDS - 1
        )
        atomic_json(state_path, state)
        with patch.object(daemon, "_renew_registration") as renew, \
                redirect_stdout(StringIO()):
            with self.assertRaisesRegex(RuntimeError, "after automatic renewal"):
                daemon.listen(self.data_dir)
        renew.assert_not_called()
        self.assertTrue(read_json(state_path).get("renewal_failed_at"))
        self.assertEqual(FakeClient.created, [])

    def test_renewal_that_needs_a_new_sign_in_says_so(self) -> None:
        FakeClient.script = ["login_failed"]
        def needs_sign_in(data_dir: Path) -> None:
            self._mark_renewed(data_dir)
            raise BlinkAccountError("oauth", "sign_in_required")

        with patch.object(daemon, "_renew_registration", side_effect=needs_sign_in), \
                redirect_stdout(StringIO()):
            with self.assertRaisesRegex(RuntimeError, "run register-blink"):
                daemon.listen(self.data_dir)

    def test_failed_fcm_renewal_stops_with_the_reason(self) -> None:
        FakeClient.script = ["login_failed"]
        with patch.object(daemon, "_renew_registration",
                          side_effect=RegistrationError("android_checkin", "network_error")), \
                redirect_stdout(StringIO()):
            with self.assertRaisesRegex(RuntimeError, "android_checkin: network_error"):
                daemon.listen(self.data_dir)

    def test_listener_restores_the_signal_handlers(self) -> None:
        FakeClient.script = ["connected"]
        before = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)}
        with redirect_stdout(StringIO()):
            daemon.listen(self.data_dir)
        restored = {call.args[0]: call.args[1] for call in daemon.signal.signal.call_args_list[-2:]}
        self.assertEqual(restored, before)

    def test_handlers_are_not_left_behind_when_setup_fails(self) -> None:
        with patch.object(daemon, "webhook_url_from_environment", return_value="http://ha/api/webhook/x"), \
                patch.object(daemon, "initialize_delivery_checkpoint", side_effect=OSError("disk")), \
                redirect_stdout(StringIO()):
            with self.assertRaises(OSError):
                daemon.listen(self.data_dir)
        daemon.signal.signal.assert_not_called()

    def test_setup_errors_say_what_to_redo(self) -> None:
        FakeClient.script = ["login_failed"]
        with patch.object(daemon, "_renew_registration",
                          side_effect=RegistrationError("android_checkin", "network_error")), \
                redirect_stdout(StringIO()):
            with self.assertRaises(daemon.SetupRequired) as raised:
                daemon.listen(self.data_dir)
        self.assertEqual(raised.exception.needs, {"fcm", "blink"})

    def test_missing_sign_in_asks_only_for_blink(self) -> None:
        (self.data_dir / "blink-auth.json").unlink()
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(daemon.SetupRequired, "run register-blink") as raised:
                daemon.listen(self.data_dir)
        self.assertEqual(raised.exception.needs, {"blink"})


class RunTests(unittest.TestCase):
    """daemon.run does the standalone setup steps itself."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.data_dir = Path(self.directory.name)
        self.listen_results: list[Exception | None] = []
        self.associate_errors: list[Exception] = []
        self.blink_token: str | None = None
        self.sign_ins = 0
        self.listening = 0
        self.tokens = iter(f"token-{n}" for n in range(1, 100))
        for target, replacement in (
            ("register_fcm", self._register_fcm),
            ("renew_fcm", self._renew_fcm),
            ("associate_fcm_token", self._associate),
            ("listen", self._listen),
        ):
            mocked = patch.object(daemon, target, side_effect=replacement)
            setattr(self, target, mocked.start())
            self.addCleanup(mocked.stop)
        redirect = redirect_stdout(StringIO())
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def _fcm_state(self) -> dict[str, Any]:
        return read_json(self.data_dir / "fcm-state.json")

    def _write_fcm(self, **extra: Any) -> None:
        state = _ready_state(fcm_token=next(self.tokens))
        state.update(extra)
        atomic_json(self.data_dir / "fcm-state.json", state)

    def _register_fcm(self, _config: Any, data_dir: Path) -> Path:
        path = data_dir / "fcm-state.json"
        if not path.exists() or self._fcm_state().get("renewal_failed_at"):
            self._write_fcm()
        return path

    def _renew_fcm(self, data_dir: Path) -> Path:
        self._write_fcm(renewal_started_at=daemon.time.time())
        return data_dir / "fcm-state.json"

    def _associate(self, data_dir: Path, callback_url: str | None = None,
                   interactive: bool = True) -> Path:
        auth_path = data_dir / "blink-auth.json"
        if self.associate_errors:
            raise self.associate_errors.pop(0)
        if callback_url is None and not auth_path.exists():
            raise BlinkAccountError("oauth", "sign_in_required")
        self.blink_token = self._fcm_state()["fcm_token"]
        auth_path.write_text(json.dumps({"tier": "t", "account_id": "1", "client_id": "2",
                                         "associated_fcm_token": self.blink_token}))
        return auth_path

    def _listen(self, _data_dir: Path, _heartbeat_seconds: int) -> None:
        # Blink must be sending to the identity the listener uses.
        self.assertEqual(self.blink_token, self._fcm_state()["fcm_token"])
        result = self.listen_results.pop(0) if self.listen_results else None
        if result is not None:
            raise result

    def _sign_in(self, data_dir: Path) -> None:
        self.sign_ins += 1
        self._associate(data_dir, callback_url="https://applinks.blink.com/signin/callback?code=x")

    def _on_listening(self) -> None:
        self.listening += 1

    def _run(self) -> None:
        daemon.run(self.data_dir, self._sign_in, on_listening=self._on_listening)

    def _signed_in(self) -> None:
        self._write_fcm()
        self._associate(self.data_dir, callback_url="x")
        self.associate_fcm_token.reset_mock()

    def test_first_start_registers_signs_in_and_listens(self) -> None:
        self._run()
        self.register_fcm.assert_called()
        self.renew_fcm.assert_not_called()
        self.assertEqual(self.sign_ins, 1)
        self.assertEqual(self.listening, 1)

    def test_signed_in_receiver_just_listens(self) -> None:
        self._signed_in()
        self._run()
        self.assertEqual(self.sign_ins, 0)
        self.associate_fcm_token.assert_not_called()
        self.listen.assert_called_once_with(self.data_dir, 600)

    def test_session_without_a_recorded_token_is_pointed_at_the_identity(self) -> None:
        self._write_fcm()
        (self.data_dir / "blink-auth.json").write_text(json.dumps(
            {"tier": "t", "account_id": "1", "client_id": "2"}))
        self._run()
        self.associate_fcm_token.assert_called_once_with(self.data_dir, interactive=False)
        self.assertEqual(self.sign_ins, 0)

    def test_failed_association_is_retried_before_listening(self) -> None:
        self._signed_in()
        self._write_fcm(renewal_started_at=daemon.time.time())  # renewed, not associated
        self.associate_errors = [BlinkAccountError("network", "request_failed")]
        with self.assertRaisesRegex(BlinkAccountError, "request_failed"):
            self._run()
        self.listen.assert_not_called()

        self._run()
        self.listen.assert_called_once()

    def test_session_that_needs_a_sign_in_asks_for_one(self) -> None:
        self._signed_in()
        self._write_fcm()
        self.associate_errors = [BlinkAccountError("oauth", "sign_in_required")]
        self._run()
        self.assertEqual(self.sign_ins, 1)
        self.listen.assert_called_once()

    def test_rejected_identity_is_retried_then_replaced_then_raised(self) -> None:
        self._signed_in()
        error = daemon.SetupRequired("run register-fcm and register-blink", {"fcm", "blink"})
        self.listen_results = [error, error, error]
        with self.assertRaises(daemon.SetupRequired):
            self._run()
        self.assertEqual(self.listen.call_count, 3)
        self.renew_fcm.assert_called_once_with(self.data_dir)
        self.assertEqual(self.sign_ins, 0)

    def test_no_new_identity_soon_after_a_renewed_one_was_rejected(self) -> None:
        self._signed_in()
        self._write_fcm(renewal_failed_at=daemon.time.time() - 60)
        with self.assertRaisesRegex(daemon.SetupRequired, "registered after .* UTC"):
            self._run()
        self.register_fcm.assert_not_called()
        self.listen.assert_not_called()

    def test_a_renewed_identity_gets_a_full_window_after_downtime(self) -> None:
        self._signed_in()
        stale = daemon.time.time() - daemon.RENEWAL_RETRY_WINDOW_SECONDS - 60
        self._write_fcm(renewal_started_at=stale)
        self.associate_fcm_token.reset_mock()
        self._run()
        self.assertGreater(self._fcm_state()["renewal_started_at"], stale + 60)
        self.listen.assert_called_once()

    def test_a_new_identity_after_the_cooldown(self) -> None:
        self._signed_in()
        self._write_fcm(renewal_failed_at=daemon.time.time() - daemon.RENEWAL_COOLDOWN_SECONDS - 1)
        self._run()
        self.associate_fcm_token.assert_called_once_with(self.data_dir, interactive=False)
        self.listen.assert_called_once()

    def test_blink_sign_in_is_asked_for_only_when_blink_needs_it(self) -> None:
        self._signed_in()
        self.listen_results = [daemon.SetupRequired("run register-blink", {"blink"})]
        self._run()
        self.renew_fcm.assert_not_called()
        self.assertEqual(self.sign_ins, 1)
        self.assertEqual(self.listening, 2)

    def test_unfinished_sign_in_is_an_error(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "did not complete"):
            daemon.run(self.data_dir, lambda data_dir: None)
        self.listen.assert_not_called()

    def test_sign_in_restarts_a_pending_renewal_window(self) -> None:
        self._write_fcm(renewal_started_at=1.0)
        self._run()
        self.assertGreater(self._fcm_state()["renewal_started_at"], daemon.time.time() - 60)


if __name__ == "__main__":
    unittest.main()
