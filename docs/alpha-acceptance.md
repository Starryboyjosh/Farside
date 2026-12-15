# Farside alpha acceptance

Record the Git revision, signed XPI SHA-256, immutable image IDs, and host and client versions. Use a fresh test profile store and synthetic users.

## Mozilla-signed tabs extension

Use the approved versioned XPI supplied with the release candidate or a release. Supply the XPI and its lowercase SHA-256 through the test environment and store it outside Git. If the packaged extension changes, follow the [maintainer signing steps](../README.md#set-up-a-local-test-instance) for the new revision and keep AMO credentials in the signing environment.

If the account already has an approved unlisted `0.1.1` upload, download that signed XPI from the add-on's version page. Use the verification command below to confirm it matches the current source. Local preflight with Mozilla's `web-ext` 10.8.0 reported zero errors and one Android compatibility warning because Android 140 predates the data collection declaration. The extension runs in desktop Firefox on the Linux server. [Mozilla self-distribution instructions](https://extensionworkshop.com/documentation/develop/getting-started-with-web-ext/#sign-your-extension-for-self-distribution)

With `xpi_path` and `xpi_sha256` set to the owner-supplied artifact and digest, check the release input before installing it.

```sh
python3 runtime/tabs-extension/verify_signed_xpi.py "$xpi_path" \
  --source-dir runtime/tabs-extension --sha256 "$xpi_sha256"
```

On a Linux Docker host with the profile-smoke prerequisites in the README, run the isolated signed acceptance before deploying:

```sh
npm run runtime:profiles:smoke -- \
  --signed-tabs-xpi "$xpi_path" --signed-tabs-sha256 "$xpi_sha256"
```

The runner verifies a disposable copy of the XPI before provisioning, then audits the required gate, digest and read-only mount in the Compose configuration. The test waits for Firefox-owned active tab and history snapshots, checks that the second account cannot see the first account’s visit, and checks private-library suppression. It also runs the bounded profile persistence and crash cleanup checks with synthetic users.

The approved `0.1.1` archive contains the reviewed JavaScript byte for byte and Mozilla's two-space JSON serialization of the reviewed manifest. The startup verifier checks the exact archive digest, one of those two manifest representations, and the executable source bytes. Firefox checks the signature on installation.

Use the base Compose configuration, which pins `FARSIDE_TABS_REQUIRED=1`. A successful session start verifies that Firefox accepted the signed add-on and sent a valid native-messaging snapshot to the worker. In the client, open **Tabs & library**, navigate a public URL with a known redirect, and confirm the tab title and destination host match Firefox. Check that new tabs appear and tabs selected or closed in the streamed Firefox update the panel.

Visit a public page in a persistent session and bookmark it. Allow up to 30 seconds for library refresh. Reopen the profile and check both records. Sign in with a second account and check that its records exclude the first account’s entries. Start a private session and confirm the library is suppressed and visits stay out of the persistent profile. End the lease and verify it no longer authorizes the old stream URL.

## Private HTTPS on an independent Linux host

The Compose gateway listens on the host's loopback interface. For a dedicated Caddy instance on the same host, replace the example hostname, private interface address, and certificate paths in this Caddyfile. Use a certificate valid for the hostname with a chain trusted by each client. Keep the backend port on loopback and restrict the HTTPS listener to the intended private interface or network.

```caddyfile
{
    auto_https disable_redirects
}

https://browser.example.net {
    bind 10.0.0.25
    tls /etc/caddy/tls/farside-fullchain.pem /etc/caddy/tls/farside-key.pem
    reverse_proxy 127.0.0.1:13000
}
```

Set `FARSIDE_PUBLIC_ORIGIN=https://browser.example.net`, `FARSIDE_ALLOWED_ORIGINS=https://browser.example.net`, and `FARSIDE_COOKIE_SECURE=true` in the deployment environment. If the HTTPS listener uses a nonstandard port, include it in both origins. Caddy's reverse proxy passes WebSocket upgrades to the same gateway as page and API requests. Keep the default forwarded-header trust boundary unless an additional proxy is explicitly configured. See the README for the optional per-client login throttling setup. [Caddy reverse proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy), [listener binding](https://caddyserver.com/docs/caddyfile/directives/bind), [TLS configuration](https://caddyserver.com/docs/caddyfile/directives/tls)

Validate the configuration with `caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` before applying it. From a trusted client, request `https://browser.example.net/healthz` and confirm a successful response with a valid certificate. An anonymous request to `https://browser.example.net/engine/` should return `401`. After login, confirm the session cookie is Secure, HttpOnly and SameSite=Strict. Check that the stream connects over `wss://browser.example.net/engine/api/websockets`, then confirm video and reconnect in the browser.

## Isolated Raspberry Pi 5 test

This procedure is retained for future portability work. Run it only on a compatible, owner-authorized, 64-bit Linux Pi 5. For this alpha, use the [independent Linux deployment guide](deploy.md).

1. Verify the revision and record the host baseline.

   ```sh
   git rev-parse HEAD
   uname -rm
   nproc
   free -h
   docker version
   docker compose version
   sudo df -h /srv "$(docker info --format '{{.DockerRootDir}}')"
   docker system df
   ip -brief address
   ip route
   ss -ltn
   docker network ls
   docker compose ls
   ls -l /dev/loop-control
   sudo losetup --find
   python3 -c 'import ctypes; c=ctypes.CDLL(None, use_errno=True); abi=c.syscall(444, 0, 0, 1); print(f"Landlock ABI {abi}"); raise SystemExit(abi < 3)'
   if test -f /sys/fs/cgroup/cgroup.controllers; then grep -w memory /sys/fs/cgroup/cgroup.controllers; fi
   ```

   Confirm `aarch64`, Landlock ABI 3+, loop-device access, Docker memory limits, native Docker bridge networking and nftables, and enough free RAM and disk for existing services, extracted image layers, build cache, and the bounded profile image. Inspect existing Docker IPAM subnets with `docker network inspect`. Confirm the test subnet and port are unused and record healthy baseline services. Stop before provisioning if Landlock or Docker memory limits are unavailable.

2. Copy `runtime/.env.pi-test.example` to a new `/etc/farside/runtime-pi-test.env` with mode `0600`. Replace the tag, token, test users file, XPI path and digest, and both origin fields. Generate the unique token with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. Keep secure cookies enabled. Route a dedicated private HTTPS hostname through a certificate-backed proxy to the test gateway’s loopback port. Forward the whole origin with WebSocket upgrades. Configure the trusted proxy peer and forwarded client address as described in the README.

3. Provision the isolated store. Check the mount unit’s paths before enabling it. The example reserves 4 GiB.

   ```sh
   sudo install -d -o root -g root -m 0755 /srv/farside
   sudo bash runtime/profile-store.sh create /srv/farside/profiles-pi-test.img /srv/farside/profiles-pi-test 4096
   sudo install -m 0644 'runtime/srv-farside-profiles\x2dpi\x2dtest.mount' /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now 'srv-farside-profiles\x2dpi\x2dtest.mount'
   sudo bash runtime/profile-store.sh verify /srv/farside/profiles-pi-test
   ```

4. From the repository root, define a function for this test project. It excludes variables from other deployments. Build and verify four test images.

   ```sh
   farside_pi_test() {
     sudo env -i PATH="$PATH" docker compose --project-name farside-pi-test \
       --env-file /etc/farside/runtime-pi-test.env \
       -f runtime/compose.yaml -f runtime/compose.test-images.yaml "$@"
   }
   farside_pi_test build
   farside_pi_test config --images | while IFS= read -r image; do
     sudo docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image"
   done
   sudo docker run --rm -it --network none farside/broker:pi-test-YOUR_TAG \
     python3 /srv/farside/broker.py hash-password
   ```

   Confirm four `linux/arm64` results and review vulnerability reports for those image IDs. Repeat the hash command for each synthetic test user. Write the entries to the users file in the README’s JSON format. Set mode `0600` and ownership to `FARSIDE_BROKER_UID`.

5. Start and inspect the stack. Substitute the chosen port if it differs from the example.

   ```sh
   time farside_pi_test up -d --no-build --wait --wait-timeout 150
   farside_pi_test ps
   curl --fail --silent --show-error http://127.0.0.1:13001/healthz
   mapfile -t test_containers < <(farside_pi_test ps -q)
   (( ${#test_containers[@]} == 4 )) && sudo docker stats "${test_containers[@]}"
   ```

   Record idle, active-browsing and recovery resource samples. Read `/sys/class/thermal/thermal_zone0/temp` in millidegrees Celsius and, if available, record `vcgencmd get_throttled`. Time **Start Firefox** to first rendered page separately from Compose startup. Record website navigation time, input-to-frame delay, network traffic during idle and scrolling, and CPU/RAM/temperature peaks. Record the client, network, display size, and whether audio played for the chosen sample. For comparison, the isolated AMD64 Playwright stream smoke reports time to observed video, received Selkies payload, and client video frame counts. [AMD64 baseline](release-readiness.md#amd64-lifecycle-and-multimedia)

6. Run the signed extension and device checklists. Verify existing host services are healthy. End the private lease, verify cleanup, and restart the test stack to confirm a persistent profile reopens.

7. Close the test HTTPS route and stop the separate test watchdog if enabled. Run `farside_pi_test down` to stop the stack and retain its volumes. Use the [runtime update and rollback checklist](#runtime-updates-and-rollback) if the test will be upgraded or resumed.

## Runtime updates and rollback

The stopped-state restore procedure passed on a disposable AMD64 stack with synthetic users, retained images from the same revision, and the test-only tabs override. Downgrade behavior depends on the release and its on-disk formats. Preserve matching backups before an upgrade.

1. Record the running source revision, exact four image IDs and platform, Compose project and environment, and signed tabs XPI path and SHA-256. Tag the previous four images with dedicated local names before rebuilding any shared tags. For an offline copy, export those named tags with `docker image save`. Keep private configuration and backups under owner-only storage.
2. On a separate test project with synthetic accounts, update the relevant base digests, lockfile or pinned uBlock URL and checksum. Review the resulting OS packages and SBOMs for the exact AMD64 and ARM64 images. The package repositories may resolve different versions in a later build. Run CI, the standalone uBlock controls, the live stream and bounded-profile smokes, and signed acceptance before adopting a runtime refresh. Changes to the packaged tabs extension require a corresponding Mozilla-signed XPI.
3. Before upgrading the target, close its HTTPS route and stop its watchdog if enabled. End the live browser lease, stop Compose without deleting volumes, and capture the bounded profile image, the broker data volume, and the Firefox configuration volume while the stack is stopped. Unmount the bounded store before copying the backing file, or use a filesystem-consistent snapshot. Preserve ownership and permissions. These snapshots cover the Firefox profiles and the broker SQLite state together.
4. To roll back, use the previous checkout, matching signed XPI, Compose project, mounts, and volume names. Restore the matched stopped-state snapshots if the newer runtime changed on-disk formats or downgrade compatibility is unknown. Restore the ext4 backing file while unmounted and keep its original size, root ownership, and mode `0600`. Use a fully allocated copy, such as GNU `cp --sparse=never --reflink=never`, to retain the host disk reservation. Mount the bounded store and run `runtime/profile-store.sh verify` on its mount point.
5. For the Pi overlay, keep its saved `FARSIDE_IMAGE_TAG` because it also names the test volumes and network. Select the retained images with a final Compose file that overrides only `image` for the `web`, `egress`, `browser`, and `broker` services, or restore their tags from the saved image archive. Use `config --images` and `docker image inspect` to check that all four references resolve to the saved IDs, then run `up -d --no-build --pull never --wait` with the previous Compose files and that image override if needed. Check loopback health first. Restore the private route and verify HTTPS, authenticated streaming, and persistent profile readback before re-enabling the watchdog.

   Example image-only override. Replace each image name with the retained tag for this installation and pass this file last with `-f`.

   ```yaml
   services:
     web:
       image: farside/web:rollback-prev
     egress:
       image: farside/egress:rollback-prev
     browser:
       image: farside/firefox:rollback-prev
     broker:
       image: farside/broker:rollback-prev
   ```

## Physical iPhone and laptop

Record the device model, OS, browser, network type, and a short observation for each result.

- Open private HTTPS in Safari and on the laptop. On iPhone, add Farside to the home screen and sign in from the installed app. Check a rejected credential followed by a successful sign-in.
- Start Firefox, visit a real public site, submit a search, and try Back, Forward and Reload in the Farside toolbar. Try **Stop loading** next to **Go** while a slow navigation is pending, then check that a later navigation succeeds. Compare a known ad-supported page with a comparable unfiltered client and record the observable difference.
- Tap links and slide two fingers together to scroll the streamed Firefox page. Tap a remote form field, then tap the keyboard icon at the lower right of the stream. Include selection, correction, punctuation, and a composed character. Dismiss the on-screen keyboard and check that the viewport recovers.
- Open a tab from the Farside toolbar, switch tabs in streamed Firefox, and use **Close tab** in the Farside toolbar. Close the last regular tab and verify that an empty tab opens and browsing can continue. Check the tab panel against Firefox and exercise recent history, saved bookmarks, and a user-initiated popup.
- Tap **Expand browser view** to give the stream the full app viewport. Rotate in Safari and in the installed app. Check safe areas, touch alignment, viewport resizing, keyboard access, and the **Restore browser controls** button. Test native browser fullscreen if the client exposes it.
- Play at least three minutes of YouTube in the foreground. Try [MDN’s HTML audio example](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/audio#try_it) and the [W3C Sintel MP4 sample](https://media.w3.org/2010/05/sintel/trailer.mp4) as separate controls. Start the source in Firefox, then tap **Unmute audio** in Farside. If output stops, record whether Firefox’s own playback timer advances, whether the stream is still moving, and whether the app reports reconnecting. Check that **Mute audio** stops playback on the phone and that **Remote audio volume** changes the level. Check speech or another visible cue for sync. Repeat after foregrounding and reconnecting in both Safari and Brave. If iOS suspends playback, tap inside the streamed browser or tap **Mute audio**, then **Unmute audio** to restore playback. The phone should show no microphone permission prompt.
- Background and foreground both clients. Interrupt and restore the network within the lease lifetime. Check whether video and input return automatically. If they stall, tap **Reconnect**. Confirm the live page is preserved and record which recovery path worked and how long it took. End or expire a session and check that starting over is clear.
- Reopen a persistent profile and check a saved bookmark. End a private session and confirm its activity is absent from the persistent profile. Confirm two synthetic accounts see separate profiles.
- Record startup time, input and scroll responsiveness, stalls, and audio/stream behavior. Mark untested items as pending.
