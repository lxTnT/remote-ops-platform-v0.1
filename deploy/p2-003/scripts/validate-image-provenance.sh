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
patched_guacd_tag=""
stock_guacd="guacamole/guacd:1.6.0"
guacd_upstream="1f664e08feae6e7d15d8146b78acab2e6fb470ae"

fail() { echo "image provenance rejected: $*" >&2; exit 1; }
t2_root="$(cd "$(dirname "$manifest")/.." && pwd)"
artifact_commit="$source_commit"
artifact_tags=""
has_t2=0
if [[ -r "$t2_root/VERSION.json" ]]; then
  has_t2="$(python3 -c 'import json,sys;print(int("artifact_manifest" in json.load(open(sys.argv[1]))))' "$t2_root/VERSION.json")" || fail 'artifact declaration invalid'
fi
if [[ "$has_t2" == 1 || -r "$t2_root/ARTIFACT-MANIFEST-V2.json" ]]; then
  artifact_reply="$(bash "$t2_root/scripts/remoteops" --version-directory "$t2_root" artifact source --role frontend-image)" || fail "artifact proof rejected"
  artifact_commit="$(python3 -c 'import json,sys;print(json.load(sys.stdin)["source_commit"])' <<< "$artifact_reply")" || fail "artifact source rejected"
  artifact_reply="$(bash "$t2_root/scripts/remoteops" --version-directory "$t2_root" artifact source-tags --role frontend-image)" || fail "artifact proof rejected"
  artifact_tags="$(python3 -c 'import json,sys;print("\n".join(json.load(sys.stdin)["source_image_tags"]))' <<< "$artifact_reply")" || fail "artifact aliases rejected"
fi
is_sha_id() { [[ "$1" =~ ^sha256:[0-9a-f]{64}$ ]]; }
is_sha() { [[ "$1" =~ ^[0-9a-f]{64}$ ]]; }
is_commit() { [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }
empty_baseline() {
  [[ -z "${entry[baseline_image_id]}" && -z "${entry[baseline_original_revision]}" && -z "${entry[baseline_reference]}" ]]
}

validate_loaded_archive() {
  local archive_path="$1" image="$2" image_id="$3" build_mode="$4" python_bin
  python_bin=python3
  if [[ "$(python3 -c 'import sys; print(sys.version_info[0])' 2>/dev/null)" != 3 ]]; then
    command -v python >/dev/null 2>&1 || fail "loaded image archive metadata validator requires Python 3"
    python_bin=python
  fi
  local expected_source="$source_commit"
  if [[ "$image" == remote-ops/frontend:* ]]; then expected_source="$artifact_commit"; fi
  "$python_bin" - "$archive_path" "$image" "$image_id" "$build_mode" "$expected_source" \
    "${entry[patch_sha256]:-}" "${entry[baseline_image_id]}" <<'PY'
import hashlib
import json
import re
import sys
import tarfile


archive_path, expected_image, expected_image_id, expected_build_mode, expected_commit = sys.argv[1:6]
patch_sha256, stock_image_id = sys.argv[6:]
guacd_upstream = "1f664e08feae6e7d15d8146b78acab2e6fb470ae"
blob_pattern = re.compile(r"^blobs/sha256/([0-9a-f]{64})$")


def reject(reason):
    print(f"archive metadata: {reason}", file=sys.stderr)
    raise SystemExit(1)


def handle_unexpected_error(exception_type, exception, traceback):
    # Do not expose the caller's local archive path or a Python traceback for
    # malformed TAR/JSON input.  The shell gate still receives a non-zero exit.
    print("archive metadata: archive is corrupt or metadata is invalid", file=sys.stderr)


sys.excepthook = handle_unexpected_error


def json_member(tar, name):
    matches = [member for member in tar.getmembers() if member.name == name]
    if len(matches) != 1 or not matches[0].isfile():
        reject(f"{name} is not a unique regular file")
    try:
        return json.loads(tar.extractfile(matches[0]).read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, OSError):
        reject(f"{name} is invalid JSON")


def blob_path(value, field):
    if not isinstance(value, str):
        reject(f"{field} is not a blob path")
    match = blob_pattern.fullmatch(value)
    if match is None:
        reject(f"{field} is not a content-addressed blob path")
    return value, match.group(1)


def blob_bytes(tar, path, field):
    matches = [member for member in tar.getmembers() if member.name == path]
    if len(matches) != 1 or not matches[0].isfile():
        reject(f"{field} blob is missing")
    payload = tar.extractfile(matches[0]).read()
    digest = path.rsplit("/", 1)[1]
    if not payload or hashlib.sha256(payload).hexdigest() != digest:
        reject(f"{field} blob digest is invalid")
    return payload


def descriptor_bytes(tar, descriptor, field, media_type=None):
    if not isinstance(descriptor, dict):
        reject(f"{field} descriptor is invalid")
    digest = descriptor.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        reject(f"{field} descriptor digest is invalid")
    size = descriptor.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        reject(f"{field} descriptor size is invalid")
    descriptor_media_type = descriptor.get("mediaType")
    if not isinstance(descriptor_media_type, str) or not descriptor_media_type:
        reject(f"{field} descriptor media type is invalid")
    if media_type is not None and descriptor_media_type != media_type:
        reject(f"{field} descriptor media type is invalid")
    path = f"blobs/sha256/{digest[7:]}"
    payload = blob_bytes(tar, path, field)
    if len(payload) != size:
        reject(f"{field} descriptor size does not match its blob")
    return payload


def canonical_name(image):
    repository, tag = image.rsplit(":", 1)
    if "/" not in repository:
        repository = f"library/{repository}"
    return f"docker.io/{repository}:{tag}", tag


with tarfile.open(archive_path, "r:") as archive:
    members = archive.getmembers()
    names = [member.name for member in members]
    if len(names) != len(set(names)):
        reject("archive contains duplicate members")

    legacy = json_member(archive, "manifest.json")
    if not isinstance(legacy, list) or len(legacy) != 1 or not isinstance(legacy[0], dict):
        reject("manifest.json must contain exactly one image")
    legacy_image = legacy[0]
    if legacy_image.get("RepoTags") != [expected_image]:
        reject("manifest.json RepoTags do not contain exactly the final image tag")
    config_path, _ = blob_path(legacy_image.get("Config"), "config")
    layer_paths = legacy_image.get("Layers")
    if not isinstance(layer_paths, list) or not layer_paths:
        reject("manifest.json layers are missing")
    layer_paths = [blob_path(path, "layer")[0] for path in layer_paths]
    config_payload = blob_bytes(archive, config_path, "config")
    for layer_path in layer_paths:
        blob_bytes(archive, layer_path, "layer")

    try:
        config = json.loads(config_payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        reject("config blob is invalid JSON")
    if config.get("architecture") != "amd64" or config.get("os") != "linux":
        reject("config does not describe linux/amd64")
    labels = ((config.get("config") or {}).get("Labels") or {})
    if expected_image.startswith("remote-ops/guacd:"):
        if (
            expected_build_mode != "guacd-patched"
            or labels.get("org.opencontainers.image.revision") != guacd_upstream
            or labels.get("org.remoteops.guacd.shared-drive.patch-sha256") != patch_sha256
            or labels.get("org.remoteops.guacd.base-image-id") != stock_image_id
        ):
            reject("config patched guacd provenance does not match Manifest")
    elif expected_image.startswith("remote-ops/"):
        if labels.get("org.opencontainers.image.revision") != expected_commit:
            reject("config revision does not match Manifest source commit")
        if labels.get("com.remoteops.build.mode") != expected_build_mode:
            reject("config build mode does not match Manifest")

    root = json_member(archive, "index.json")
    if not isinstance(root, dict):
        reject("index.json is not a supported OCI image index or image manifest")
    if root.get("mediaType") == "application/vnd.oci.image.index.v1+json":
        if root.get("schemaVersion") != 2:
            reject("index.json is not an OCI image index")
        root_descriptors = root.get("manifests")
        if not isinstance(root_descriptors, list) or len(root_descriptors) != 1:
            reject("index.json must contain exactly one root image descriptor")
        root_descriptor = root_descriptors[0]
        if not isinstance(root_descriptor, dict) or root_descriptor.get("digest") != expected_image_id:
            reject("index.json root descriptor does not match Manifest image ID")
        if root_descriptor.get("mediaType") == "application/vnd.oci.image.manifest.v1+json":
            # Some single-platform official images put the image-manifest
            # descriptor directly under the archive's OCI index.
            image_manifest_descriptor = root_descriptor
        elif root_descriptor.get("mediaType") == "application/vnd.oci.image.index.v1+json":
            nested_payload = descriptor_bytes(
                archive,
                root_descriptor,
                "root OCI index",
                "application/vnd.oci.image.index.v1+json",
            )
            try:
                nested = json.loads(nested_payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                reject("root OCI index blob is invalid JSON")
            if (
                not isinstance(nested, dict)
                or nested.get("schemaVersion") != 2
                or nested.get("mediaType") != "application/vnd.oci.image.index.v1+json"
            ):
                reject("root OCI index blob is not an OCI image index")
            platform_descriptors = [
                descriptor
                for descriptor in nested.get("manifests", [])
                if isinstance(descriptor, dict)
                and descriptor.get("platform", {}).get("architecture") == "amd64"
                and descriptor.get("platform", {}).get("os") == "linux"
            ]
            if len(platform_descriptors) != 1:
                reject("OCI index does not contain exactly one linux/amd64 image manifest")
            image_manifest_descriptor = platform_descriptors[0]
        else:
            reject("root OCI descriptor media type is invalid")
    elif root.get("mediaType") == "application/vnd.oci.image.manifest.v1+json":
        # Docker 29 also emits a direct OCI image manifest for some official
        # single-platform images (for example nginx). It is a complete graph,
        # but has no nested image-index layer, so validate it directly.
        root_descriptor = root
        if root_descriptor.get("digest") != expected_image_id:
            reject("index.json root descriptor does not match Manifest image ID")
        image_manifest_descriptor = root_descriptor
    else:
        reject("index.json is not a supported OCI image index or image manifest")
    expected_canonical, expected_tag = canonical_name(expected_image)
    annotations = root_descriptor.get("annotations")
    if not isinstance(annotations, dict):
        reject("index.json root descriptor annotations are missing")
    if annotations.get("io.containerd.image.name") != expected_canonical:
        reject("index.json containerd image reference does not match final tag")
    if annotations.get("org.opencontainers.image.ref.name") != expected_tag:
        reject("index.json OCI ref name does not match final tag")
    for key in annotations:
        if key.endswith(".image.name") or key.endswith(".ref.name"):
            if key not in {"io.containerd.image.name", "org.opencontainers.image.ref.name"}:
                reject("index.json contains an extra OCI image reference")

    image_manifest_payload = descriptor_bytes(
        archive,
        image_manifest_descriptor,
        "linux/amd64 image manifest",
        "application/vnd.oci.image.manifest.v1+json",
    )
    try:
        image_manifest = json.loads(image_manifest_payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        reject("image manifest blob is invalid JSON")
    if (
        not isinstance(image_manifest, dict)
        or image_manifest.get("schemaVersion") != 2
        or image_manifest.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"
    ):
        reject("image manifest blob is not an OCI image manifest")
    oci_config_descriptor = image_manifest.get("config")
    if not isinstance(oci_config_descriptor, dict) or oci_config_descriptor.get("mediaType") not in {
        "application/vnd.oci.image.config.v1+json",
        "application/vnd.docker.container.image.v1+json",
    }:
        reject("OCI config descriptor media type is invalid")
    descriptor_bytes(archive, oci_config_descriptor, "OCI config")
    manifest_config_path, _ = blob_path(
        f"blobs/sha256/{oci_config_descriptor.get('digest', '').split(':', 1)[-1]}",
        "OCI config",
    )
    if manifest_config_path != config_path:
        reject("OCI config does not match manifest.json Config")
    manifest_layers = image_manifest.get("layers")
    if not isinstance(manifest_layers, list) or len(manifest_layers) != len(layer_paths):
        reject("OCI layers do not match manifest.json Layers")
    allowed_layer_media_types = {
        "application/vnd.oci.image.layer.v1.tar",
        "application/vnd.oci.image.layer.v1.tar+gzip",
        "application/vnd.oci.image.layer.v1.tar+zstd",
        "application/vnd.oci.image.layer.nondistributable.v1.tar",
        "application/vnd.oci.image.layer.nondistributable.v1.tar+gzip",
        "application/vnd.docker.image.rootfs.diff.tar",
        "application/vnd.docker.image.rootfs.diff.tar.gzip",
        "application/vnd.docker.image.rootfs.foreign.diff.tar.gzip",
    }
    for index, descriptor in enumerate(manifest_layers):
        if not isinstance(descriptor, dict) or descriptor.get("mediaType") not in allowed_layer_media_types:
            reject(f"OCI layer {index} descriptor media type is invalid")
        descriptor_bytes(archive, descriptor, f"OCI layer {index}")
        path, _ = blob_path(
            f"blobs/sha256/{descriptor.get('digest', '').split(':', 1)[-1]}",
            f"OCI layer {index}",
        )
        if path != layer_paths[index]:
            reject("OCI layer does not match manifest.json Layers")

print("archive metadata: PASS")
PY
}

validate_loaded_image() {
  local image="$1" archive_path actual_archive_sha actual_id actual_arch actual_os actual_tags actual_tag actual_revision actual_patch actual_mode actual_baseline_id actual_baseline_revision actual_baseline_reference source_alias source_alias_count image_repository
  archive_path="$(dirname "$manifest")/${entry[archive]}"
  [[ -r "$archive_path" ]] || fail "loaded image archive is missing: $image"
  if ! actual_archive_sha="$(sha256sum "$archive_path" | awk '{print $1}')"; then
    fail "loaded image archive hash is unavailable: $image"
  fi
  [[ "$actual_archive_sha" == "${entry[sha256]}" ]] || fail "loaded image archive SHA-256 differs from Manifest: $image"
  validate_loaded_archive "$archive_path" "$image" "${entry[image_id]}" "${entry[build_mode]}" \
    || fail "loaded image archive metadata does not match Manifest: $image"
  actual_id="$(docker image inspect -f '{{.Id}}' "$image")" || fail "loaded image is missing: $image"
  actual_arch="$(docker image inspect -f '{{.Architecture}}' "$image")" || fail "loaded image architecture unavailable: $image"
  actual_os="$(docker image inspect -f '{{.Os}}' "$image")" || fail "loaded image OS unavailable: $image"
  [[ "$actual_id" == "${entry[image_id]}" ]] || fail "loaded image ID differs from Manifest: $image"
  [[ "$actual_arch" == amd64 && "$actual_os" == linux ]] || fail "loaded image is not linux/amd64: $image"
  if [[ "$image" == remote-ops/guacd:* ]]; then
    actual_revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")"
    actual_patch="$(docker image inspect -f '{{index .Config.Labels "org.remoteops.guacd.shared-drive.patch-sha256"}}' "$image")"
    actual_baseline_id="$(docker image inspect -f '{{index .Config.Labels "org.remoteops.guacd.base-image-id"}}' "$image")"
    [[ "$actual_revision" == "$guacd_upstream" && "$actual_patch" == "${entry[patch_sha256]}"
       && "$actual_baseline_id" == "${entry[baseline_image_id]}" ]] || fail "loaded patched guacd provenance differs: $image"
    actual_tags="$(docker image inspect -f '{{range .RepoTags}}{{println .}}{{end}}' "$image")"
    grep -Fqx -- "$image" <<< "$actual_tags" || fail "loaded guacd final RepoTag is missing: $image"
  fi
  if [[ "$image" == remote-ops/api:* || "$image" == remote-ops/gateway:* || "$image" == remote-ops/frontend:* ]]; then
    image_repository="${image%%:*}"
    actual_revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")"
    actual_mode="$(docker image inspect -f '{{index .Config.Labels "com.remoteops.build.mode"}}' "$image")"
    expected_revision="$source_commit"
    if [[ "$image" == remote-ops/frontend:* ]]; then expected_revision="$artifact_commit"; fi
    [[ "$actual_revision" == "$expected_revision" ]] || fail "loaded custom image revision differs: $image"
    [[ "$actual_mode" == "${entry[build_mode]}" ]] || fail "loaded custom image build mode differs: $image"
    actual_tags="$(docker image inspect -f '{{range .RepoTags}}{{println .}}{{end}}' "$image")" || fail "loaded image tags unavailable: $image"
    grep -Fqx -- "$image" <<< "$actual_tags" || fail "loaded image final RepoTag is missing: $image"
    source_alias="${image_repository}:source-${actual_revision}"
    source_alias_count=0
    while IFS= read -r actual_tag; do
      [[ -n "$actual_tag" ]] || continue
      [[ "$actual_tag" == "$image" ]] && continue
      if [[ "$image" == remote-ops/frontend:* && -n "$artifact_tags" ]] && grep -Fqx -- "$actual_tag" <<< "$artifact_tags"; then continue; fi
      # A developer daemon can retain exactly one immutable source alias for
      # this image while a test loads a distinct target tag. Any other alias,
      # including a previous/old release tag or a same-suffix wrong-prefix
      # alias, is a residual tag and fails closed.
      [[ "$actual_tag" == "$source_alias" ]] || fail "loaded image has a residual RepoTag: $image"
      source_alias_count=$((source_alias_count + 1))
      [[ "$source_alias_count" -le 1 ]] || fail "loaded image has a residual RepoTag: $image"
    done <<< "$actual_tags"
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
  if [[ "$image" != remote-ops/guacd:* && -v 'entry[patch_sha256]' ]]; then
    fail "patch provenance belongs to versioned guacd only: $image"
  fi
  case "$image" in
    remote-ops/guacd:*)
      [[ -z "$patched_guacd_tag" && "$has_t2" == 0 && ! -r "$t2_root/ARTIFACT-MANIFEST-V2.json" ]] \
        || fail "unexpected or reused patched guacd: $image"
      patched_guacd_tag="${image##*:}"
      [[ "${entry[build_mode]}" == guacd-patched && -z "${entry[repo_digest]}"
         && "${entry[baseline_reference]}" == "$stock_guacd"
         && "${entry[baseline_original_revision]}" == "$guacd_upstream"
         && "${entry[image_id]}" != "${entry[baseline_image_id]}" ]] \
        || fail "patched guacd build mode or baseline differs: $image"
      is_sha "${entry[patch_sha256]:-}" || fail "patched guacd digest is invalid: $image"
      is_sha_id "${entry[baseline_image_id]}" || fail "patched guacd stock image ID is invalid: $image"
      ;;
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
      image|image_id|platform|source_commit|repo_digest|build_mode|baseline_image_id|baseline_original_revision|baseline_reference|archive|sha256|patch_sha256) ;;
      *) fail "unknown Manifest field: $key" ;;
    esac
    [[ ! -v "entry[$key]" ]] || fail "duplicate Manifest field: $key"
    entry[$key]="$value"
    continue
  fi
  fail "Manifest contains an unsupported line"
done < "$manifest"

finish_entry
for required_image in mysql:8.4 mysql:8.0 guacamole/guacamole:1.6.0; do
  [[ -v "seen_images[$required_image]" ]] || fail "Manifest lacks image: $required_image"
done
if [[ -n "$patched_guacd_tag" ]]; then
  [[ "$patched_guacd_tag" == "$api_tag" && -n "$frontend_tag" && ! -v "seen_images[$stock_guacd]" ]] \
    || fail "patched guacd tag or replacement differs"
else
  [[ -v "seen_images[$stock_guacd]" ]] || fail "Manifest lacks stock guacd"
fi
if [[ -r "$t2_root/VERSION.json" ]]; then
  declared_guacd="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("guacd_image", ""))' "$t2_root/VERSION.json")" \
    || fail "guacd declaration is invalid"
  if [[ -n "$patched_guacd_tag" ]]; then
    [[ "$declared_guacd" == "remote-ops/guacd:$patched_guacd_tag" ]] || fail "guacd declaration differs"
  else
    [[ -z "$declared_guacd" ]] || fail "unexpected guacd declaration"
  fi
fi
if [[ -n "$frontend_tag" ]]; then
  [[ -v 'seen_images[nginx:1.27-alpine]' ]] || fail "Manifest lacks nginx"
  [[ "$entry_count" == 8 ]] || fail "Manifest must contain exactly eight entries for FE-004"
  [[ -n "$api_tag" && "$api_tag" == "$gateway_tag" && "$gateway_tag" == "$frontend_tag" ]] || fail "API, Gateway and Frontend image tags differ or are missing"
else
  [[ "$entry_count" == 6 ]] || fail "Manifest must contain exactly six entries"
  [[ -n "$api_tag" && "$api_tag" == "$gateway_tag" ]] || fail "API and Gateway image tags differ or are missing"
fi

echo "RESULT: PASS"
echo "CHECK: image-provenance-$mode"
