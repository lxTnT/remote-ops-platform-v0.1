#!/usr/bin/env bash
set -euo pipefail

mode="${1:-}"
manifest="${2:-}"
source_commit="${3:-}"
[[ "$mode" == manifest || "$mode" == loaded ]] || { echo "invalid provenance validation mode" >&2; exit 1; }
[[ -r "$manifest" ]] || { echo "image Manifest is unreadable" >&2; exit 1; }
[[ "$source_commit" =~ ^[0-9a-fA-F]{40}$ ]] || { echo "source commit is invalid" >&2; exit 1; }

declare -A entry=() seen_images=()
entry_count=0
api_tag=""
gateway_tag=""
frontend_tag=""

fail() { echo "image provenance rejected: $*" >&2; exit 1; }
is_sha_id() { [[ "$1" =~ ^sha256:[0-9a-f]{64}$ ]]; }
is_sha() { [[ "$1" =~ ^[0-9a-f]{64}$ ]]; }
is_commit() { [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }
empty_baseline() {
  [[ -z "${entry[baseline_image_id]}" && -z "${entry[baseline_original_revision]}" && -z "${entry[baseline_reference]}" ]]
}

validate_loaded_image() {
  local image="$1" archive_path actual_archive_sha actual_id actual_arch actual_os actual_revision actual_mode actual_baseline_id actual_baseline_revision actual_baseline_reference
  archive_path="$(dirname "$manifest")/${entry[archive]}"
  [[ -r "$archive_path" ]] || fail "loaded image archive is missing: $image"
  if ! actual_archive_sha="$(sha256sum "$archive_path" | awk '{print $1}')"; then
    fail "loaded image archive hash is unavailable: $image"
  fi
  [[ "$actual_archive_sha" == "${entry[sha256]}" ]] || fail "loaded image archive SHA-256 differs from Manifest: $image"
  actual_id="$(docker image inspect -f '{{.Id}}' "$image")" || fail "loaded image is missing: $image"
  actual_arch="$(docker image inspect -f '{{.Architecture}}' "$image")" || fail "loaded image architecture unavailable: $image"
  actual_os="$(docker image inspect -f '{{.Os}}' "$image")" || fail "loaded image OS unavailable: $image"
  [[ "$actual_id" == "${entry[image_id]}" ]] || fail "loaded image ID differs from Manifest: $image"
  [[ "$actual_arch" == amd64 && "$actual_os" == linux ]] || fail "loaded image is not linux/amd64: $image"
  if [[ "$image" == remote-ops/api:* || "$image" == remote-ops/gateway:* || "$image" == remote-ops/frontend:* ]]; then
    actual_revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")"
    actual_mode="$(docker image inspect -f '{{index .Config.Labels "com.remoteops.build.mode"}}' "$image")"
    [[ "$actual_revision" == "$source_commit" ]] || fail "loaded custom image revision differs: $image"
    [[ "$actual_mode" == "${entry[build_mode]}" ]] || fail "loaded custom image build mode differs: $image"
    if [[ "${entry[build_mode]}" == offline-rebase ]]; then
      actual_baseline_id="$(docker image inspect -f '{{index .Config.Labels "com.remoteops.build.baseline.image-id"}}' "$image")"
      actual_baseline_revision="$(docker image inspect -f '{{index .Config.Labels "com.remoteops.build.baseline.revision"}}' "$image")"
      actual_baseline_reference="$(docker image inspect -f '{{index .Config.Labels "com.remoteops.build.baseline.reference"}}' "$image")"
      [[ "$actual_baseline_id" == "${entry[baseline_image_id]}" ]] || fail "loaded baseline image ID differs: $image"
      [[ "$actual_baseline_revision" == "${entry[baseline_original_revision]}" ]] || fail "loaded baseline revision differs: $image"
      [[ "$actual_baseline_reference" == "${entry[baseline_reference]}" ]] || fail "loaded baseline reference differs: $image"
    fi
  fi
}

finish_entry() {
  local required image image_tag
  (( ${#entry[@]} > 0 )) || return 0
  for required in image image_id platform source_commit repo_digest build_mode baseline_image_id baseline_original_revision baseline_reference archive sha256; do
    [[ -v "entry[$required]" ]] || fail "Manifest entry is missing $required"
  done
  image="${entry[image]}"
  [[ -z "${seen_images[$image]:-}" ]] || fail "duplicate image entry: $image"
  seen_images[$image]=1
  [[ "${entry[platform]}" == linux/amd64 ]] || fail "platform mismatch: $image"
  [[ "${entry[source_commit]}" == "$source_commit" ]] || fail "source commit mismatch: $image"
  is_sha_id "${entry[image_id]}" || fail "image ID is invalid: $image"
  is_sha "${entry[sha256]}" || fail "archive hash is invalid: $image"
  [[ "${entry[archive]}" =~ ^[A-Za-z0-9_.-]+\.tar$ ]] || fail "archive name is unsafe: $image"
  case "$image" in
    remote-ops/api:*) api_tag="${image##*:}" ;;
    remote-ops/gateway:*) gateway_tag="${image##*:}" ;;
    remote-ops/frontend:*) frontend_tag="${image##*:}" ;;
    mysql:8.4|mysql:8.0|guacamole/guacamole:1.6.0|guacamole/guacd:1.6.0)
      [[ "${entry[build_mode]}" == official ]] || fail "official build mode mismatch: $image"
      empty_baseline || fail "official image has baseline fields: $image"
      [[ "${entry[repo_digest]}" =~ @sha256:[0-9a-f]{64}$ ]] || fail "official repo digest is invalid: $image"
      ;;
    nginx:1.27-alpine)
      [[ "${entry[build_mode]}" == official ]] || fail "official build mode mismatch: $image"
      empty_baseline || fail "official image has baseline fields: $image"
      [[ "${entry[repo_digest]}" =~ @sha256:[0-9a-f]{64}$ ]] || fail "official repo digest is invalid: $image"
      ;;
    *) fail "unexpected image: $image" ;;
  esac
  if [[ "$image" == remote-ops/api:* || "$image" == remote-ops/gateway:* || "$image" == remote-ops/frontend:* ]]; then
    if [[ "${entry[build_mode]}" == online ]]; then
      empty_baseline || fail "online image has baseline fields: $image"
    elif [[ "${entry[build_mode]}" == offline-rebase ]]; then
      is_sha_id "${entry[baseline_image_id]}" || fail "offline baseline image ID is invalid: $image"
      is_commit "${entry[baseline_original_revision]}" || fail "offline baseline revision is invalid: $image"
      [[ -n "${entry[baseline_reference]}" ]] || fail "offline baseline reference is missing: $image"
      [[ "${entry[baseline_image_id]}" != "${entry[image_id]}" ]] || fail "offline image equals its baseline: $image"
    else
      fail "custom build mode is invalid: $image"
    fi
  fi
  [[ "$mode" == loaded ]] && validate_loaded_image "$image"
  entry_count=$((entry_count + 1))
  entry=()
}

while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
  line="${raw_line%$'\r'}"
  if [[ "$line" =~ ^[[:space:]]*\[[[:space:]]*$ || "$line" =~ ^[[:space:]]*\][[:space:]]*$ ]]; then
    continue
  fi
  if [[ "$line" =~ ^[[:space:]]*\}[,]?[[:space:]]*$ ]]; then
    finish_entry
    continue
  fi
  if [[ "$line" =~ ^[[:space:]]*\{[[:space:]]*$ ]]; then
    (( ${#entry[@]} == 0 )) || fail "nested or unfinished Manifest entry"
    continue
  fi
  if [[ "$line" =~ ^[[:space:]]*\"([a-z0-9_]+)\"[[:space:]]*:[[:space:]]*\"([^\"]*)\"[,]?[[:space:]]*$ ]]; then
    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    case "$key" in
      image|image_id|platform|source_commit|repo_digest|build_mode|baseline_image_id|baseline_original_revision|baseline_reference|archive|sha256) ;;
      *) fail "unknown Manifest field: $key" ;;
    esac
    [[ ! -v "entry[$key]" ]] || fail "duplicate Manifest field: $key"
    entry[$key]="$value"
    continue
  fi
  fail "Manifest contains an unsupported line"
done < "$manifest"

finish_entry
if [[ -n "$frontend_tag" ]]; then
  [[ "$entry_count" == 8 ]] || fail "Manifest must contain exactly eight entries for FE-004"
  [[ -n "$api_tag" && "$api_tag" == "$gateway_tag" && "$gateway_tag" == "$frontend_tag" ]] || fail "API, Gateway and Frontend image tags differ or are missing"
else
  [[ "$entry_count" == 6 ]] || fail "Manifest must contain exactly six entries"
  [[ -n "$api_tag" && "$api_tag" == "$gateway_tag" ]] || fail "API and Gateway image tags differ or are missing"
fi

echo "RESULT: PASS"
echo "CHECK: image-provenance-$mode"
