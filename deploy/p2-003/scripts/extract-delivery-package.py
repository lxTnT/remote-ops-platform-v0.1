#!/usr/bin/env python3
"""Safely extract a Remote Ops delivery ZIP with UTF-8 path fidelity."""

from __future__ import annotations

import shutil
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import NoReturn


def fail(message: str) -> NoReturn:
    raise SystemExit(f"delivery ZIP extraction rejected: {message}")


def normalized_parts(info: zipfile.ZipInfo) -> tuple[str, ...]:
    name = info.filename
    if not name or "\x00" in name or "\\" in name:
        fail("entry name is empty or non-portable")
    if any(ord(character) > 127 for character in name) and not (info.flag_bits & 0x800):
        fail("non-ASCII entry name is not marked as UTF-8")

    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        fail("entry path is absolute or contains traversal")
    normalized = path.as_posix() + ("/" if info.is_dir() else "")
    if normalized != name:
        fail("entry path is not normalized")

    mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(mode)
    if file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
        fail("entry is not a regular file or directory")
    return path.parts


def extract(archive_path: Path, destination: Path) -> None:
    if not archive_path.is_file():
        fail("archive is missing")
    if destination.exists() or not destination.parent.is_dir():
        fail("destination must be absent and its parent must already exist")

    with zipfile.ZipFile(archive_path) as archive:
        if len(archive.infolist()) > 10_000:
            fail("archive contains too many entries")
        if sum(info.file_size for info in archive.infolist()) > 20 * 1024**3:
            fail("archive uncompressed size exceeds the release limit")
        entries: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
        seen: set[str] = set()
        for info in archive.infolist():
            parts = normalized_parts(info)
            key = "/".join(parts)
            if key in seen:
                fail("duplicate normalized entry")
            seen.add(key)
            entries.append((info, parts))

        destination.mkdir()
        for info, parts in entries:
            target = destination.joinpath(*parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info, "r") as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)

    print("RESULT: PASS")
    print("CHECK: delivery-zip-safe-utf8-extraction")


def main() -> None:
    if len(sys.argv) != 3:
        fail("usage: extract-delivery-package.py ARCHIVE DESTINATION")
    extract(Path(sys.argv[1]), Path(sys.argv[2]))


if __name__ == "__main__":
    main()
