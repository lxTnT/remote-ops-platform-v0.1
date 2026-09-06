#!/usr/bin/env python3
"""Set a Docker 29+ archive's legacy and OCI references without loading it.

The input contract is the OCI archive emitted by Docker 29+ ``docker save``:
it contains both a single-image ``manifest.json`` and an OCI ``index.json``
whose descriptor points at the complete config/layer graph.  The rewriter
adds the final business reference to both archive entry points.  A legacy
manifest-only archive is intentionally rejected instead of being treated as a
successful offline image export.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


# Only the three versioned business images may be retagged inside a Docker
# archive.  Official runtime images retain their upstream tags and all other
# repositories/components remain outside this controlled operation.
TAG = re.compile(r"^remote-ops/(?:api|gateway|frontend):[A-Za-z0-9._-]+$")


def rewrite(archive: Path, tag: str) -> None:
    if not TAG.fullmatch(tag):
        raise RuntimeError("target image tag is outside the controlled business images")
    repository, image_tag = tag.rsplit(":", 1)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{archive.name}.", dir=archive.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    manifest_count = 0
    index_count = 0
    try:
        with tarfile.open(archive, "r:") as source, tarfile.open(temporary, "w:") as target:
            for member in source:
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts:
                    raise RuntimeError("Docker archive contains an unsafe member path")
                payload = source.extractfile(member) if member.isfile() else None
                if member.name == "manifest.json":
                    manifest_count += 1
                    if payload is None:
                        raise RuntimeError("Docker archive manifest is not a regular file")
                    document = json.loads(payload.read().decode("utf-8"))
                    if not isinstance(document, list) or len(document) != 1:
                        raise RuntimeError("Docker archive must contain exactly one image")
                    existing = document[0].get("RepoTags")
                    if existing not in (None, []):
                        raise RuntimeError("Docker archive unexpectedly already contains a tag")
                    document[0]["RepoTags"] = [tag]
                    data = json.dumps(document, separators=(",", ":")).encode("utf-8")
                    member.size = len(data)
                    payload = io.BytesIO(data)
                elif member.name == "index.json":
                    index_count += 1
                    if payload is None:
                        raise RuntimeError("Docker archive index is not a regular file")
                    document = json.loads(payload.read().decode("utf-8"))
                    if (
                        not isinstance(document, dict)
                        or document.get("schemaVersion") != 2
                        or document.get("mediaType")
                        != "application/vnd.oci.image.index.v1+json"
                    ):
                        raise RuntimeError("Docker archive OCI index is invalid")
                    descriptors = document.get("manifests")
                    if not isinstance(descriptors, list) or len(descriptors) != 1:
                        raise RuntimeError("Docker archive OCI index must contain exactly one image")
                    descriptor = descriptors[0]
                    if not isinstance(descriptor, dict):
                        raise RuntimeError("Docker archive OCI image descriptor is invalid")
                    annotations = descriptor.get("annotations")
                    if annotations is not None and not isinstance(annotations, dict):
                        raise RuntimeError("Docker archive OCI image annotations are invalid")
                    annotations = dict(annotations or {})
                    if "io.containerd.image.name" in annotations or "org.opencontainers.image.ref.name" in annotations:
                        raise RuntimeError("Docker archive unexpectedly already contains a tag")
                    annotations.update(
                        {
                            "io.containerd.image.name": f"docker.io/{repository}:{image_tag}",
                            "org.opencontainers.image.ref.name": image_tag,
                        }
                    )
                    descriptor["annotations"] = annotations
                    data = json.dumps(document, separators=(",", ":")).encode("utf-8")
                    member.size = len(data)
                    payload = io.BytesIO(data)
                target.addfile(member, payload)
        if manifest_count != 1:
            raise RuntimeError("Docker archive manifest count is not exactly one")
        if index_count != 1:
            raise RuntimeError("Docker archive OCI index count is not exactly one")
        os.replace(temporary, archive)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    rewrite(args.archive.resolve(), args.tag)
    print("RESULT: PASS")


if __name__ == "__main__":
    main()
