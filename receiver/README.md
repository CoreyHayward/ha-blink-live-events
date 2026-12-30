# Standalone receiver

The receiver runs separately from Home Assistant. It keeps an independent Android-style FCM identity, links that identity to a Blink client session, listens for pushes over Google's MCS transport, acknowledges messages when Blink requests a receipt, and forwards supported events to the HA integration.

Read the repository [installation guide](../README.md) first. This file covers the receiver host and registration commands.

## Requirements

- Linux host with Docker Engine and Docker Compose v2; ARM64 and AMD64 are supported by the Python receiver.
- Outbound DNS and internet access, including TCP port 5228 for Google's MCS connection.
- The receiver's bundled Blink Android Firebase client configuration, with optional overrides in `.env`.
- A local-only Home Assistant webhook URL from the integration's Configure screen.

The receiver includes only the four Firebase client values it needs in `firebase-config.default.json`; you do not need to obtain the Blink APK or extract the values. These defaults match Blink Android 60.0 and may need updating if Blink changes its Firebase project. [Firebase describes its Android config as containing unique, non-secret identifiers](https://firebase.google.com/docs/android/google-services-plugin-and-file), and [Firebase API keys identify the project rather than authorize access](https://firebase.google.com/docs/projects/api-keys). The FCM token, Firebase installation credentials, and Blink session remain private per-installation state.

If Blink changes its Firebase values, add only the changed settings to the ignored `.env` file:

```dotenv
BLINK_LIVE_EVENTS_FIREBASE_API_KEY=...
BLINK_LIVE_EVENTS_FIREBASE_APP_ID=...
BLINK_LIVE_EVENTS_FIREBASE_PROJECT_ID=...
BLINK_LIVE_EVENTS_FIREBASE_SENDER_ID=...
```

These environment variables override the corresponding bundled values when creating the FCM identity. Changing them does not modify an identity already stored in the receiver's persistent data volume. Alternatively, supply a JSON file with any values to override by mounting it read-only into the one-shot registration container and passing `--firebase-config /path/in/container`. The JSON keys are `google_api_key`, `google_app_id`, `project_id`, and `gcm_defaultSenderId`.

The optional JSON file is merged over the bundled defaults, then any `.env` overrides are applied. Do not place FCM tokens, Firebase installation credentials, Blink credentials, or Blink session data in this file.

## Pull and register

Run these commands from the setup directory containing `receiver/compose.yaml` and `.env`:

```sh
docker compose -f receiver/compose.yaml pull
```

Create the independent FCM identity using the bundled values, or any overrides in `.env`:

```sh
docker compose -f receiver/compose.yaml run --rm blink-live-events register-fcm
```

In the integration's **Configure → View receiver URL** screen, copy the private URL into `.env` as `BLINK_LIVE_EVENTS_HA_WEBHOOK_URL`. Keep the URL private. It is a secret capability to publish Blink events to your HA instance.

Then associate the FCM identity with Blink:

```sh
docker compose -f receiver/compose.yaml run --rm -it blink-live-events register-blink
```

Open the printed URL in a trusted browser and sign in on Blink's hosted page. Complete verification there, then paste the full callback address into the hidden terminal prompt. The receiver does not ask for or store your Blink password or verification code.

**Without an interactive terminal** (a NAS UI, a remote shell, or automation): split sign-in into two commands. The first prints the URL and keeps the pending sign-in in the private data volume for 15 minutes. The second finishes it with the callback URL, read from stdin:

```sh
docker compose -f receiver/compose.yaml run --rm blink-live-events register-blink --start
docker compose -f receiver/compose.yaml run --rm -T blink-live-events register-blink --callback-url -
```

Paste the callback URL into the second command and press Enter, or pipe it in. `--callback-url <url>` also works, but leaves the URL in your shell history. The code in it is single-use and only works with the private verifier in the data volume.

Start the persistent listener:

```sh
docker compose -f receiver/compose.yaml up -d
docker compose -f receiver/compose.yaml logs -f blink-live-events
```

`FCM transport connected; waiting for Blink pushes` confirms that Google transport connected. Validate that the separate Blink association is accepted by generating one doorbell press and one motion-only event. A push must arrive from the cloud connection; successful registration alone is not event validation.

Blink doorbell motion currently arrives as `event_type=pir` under `category=media`; the receiver classifies it as camera motion. Other motion events use `cloud_motion` or `cam2sm_motion`. Any other push with a non-empty `event_type` is forwarded as a generic event, even when its category or camera model is unfamiliar. The Home Assistant integration requires an `event_id` and `event_type` for generic events; events without an event type are retained privately but not sent.

## Configuration and privacy

- The bundled Firebase file contains public client identifiers only. The ignored `.env` may contain replacement values; keep it out of commits.
- `.env` is ignored by Git. It contains the HA webhook URL; keep its permissions at `0600`.
- Receiver state is stored in the private Docker volume `receiver_blink-live-events-data`. It contains FCM and Blink session tokens plus private raw message captures. Protect backups of this volume accordingly.
- The HA payload includes optional camera and network IDs when Blink provides them. It omits Blink account IDs, transaction IDs, FCM IDs, and raw push data. New event types are not blocked by a per-camera or per-event allowlist.
- The Compose service has no published listening ports. It initiates the outbound FCM connection and sends events to HA.
- Change the webhook ID from the integration Configure flow if its URL is exposed, then update `.env` and restart the receiver.

## Current limitations

When Google rejects the receiver's FCM login, the listener renews its FCM identity and re-associates it with Blink through the stored session. It retries that same identity with backoff for up to 15 minutes. The retry window is saved in private state, so Docker restarts do not create additional identities. If it still cannot connect, run `register-fcm` and `register-blink`. The `run` command, which the Home Assistant app uses, does those steps itself and asks for a Blink sign-in only when Blink requires one. A token that stops receiving pushes without a rejected login is not detected. Blink may also change its app registration or OAuth flows without notice. The implementation has been validated against Blink Android 60.0; check compatibility after Blink app updates.

The receiver does not poll camera media, retrieve clips to detect events, or create camera entities. Existing Blink camera and live-view integrations can continue to run separately.
