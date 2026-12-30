"""Tests for the Home Assistant app's entry point (run.py).

The receiver package is the real one; only the calls that would reach Google,
Blink or the Supervisor are replaced.
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import receiver.blink_live_events.daemon as daemon
from receiver.blink_live_events.blink_account import AUTH_STATE_NAME, BlinkAccountError
from receiver.blink_live_events.fcm_registration import STATE_NAME as FCM_STATE_NAME

RUN_PY = Path(__file__).resolve().parents[1] / "run.py"
_spec = importlib.util.spec_from_file_location("blink_live_events_app_run", RUN_PY)
run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run)

CALLBACK = "https://applinks.blink.com/signin/callback?code=abc&state=xyz"
AUTH = {"tier": "u011", "account_id": 1, "client_id": 2}


class AppTestCase(unittest.TestCase):
    """Runs the app on the real receiver loop (daemon.run).

    Only registration, renewal and the listener itself are replaced, since
    they would reach Google and Blink.
    """

    def setUp(self) -> None:
        self.data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, value in (
            ("DATA_DIR", self.data_dir),
            ("OPTIONS_PATH", self.data_dir / "options.json"),
            ("RETRY_MIN_SECONDS", 0),
        ):
            self.enterContext(patch.object(run, name, value))
        self.notifications: list[tuple[str, dict]] = []
        self.enterContext(
            patch.object(run, "persistent_notification", lambda service, data: self.notifications.append((service, data)))
        )
        self.enterContext(redirect_stdout(StringIO()))

        self.listen_results: list = []
        self.register_fcm = self.enterContext(patch.object(daemon, "register_fcm", side_effect=self._register_fcm))
        self.renew = self.enterContext(patch.object(daemon, "renew_fcm", side_effect=self._renew))
        self.reassociate = self.enterContext(patch.object(daemon, "associate_fcm_token", side_effect=self._associate))
        self.listen = self.enterContext(patch.object(daemon, "listen", side_effect=self._listen))
        self.package = run.ReceiverPackage()
        self.package.start_sign_in = Mock(return_value="https://api.oauth.blink.com/oauth/v2/authorize?x=1")
        self.package.associate_fcm_token = Mock(side_effect=self._associate)
        self.receiver = run.Receiver(self.package)

    def _register_fcm(self, _config, data_dir: Path) -> Path:
        path = data_dir / FCM_STATE_NAME
        if not path.exists():
            path.write_text(json.dumps({"status": "ready", "fcm_token": "token-1"}))
        return path

    def _renew(self, data_dir: Path) -> None:
        (data_dir / FCM_STATE_NAME).write_text(json.dumps({"status": "ready", "fcm_token": "token-2"}))
        self.reassociate(data_dir, interactive=False)

    def _listen(self, _data_dir: Path, _heartbeat_seconds: int) -> None:
        self.assertEqual(self.receiver.status, "running")
        result = self.listen_results.pop(0) if self.listen_results else None
        if result is not None:
            raise result

    def _associate(self, data_dir: Path, callback_url=None, interactive=True) -> Path:
        token = json.loads((data_dir / FCM_STATE_NAME).read_text())["fcm_token"]
        path = data_dir / AUTH_STATE_NAME
        path.write_text(json.dumps({**AUTH, "associated_fcm_token": token}))
        return path

    def signed_in(self) -> None:
        self._register_fcm(None, self.data_dir)
        self._associate(self.data_dir)

    def run_in_thread(self) -> tuple[threading.Thread, list]:
        result: list = []
        thread = threading.Thread(target=lambda: result.append(self.receiver.run()), daemon=True)
        thread.start()
        for _ in range(200):
            if self.receiver.status == "sign_in_needed":
                break
            thread.join(0.01)
        return thread, result


class SignInTests(AppTestCase):
    def test_first_start_asks_for_sign_in_and_listens_after_it(self) -> None:
        thread, result = self.run_in_thread()
        self.assertEqual(self.receiver.status, "sign_in_needed")
        self.assertEqual(self.notifications[-1][0], "create")
        self.listen.assert_not_called()

        self.assertIsNone(self.receiver.finish_sign_in(CALLBACK))
        thread.join(2)

        self.assertEqual(result, [0])
        self.package.associate_fcm_token.assert_called_once_with(run.DATA_DIR, callback_url=CALLBACK)
        self.listen.assert_called_once()
        self.assertEqual(self.notifications[-1][0], "dismiss")

    def test_rejects_an_address_that_is_not_the_callback(self) -> None:
        thread, _ = self.run_in_thread()
        error = self.receiver.finish_sign_in("https://example.com/signin/callback?code=abc")
        self.assertIn("not a Blink sign-in callback", error)
        self.package.associate_fcm_token.assert_not_called()
        self.receiver.finish_sign_in(CALLBACK)
        thread.join(2)

    def test_a_rejected_callback_keeps_waiting_for_sign_in(self) -> None:
        thread, result = self.run_in_thread()
        self.package.associate_fcm_token.side_effect = BlinkAccountError("oauth", "invalid_grant")
        error = self.receiver.finish_sign_in(CALLBACK)
        self.assertIn("did not accept", error)
        self.assertEqual(self.receiver.status, "sign_in_needed")
        self.assertEqual(result, [])

        self.package.associate_fcm_token.side_effect = self._associate
        self.assertIsNone(self.receiver.finish_sign_in(CALLBACK))
        thread.join(2)
        self.assertEqual(result, [0])

    def test_sign_in_is_refused_when_not_needed(self) -> None:
        self.receiver.set_status("running")
        url, error = self.receiver.start_sign_in()
        self.assertIsNone(url)
        self.assertIn("No sign-in", error)
        self.package.start_sign_in.assert_not_called()

    def test_blink_asking_for_a_new_sign_in_shows_the_page_again(self) -> None:
        self.signed_in()
        self.listen_results = [daemon.SetupRequired("run register-blink", {daemon.BLINK})]
        thread, result = self.run_in_thread()
        self.assertEqual(self.receiver.status, "sign_in_needed")
        self.receiver.finish_sign_in(CALLBACK)
        thread.join(2)
        self.assertEqual(result, [0])
        self.assertEqual(self.listen.call_count, 2)


class RecoveryTests(AppTestCase):
    def test_signed_in_receiver_just_listens(self) -> None:
        self.signed_in()
        self.assertEqual(self.receiver.run(), 0)
        self.package.associate_fcm_token.assert_not_called()
        self.listen.assert_called_once()

    def test_rejected_identity_is_replaced_without_the_page(self) -> None:
        self.signed_in()
        error = daemon.SetupRequired("run register-fcm and register-blink", {daemon.FCM, daemon.BLINK})
        self.listen_results = [error, error]
        self.assertEqual(self.receiver.run(), 0)
        self.renew.assert_called_once_with(run.DATA_DIR)
        self.package.associate_fcm_token.assert_not_called()
        self.assertEqual(self.listen.call_count, 3)

    def test_existing_session_is_pointed_at_the_identity_once(self) -> None:
        self._register_fcm(None, self.data_dir)
        (self.data_dir / AUTH_STATE_NAME).write_text(json.dumps(AUTH))  # from before the token was recorded
        self.assertEqual(self.receiver.run(), 0)
        self.reassociate.assert_called_once_with(run.DATA_DIR, interactive=False)
        self.receiver.run()
        self.reassociate.assert_called_once()

    def test_errors_are_retried_and_reported(self) -> None:
        self.signed_in()
        failures = iter([RuntimeError("gcm_register: network")])

        def register_fcm(config, data_dir):
            error = next(failures, None)
            if error:
                raise error
            return self._register_fcm(config, data_dir)

        self.register_fcm.side_effect = register_fcm
        self.listen_results = [RuntimeError("something unexpected")]

        with patch.object(run.time, "sleep") as sleep:
            self.assertEqual(self.receiver.run(), 0)

        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.listen.call_count, 2)
        created = [data["title"] for service, data in self.notifications if service == "create"]
        self.assertEqual(created, ["Blink Live Events receiver error"] * 2)
        self.assertEqual(self.notifications[-1][0], "dismiss")


class PageTests(AppTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(run, "INGRESS_PORT", 0))
        self.enterContext(patch.object(run, "INGRESS_PEER", "127.0.0.1"))
        self.server = run.serve_page(self.receiver)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"

    def request(self, path: str, body: dict | None = None, content_type: str = "application/json"):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read()

    def test_serves_the_page_and_status(self) -> None:
        status, body = self.request("")
        self.assertEqual(status, 200)
        self.assertIn(b"Blink Live Events Receiver", body)
        self.receiver.set_status("running")
        self.assertEqual(json.loads(self.request("status")[1])["status"], "running")

    def test_sign_in_returns_the_blink_url(self) -> None:
        self.receiver.set_status("sign_in_needed")
        status, body = self.request("sign-in", {})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["url"].startswith("https://api.oauth.blink.com/"))

    def test_finish_needs_json(self) -> None:
        self.receiver.set_status("sign_in_needed")
        self.assertEqual(self.request("finish", {"callback_url": CALLBACK}, "text/plain")[0], 415)
        self.package.associate_fcm_token.assert_not_called()

    def test_only_the_ingress_proxy_is_served(self) -> None:
        with patch.object(run, "INGRESS_PEER", "172.30.32.2"):
            self.assertEqual(self.request("status")[0], 403)


class StartupTests(AppTestCase):
    def test_refuses_a_receiver_url_that_is_not_a_webhook(self) -> None:
        run.OPTIONS_PATH.write_text(json.dumps({"webhook_url": "http://homeassistant:8123/"}))
        with patch.object(run, "drop_privileges"):
            self.assertEqual(run.main(), 1)


if __name__ == "__main__":
    unittest.main()
