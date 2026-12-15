#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage:
  profile-store.sh create IMAGE_PATH MOUNT_PATH SIZE_MIB
  profile-store.sh mount IMAGE_PATH MOUNT_PATH
  profile-store.sh verify MOUNT_PATH
  profile-store.sh unmount MOUNT_PATH
  profile-store.sh test

The image must be a new file. create preallocates it, formats it as ext4 with
reserved root blocks, mounts it nodev/nosuid, and writes the protected quota marker.
EOF
}

fail() { printf 'profile-store: %s\n' "$*" >&2; exit 1; }
need_root() { [[ "$(id -u)" == 0 ]] || fail "run this host provisioning command as root"; }
absolute_path() { [[ "$1" == /* && "$1" != *$'\n'* ]] || fail "paths must be absolute and contain no newline"; }
validate_trusted_directory_chain() {
  local directory="$1" current=/ component owner mode mode_bits
  local -a components
  IFS='/' read -r -a components <<< "$directory"
  for component in "${components[@]}"; do
    [[ -n "$component" ]] || continue
    current="${current%/}/$component"
    [[ ! -L "$current" && -d "$current" ]] || fail "path ancestry must contain only real directories: $current"
    owner="$(stat -c '%u' -- "$current")"
    [[ "$owner" == 0 ]] || fail "path ancestry must be owned by root: $current"
    mode="$(stat -c '%a' -- "$current")"
    mode_bits=$((8#$mode))
    if (( mode_bits & 0022 )) && (( (mode_bits & 01000) == 0 )); then
      fail "path ancestry must not be writable by non-root users: $current"
    fi
  done
}
assert_preallocated_image() {
  local image="$1" expected_bytes="$2" file_bytes allocated_blocks
  file_bytes="$(stat -c '%s' -- "$image")"
  allocated_blocks="$(stat -c '%b' -- "$image")"
  [[ "$file_bytes" == "$expected_bytes" ]] || fail "profile image size does not match the requested hard limit"
  (( allocated_blocks * 512 >= expected_bytes )) || fail "profile image is sparse; host storage was not fully reserved"
}

verify_mount() {
  local mount_dir="$1" fstype options
  [[ -d "$mount_dir" && ! -L "$mount_dir" ]] || fail "mount path must be an existing real directory"
  mountpoint -q -- "$mount_dir" || fail "profile store is not mounted"
  fstype="$(findmnt -n -o FSTYPE --target "$mount_dir")"
  [[ "$fstype" == ext4 ]] || fail "profile store must be ext4, got ${fstype:-unknown}"
  options=",$(findmnt -n -o OPTIONS --target "$mount_dir"),"
  [[ "$options" == *,nodev,* && "$options" == *,nosuid,* ]] || fail "profile store must be mounted nodev,nosuid"
  python3 "$(dirname "$0")/profile_store.py" verify "$mount_dir" >/dev/null
}

command_name="${1:-}"
case "$command_name" in
  create)
    [[ $# == 4 ]] || { usage; exit 2; }
    need_root
    umask 077
    image="$2" mount_dir="$3" size_mib="$4"
    absolute_path "$image"; absolute_path "$mount_dir"
    [[ "$size_mib" =~ ^[0-9]+$ ]] || fail "SIZE_MIB must be a positive integer"
    (( size_mib >= 256 )) || fail "profile store must be at least 256 MiB"
    for tool in fallocate mkfs.ext4 mount mountpoint findmnt python3 stat; do command -v "$tool" >/dev/null || fail "required host tool is missing: $tool"; done
    [[ ! -e "$image" && ! -L "$image" ]] || fail "refusing to overwrite an existing profile image"
    [[ ! -L "$mount_dir" ]] || fail "refusing to use a symlinked mount path"
    image_parent="$(dirname "$image")"
    mount_parent="$(dirname "$mount_dir")"
    validate_trusted_directory_chain "$image_parent"
    validate_trusted_directory_chain "$mount_parent"
    [[ -d "$mount_dir" ]] || mkdir -m 0700 -- "$mount_dir"
    validate_trusted_directory_chain "$mount_dir"
    if mountpoint -q -- "$mount_dir"; then fail "refusing to provision over an existing mount"; fi
    [[ -z "$(find "$mount_dir" -mindepth 1 -maxdepth 1 -print -quit)" ]] || fail "mount directory must be empty"
    image_created=0 mounted_here=0
    cleanup() {
      status=$?
      if (( status != 0 )); then
        if (( mounted_here )); then umount -- "$mount_dir" || true; fi
        if (( image_created )); then rm -f -- "$image"; fi
      fi
      exit "$status"
    }
    trap cleanup EXIT
    quota_bytes=$((size_mib * 1024 * 1024))
    if ! (set -o noclobber; : > "$image"); then fail "could not exclusively create profile image"; fi
    image_created=1
    fallocate -l "$quota_bytes" -- "$image"
    assert_preallocated_image "$image" "$quota_bytes"
    chmod 0600 -- "$image"
    mkfs.ext4 -F -m 5 -E nodiscard -L farside-profiles "$image" >/dev/null
    # Formatting can leave free image extents sparse on some host filesystems.
    # Re-reserve those extents after mkfs without changing the fixed image size.
    fallocate -l "$quota_bytes" -- "$image"
    assert_preallocated_image "$image" "$quota_bytes"
    mount -o loop,nodev,nosuid -t ext4 -- "$image" "$mount_dir"
    mounted_here=1
    python3 "$(dirname "$0")/profile_store.py" initialize "$mount_dir" "$quota_bytes"
    verify_mount "$mount_dir"
    mounted_here=0 image_created=0
    trap - EXIT
    printf 'Profile store ready at %s with a %s MiB hard filesystem cap.\n' "$mount_dir" "$size_mib"
    ;;
  mount)
    [[ $# == 3 ]] || { usage; exit 2; }
    need_root
    image="$2" mount_dir="$3"
    absolute_path "$image"; absolute_path "$mount_dir"
    validate_trusted_directory_chain "$(dirname "$image")"
    validate_trusted_directory_chain "$mount_dir"
    [[ -f "$image" && ! -L "$image" ]] || fail "profile image is missing or not a regular file"
    [[ "$(stat -c '%u' -- "$image")" == 0 && "$(stat -c '%a' -- "$image")" == 600 ]] || fail "profile image must be root-owned and mode 0600"
    [[ -d "$mount_dir" && ! -L "$mount_dir" ]] || fail "mount path must be an existing real directory"
    if mountpoint -q -- "$mount_dir"; then verify_mount "$mount_dir"; exit 0; fi
    mount -o loop,nodev,nosuid -t ext4 -- "$image" "$mount_dir"
    if ! verify_mount "$mount_dir"; then umount -- "$mount_dir" || true; exit 1; fi
    ;;
  verify)
    [[ $# == 2 ]] || { usage; exit 2; }
    verify_mount "$2"
    ;;
  unmount)
    [[ $# == 2 ]] || { usage; exit 2; }
    need_root
    mount_dir="$2"
    absolute_path "$mount_dir"
    verify_mount "$mount_dir"
    umount -- "$mount_dir"
    ;;
  test)
    [[ $# == 1 ]] || { usage; exit 2; }
    need_root
    for tool in umount mountpoint findmnt python3 mktemp; do command -v "$tool" >/dev/null || fail "required host tool is missing: $tool"; done
    test_root="$(mktemp -d /tmp/farside-profile-quota-test.XXXXXX)"
    image="$test_root/profile.img" mount_dir="$test_root/mount"
    chmod 0711 -- "$test_root"
    mkdir -m 0700 -- "$mount_dir"
    mounted=0
    cleanup_test() {
      status=$?
      if (( mounted )); then umount -- "$mount_dir" || true; fi
      rm -rf -- "$test_root"
      exit "$status"
    }
    trap cleanup_test EXIT
    bash "$0" create "$image" "$mount_dir" 256
    mounted=1
    verify_mount "$mount_dir"
    mkdir "$mount_dir/write-probe"
    chown 911:911 "$mount_dir/write-probe"
    python3 - "$mount_dir/write-probe" <<'PY'
import errno
import os
import sys

directory = sys.argv[1]
pid = os.fork()
if pid == 0:
    os.setgid(911)
    os.setuid(911)
    try:
        fd = os.open(os.path.join(directory, "fill.bin"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        info = os.stat(directory)
        print(f"quota test setup failed: errno={exc.errno}, euid={os.geteuid()}, directory uid={info.st_uid}, mode={oct(info.st_mode & 0o777)}", file=sys.stderr, flush=True)
        os._exit(2)
    written = 0
    block = b"x" * (1024 * 1024)
    try:
        while True:
            written += os.write(fd, block)
    except OSError as exc:
        os.close(fd)
        if exc.errno != errno.ENOSPC or not (128 * 1024 * 1024 < written < 256 * 1024 * 1024):
            print(f"quota test failed: errno={exc.errno}, written={written}", file=sys.stderr)
            os._exit(1)
        print(f"unprivileged UID 911 reached ENOSPC after {written} bytes", flush=True)
        os._exit(0)
else:
    _, status = os.waitpid(pid, 0)
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        raise SystemExit(1)
PY
    python3 "$(dirname "$0")/profile_store.py" verify "$mount_dir"
    ;;
  *) usage; exit 2 ;;
esac
