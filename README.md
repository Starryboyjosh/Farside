# Farside

Farside is a standalone, self-hosted remote browser for Linux. Run Firefox with uBlock Origin on a separate machine and access that browser from your phone, tablet or computer through a mobile-friendly web app powered by Selkies. The authenticated service supports up to 32 local accounts and one active browser session, with separate persistent profiles and disposable private sessions.

The basic idea is to bring a desktop browser and its extensions to devices where they are not available locally, without building a new browser engine. Start a remote session when you need it and end it when you are done; Firefox stops and the lightweight service remains available. Farside is not a VPN, a general remote desktop or a dedicated media-streaming server. It does not guarantee anonymity or block every advertisement or popup.

## Project status and future direction

Farside v0.1.0-alpha is an experimental release candidate. The Linux AMD64 runtime and physical iPhone browsing have been demonstrated. Raspberry Pi 5 is a future hosting target, not a requirement for this alpha. Native ARM64 operation and Pi performance remain unverified, as does the post-change physical iPhone multimedia retest. No operating-system migration or further hardware trial is required to prepare the source for review. Publication remains subject to owner approval.

The immediate scope is the existing remote browser. Future work may improve startup time, multimedia reliability, mobile controls, idle efficiency and host portability. The project can be maintained or revisited independently of any home-server infrastructure.

Start with the [Linux deployment guide](docs/deploy.md) to check host compatibility, install the signed add-on, and configure private HTTPS. See the [security model](SECURITY.md) and [alpha release readiness report](docs/release-readiness.md) for supported use and current limits.

## Run locally

Requirements: Node.js 20.19+ or 22.12+ and npm.

```sh
npm install
npm run dev
```

The development app binds to `127.0.0.1:5174`. It opens only the bundled pages `docs.farside.test`, `media.farside.test`, and `status.farside.test`. Unknown addresses, popups, and redirects remain local and require an explicit fixture decision. The DEMO profile, account/session states, private mode, keyboard, audio, quality, touch, and viewport controls are in-memory simulations; they are not authentication, remote user isolation, or a working browser session.

## Checks

Run these commands from this directory:

```sh
npm run typecheck
npm run lint
npm test
npm run e2e
npm run build
npm run production:e2e
```

The UI Playwright suite emulates desktop, phone portrait/landscape, tablet, and 320px layouts in Chromium. `production:e2e` builds the fail-closed production shell and checks the PWA manifest, same-origin app-shell cache, offline shell, and absence of demo fixtures. Browser emulation does not prove behavior on physical iOS Safari.

### Client and server platform compatibility

Farside is a browser-based PWA, not a native application or an OS compatibility shim. A laptop can open the self-hosted Farside URL in a modern browser; Firefox itself runs remotely on the Farside host, so it does not need to be installed on the client. The client browser needs WebSocket support and video playback for the live stream. The UI adapts to desktop, tablet, and phone layouts.

Current evidence is narrower than the intended device range:

| Platform | Evidence | Status |
| --- | --- | --- |
| Linux x86_64 server | Real Firefox/Selkies runtime, authenticated navigation, streamed input, persistent profiles, private cleanup, and crash recovery | Locally verified |
| Linux x86_64 client | Chromium Playwright UI and production-shell checks; real runtime stream exercised from Chromium | Locally verified |
| Windows/macOS laptop client | Desktop Chromium viewport and production-shell tests; no physical OS-specific browser run | Intended, OS validation open |
| Android phone/tablet client | Chromium phone/tablet viewport emulation; no physical Android run | Intended, device validation open |
| iPhone client | Owner confirmed Safari and Brave browsing and YouTube playback over private HTTPS; sustained playback and audio varied | Physical browsing verified; media retest pending |
| Linux ARM64 server, including Raspberry Pi 5 | All four production images build and inspect as `linux/arm64`; no ARM64 host runtime or performance run | Image architecture verified; hardware validation open |

The layout tests demonstrate responsive UI behavior; they do not establish OS/browser compatibility, stream performance, keyboard/IME behavior, or installed-PWA behavior on physical devices. Pi 5 runtime and resource measurements, installed iPhone PWA acceptance, and laptop OS-specific runs remain open.

### Hosting alternatives and workarounds

The client and server have different requirements. Windows, macOS, Android and iOS devices can use the web client without running the Linux server locally, subject to browser compatibility. The server requires a compatible Linux kernel, active Landlock ABI 3 or newer, Docker Compose with memory limits, loop-backed ext4 storage and nftables. Run the documented preflight (`scripts/farside.sh check`) on the intended server before installation.

| Host option | Suggested approach | Validation |
| --- | --- | --- |
| Linux AMD64 PC, mini PC or home server | Use a compatible native Linux host and the [deployment guide](docs/deploy.md). | AMD64 runtime demonstrated; individual distributions still need preflight. |
| Raspberry Pi 5 with current incompatible Raspberry Pi kernel | Keep the existing OS and run Farside on a separate compatible Linux server; connect to it over private HTTPS. | Separate AMD64 hosting demonstrated. Native Pi deployment blocked on the inspected kernel. |
| Raspberry Pi 5 with another Linux distribution | A supported Ubuntu Server ARM64 Raspberry Pi image is a candidate for a future spare-media trial. Other distributions or official kernel updates may work if the live preflight passes. | Proposed only; no native Pi validation. |
| Other Linux ARM64 hosts | Use a compatible kernel and native ARM64 images, then run signed runtime acceptance and resource tests. | ARM64 image builds verified; native runtime unverified. |
| Windows or macOS server | As an optional workaround, use a full Linux virtual machine with a compatible guest kernel, Docker and sufficient storage/resources, or use a separate Linux server. | Proposed only. Native Windows/macOS hosting and Docker Desktop are not supported or verified. |

A container cannot supply missing host-kernel security features. Do not disable Landlock, bypass the signed extension gate, or weaken isolation to make an incompatible platform start. See [Raspberry Pi 5 compatibility and rollback](docs/pi5-compatibility.md) for the observed kernel limitations, candidate OS and safe future trial. Do not replace an existing Pi operating system solely to run Farside.

Use private HTTPS (for example Tailscale Serve or a correctly configured private reverse proxy) for remote access. An external Linux host can serve clients on any supported device without changing their operating system.

## Installable shell

The production manifest and app-shell service worker support installation and offline display of the unavailable-service shell. The worker caches only same-origin production shell assets and icons; it does not persist demo state, fixture pages, arbitrary browsing, or third-party resources. The offline shell does not provide offline browsing or a browser session.

## Local authenticated Firefox/Selkies runtime

The Compose runtime includes the PWA gateway, a stdlib Python broker, an isolated Firefox/Selkies engine, an egress firewall sidecar, and a narrow Unix-socket session worker. The broker has no Docker socket. The root worker accepts fixed start, stop, status, and owner-scoped navigation operations and checks Unix peer credentials. Firefox and Selkies run as the unprivileged LinuxServer `abc` user; Firefox receives a dedicated profile directory and a fail-closed Landlock filesystem policy (ABI 3 or newer). Firefox can read required system files but can write only inside its active lease profile, including its Downloads and temporary directories; `/config`, shared `/tmp`, and other users' profiles are outside its allowed filesystem tree. Kernels without the required Landlock support cannot start Firefox. Persistent browser profiles and downloads live on a host-provisioned, preallocated ext4 image mounted into the engine at `/farside-data`. Its filesystem capacity is a hard aggregate byte bound; 5% of blocks are reserved for root worker cleanup. The worker refuses to create profiles unless it sees the root-owned quota marker, ext4 filesystem, mount, bounded capacity, and `nodev,nosuid` flags. Firefox receives no mount or quota administration capability. Inactive persistent profiles are root-owned mode 0700; the active profile is assigned to Firefox and returned to root ownership on stop. Private profiles are deleted only after Firefox and the Selkies service have stopped and deletion is confirmed. This is logical cleanup, not a forensic erasure guarantee. A root-only marker in browser-container tmpfs is recorded in `active.json` for each lease. If Firefox exits but its process group cannot be safely verified, the worker revokes streaming and asks s6 to halt the browser container; Compose's `unless-stopped` policy restarts it. The next browser-container boot has a fresh marker and private PID namespace, so startup can purge prior-generation private profiles without signaling potentially reused PIDs. A worker-only restart does not rotate this marker and retains the existing fail-closed PID checks. If shutdown/restart or deletion cannot be confirmed, the slot and profile remain reserved.

The gateway authorizes every engine request before WebSocket upgrade. The production toolbar sends address and search requests, Back, Forward, Reload, Stop loading, New tab, Close tab, History, Bookmarks, and Bookmark page actions through the authenticated broker to the active Firefox window. A Mozilla-signed WebExtension reads Firefox-owned tabs, up to 30 recent history items and 50 recently added URL bookmarks, and sends bounded snapshots through an allowlisted native-messaging host and a per-profile Unix datagram socket. Firefox's bounded `bookmarks.getRecent(50)` API is used instead of materializing the entire bookmark tree; independent API calls time out after three seconds, and tab heartbeats do not wait for library reads. The extension refreshes library data every 30 seconds and reports history and bookmark availability/freshness separately. Authenticated same-origin API requests expose only the active user's current snapshot; the PWA shows tab titles/hosts and clickable history/bookmark titles without rendering full URLs. Private-mode sessions suppress history and bookmarks, and lease cleanup clears the in-memory bridge. API data is `no-store` and the service worker bypasses `/api/` responses. A signed extension is required for live tab and library state. Production container startup requires an XPI with the expected ID, permissions, source files, and Mozilla signature envelope; Firefox validates the actual signature when installing it. The approved Mozilla-signed Tabs Snapshot v0.1.1 includes the reviewed history and bookmark permissions and has passed production activation on AMD64. If the extension is rejected at runtime, the UI reports unavailable state and does not fabricate library entries. On stop, the worker kills Firefox and restarts the supervised Selkies service, closing already-upgraded streams before returning the slot. If a required Selkies restart fails, the worker drains and halts the browser container so Docker can restart it; the lease and profile remain reserved until recovery confirms a new container generation. Tap **Unmute audio** in the stream controls to start Selkies audio playback. The adjacent slider adjusts remote audio volume. If mobile playback stays suspended after returning to the app, tap inside the stream or toggle mute and unmute. The runtime disables clipboard, microphone, webcam, file transfer, printing, command controls, and sharing. The official signed uBlock Origin XPI is checksum-pinned and installed by Firefox policy. Firefox traffic shares a network namespace with an nftables egress filter that blocks loopback, private, link-local, CGNAT, metadata, and private IPv6 destinations. There is no host network, host path, Docker socket, or public browser port.

Firefox's managed popup policy blocks pop-up windows by default and has no pre-approved origins. Firefox still allows windows opened directly in response to a user click or key press; a page can reserve a blank window in that gesture and navigate it after asynchronous work. A popup first opened only after asynchronous work is blocked. The disposable real-browser test covers this distinction with a delayed public destination; actual OAuth/payment providers and physical iPhone behavior still need validation. Overlays styled as page content and some redirects are separate behaviors and are not claimed to be fully blocked. See Mozilla's [Firefox policy reference](https://mozilla.github.io/policy-templates/#popupblocking) and [popup blocker behavior](https://support.mozilla.org/en-US/kb/pop-blocker-settings-exceptions-troubleshooting).

### Set up a local test instance

Requirements: Docker Compose, Node.js 20.19+ or 22.12+, and npm. These steps use local synthetic credentials only.

1. Copy the environment example, make an empty owner-only credentials file, and set the broker UID to the owner of that file:

```sh
cp runtime/.env.example /tmp/farside.env
chmod 600 /tmp/farside.env
install -m 600 /dev/null /tmp/farside-users.json
# Edit /tmp/farside.env: set FARSIDE_USERS_FILE=/tmp/farside-users.json
# and FARSIDE_BROKER_UID to the file owner's numeric UID.
# Generate a unique high-entropy Selkies control token and place it in
# FARSIDE_STREAM_MASTER_TOKEN in /tmp/farside.env:
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Before starting Compose, provision the bounded profile filesystem. The example reserves 4 GiB on the host; choose a size that leaves room for other host services. The image is preallocated, so provisioning fails when that space is not available. This host setup requires root and does not grant any added capability to Firefox:

```sh
sudo install -d -o root -g root -m 0755 /srv/farside
sudo bash runtime/profile-store.sh create /srv/farside/profiles.img /srv/farside/profiles 4096
sudo install -m 0644 runtime/srv-farside-profiles.mount /etc/systemd/system/srv-farside-profiles.mount
sudo systemctl daemon-reload
sudo systemctl enable srv-farside-profiles.mount
sudo systemctl start srv-farside-profiles.mount
sudo bash runtime/profile-store.sh verify /srv/farside/profiles
```

Set `FARSIDE_PROFILE_STORE_DIR=/srv/farside/profiles` in `/tmp/farside.env`. The systemd mount starts before Docker on reboot. Compose uses a bind mount with host-path auto-creation disabled, and the session worker independently checks the mounted filesystem and root-owned quota marker before accepting sessions. A full image returns `ENOSPC`; Firefox cannot use the filesystem's root-reserved blocks. The cap is shared by all users' persistent profiles and downloads; it is not a per-user quota. Run only one browser container against a given profile-store path. For a second independent installation on the same host, use a distinct `FARSIDE_PROJECT_NAME`, profile-store path, and any explicitly overridden volume names.

If migrating from an older `farside-profile-data` Docker volume, stop Farside first and copy only `profiles/users/` into the new mounted store. Do not copy stale `active.json` or private-session profiles. Keep the old volume untouched until user profiles have been inspected and a fresh session has been verified. Do not run `docker volume prune` as part of migration.

2. Build the broker image and generate a password hash. The password prompt runs with no deployment mounts or network access.

```sh
docker compose --env-file /tmp/farside.env -f runtime/compose.yaml build broker
docker run --rm -it --network none farside/broker:local \
  python3 /srv/farside/broker.py hash-password
```

Write a JSON array to `/tmp/farside-users.json` using the entered username and generated hash:

```json
[{"username":"owner","passwordHash":"scrypt$16384$8$1$BASE64_SALT$BASE64_HASH"}]
```

The displayed hash here is only a format example. Replace it with the generated value. Keep the file mode `0600` and set its owner to `FARSIDE_BROKER_UID`. Add additional local users as separate records if needed. Never store production credentials in this repository.

3. Use the approved versioned XPI from the release materials. If you maintain a modified extension, prepare its source package, sign it for self-distribution, and set `FARSIDE_TABS_SIGNED_XPI` in `/tmp/farside.env` to the resulting signed XPI. `runtime:tabs:package` creates a fresh random mode-`0700` source directory and refuses reused or pre-existing output paths. Keep the source and artifact directories owner-only and unique; never point signing at a shared or previously used `/tmp` directory. `web-ext` requires your own AMO API credentials; keep them outside this repository and do not put them in `/tmp/farside.env` or Docker build arguments. Compose mounts the artifact read-only. The root startup gate checks its add-on ID, exact permissions, signature envelope, and exact source files before the worker starts; Firefox then verifies the signature during policy installation.

```sh
(
set -eu
source_dir="$(npm run --silent runtime:tabs:package)"
artifact_dir="$(mktemp -d -p "$(dirname -- "$source_dir")" farside-tabs-artifacts.XXXXXXXX)"
chmod 700 "$artifact_dir"
# Install web-ext separately if it is not already available.
# Export WEB_EXT_API_KEY and WEB_EXT_API_SECRET from your secret manager first.
web-ext sign --no-config-discovery --source-dir "$source_dir" \
  --artifacts-dir "$artifact_dir" --channel=unlisted
xpi_count="$(find "$artifact_dir" -mindepth 1 -maxdepth 1 -type f -name '*.xpi' | wc -l)"
test "$xpi_count" -eq 1
xpi_path="$(find "$artifact_dir" -mindepth 1 -maxdepth 1 -type f -name '*.xpi' -print -quit)"
sha256sum "$xpi_path"
printf 'FARSIDE_TABS_SIGNED_XPI=%s\n' "$xpi_path"
printf 'FARSIDE_TABS_SIGNED_XPI_SHA256=%s\n' "$(sha256sum "$xpi_path" | awk '{print $1}')"
# Set FARSIDE_TABS_SIGNED_XPI and FARSIDE_TABS_SIGNED_XPI_SHA256 in
# /tmp/farside.env to the emitted XPI path and its lowercase SHA-256 digest.
)
```

Mozilla's current [self-distribution instructions](https://extensionworkshop.com/documentation/develop/getting-started-with-web-ext/) require AMO credentials and signing; the runtime never disables Firefox's signature enforcement. For Linux, Firefox's [native-manifest search path](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Native_manifests#linux) includes `/usr/lib/mozilla/native-messaging-hosts`. The signed XPI stays outside the image and is supplied as a read-only runtime mount. `npm run runtime:policy:smoke` uses a disposable test configuration with the signed-extension gate explicitly disabled; production startup requires the signed XPI.

4. For local HTTP, keep `FARSIDE_PUBLIC_ORIGIN=http://localhost:13000` and `FARSIDE_COOKIE_SECURE=false`. Ensure that origin and `FARSIDE_ALLOWED_ORIGINS` match the exact browser-visible URL. Then start the real runtime:

```sh
docker compose --env-file /tmp/farside.env -f runtime/compose.yaml up -d --build
```

Open `http://localhost:13000/`. The app starts at `about:blank`; the PWA address field sends public HTTP(S) URLs or non-URL searches to the real Firefox session. Search uses Google by default; set `FARSIDE_SEARCH_URL` to an HTTPS URL template containing exactly one `{query}` placeholder to choose another provider. Requests reject private IP literals, localhost names, credentials, non-HTTP(S) schemes, and nonstandard ports; the browser egress firewall remains the network enforcement boundary for DNS rebinding, redirects, and page subresources. The runtime uses one active session globally and returns a capacity error to other users until the owner stops or expires their session. Persistent profiles reside in the bounded ext4 filesystem described above. Private-mode profiles are removed after a confirmed stop; Docker storage, swap, memory, or files a user explicitly saves outside the profile cannot be promised forensically erased.

For Linux hosts, enable the included recovery watchdog so an unexpected egress-container restart also reconnects Firefox to the new network namespace. The monitor reads only the selected Compose project's `egress` and `browser` containers and recreates only `browser` when their network namespace IDs differ. It uses the local Docker Unix socket, so its service account has Docker-administrator authority; keep the unit, source tree, Compose environment file, and Docker socket restricted to trusted administrators. Before enabling the unit, place the reviewed Farside source checkout at `/opt/farside` (or update the unit paths to match the checkout) and place its private Compose settings at `/etc/farside/runtime.env` with mode `0600`. The unit file refers to those paths; it does not copy or deploy the source. Then install and enable the unit:

```sh
sudo install -d -o root -g root -m 0700 /etc/farside
sudo install -m 0600 /tmp/farside.env /etc/farside/runtime.env
sudo install -m 0644 runtime/farside-egress-recovery.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now farside-egress-recovery.service
sudo systemctl status farside-egress-recovery.service
```

If the source directory, project name, Docker socket, or Compose override differs from the unit defaults, edit its `ExecStart` before enabling it. The watchdog is a Linux/systemd host integration; macOS/Windows Docker Desktop recovery has not been implemented or verified. This monitor detects and repairs container network-namespace divergence. It does not prove Docker daemon crash, host reboot, or physical Pi recovery.

For any network-accessible deployment, configure an HTTPS reverse proxy and exact `FARSIDE_PUBLIC_ORIGIN`, set `FARSIDE_COOKIE_SECURE=true`, and set `FARSIDE_ALLOWED_ORIGINS` to the exact origin. Preserve same-origin `/api/` and `/engine/` routing, WebSocket Upgrade headers, and the current gateway as the only upstream route. Do not expose the Selkies port. The operator supplies the TLS terminator. Private Tailscale Serve has passed an AMD64 workstation trial.

A [private HTTPS example](docs/alpha-acceptance.md#private-https-on-an-independent-linux-host) shows how to put the loopback gateway behind Caddy on a standalone Linux host.

Login throttling is keyed to the client address received by the broker through the Farside Nginx gateway. Direct ingress uses the network peer address. When an HTTPS terminator sits in front of Farside, edit `runtime/farside-nginx.conf` to trust only that terminator's exact source IP/CIDR using the commented `set_real_ip_from`, `real_ip_header X-Forwarded-For`, and `real_ip_recursive on` directives. The terminator must replace untrusted incoming `X-Forwarded-For` values with the actual client address. Nginx uses the trusted resolved address for the broker header. Until this is configured, requests behind the terminator share its address bucket; do not trust a broad public CIDR or remove the throttle. Nginx's real-IP module only accepts replacement addresses from configured trusted sources.

### Runtime checks and lifecycle

Run the broker contract tests and the authenticated browser E2E against an isolated local Compose project:

```sh
python3 -m unittest discover -s runtime -p 'test_*.py' -v
FARSIDE_RUNTIME_URL=http://localhost:13000 \
FARSIDE_TEST_USER=owner FARSIDE_TEST_PASSWORD='your synthetic password' \
npm run runtime:e2e
```

To build the disposable LinuxServer Firefox image and verify that the managed popup policy is packaged before starting and stopping a synthetic worker session, run `npm run runtime:policy:smoke`. This requires Docker and may pull the pinned base images and checksum-pinned uBlock artifact; it does not touch the running Compose deployment.

The focused real-browser popup acceptance is included in `npm run runtime:stream:smoke`: it checks that Firefox blocks a delayed popup and opens a public destination when a click is delivered through the live Selkies stream. The popup policy remains locked with no preapproved origins. This test does not claim to handle delayed OAuth/payment popups that Firefox considers unsolicited.

Generic runtime unit discovery intentionally skips the two tests that mutate or inspect a real nftables table. Run those only inside a disposable network namespace with the runtime egress rules loaded, as root, and with `FARSIDE_RUN_EGRESS_LIVE_TESTS=1`; never set that flag in the host shell. This keeps routine test discovery from changing or depending on the host firewall.

The browser E2E checks anonymous denial, two-user slot/metadata isolation, real Firefox video frames, keyboard and Selkies wheel input, offline recovery, stale-token rejection after lease handover, and closure of the old WebSocket on stop. Its wheel assertion checks the `m2` message's wheel-button bit and positive notch count; generic pointer events alone do not satisfy it. The broker tests cover CSRF/Origin, idle expiry, per-lease stream-token rotation, persistent/private profile lifecycle, cleanup retry, symlink rejection, both start/logout orderings, and simulated crash-triggered container recycle followed by prior-generation private-profile cleanup. A disposable run against the pinned LinuxServer image verified `/run/s6/basedir/bin/halt` exits the container; a second isolated run verified Docker `unless-stopped` restarted it (restart count 1). These local AMD64 checks do not verify ARM64 performance, routed IPv6 or the proposed Pi deployment.

### ARM64 image build check

With Docker Buildx and an ARM64-capable builder configured, run `npm run runtime:build:arm64`. The script builds the web, Firefox, egress and broker targets for `linux/arm64`, loads each into the local image store, and checks the image's reported OS/architecture. Images use the repository's pinned base digests and the pinned signed uBlock artifact checksum. The check does not run the images, establish Raspberry Pi 5 compatibility/performance, or replace on-device smoke testing. It leaves four local tags under `farside/ci-arm64-*`; remove only those tags after inspection if storage is constrained.

### Raspberry Pi 5 first runtime smoke (future validation)

This is a future development procedure, not a required alpha installation step. The previously inspected Pi kernel failed the Landlock and memory-cgroup preflight; do not attempt runtime deployment on that kernel or change a production host without separate approval. See [Pi compatibility](docs/pi5-compatibility.md).

After copying the Farside source to an ARM64 Linux test host with Docker Compose, check available storage first (allow at least 4 GiB free in Docker's data root for image layers; `/tmp` only holds small runner files). Run `python3 scripts/runtime_stream_smoke.py` from the Farside root. It builds the native ARM64 images, creates a unique disposable Compose project, uses two synthetic users and a 1 GiB tmpfs browser profile, binds its gateway to a random loopback port, and exercises authentication/ownership, real Firefox streaming and input, offline/reconnect, worker health during startup, and the egress firewall's private-gateway block (with the broker as a positive-control client). It then SIGKILLs only that disposable project's egress PID 1 using a uniquely named, labeled, networkless helper. The helper opens a pidfd, verifies the target PID's cgroup and process identity, and signals through the pidfd; its container is removed and absence is checked on success, failure, and timeout paths. The runner requires Docker to restart the egress container, restore its firewall table, report it healthy, preserve the Firefox-to-egress network namespace, retain direct public HTTPS access from Firefox, and continue blocking the private gateway. This checks unexpected container-process recovery; it does not simulate a Docker daemon crash or host reboot. The smoke removes its test containers, network, volumes, image tags and generated credentials; it does not start or reconfigure the production Compose project. Docker may retain shared upstream base-image layers in its cache; inspect `docker system df` and remove only identified Farside test images if you need space. Do not use a global Docker prune on a host with other services.

This first smoke deliberately sets `FARSIDE_TABS_REQUIRED=0`; it verifies the core browser service, not signed tabs-extension activation/readback. The buildx check proves cross-build architecture but not runtime. On a Pi 5, record the smoke result, OS/kernel and Docker versions, storage before/after, CPU/RAM/temperature/throttling, stream responsiveness, and that existing services remain healthy. Then run the required signed-XPI acceptance. Do not treat the disposable smoke as a production deployment or hardware performance approval.

For a co-resident isolated Pi test that starts the runtime Compose project directly, copy `runtime/.env.pi-test.example` to a new `/etc/farside/runtime-pi-test.env` file with mode `0600`, replace every placeholder, and use `--project-name farside-pi-test` plus both `runtime/compose.yaml` and `runtime/compose.test-images.yaml`. Verify the example port and subnet are unused before use. The override prefixes image tags, named volumes, and network name with `pi-test` and the unique tag, pins the profile bind to `/srv/farside/profiles-pi-test`, and requires the per-test network addresses and port; it cannot retag the shared `farside/*:local` images or bind the regular profile store. Clear inherited `FARSIDE_*` variables when running the test Compose commands so the dedicated environment file is authoritative. Provision the separate bounded store with `runtime/profile-store.sh` and `runtime/srv-farside-profiles\x2dpi\x2dtest.mount`; never reuse `/etc/farside/runtime.env` or `/srv/farside/profiles.img` for the test. The base Compose file pins `FARSIDE_TABS_REQUIRED=1`; an environment-file value cannot disable that production gate. If egress recovery is enabled, install `runtime/farside-egress-recovery-pi-test.service` as a separate test unit; it is pinned to project `farside-pi-test`, the dedicated test environment file, and both Compose files. Do not install that unit over the regular recovery service. Reserve the project name for this isolated test and review all chosen paths and addresses before use.

The opt-in persistent-data and browser-generation acceptance test uses real Firefox against a dedicated disposable Compose project and a bounded ext4 profile store. Run `npm run runtime:profiles:smoke`; the runner creates a 2 GiB image under a unique `/tmp/farside-profile-e2e-<random>/` path, starts uniquely tagged services with synthetic users and a loopback-only gateway, then verifies per-user cookies/history, profile reopen, private-data removal and browser-container crash recovery. It requires Docker, at least 4 GiB free in `/tmp`, and at least 4 GiB host memory available; the in-store headroom guard stops the test browser if free space drops below 1 GiB. A temporary privileged helper provisions and removes only the isolated test image; the Firefox service retains its production capability restrictions. The profile-only Compose override disables the separate signed-tabs-XPI readiness gate, so this test does not verify extension activation or live tab-state readback. It also does not test host reboot, backup restore, ARM64, iPhone or production hardware. If cleanup cannot be verified, the runner preserves its owner-only environment file and store and prints their exact paths for recovery.

Run the three standalone filtering controls from the repository root:

```sh
bash scripts/test-ublock-worker-readiness.sh
```

The runner builds the current Firefox target under a disposable tag and uses loopback-only test containers. Each starts Selkies’ bundled Xvfb with a fresh Xauthority cookie. The production worker copies the cookie into the lease and launches Firefox as UID 911 under Landlock.

1. With signed uBlock, the worker confirms a permitted request reaches the listener and that uBlock blocks the controlled `/pagead/landing` request on the same hostname, scheme, and port. The worker closes the temporary probe window before reporting startup success.
2. With an empty policy and extensions directory mounted inside the disposable container, startup must fail before opening a probe window and must release the test lease.
3. With the same empty mounts, a separate page probe must observe both the permitted request and the tracker reaching the listener. This establishes that the tracker is reachable without uBlock.

The standalone controls substitute an in-process egress window recorder, so run `bash scripts/test-ublock-controller-integration.sh` for the separate real nftables stale-cache controls. The live worker uses a 45-second nftables exception for Firefox UID 911 to reach only `127.0.0.1:80`. The controller listens on namespace loopback port 3031 and accepts only the fixed root-owned enable and disable operations. The production Firefox init adds the dedicated test hostname mapping to its own container and fails closed if that name already maps elsewhere.

The one-shot containers are the cleanup boundary for the standalone probes. The production worker uses a container-generation marker and recycles the browser container if it cannot verify Firefox process-group shutdown. The broker keeps the lease and profile reserved until a fresh container generation recovers.

Stop the local stack while retaining profiles and broker state with:

```sh
docker compose --env-file /tmp/farside.env -f runtime/compose.yaml down
```

Restart with the same environment, named config/IPC/broker volumes, and mounted profile image. `down -v` permanently deletes the config, IPC, and broker data volumes but does not remove the host profile image. Use it only when you intend to erase this local instance. Do not use the runtime test project's cleanup commands against another Compose project.

To verify the storage cap on a Linux host before starting the stack, run `sudo bash runtime/profile-store.sh test`. It formats and mounts a preallocated 256 MiB image under a unique `/tmp` directory, verifies the production marker checker, writes as Firefox UID 911 until the filesystem returns `ENOSPC`, checks the write stayed below the image limit, then unmounts and removes only that temporary test directory. The test requires Linux loop-device and mount privileges.

See the [alpha evidence](docs/release-readiness.md#current-acceptance) for tested sandbox behavior and known limitations. Private mode removes its profile after verified cleanup. Platform caches, swap and user-selected Save As paths are outside that lifecycle.

## Alpha acceptance

The [alpha runbook](docs/alpha-acceptance.md) covers signed-XPI activation and readback, independent Linux HTTPS deployment, rollback and client checks. Playwright browser emulation covers layout and control behavior. Native Pi validation and the post-change physical iPhone media retest are future validation work.

## Runtime updates and release preparation

Update the Firefox/Selkies and broker base digests deliberately. When updating uBlock, record the exact AMO file URL, version, and SHA-256 and rebuild with signature enforcement enabled. Keep the Node lockfile and verify the pinned inputs against upstream artifacts. Distribution package upgrades resolve from the current repositories. Record the resolved package versions, build date and final image digests for each tested release.

CI covers lint, types, frontend, Python and extension tests, the production build, and the browser shell. Linux container tests that exercise the isolated Firefox stack, nftables or loop mounts run separately with synthetic users. Use the [runtime update and rollback checklist](docs/alpha-acceptance.md#runtime-updates-and-rollback) to capture the exact image set, matching XPI, and stopped-state backups before upgrading or publishing.

## Project boundary and limits

Farside has its own manifest and lockfile and builds from this directory without StarGate parent imports. The normal static production PWA does not load the demo adapter and remains unavailable. The separate local runtime build connects to the real Firefox client described above. Do not treat the mock UI as authentication or isolation, or the single-session runtime as multiuser protection, certificate verification, anonymity, or successful remote recovery.

Future development can consider native Raspberry Pi 5 and other ARM64 host support, broader client validation, adaptive quality tuning and system packages. The alpha keeps desktop Firefox controls visible in the streamed area. Multimedia playback may vary by site and client; a reported YouTube interruption remains unresolved. See the [release readiness report](docs/release-readiness.md) for measured results, security scan findings and outstanding checks.

## License

Farside's original source code is licensed under the GNU Affero General Public License, version 3 only. See [LICENSE](LICENSE). Third-party dependencies, Firefox, uBlock Origin, and container base images remain under their own licenses.

The locked npm dependency license inventory is in [DEPENDENCY-LICENSES.md](DEPENDENCY-LICENSES.md). Regenerate it with `npm run licenses:npm`. The production PWA serves the notices for its bundled npm dependencies at `/third-party-licenses.txt`.

The current partial runtime artifact inventory is in [RUNTIME-LICENSES.md](RUNTIME-LICENSES.md). It records pinned artifacts and inspected license evidence, while tracking OS package and embedded third-party notice classification as release work.
