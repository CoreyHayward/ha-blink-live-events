# The app runs the published receiver image unchanged; run.py only adds the
# Home Assistant app glue (options, the Blink sign-in page, notifications).
# The release workflow pins this tag to the release, in step with
# config.yaml's version. Supervisor builds run.py from the branch it tracks on
# top of that image, so between releases run.py must keep working with the
# last released receiver. Until the first release with daemon.run this is the
# main image.
FROM ghcr.io/coreyhayward/ha-blink-live-events:main

LABEL \
    org.opencontainers.image.title="Blink Live Events Receiver" \
    org.opencontainers.image.description="Home Assistant app for the Blink Live Events receiver" \
    org.opencontainers.image.source="https://github.com/CoreyHayward/ha-blink-live-events" \
    org.opencontainers.image.licenses="MIT"

# The Supervisor mounts /data owned by root. run.py starts as root, hands
# /data to the receiver's unprivileged user and drops root before doing
# anything else.
USER root
ENV PYTHONPATH=/opt
COPY run.py index.html /opt/app/
ENTRYPOINT ["python", "/opt/app/run.py"]
