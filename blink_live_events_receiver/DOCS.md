# Blink Live Events Receiver

This app runs the Blink Live Events receiver inside Home Assistant. It makes outbound connections only: to Google's push service (TCP 5228), to Blink, and to Home Assistant's webhook. It opens no ports on your network; its sign-in page is reached only through Home Assistant.

## Setup

1. Install the **Blink Live Events** integration (from HACS) and add it in **Settings → Devices & services**. Open its **Configure** page, select **View receiver URL** and copy the URL.
2. In this app's **Configuration** tab, paste that URL into **Receiver URL** and save.
3. Start the app and select **Open Web UI**.
4. Select **Sign in to Blink**. Blink's own page opens in a new tab; sign in and complete verification there. Your password and verification code are entered only on Blink's page. Do this on a computer: on a phone with the Blink app installed, the last step opens the app instead.
5. Blink then redirects to an `applinks.blink.com/signin/callback?...` address. The page itself may not load; that is expected. Copy the full address from the browser's address bar and paste it into the field on the app's page. The sign-in finishes on its own.
6. The page shows that the receiver is running. Press the doorbell to test.

The address holds a single-use code that only works with this app's sign-in. If Blink rejects it, select **Sign in to Blink** again.

## When Blink needs a new sign-in

If the receiver can no longer refresh its Blink session, the app shows a notification in Home Assistant that links to its page. Sign in again as in steps 4 and 5. If the receiver stops with any other error, the app shows a notification too and keeps retrying.

The app can only notice problems the receiver reports. If Blink quietly stops sending pushes, nothing looks wrong until a doorbell press fails to arrive, so test with a press after any change on the Blink side.

## Stopping or switching accounts

To stop receiving events, stop or uninstall the app; uninstalling also deletes its Blink session from `/data`. To use a different Blink account, uninstall and reinstall the app and sign in again. The receiver's client may stay registered in your Blink account after that.

## Receiver URL

The URL is a secret: anyone on your network who has it can send events to the integration. If you rotate it in the integration's **Configure** page, update **Receiver URL** here and restart the app.

The URL from the Configure page usually works as it is. If it points to an address the app cannot reach, use `http://homeassistant:8123/api/webhook/...` with the same webhook ID (with `https` or another port if Home Assistant's HTTP server is set up that way).

## Moving from the standalone receiver

The app registers its own push identity and Blink session, so it does not need the standalone receiver's data. Stop the standalone container once the app works, so Home Assistant doesn't receive every event twice.

## Data and backups

The push identity, Blink session and event history are stored in the app's private `/data` folder and are included in Home Assistant backups. Treat those backups as sensitive.
