# Blink Live Events Receiver

Runs the [Blink Live Events](https://github.com/CoreyHayward/ha-blink-live-events) receiver as a Home Assistant app, so Home Assistant OS users don't need a separate Docker host. It keeps a connection to Blink's cloud push channel and forwards doorbell presses and motion to the Blink Live Events integration as soon as Blink sends them.

The app runs the same receiver image as the standalone Docker setup. See the Documentation tab for setup.
