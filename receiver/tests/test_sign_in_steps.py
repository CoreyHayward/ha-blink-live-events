from __future__ import annotations

import hashlib
import json
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import receiver.blink_live_events.__main__ as cli
import receiver.blink_live_events.blink_account as blink_account
from receiver.blink_live_events.blink_account import (
    OAUTH_LOGIN_TTL_SECONDS,
    OAUTH_REDIRECT_URI,
    PENDING_SIGN_IN_NAME,
    BlinkAccountError,
    _base64url,
    associate_fcm_token,
    start_sign_in,
)
from receiver.blink_live_events.state import read_json


def _ready_fcm(data_dir: Path) -> None:
    (data_dir / "fcm-state.json").write_text(json.dumps({
        "status": "ready", "fcm_token": "test-fcm-token",
    }))


def _callback(state: str, code: str = "private-one-time-code") -> str:
    return OAUTH_REDIRECT_URI + "?" + urlencode({"code": code, "state": state})


TOKENS = json.dumps(
    {"access_token": "access", "refresh_token": "refresh", "expires_in": 3600}
).encode()
TIER = json.dumps({"tier": "test-tier", "account_id": 123}).encode()


class StartSignInTests(unittest.TestCase):
    def test_start_saves_private_pending_sign_in_and_returns_matching_url(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            with patch.object(blink_account, "_request") as request:
                url = start_sign_in(data_dir)

            pending_path = data_dir / PENDING_SIGN_IN_NAME
            pending = read_json(pending_path)
            fields = parse_qs(urlsplit(url).query)
            challenge = _base64url(hashlib.sha256(pending["verifier"].encode()).digest())

            request.assert_not_called()
            self.assertEqual(pending_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(fields["state"], [pending["oauth_state"]])
            self.assertEqual(fields["hardware_id"], [pending["hardware_id"]])
            self.assertEqual(fields["code_challenge"], [challenge])
            self.assertNotIn(pending["verifier"], url)

    def test_start_requires_fcm_registration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            with self.assertRaisesRegex(BlinkAccountError, "fcm_registration_not_ready"):
                start_sign_in(data_dir)
            self.assertFalse((data_dir / PENDING_SIGN_IN_NAME).exists())


class FinishSignInTests(unittest.TestCase):
    def test_callback_finishes_sign_in_and_associates_receiver(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            start_sign_in(data_dir)
            pending = read_json(data_dir / PENDING_SIGN_IN_NAME)
            with patch.object(blink_account, "_request", side_effect=[
                (200, {}, TOKENS),
                (200, {}, TIER),
                (200, {"Client-Id": "456"}, b"{}"),
                (200, {}, b"{}"),
            ]) as request:
                associate_fcm_token(data_dir, callback_url=_callback(pending["oauth_state"]))

            exchange = request.call_args_list[0].kwargs["form"]
            self.assertEqual(exchange["code"], "private-one-time-code")
            self.assertEqual(exchange["code_verifier"], pending["verifier"])
            self.assertEqual(
                request.call_args_list[3].args[1],
                "https://rest-test-tier.immedia-semi.com/clients/456/update",
            )
            auth = read_json(data_dir / "blink-auth.json")
            self.assertEqual(auth["hardware_id"], pending["hardware_id"])
            self.assertEqual(auth["oauth_client_id"], "android")
            self.assertFalse((data_dir / PENDING_SIGN_IN_NAME).exists())

    def test_callback_without_pending_sign_in_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            with patch.object(blink_account, "_request") as request:
                with self.assertRaisesRegex(BlinkAccountError, "no_pending_sign_in"):
                    associate_fcm_token(data_dir, callback_url=_callback("any"))
            request.assert_not_called()

    def test_expired_sign_in_is_refused_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            start_sign_in(data_dir)
            pending_path = data_dir / PENDING_SIGN_IN_NAME
            pending = read_json(pending_path)
            pending["started_at"] = time.time() - OAUTH_LOGIN_TTL_SECONDS - 1
            pending_path.write_text(json.dumps(pending))
            with patch.object(blink_account, "_request") as request:
                with self.assertRaisesRegex(BlinkAccountError, "sign_in_expired"):
                    associate_fcm_token(data_dir, callback_url=_callback(pending["oauth_state"]))
            request.assert_not_called()
            self.assertFalse(pending_path.exists())

    def test_mismatched_callback_keeps_pending_sign_in_for_a_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            start_sign_in(data_dir)
            with patch.object(blink_account, "_request") as request:
                with self.assertRaisesRegex(BlinkAccountError, "state_mismatch"):
                    associate_fcm_token(data_dir, callback_url=_callback("wrong-state"))
            request.assert_not_called()
            self.assertTrue((data_dir / PENDING_SIGN_IN_NAME).exists())

    def test_spent_code_removes_pending_sign_in_even_when_blink_refuses_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            start_sign_in(data_dir)
            pending = read_json(data_dir / PENDING_SIGN_IN_NAME)
            with patch.object(blink_account, "_request", return_value=(400, {}, b"{}")):
                with self.assertRaisesRegex(BlinkAccountError, "http_400"):
                    associate_fcm_token(data_dir, callback_url=_callback(pending["oauth_state"]))
            self.assertFalse((data_dir / PENDING_SIGN_IN_NAME).exists())
            self.assertFalse((data_dir / "blink-auth.json").exists())


class CommandLineTests(unittest.TestCase):
    def test_start_prints_url_without_private_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            _ready_fcm(data_dir)
            stdout = StringIO()
            with patch("sys.argv", ["prog", "--data-dir", directory, "register-blink", "--start"]), \
                    redirect_stdout(stdout):
                self.assertEqual(cli.main(), 0)
            pending = read_json(data_dir / PENDING_SIGN_IN_NAME)
            self.assertIn("https://api.oauth.blink.com/oauth/v2/authorize?", stdout.getvalue())
            self.assertNotIn(pending["verifier"], stdout.getvalue())

    def test_callback_dash_reads_url_from_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch("sys.argv", ["prog", "--data-dir", directory, "register-blink",
                                    "--callback-url", "-"]), \
                    patch("sys.stdin", StringIO(_callback("s") + "\n")), \
                    patch.object(cli, "associate_fcm_token",
                                 return_value=Path(directory) / "blink-auth.json") as associate, \
                    redirect_stdout(StringIO()):
                self.assertEqual(cli.main(), 0)
            self.assertEqual(associate.call_args.kwargs["callback_url"], _callback("s"))

    def test_run_without_a_terminal_says_to_sign_in(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _ready_fcm(Path(directory))
            stderr = StringIO()
            with patch("sys.argv", ["prog", "--data-dir", directory, "run"]), \
                    patch("sys.stdin", StringIO()), \
                    patch("sys.stderr", stderr), \
                    patch.object(cli, "associate_fcm_token") as associate, \
                    redirect_stdout(StringIO()):
                self.assertEqual(cli.main(), 1)
            associate.assert_not_called()
            self.assertIn("run register-blink", stderr.getvalue())

    def test_start_and_callback_url_are_exclusive(self) -> None:
        with patch("sys.argv", ["prog", "register-blink", "--start", "--callback-url", "x"]), \
                patch("sys.stderr", StringIO()):
            with self.assertRaises(SystemExit):
                cli.main()


if __name__ == "__main__":
    unittest.main()
