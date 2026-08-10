#!/usr/bin/env python3
"""Set the single RepoTag in a Docker archive without loading/publishing it."""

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
    fd, temporary_name = tempfile.mkstemp(prefix=f".{archive.name}.", dir=archive.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    manifest_count = 0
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
                target.addfile(member, payload)
        if manifest_count != 1:
            raise RuntimeError("Docker archive manifest count is not exactly one")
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
