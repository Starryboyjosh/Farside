#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
tag_prefix="${FARSIDE_ARM64_TAG_PREFIX:-farside/ci-arm64}"

if [[ ! "$tag_prefix" =~ ^[a-zA-Z0-9][a-zA-Z0-9._/-]*$ || "$tag_prefix" == */ || "$tag_prefix" == *..* ]]; then
  printf 'Invalid FARSIDE_ARM64_TAG_PREFIX. Use a local image tag prefix without whitespace or option prefixes.\n' >&2
  exit 2
fi

if ! docker buildx version >/dev/null 2>&1; then
  printf 'Docker Buildx is required. Enable an ARM64-capable Buildx builder before running this check.\n' >&2
  exit 2
fi

build_and_verify() {
  local target="$1" dockerfile="$2" actual
  local tag="$tag_prefix-$target"
  docker buildx build \
    --pull \
    --platform linux/arm64 \
    --load \
    --file "$dockerfile" \
    --target "$target" \
    --tag "$tag" \
    "$repo_root"
  actual="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$tag")"
  if [[ "$actual" != linux/arm64 ]]; then
    printf 'Expected %s to be linux/arm64, got %s\n' "$tag" "$actual" >&2
    exit 1
  fi
  printf 'Verified %s: %s\n' "$tag" "$actual"
}

build_and_verify farside-web-runtime runtime/Dockerfile
build_and_verify firefox-runtime runtime/Dockerfile
build_and_verify egress-runtime runtime/Dockerfile
build_and_verify broker runtime/broker.Dockerfile

printf 'ARM64 image builds passed. This validates image architecture only, not Raspberry Pi runtime behavior.\n'
