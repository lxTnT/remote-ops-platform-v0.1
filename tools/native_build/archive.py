"""Strict Docker archive graph validation for the native image exporter.

This module is deliberately independent from the exporter.  It mirrors the
unchanged delivery consumer's direct and nested OCI traversal while binding
the graph to one planned daemon inspect record.
"""

from __future__ import annotations

import hashlib
import json
import re
import tarfile
from pathlib import Path
from typing import Any, Mapping

from .contracts import NativeBuildError, require_full_image_id


BLOB = re.compile(r"^blobs/sha256/([0-9a-f]{64})$")
IMAGE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
LAYER_MEDIA_TYPES = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+zstd",
    "application/vnd.oci.image.layer.nondistributable.v1.tar",
    "application/vnd.oci.image.layer.nondistributable.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
    "application/vnd.docker.image.rootfs.foreign.diff.tar.gzip",
}
CONFIG_MEDIA_TYPES = {
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
}


def _reject(code: str, message: str) -> None:
    raise NativeBuildError(code, message, phase="EXPORT_VALIDATE")


def _effective_config_value(field: str, value: Any) -> Any:
    # Docker's API expands some omitted OCI fields to empty values. Only
    # these documented empty representations are equivalent; populated
    # fields remain subject to an exact comparison.
    if value is None:
        if field in {"Env", "Entrypoint", "Cmd", "Shell", "OnBuild"}:
            return []
        if field in {"ExposedPorts", "Volumes", "Healthcheck"}:
            return {}
        if field in {"User", "WorkingDir", "StopSignal"}:
            return ""
    return value


def _json_member(members: Mapping[str, tarfile.TarInfo], stream: tarfile.TarFile, name: str) -> Any:
    member = members.get(name)
    if member is None or not member.isfile():
        _reject("ARCHIVE_INVALID", f"{name} is not a unique regular file")
    try:
        handle = stream.extractfile(member)
        if handle is None:
            _reject("ARCHIVE_INVALID", f"{name} cannot be read")
        return json.loads(handle.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NativeBuildError("ARCHIVE_INVALID", f"{name} is invalid JSON", phase="EXPORT_VALIDATE") from exc


def _blob_path(value: Any, field: str) -> tuple[str, str]:
    if not isinstance(value, str):
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} is not a blob path")
    match = BLOB.fullmatch(value)
    if match is None:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} is not a content-addressed blob path")
    return value, match.group(1)


def _blob_bytes(
    members: Mapping[str, tarfile.TarInfo], stream: tarfile.TarFile, path: str, field: str, *, expected_size: int | None = None
) -> bytes:
    member = members.get(path)
    if member is None or not member.isfile():
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} blob is missing")
    if expected_size is not None and member.size != expected_size:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} member size differs")
    handle = stream.extractfile(member)
    if handle is None:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} blob cannot be read")
    payload = handle.read()
    expected_digest = path.rsplit("/", 1)[1]
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} blob digest is invalid")
    if expected_size is not None and len(payload) != expected_size:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} descriptor size differs from its blob")
    return payload


def _descriptor_bytes(
    members: Mapping[str, tarfile.TarInfo], stream: tarfile.TarFile, descriptor: Any, field: str, media_type: str | None = None
) -> tuple[bytes, str]:
    if not isinstance(descriptor, dict):
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} descriptor is invalid")
    digest = descriptor.get("digest")
    if not isinstance(digest, str) or IMAGE_DIGEST.fullmatch(digest) is None:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} descriptor digest is invalid")
    size = descriptor.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} descriptor size is invalid")
    descriptor_media_type = descriptor.get("mediaType")
    if not isinstance(descriptor_media_type, str) or not descriptor_media_type:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} descriptor media type is invalid")
    if media_type is not None and descriptor_media_type != media_type:
        _reject("ARCHIVE_GRAPH_INVALID", f"{field} descriptor media type is invalid")
    path = f"blobs/sha256/{digest[7:]}"
    return _blob_bytes(members, stream, path, field, expected_size=size), digest


def _canonical_name(image: str) -> tuple[str, str]:
    if ":" not in image:
        _reject("ARCHIVE_TAG_INVALID", "image reference has no tag")
    repository, tag = image.rsplit(":", 1)
    canonical_repository = repository if "/" in repository else f"library/{repository}"
    return f"docker.io/{canonical_repository}:{tag}", tag


def _planned_config(planned: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    config = planned.get("Config")
    rootfs = planned.get("RootFS")
    if not isinstance(config, Mapping) or not isinstance(rootfs, Mapping):
        _reject("ARCHIVE_PLAN_MISSING", "planned inspect must include Config and RootFS")
    return config, rootfs


def validate_archive(
    archive: Path,
    image: str,
    *,
    custom: bool,
    planned: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate a Docker 29 archive and bind it to one planned image inspect.

    Both a direct OCI image manifest root and a nested OCI index root are
    supported.  The daemon root identity and archive config digest are kept as
    separate receipt fields.
    """

    if planned is None:
        _reject("ARCHIVE_PLAN_MISSING", f"planned image inspect is required: {image}")
    planned_id = require_full_image_id(str(planned.get("Id", "")), code="ARCHIVE_PLAN_MISSING")
    planned_config, planned_rootfs = _planned_config(planned)
    try:
        with tarfile.open(archive, "r:") as stream:
            members_list = stream.getmembers()
            names = [member.name.replace("\\", "/") for member in members_list]
            if len(names) != len(set(names)):
                _reject("ARCHIVE_INVALID", "archive contains duplicate members")
            for name in names:
                if name.startswith("/") or ".." in name.split("/"):
                    _reject("ARCHIVE_UNSAFE", "archive contains an unsafe member path")
            members = {name: member for name, member in zip(names, members_list)}
            legacy = _json_member(members, stream, "manifest.json")
            if not isinstance(legacy, list) or len(legacy) != 1 or not isinstance(legacy[0], dict):
                _reject("ARCHIVE_INVALID", "manifest.json must contain exactly one image")
            legacy_image = legacy[0]
            expected_tags = [image]
            if legacy_image.get("RepoTags") != expected_tags:
                _reject("ARCHIVE_TAG_INVALID", "manifest.json RepoTags do not contain exactly the final image tag")
            config_path, _ = _blob_path(legacy_image.get("Config"), "config")
            layer_paths_value = legacy_image.get("Layers")
            if not isinstance(layer_paths_value, list) or not layer_paths_value:
                _reject("ARCHIVE_GRAPH_INVALID", "manifest.json layers are missing")
            layer_paths = [_blob_path(value, "layer")[0] for value in layer_paths_value]
            _blob_bytes(members, stream, config_path, "config")
            for index, layer_path in enumerate(layer_paths):
                _blob_bytes(members, stream, layer_path, f"layer {index}")

            root = _json_member(members, stream, "index.json")
            root_descriptor: Mapping[str, Any]
            image_manifest_payload: bytes
            image_manifest_digest: str
            if not isinstance(root, dict):
                _reject("ARCHIVE_INVALID", "index.json is not a supported OCI image index or image manifest")
            if root.get("mediaType") == "application/vnd.oci.image.index.v1+json":
                if root.get("schemaVersion") != 2:
                    _reject("ARCHIVE_GRAPH_INVALID", "OCI root index schema version is invalid")
                roots = root.get("manifests")
                if not isinstance(roots, list) or len(roots) != 1:
                    _reject("ARCHIVE_GRAPH_INVALID", "OCI root index must contain one descriptor")
                root_descriptor = roots[0]
                if not isinstance(root_descriptor, Mapping) or root_descriptor.get("digest") != planned_id:
                    _reject("ARCHIVE_PLAN_MISMATCH", "OCI root descriptor does not match planned image ID")
                root_media = root_descriptor.get("mediaType")
                if root_media == "application/vnd.oci.image.manifest.v1+json":
                    image_manifest_payload, image_manifest_digest = _descriptor_bytes(members, stream, root_descriptor, "root image manifest", root_media)
                elif root_media == "application/vnd.oci.image.index.v1+json":
                    nested_payload, _ = _descriptor_bytes(members, stream, root_descriptor, "nested OCI index", root_media)
                    try:
                        nested = json.loads(nested_payload.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise NativeBuildError("ARCHIVE_GRAPH_INVALID", "nested OCI index is invalid JSON", phase="EXPORT_VALIDATE") from exc
                    if not isinstance(nested, dict) or nested.get("schemaVersion") != 2 or nested.get("mediaType") != "application/vnd.oci.image.index.v1+json":
                        _reject("ARCHIVE_GRAPH_INVALID", "nested OCI index is invalid")
                    candidates = [
                        item
                        for item in nested.get("manifests", [])
                        if isinstance(item, Mapping)
                        and isinstance(item.get("platform"), Mapping)
                        and item["platform"].get("architecture") == "amd64"
                        and item["platform"].get("os") == "linux"
                    ]
                    if len(candidates) != 1:
                        _reject("ARCHIVE_GRAPH_INVALID", "nested OCI index has no unique linux/amd64 image manifest")
                    image_manifest_payload, image_manifest_digest = _descriptor_bytes(
                        members, stream, candidates[0], "linux/amd64 image manifest", "application/vnd.oci.image.manifest.v1+json"
                    )
                else:
                    _reject("ARCHIVE_GRAPH_INVALID", "OCI root descriptor media type is invalid")
            elif root.get("mediaType") == "application/vnd.oci.image.manifest.v1+json":
                root_descriptor = root
                if root.get("digest") != planned_id:
                    _reject("ARCHIVE_PLAN_MISMATCH", "direct OCI root descriptor does not match planned image ID")
                image_manifest_payload, image_manifest_digest = _descriptor_bytes(
                    members, stream, root_descriptor, "linux/amd64 image manifest", "application/vnd.oci.image.manifest.v1+json"
                )
            else:
                _reject("ARCHIVE_INVALID", "index.json is not a supported OCI image index or image manifest")

            expected_canonical, expected_tag = _canonical_name(image)
            annotations = root_descriptor.get("annotations")
            if not isinstance(annotations, Mapping) or annotations.get("io.containerd.image.name") != expected_canonical or annotations.get("org.opencontainers.image.ref.name") != expected_tag:
                _reject("ARCHIVE_TAG_INVALID", "OCI root descriptor annotations do not match the final tag")
            image_manifest = json.loads(image_manifest_payload.decode("utf-8"))
            if not isinstance(image_manifest, dict) or image_manifest.get("schemaVersion") != 2 or image_manifest.get("mediaType") != "application/vnd.oci.image.manifest.v1+json":
                _reject("ARCHIVE_GRAPH_INVALID", "image manifest is invalid")
            oci_config = image_manifest.get("config")
            if not isinstance(oci_config, Mapping) or oci_config.get("mediaType") not in CONFIG_MEDIA_TYPES:
                _reject("ARCHIVE_GRAPH_INVALID", "OCI config descriptor media type is invalid")
            oci_config_payload, oci_config_digest = _descriptor_bytes(members, stream, oci_config, "OCI config")
            if f"blobs/sha256/{oci_config_digest[7:]}" != config_path:
                _reject("ARCHIVE_GRAPH_INVALID", "OCI config does not match manifest.json Config")
            oci_layers = image_manifest.get("layers")
            if not isinstance(oci_layers, list) or len(oci_layers) != len(layer_paths):
                _reject("ARCHIVE_GRAPH_INVALID", "OCI layers do not match manifest.json Layers")
            layer_digests: list[str] = []
            for index, descriptor in enumerate(oci_layers):
                if not isinstance(descriptor, Mapping) or descriptor.get("mediaType") not in LAYER_MEDIA_TYPES:
                    _reject("ARCHIVE_GRAPH_INVALID", f"OCI layer {index} descriptor media type is invalid")
                _, digest = _descriptor_bytes(members, stream, descriptor, f"OCI layer {index}")
                expected_path = f"blobs/sha256/{digest[7:]}"
                if expected_path != layer_paths[index]:
                    _reject("ARCHIVE_GRAPH_INVALID", "OCI layer does not match manifest.json Layers")
                layer_digests.append(digest)
            config_document = json.loads(oci_config_payload.decode("utf-8"))
            if not isinstance(config_document, dict) or config_document.get("architecture") != "amd64" or config_document.get("os") != "linux":
                _reject("ARCHIVE_PLAN_MISMATCH", "archive config platform differs from planned image")
            archive_config = config_document.get("config")
            if not isinstance(archive_config, Mapping):
                _reject("ARCHIVE_PLAN_MISMATCH", "archive effective config is missing")
            for field in ("Env", "User", "ExposedPorts", "Volumes", "Healthcheck", "StopSignal", "Shell", "OnBuild", "Entrypoint", "Cmd", "WorkingDir"):
                if _effective_config_value(field, planned_config.get(field)) != _effective_config_value(field, archive_config.get(field)):
                    _reject("ARCHIVE_PLAN_MISMATCH", f"archive effective config differs: {field}")
            if (planned_config.get("Labels") or {}) != (archive_config.get("Labels") or {}):
                _reject("ARCHIVE_PLAN_MISMATCH", "archive labels differ from planned image")
            archive_rootfs = config_document.get("rootfs")
            if not isinstance(archive_rootfs, Mapping) or planned_rootfs.get("Type") != archive_rootfs.get("type") or list(planned_rootfs.get("Layers") or []) != list(archive_rootfs.get("diff_ids") or []):
                _reject("ARCHIVE_PLAN_MISMATCH", "archive RootFS differs from planned image")
            if planned.get("Architecture") != "amd64" or planned.get("Os") != "linux":
                _reject("ARCHIVE_PLAN_MISMATCH", "planned image is not linux/amd64")
            if custom and not (archive_config.get("Labels") or {}).get("org.opencontainers.image.revision"):
                _reject("ARCHIVE_PLAN_MISMATCH", "custom archive source label is missing")
            return {
                "config": config_path,
                "oci_descriptor": planned_id,
                "image_manifest": image_manifest_digest,
                "config_sha256": oci_config_digest,
                "layer_digests": layer_digests,
                "root_shape": root.get("mediaType"),
            }
    except NativeBuildError:
        raise
    except (OSError, tarfile.TarError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NativeBuildError("ARCHIVE_INVALID", "archive graph is corrupt or invalid", phase="EXPORT_VALIDATE") from exc
