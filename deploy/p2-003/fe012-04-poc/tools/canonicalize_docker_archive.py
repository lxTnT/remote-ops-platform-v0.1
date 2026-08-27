#!/usr/bin/env python3
"""Create a deterministic Docker-archive tar from ``docker save`` output.

Docker's save archive contains only image metadata, configs and layer tar
members.  This helper preserves those bytes and names while normalising tar
metadata that otherwise depends on the daemon or filesystem.  It intentionally
does not rewrite image JSON or layer contents; the image ID remains the
content-addressed identity recorded in IMAGE-MANIFEST.txt.
"""

from __future__ import annotations

import argparse
import io
import json
import tarfile
from pathlib import Path

EPOCH = 315532800  # 1980-01-01T00:00:00Z, representable by ZIP and tar.


def canonical_payload(name: str, payload: bytes) -> bytes:
    """Normalise only non-content-addressed archive index documents.

    Docker Desktop may emit the same images in a different order in the
    compatibility ``manifest.json`` array. OCI ``index.json`` descriptor
    order is likewise not semantically significant. Blob bytes are never
    rewritten because their filenames are their content digests.
    """
    if name not in {"manifest.json", "index.json", "oci-layout"}:
        return payload

    value = json.loads(payload.decode("utf-8"))
    if name == "manifest.json":
        if not isinstance(value, list):
            raise ValueError("docker manifest.json must be an array")
        value.sort(key=lambda entry: (
            str(entry.get("Config", "")) if isinstance(entry, dict) else "",
            json.dumps(entry, sort_keys=True, separators=(",", ":")),
        ))
    elif name == "index.json":
        if not isinstance(value, dict):
            raise ValueError("OCI index.json must be an object")
        manifests = value.get("manifests")
        if manifests is not None:
            if not isinstance(manifests, list):
                raise ValueError("OCI index manifests must be an array")
            manifests.sort(key=lambda descriptor: (
                str(descriptor.get("digest", "")) if isinstance(descriptor, dict) else "",
                json.dumps(descriptor, sort_keys=True, separators=(",", ":")),
            ))

    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def canonicalize(source: Path, destination: Path) -> None:
    with tarfile.open(source, mode="r:*") as source_tar:
        members = sorted(source_tar.getmembers(), key=lambda member: member.name)
        names = [member.name for member in members]
        if len(names) != len(set(names)):
            raise ValueError("docker archive contains duplicate member names")
        with tarfile.open(destination, mode="w", format=tarfile.USTAR_FORMAT) as target_tar:
            for member in members:
                if len(member.name.encode("utf-8")) > 100 or len(member.linkname.encode("utf-8")) > 100:
                    raise ValueError("docker archive member exceeds deterministic USTAR limits")
                info = tarfile.TarInfo(member.name)
                info.mode = member.mode & 0o7777
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mtime = EPOCH
                info.type = member.type
                info.linkname = member.linkname
                info.pax_headers = {}
                if member.isreg():
                    data = source_tar.extractfile(member)
                    if data is None:
                        raise ValueError(f"docker archive member has no data: {member.name}")
                    payload = canonical_payload(member.name, data.read())
                    info.size = len(payload)
                    target_tar.addfile(info, io.BytesIO(payload))
                else:
                    info.size = 0
                    target_tar.addfile(info)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.source.resolve() == args.destination.resolve():
        raise SystemExit("source and destination must differ")
    canonicalize(args.source, args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
