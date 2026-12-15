# Deploy Farside on Linux

Farside v0.1.0-alpha is a single-session engineering alpha. A mobile or desktop browser connects to the PWA gateway over HTTPS. The authenticated broker starts Firefox in an isolated container and the gateway carries the existing Selkies video, audio and input stream over same-origin WebSockets. StarGate and Tailscale are optional. Authentication uses provisioned local accounts.

## Requirements

- Native Linux AMD64 or ARM64 with Docker Engine and the Docker Compose plugin. Host setup uses Bash, Python 3, GNU coreutils, util-linux and e2fsprogs. AMD64 has signed runtime acceptance. ARM64 has image-build evidence. Native ARM64 validation, including Raspberry Pi 5, is a future objective. See the [Pi compatibility report](pi5-compatibility.md).
- Enabled Landlock ABI 3 or newer, working nftables in network namespaces, Docker bridge networking, cgroup memory limits, and loop devices and ext4 for the bounded profile store. Run `scripts/farside.sh check` with access to the intended Docker daemon. Container startup also verifies the runtime boundaries.
- Start with a 4-core system and 4 GiB RAM reserved for this service when using the default 2 GiB browser limit. For the example store, reserve 4 GiB in its filesystem and allow at least another 4 GiB free in Docker's data root for building and extracting images. Keep extra space for backups. These are planning figures, with actual performance dependent on the host and workload.
- A trusted HTTPS reverse proxy on the host with WebSocket support and access restricted to the intended private network. See the [private HTTPS example](alpha-acceptance.md#private-https-on-an-independent-linux-host). The gateway binds to host loopback.
- A release source checkout and its matching `farside-tabs-snapshot-0.1.1.xpi` and `SHA256SUMS` files. User installations use the approved release artifact. Signing accounts are required only by maintainers preparing changed extensions.

## Setup

1. From the versioned source checkout, run `scripts/farside.sh check`. Reserve a free loopback port and an unused Docker subnet. Check `docker network ls` and `docker network inspect` for overlaps. If you change `FARSIDE_SUBNET`, assign distinct addresses in it to `FARSIDE_EGRESS_IP`, `FARSIDE_WEB_IP`, and `FARSIDE_BROKER_IP`. Set `FARSIDE_TRUSTED_PROXY_IP` to the same address as `FARSIDE_WEB_IP`. Give each installation its own Compose project and network name.
2. Copy `runtime/.env.example` to a mode-`0600` file outside the checkout (the examples below use `/etc/farside/runtime.env`). Set absolute paths and both origin fields to the chosen exact HTTPS origin, including any nondefault port. Set `FARSIDE_COOKIE_SECURE=true` and generate the stream secret with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. Keep the environment file, the users file and backups private.
3. Verify the XPI with `sha256sum -c SHA256SUMS` from the directory containing the release artifact. Mount the original XPI by setting `FARSIDE_TABS_SIGNED_XPI` to its absolute path and `FARSIDE_TABS_SIGNED_XPI_SHA256` to the published digest. The [acceptance runbook](alpha-acceptance.md#mozilla-signed-tabs-extension) also documents the source comparison. Firefox verifies Mozilla's signature during production startup.
4. Provision and verify the [bounded persistent store](../README.md#set-up-a-local-test-instance). Use the lifecycle mount unit provided for the default path on systemd hosts, or organize an equivalent startup ordering on other hosts. Mount the store before starting the stack and keep one browser container per store.
5. Build the four images and generate the account hash using the built image. Docker builds the PWA, so the host does not need Node.js:

   ```sh
   scripts/farside.sh build /etc/farside/runtime.env
   docker run --rm -it --network none farside/broker:local \
     python3 /srv/farside/broker.py hash-password
   ```

   Put the generated hash in the users JSON file, using the format `[{"username":"owner","passwordHash":"GENERATED_HASH"}]`. Set the file owner to the numeric `FARSIDE_BROKER_UID` and mode `0600`. Use a unique strong password.
6. Start the stack, apply the dedicated private HTTPS route, and run the [HTTPS acceptance checks](alpha-acceptance.md#private-https-on-an-independent-linux-host). A healthy gateway alone does not prove that signed Firefox starts; sign in and start a session.

Commands must be run by an administrator or another account with access to the selected Docker daemon and private environment file. For the example root-owned configuration, prefix the script commands with `sudo`.

| Operation | Command from the source checkout |
| --- | --- |
| Start | `scripts/farside.sh start /etc/farside/runtime.env` |
| Status | `scripts/farside.sh status /etc/farside/runtime.env` |
| Stop | End active sessions in the PWA first, then run `scripts/farside.sh stop /etc/farside/runtime.env` |
| Remove runtime | `scripts/farside.sh remove /etc/farside/runtime.env` preserves volumes and profiles |
| Uninstall | Remove the runtime, disable only its HTTPS route and any dedicated recovery service, then unmount and disable its profile unit. Keep the store and configuration until backups are verified. |

## Session lifecycle and performance

**Idle.** The gateway, broker, egress firewall and supervised engine container are ready. Firefox is stopped. Selkies and the display/audio services have a small standby footprint. Unmuting a connected stream starts capture. The broker has no Docker socket.

**Active.** An authenticated request for a persistent or private session starts Firefox, checks signed uBlock Origin and the signed tabs extension, and authorizes the stream. There is one active Firefox session per deployment.

**Shutdown.** **End session** or exceeding the idle or absolute limit revokes streaming authorization, terminates Firefox, and resets Selkies so old stream sockets close. Persistent profiles return to root ownership. The private profile is removed once process shutdown is confirmed. A failed cleanup keeps the slot reserved until the runtime can verify recovery.

| Setting | Default | Effect |
| --- | --- | --- |
| `FARSIDE_IDLE_MINUTES` | 30 | Idle session expiry in minutes |
| `FARSIDE_SESSION_MINUTES` | 720 | Absolute session lifetime in minutes |
| `FARSIDE_VIDEO_FPS` | `30-30` | Fixed frame-rate target, using Selkies range syntax |
| `FARSIDE_VIDEO_CRF` | 25 | Encoder quality. Increasing CRF reduces quality and generally bandwidth. |
| `FARSIDE_VIDEO_WIDTH`, `FARSIDE_VIDEO_HEIGHT` | 0, 0 | Follow the client viewport. Set both explicitly for a fixed streaming size. |
| `FARSIDE_BROWSER_CPUS`, `FARSIDE_BROWSER_MEMORY` | 2.0, 2g | Browser-container CPU quota and memory ceiling. Keep memory at or above the 512 MiB reservation. |

On a low-power host, test a fixed landscape size such as 1280 × 720, or reduce the frame rate if motion is less important. Hardware and websites vary in decoding cost. See the [release evidence](release-readiness.md) for measured AMD64 results and client limitations.

## Troubleshooting

- **Startup fails.** Check the Compose service status and browser logs. Verify the host has active Landlock, cgroup memory limits and the ext4 profile mount. Recheck the full XPI digest and source revision before investigating the extension; leave signature enforcement and the readiness gates enabled.
- **The PWA loads but there is no stream.** Verify exact HTTPS origins, certificate trust, WebSocket forwarding, and a same-origin request to `/engine/`. Before login that request should return 401. Check for an expired session or a lease held by another account.
- **Video plays without sound.** Start the media inside Firefox, then tap **Unmute audio** in Farside. If foregrounding left Safari suspended, tap inside the stream or toggle mute again. Try a known plain media source and note whether Firefox's own playback counter stops or only Farside's output stops. The client slider sets remote volume; the device controls its local output.
- **Profiles cannot be written.** Inspect free space on both the bounded profile mount and Docker's filesystem. Stop the stack before taking a backup, restoring files, or replacing the store.
- **Video is slow or stops.** Capture elapsed time, source, client, stream reconnect state and browser container limits. Check container CPU and memory plus host thermal/throttle data. Web pages, site-specific media and iOS background behavior can differ from controlled media tests.

## Update, backup and rollback

End the active lease and stop the stack. Back up the stopped bounded profile image and private configuration, and securely record the release revision, XPI digest and four image IDs. For a quick rollback, save the four currently tagged images to a protected archive with `docker image save` before replacing the tags. Check that the archive can be read. Keep the previous source checkout and XPI together.

Build from a reviewed versioned checkout with the matching signed artifact, then start with the same private setup and repeat the acceptance checks. For rollback, stop the new stack, load the saved images with `docker image load`, use the previous checkout and XPI, and restore the stopped-state backup if Firefox profile formats changed. The backup can include cookies, history, bookmarks and downloads. Protect it like credentials. See the [update checklist](alpha-acceptance.md#runtime-updates-and-rollback).
