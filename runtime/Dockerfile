# syntax=docker/dockerfile:1.7

# Keep the upstream runtime immutable.  The digest is the multi-platform
# manifest selected by Docker for the host architecture at build time.
ARG LINUXSERVER_FIREFOX_IMAGE=lscr.io/linuxserver/firefox@sha256:3d7674ea77873beb872c7a8e2e24f0c5cab27895d83926c96f30820cfaf5d2f6

FROM node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498 AS web-build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html .
COPY tsconfig.json tsconfig.app.json tsconfig.node.json vite.config.ts eslint.config.js ./
COPY src ./src
COPY public ./public
ENV VITE_FARSIDE_RUNTIME_ENABLED=true
RUN npm run build

FROM nginx:1.29-alpine@sha256:5616878291a2eed594aee8db4dade5878cf7edcb475e59193904b198d9b830de AS farside-web-runtime
RUN apk upgrade --no-cache
COPY runtime/nginx.conf /etc/nginx/nginx.conf
COPY runtime/farside-nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /src/dist /usr/share/nginx/html
USER 101:101
EXPOSE 8080

FROM ${LINUXSERVER_FIREFOX_IMAGE} AS firefox-runtime

# Firefox uses the Ubuntu base image library for AAC decoding.
USER root
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends libavcodec62 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /usr/lib/firefox/distribution/extensions

# This is the signed AMO artifact.  The checksum makes a changed or replaced
# download fail the image build instead of silently changing the browser.
ADD --checksum=sha256:5ffd52b863d5a02a639423e90252f7a7f8866c5599e360970f4d1f69dfc4b74a \
    https://addons.mozilla.org/firefox/downloads/file/5316374/ublock_origin-1.77.4.xpi \
    /usr/lib/firefox/distribution/extensions/uBlock0@raymondhill.net.xpi
COPY runtime/policies.json /usr/lib/firefox/distribution/policies.json
COPY runtime/pulse-client.conf /etc/farside/pulse-client.conf
COPY runtime/profile_store.py /usr/local/bin/profile_store.py
COPY runtime/probe_contract.py /usr/local/bin/probe_contract.py
COPY runtime/ublock_readiness.py /usr/local/bin/ublock_readiness.py
COPY runtime/firefox-autostart-init /custom-cont-init.d/99-farside-autostart
COPY runtime/session_worker.py /usr/local/bin/farside-session-worker
COPY runtime/firefox_sandbox.py /usr/local/bin/firefox_sandbox.py
COPY runtime/firefox_launcher.py /usr/local/bin/farside-firefox-launcher
COPY runtime/tabs_state.py /usr/local/bin/tabs_state.py
COPY runtime/session-worker-init /custom-cont-init.d/98-farside-session-worker
COPY runtime/session-worker-service /custom-services.d/farside-session-worker
RUN chmod 0444 /usr/lib/firefox/distribution/policies.json \
    /usr/lib/firefox/distribution/extensions/uBlock0@raymondhill.net.xpi \
    /usr/local/bin/farside-session-worker \
    /usr/local/bin/firefox_sandbox.py \
    /usr/local/bin/farside-firefox-launcher \
    /usr/local/bin/tabs_state.py \
    /usr/local/bin/profile_store.py \
    /usr/local/bin/probe_contract.py \
    /usr/local/bin/ublock_readiness.py \
    && chmod 0555 \
    /custom-cont-init.d/98-farside-session-worker \
    /custom-services.d/farside-session-worker

COPY runtime/tabs-extension/host.py /usr/local/libexec/farside-tabs-host
COPY runtime/tabs-extension/native-messaging-host.json /usr/lib/mozilla/native-messaging-hosts/farside_tabs.json
COPY runtime/tabs-extension/verify_signed_xpi.py /usr/local/bin/verify-farside-tabs-xpi
COPY runtime/tabs-extension/manifest.json runtime/tabs-extension/background.js /usr/local/share/farside-tabs-source/
RUN mkdir -p /etc/farside \
    && chmod 0555 /usr/local/libexec/farside-tabs-host /usr/local/bin/verify-farside-tabs-xpi \
    && chmod 0444 /usr/lib/mozilla/native-messaging-hosts/farside_tabs.json

FROM ${LINUXSERVER_FIREFOX_IMAGE} AS egress-runtime

# The egress sidecar shares its network namespace with the browser.  It
# installs the packet filter and serves the fixed root-only probe controller;
# it has no host mounts.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends nftables \
    && rm -rf /var/lib/apt/lists/*
COPY runtime/egress.nft /etc/farside/egress.nft
COPY runtime/egress_control.py /usr/local/bin/farside-egress-control
COPY runtime/probe_contract.py /usr/local/bin/probe_contract.py
RUN chmod 0444 /etc/farside/egress.nft \
    && chmod 0444 /usr/local/bin/probe_contract.py \
    && chmod 0555 /usr/local/bin/farside-egress-control
ENTRYPOINT ["/bin/sh", "-c", "sed -e \"s/172.30.0.3/${FARSIDE_WEB_IP:-172.30.0.3}/g\" -e \"s/172.30.0.2/${FARSIDE_EGRESS_IP:-172.30.0.2}/g\" /etc/farside/egress.nft > /tmp/farside-egress.nft && nft -f /tmp/farside-egress.nft && exec python3 /usr/local/bin/farside-egress-control --host 127.0.0.1 --port 3031"]

# Dedicated disposable image for the end-to-end worker/controller/firewall
# startup-gate integration check. It is never used by the production Compose
# services and carries no extra runtime daemon.
FROM firefox-runtime AS firefox-egress-integration
RUN apt-get update \
    && apt-get install -y --no-install-recommends nftables \
    && rm -rf /var/lib/apt/lists/*
COPY runtime/egress.nft /etc/farside/egress.nft
COPY runtime/session_worker.py /usr/local/bin/session_worker.py
COPY runtime/egress_control.py /usr/local/bin/egress_control.py
COPY runtime/probe_contract.py /usr/local/bin/probe_contract.py
RUN chmod 0444 /etc/farside/egress.nft /usr/local/bin/session_worker.py /usr/local/bin/egress_control.py /usr/local/bin/probe_contract.py

# Disposable stream smoke only. The Compose override mounts /farside-data as
# a size-limited tmpfs; production continues to use firefox-runtime and its
# mandatory host-verified bounded ext4 store.
FROM firefox-runtime AS firefox-ephemeral-stream-smoke
COPY runtime/session-worker-service-ephemeral /custom-services.d/farside-session-worker
COPY runtime/session_worker.py /usr/local/bin/session_worker.py
COPY runtime/session_worker_ephemeral_smoke.py /usr/local/bin/farside-session-worker-ephemeral
COPY runtime/probe_contract.py /usr/local/bin/probe_contract.py
RUN chmod 0444 /usr/local/bin/session_worker.py /usr/local/bin/probe_contract.py \
    && chmod 0555 /custom-services.d/farside-session-worker /usr/local/bin/farside-session-worker-ephemeral
