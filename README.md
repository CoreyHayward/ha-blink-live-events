<h1 align="center"><img src="brand/readme-header.png" alt="Blink Live Events" width="720"></h1>

Receive Blink doorbell presses and camera motion in Home Assistant over Blink's cloud push channel. Events are forwarded as soon as Blink sends them, so automations do not wait for the polling cycle used by Home Assistant's [official Blink integration](https://www.home-assistant.io/integrations/blink/) or for a clip to finish. A Home Assistant custom integration exposes native event entities and a general event-bus event, so you can decide what automations or integrations to build.

This is a community reverse-engineered project, not an official Blink, Amazon, Google, or Home Assistant product. Blink can change its app and cloud API without notice.

[![Open Blink Live Events in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=CoreyHayward&repository=ha-blink-live-events) [![GHCR image pulls](https://ghcr-badge.elias.eu.org/shield/CoreyHayward/ha-blink-live-events/ha-blink-live-events)](https://github.com/CoreyHayward/ha-blink-live-events/pkgs/container/ha-blink-live-events)

## Quickstart

You need Home Assistant 2026.10.0 or newer, plus a Linux host with Docker Engine, Docker Compose v2, `curl`, and outbound internet access. The receiver can run on a separate host from Home Assistant, but it needs network access to HA's internal URL.

On Home Assistant OS you can skip the Docker host and run the receiver as a Home Assistant app instead: install the integration (step 1), then follow [Run the receiver as a Home Assistant app](#alternative-run-the-receiver-as-a-home-assistant-app).

1. **Install the Home Assistant integration.** In HACS, search for **Blink Live Events**, open the repository, select **Download**, and restart Home Assistant. You can also use the HACS button above. If it is not yet visible in your catalog, add `https://github.com/CoreyHayward/ha-blink-live-events` as a custom **Integration** repository. Add the integration, open **Configure → View receiver URL**, and copy the private URL. For a manual install, copy `custom_components/blink_live_events` into `<config>/custom_components/` and restart HA. If HA cannot show a receiver URL, configure its internal URL in **Settings → System → Network** first.

2. **Prepare the receiver.** On your Linux Docker host, download the Compose file and environment template:

   ```sh
   mkdir -p blink-live-events/receiver
   cd blink-live-events
   curl -fsSL https://raw.githubusercontent.com/CoreyHayward/ha-blink-live-events/main/receiver/compose.yaml -o receiver/compose.yaml
   curl -fsSL https://raw.githubusercontent.com/CoreyHayward/ha-blink-live-events/main/.env.example -o .env.example
   cp .env.example .env
   chmod 600 .env
   ```

   Put the copied URL in `.env` as `BLINK_LIVE_EVENTS_HA_WEBHOOK_URL`.

3. **Register Blink and start listening.** Run these commands from the setup directory:

   ```sh
   docker compose -f receiver/compose.yaml pull
   docker compose -f receiver/compose.yaml run --rm blink-live-events register-fcm
   docker compose -f receiver/compose.yaml run --rm -it blink-live-events register-blink
   docker compose -f receiver/compose.yaml up -d
   docker compose -f receiver/compose.yaml logs -f blink-live-events
   ```

   `register-blink` opens a Blink-hosted sign-in flow. Complete sign-in and verification in your browser, then paste the full callback URL into the hidden terminal prompt. The receiver never sees your password or verification code. Test with one doorbell press and one separate motion event.

See [Installation](#installation) for detailed setup, troubleshooting, and security information.

## Devices tested

End-to-end push reception and Home Assistant delivery were verified for the Blink Video Doorbell, Blink Mini Pan-Tilt Camera, and two Blink Outdoor 3 cameras below.

| Product | Blink-reported model | Events observed |
| --- | --- | --- |
| Blink Video Doorbell | `lotus` | Button press (`button_press`) and PIR motion (`category=media`, `event_type=pir`) |
| Blink Outdoor 3 (two units) | `catalina` | Motion on both units (`category=motion`, `event_type=cam2sm_motion`) |
| Blink Mini Pan-Tilt Camera (OWL) | `mini/owl` | Motion (`category=media`, `event_type=pir`); forwarded to HA and alert received |

The model identifiers come from Blink's app protocol. Testing covers only the listed hardware and app setup. The receiver does not keep a camera model allowlist: if Blink sends a push from another device with a non-empty `event_type`, it is still forwarded as a generic event for you to inspect and use.

## What you get

- `event.blink_live_events_doorbell` for doorbell presses.
- `event.blink_live_events_camera_motion` for camera motion.
- Optional per-camera devices, event entities and auto-resetting binary sensors discovered from incoming pushes.
- The `blink_live_events_event` HA event with a sanitized, documented event payload.
- A private, local-only HA webhook endpoint generated during integration setup.
- A standalone Docker Compose receiver for Linux hosts, including ARM64 systems such as Raspberry Pi.

The integration does not install notification automations or require Companion app services. It does not change the official Blink integration, camera entities, or live-view proxies.

### Optional per-camera discovery

After setup, trigger motion on a camera or press a doorbell. Home Assistant offers
the camera under **Settings → Devices & services → Discovered** once a push with
its camera ID arrives. Add the device or choose Ignore; no extra receiver or
webhook is needed. Cameras without an observed push containing an ID cannot be
discovered yet.

Each added camera has a motion event and motion binary sensor. Doorbells also
get a doorbell event and pulse binary sensor once a button press is observed.
The binary sensors turn on when their matching push arrives and turn off 15
seconds after the most recent matching push. This is a synthetic activity
indicator, not a continuous measurement of motion or occupancy. Use the event
entities when every individual press or motion notification matters.

The first push that discovers an unconfigured camera still reaches the existing
combined entities and event bus; individual camera entities receive subsequent
pushes after you add the camera. Ignoring a camera skips its individual entities
only, not the existing combined entities or bus. Existing automations continue
to work without any changes.

## How it works

```mermaid
flowchart LR
    B[Blink cloud] -->|FCM push| R[Standalone receiver]
    R -->|Local-only webhook| H[Home Assistant integration]
    H -->|event entities| E[Your automations]
    H -->|HA event bus| X[Custom integrations, scripts, and other consumers]
```

The receiver holds its own FCM identity and Blink client session. Home Assistant never receives Blink account credentials. The receiver forwards sanitized event metadata, including optional camera and network IDs, and any Blink video description title and text to Home Assistant. Private FCM IDs, Blink account IDs, transaction IDs, and raw push payloads stay in the receiver's private data volume.

## Installation

The custom integration requires Home Assistant 2026.10.0 or newer.

### 1. Install the Home Assistant integration

In HACS, search for **Blink Live Events**, open the repository, select **Download**, and restart Home Assistant. If it is not yet visible in your catalog, add `https://github.com/CoreyHayward/ha-blink-live-events` as a custom **Integration** repository. To install manually, copy `custom_components/blink_live_events` into `<config>/custom_components/` and restart HA.

In **Settings → Devices & services → Add integration**, add **Blink Live Events**. Open its **Configure** page and select **View receiver URL**. Copy this private URL for the receiver setup. If the URL is exposed, use **Rotate receiver URL** and update the receiver's `.env` file.

### 2. Download the receiver setup files

Use a Linux host with Docker Engine and Docker Compose v2, outbound internet access, and access to your HA local URL. The receiver makes an outbound connection to Google's MCS service (TCP 5228) and sends events to HA. It has no inbound listening port.

Download just the Compose file and environment template; you do not need to clone the source repository:

```sh
mkdir -p blink-live-events/receiver
cd blink-live-events
curl -fsSL https://raw.githubusercontent.com/CoreyHayward/ha-blink-live-events/main/receiver/compose.yaml -o receiver/compose.yaml
curl -fsSL https://raw.githubusercontent.com/CoreyHayward/ha-blink-live-events/main/.env.example -o .env.example
cp .env.example .env
chmod 600 .env
```

The receiver image includes the minimal Firebase client configuration currently used by the Blink Android app, so you do not need to extract values from the app. If Blink changes its Firebase project, override individual values in `.env`; see the [receiver guide](receiver/README.md). These are Firebase client identifiers, not user credentials or FCM registration tokens.

### 3. Register Blink and start listening

Set `BLINK_LIVE_EVENTS_HA_WEBHOOK_URL` in `.env` to the private URL from the integration's Configure screen. The default image tag is `latest` (the stable release). Set `BLINK_LIVE_EVENTS_IMAGE_TAG` to `main` to test the newest validated main-branch image, or to a release such as `v0.1.2` to pin a version. Pull the image for your host architecture:

```sh
docker compose -f receiver/compose.yaml pull
```

Create the independent FCM identity and associate it with Blink:

```sh
docker compose -f receiver/compose.yaml run --rm \
  blink-live-events register-fcm

docker compose -f receiver/compose.yaml run --rm -it blink-live-events register-blink
```

`register-blink` prints a Blink-hosted sign-in URL. Sign in and complete verification in your browser, then paste the full callback URL into the hidden terminal prompt. Your password and verification code are entered only on Blink's page.

**Without an interactive terminal** (a NAS UI, a remote shell, or automation): split sign-in into two commands. The first prints the URL and keeps the pending sign-in in the private data volume for 15 minutes. The second finishes it with the callback URL, read from stdin:

```sh
docker compose -f receiver/compose.yaml run --rm blink-live-events register-blink --start
docker compose -f receiver/compose.yaml run --rm -T blink-live-events register-blink --callback-url -
```

Paste the callback URL into the second command and press Enter, or pipe it in. `--callback-url <url>` also works, but leaves the URL in your shell history. The code in it is single-use and only works with the private verifier in the data volume.

Start the service and follow its logs:

```sh
docker compose -f receiver/compose.yaml up -d
docker compose -f receiver/compose.yaml logs -f blink-live-events
```

The listener waits for real Blink pushes. Test one doorbell press and a separate motion-only event to validate your own registration. A connected FCM transport alone does not prove Blink has associated the token.

See [receiver/README.md](receiver/README.md) for registration details, security, and troubleshooting limitations.

### Alternative: run the receiver as a Home Assistant app

On Home Assistant OS (or any install with the Supervisor), the receiver can run as an app next to Home Assistant instead of on a separate Docker host. It uses the same receiver image.

[![Add the repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FCoreyHayward%2Fha-blink-live-events)

Or add `https://github.com/CoreyHayward/ha-blink-live-events` under **Repositories** in the app store's **⋮** menu (**Settings → Apps**). Install **Blink Live Events Receiver**, paste the receiver URL from step 1 into its configuration and start it. Then select **Open Web UI** and sign in to Blink there: the app's own page replaces the terminal steps. Its Documentation tab has the details. This replaces steps 2 and 3.

### Container images and releases

After validation passes, pushes to `main` publish multi-architecture `linux/amd64` and `linux/arm64` images to GitHub Container Registry with the moving `main` tag and an immutable `sha-…` tag. Use `main` to try the newest code before a stable release.

Create a stable release from **Actions → Release → Run workflow** on the `main` branch. Choose a patch, minor, or major version bump. The workflow updates the Home Assistant integration's manifest version and the Home Assistant app's version and base image tag, runs receiver tests, Home Assistant tests, HACS validation, and hassfest, then publishes the versioned image plus `latest`, pushes the version commit to `main`, and creates a GitHub release with generated notes. The commit goes to `main` only after the image exists, because the app builds `FROM` that image tag. The `latest` tag always points to the newest stable release.

The image is `ghcr.io/coreyhayward/ha-blink-live-events` and can be pulled anonymously; no GHCR login is needed. The Compose default is `latest`. To pin a stable version, set `BLINK_LIVE_EVENTS_IMAGE_TAG` in `.env` to a published `v*` tag. To build from source instead, clone the repository and run `docker build -f receiver/Dockerfile -t ghcr.io/coreyhayward/ha-blink-live-events:local .`, then set `BLINK_LIVE_EVENTS_IMAGE_TAG=local` in `.env`.

## Home Assistant event contract

The integration fires `blink_live_events_event` once for every accepted push. Automations, scripts, custom integrations, and event listeners can subscribe to it. Known motion events map to `camera_motion`. This includes `pir` and `cv_motion` even when Blink reports `category=media`. Any other push with a non-empty `event_type` is forwarded as `classification: other`, including events from untested camera models and event types. No per-camera model list is required. Events without an `event_type` are retained privately by the receiver but are not forwarded. The integration keeps native event entities for doorbell presses and motion; generic events remain available through the event bus for custom integrations and automations. Its `event_data` fields are:

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer event contract version, initially `1`. |
| `source` | Always `blink_live_events`. |
| `event_id` | Stable SHA-256 delivery key used by the receiver to suppress duplicate delivery. |
| `classification` | `doorbell_press`, `camera_motion`, or `other` for a new event type. |
| `category` | Blink's notification category when present (`media` or `motion`). |
| `event_type` | Blink's event type, such as `button_press`, `cam2sm_motion`, `pir`, or `cv_motion`. |
| `ha_event_type` | HA semantic type: `ring` for a doorbell or `motion` for a camera. |
| `camera_name` | Blink camera name for motion events, when included by Blink. |
| `camera_id` | Blink camera identifier when included in the push. Derived from `camera`, falling back to `target_id`. |
| `network_id` | Blink network identifier when included in the push. Derived from `network`. |
| `provider_timestamp` | Provider send time in UTC, when present. |
| `created_at` | Blink event timestamp, when present. |
| `received_at` | Receiver UTC receipt timestamp. |
| `title` | Blink’s notification title for `smart_video_description` events, when present, up to 160 characters. |
| `description` | Blink’s description text for `smart_video_description` events, when present, up to 1,024 characters. |

Optional fields may be absent if the Blink push does not include them. `camera_id` and `network_id` are additive optional fields under schema version 1, so existing consumers can ignore them. For `other`, the minimum accepted fields are `event_id` and a non-empty `event_type`. The `event_type` field is Blink's raw event type; `ha_event_type` is present only for recognized doorbell and motion events. Event entity states use `ring` and `motion`, and their attributes contain sanitized metadata (with Blink's raw type exposed as `blink_event_type`).

### Build your own automation

One option is to listen to the integration event directly:

```yaml
triggers:
  - trigger: event
    event_type: blink_live_events_event
    event_data:
      classification: camera_motion
conditions: []
actions:
  - action: notify.notify
    data:
      title: Blink motion
      message: "{{ trigger.event.data.camera_name or 'A Blink camera' }} detected motion."
```

For a doorbell, set `classification: doorbell_press`. To handle a type that has not been mapped yet, filter on `classification: other` and branch on the raw `event_type`. Or automate from the native event entities by selecting one as an event trigger in the HA automation editor. An optional starting point is [`examples/automation-event-bus.yaml`](examples/automation-event-bus.yaml); the integration does not install it.

To target one camera, add its exact Blink name as `camera_name` in the event filter. For example, replace `Camera 1` below with the name in your Blink app:

```yaml
triggers:
  - trigger: event
    event_type: blink_live_events_event
    event_data:
      classification: camera_motion
      camera_name: "Camera 1"
```

If camera names are duplicated or may change, target the camera by its `camera_id` instead. You can see the ID in the event data in Developer Tools → Events while listening for `blink_live_events_event`:

```yaml
triggers:
  - trigger: event
    event_type: blink_live_events_event
    event_data:
      classification: camera_motion
      camera_id: "123456"
```

For a complete example from my setup, see [`examples/automation-notify-with-snapshot.yaml`](examples/automation-notify-with-snapshot.yaml). It maps my three camera names to their proxy entities and sends a text notification immediately. It then asks the proxy for a fresh snapshot; the proxy refresh action returns after Blink's image is cached. Home Assistant saves it with [`camera.snapshot`](https://www.home-assistant.io/actions/camera.snapshot/) and sends the image with the same notification tag, so Companion replaces the text version with the image version. [Companion supports replacing a notification by reusing its tag](https://companion.home-assistant.io/docs/notifications/notifications-basic/#replacing). Replace the camera and phone entity IDs with your own. The proxy refresh button wakes the camera and uses battery power. The example saves a unique image per event under `/media`; remove older images periodically. Companion attachments use Home Assistant's authenticated [`/media/local/` path](https://companion.home-assistant.io/docs/notifications/notification-attachments/).

## Security and limitations

- The HA webhook URL is a secret. HA registers it as local-only; keep the URL and `.env` private and rotate it if exposed.
- Receiver state in the Docker volume includes FCM and Blink session tokens plus private raw-message captures. Protect host backups of that volume.
- The integration and receiver do not send notifications by default.
- If Google rejects the receiver's FCM login, the listener registers a new FCM identity and re-associates it with Blink using the stored session. It retries that same identity with backoff for up to 15 minutes, keeping the retry window in persistent state so Docker restarts do not create more identities. If it still cannot connect, run `register-fcm` and `register-blink`. The `run` command, which the Home Assistant app uses, does those steps itself and asks for a Blink sign-in only when Blink requires one. A token that stops receiving pushes without a rejected login is not detected.
- Blink's app registration and OAuth flow may change. The receiver currently follows the Blink Android 60.0 protocol and needs revalidation after app updates.
- This project receives doorbell and motion events only. It does not provide camera streams or clips; use a separate camera/live-view integration for those.

Protocol notes and validation scope are documented in [the protocol investigation](docs/protocol-investigation.md).

## Development and validation

Run the receiver unit tests with Python 3.12 and its pinned requirements:

```sh
python -m pip install -r receiver/requirements.txt
python -m unittest discover -s receiver/tests -v
python -m unittest discover -s blink_live_events_receiver/tests -v
```

The second command tests the Home Assistant app's entry point against the receiver package.

Run the HA integration tests in a separate Python 3.14 environment because Home Assistant pins an `aiohttp` version that differs from the receiver's BlinkPy dependency:

```sh
python -m pip install -r requirements_test.txt
pytest -q
```

## Support

If Blink Live Events is useful to you, [support the project on PayPal](https://paypal.me/coreyhayward).

## License

Project code is released under the [MIT License](LICENSE). Vendored files retain the license shipped with their original source.
