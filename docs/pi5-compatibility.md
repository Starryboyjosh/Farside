# Raspberry Pi 5 compatibility

Native Pi 5 support is a future portability objective. The v0.1.0-alpha source release is based on verified Linux AMD64 operation. A separate compatible Linux host can serve a Pi owner over private HTTPS while the Pi stays on its existing operating system.

Farside requires an active Landlock ABI of at least 3 and working Docker memory limits. Keep both requirements when changing the host OS.

## Recorded host preflight

| Check | Observed result |
| --- | --- |
| Architecture and kernel | `aarch64`, `6.18.60+rpt-rpi-2712` |
| Kernel configuration | `# CONFIG_SECURITY_LANDLOCK is not set`; `CONFIG_LSM=""`; `CONFIG_MEMCG=y` |
| Enabled LSMs | `capability` |
| Landlock version syscall | `landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION)` returned `-1`, errno 38 (`ENOSYS`); no ABI reported |
| Active cgroup v2 controllers | `cpuset cpu io pids`; boot command line includes `cgroup_disable=memory` |
| Deployment | Stopped at preflight. Host kernel, boot settings, networks and running services were left intact. |

The current Landlock failure requires a different kernel configuration. Enabling the memory controller alone would leave the filesystem isolation prerequisite unsatisfied.

## Possible future separate-media trial

Use an official Ubuntu Server 26.04 LTS ARM64 Raspberry Pi image on a spare SSD or SD card. The inspected Canonical ARM64 Raspberry Pi kernel package, `7.0.0-1020.20`, had `CONFIG_SECURITY_LANDLOCK=y`, `CONFIG_LSM="landlock,yama,integrity,apparmor"`, `CONFIG_MEMCG=y`, `CONFIG_BLK_DEV_LOOP=y`, `CONFIG_EXT4_FS=y`, and `CONFIG_NF_TABLES=m`. The exact package version is evidence of the supported kernel line. Use the maintained version available for the trial and check the running kernel after boot. Package configuration does not establish the board's runtime ABI or performance. [Canonical's Raspberry Pi images](https://ubuntu.com/hardware/docs/boards/how-to/ubuntu_supported/raspberry-pi/), [Canonical kernel archive](https://ports.ubuntu.com/pool/main/l/linux-raspi/)

With explicit owner authorization and an agreed outage:

1. Document the Pi's current boot media and attached data drives. Back up the current system and application data, verify the backups, and record service health before shutdown. Verify the official trial image checksum and write it to the spare media only.
2. Shut down the Pi, disconnect the original system and data media, and boot with the trial media only. Keep the current bootloader settings. If they do not allow this boot path, stop and restore the original media.
3. Record `uname -a`, the kernel configuration and active LSMs. Run `scripts/farside.sh check` and confirm a real ABI of at least 3, Docker memory limits, working loop-backed ext4, nftables, and sufficient resources. Use a separate test username, storage, image tags, private HTTPS route, network and ports. Follow the [isolated deployment runbook](alpha-acceptance.md#isolated-raspberry-pi-5-test).
4. Build and inspect all four native ARM64 images, review scan findings, and run signed acceptance on the board. Measure idle, browser startup, active multimedia and shutdown. Log CPU, memory, Pi temperature, and `vcgencmd get_throttled` before and after sustained playback where the firmware tool is available. Record playback source, resolution, FPS, audio behavior, responsiveness and recovery. Run the iPhone acceptance on that endpoint.
5. End the trial session and stop the trial stack. For rollback, power down, remove the trial drive, reconnect the original media, boot it with the existing boot settings and verify all prior services. The isolated spare-media trial establishes hardware compatibility. Moving the existing services to a new OS requires a separate backup, migration and rollback plan.

## Alternatives

- If Raspberry Pi OS publishes an official kernel with enabled Landlock and functioning memory cgroups, it could preserve the current distro and use its normal update path. Verify the actual package configuration and live ABI first. Test on duplicate media before any production change.
- Debian stable's published Raspberry Pi image guidance does not list Pi 5 as a supported Trixie image target. Reassess when stable Pi 5 images and their kernel configuration can be verified. [Debian Raspberry Pi images](https://wiki.debian.org/RaspberryPiImages)
- A self-built Raspberry Pi kernel could enable Landlock but would require ongoing kernel maintenance and regression testing. Replacing Landlock with another LSM would require independently reviewed per-session filesystem confinement, cleanup and failure behavior. Neither path has equivalent deployment evidence today. [Linux Landlock documentation](https://docs.kernel.org/userspace-api/landlock.html)
