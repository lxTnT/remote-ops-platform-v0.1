#!/usr/bin/env python3
"""Verify a loaded Docker tag by its portable config digest and platform."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile


CONFIG_PATTERNS = (
    re.compile(r"^blobs/sha256/([0-9a-f]{64})$"),
    re.compile(r"^([0-9a-f]{64})\.json$"),
)


def fail(message: str) -> int:
    print(f"RESULT: FAIL\nREASON: {message}")
    return 1


def config_digest(config_path: str) -> str:
    for pattern in CONFIG_PATTERNS:
        match = pattern.fullmatch(config_path)
        if match:
            return "sha256:" + match.group(1)
    raise ValueError("Docker archive config path is not content-addressed")


def inspect_image(image: str) -> tuple[str, str]:
    with tempfile.TemporaryFile() as archive_file:
        result = subprocess.run(
            ["docker", "image", "save", image],
            stdout=archive_file,
            stderr=subprocess.PIPE,
            check=False,
        )
        if result.returncode != 0:
            reason = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"cannot save loaded image {image}: {reason}")
        archive_file.seek(0)
        with tarfile.open(fileobj=archive_file, mode="r:*") as archive:
            manifest_file = archive.extractfile("manifest.json")
            if manifest_file is None:
                raise ValueError("Docker archive manifest.json is missing")
            records = json.load(manifest_file)
            matching = [
                record
                for record in records
                if image in (record.get("RepoTags") or [])
            ]
            if len(matching) != 1:
                raise ValueError("Docker archive does not contain exactly one requested tag")
            config_path = matching[0].get("Config")
            if not isinstance(config_path, str):
                raise ValueError("Docker archive config path is missing")
            config_file = archive.extractfile(config_path)
            if config_file is None:
                raise ValueError("Docker archive config blob is missing")
            config = json.load(config_file)
            platform = f"{config.get('os', '')}/{config.get('architecture', '')}"
            return config_digest(config_path), platform


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--expected-config-digest", required=True)
    parser.add_argument("--expected-platform", default="linux/amd64")
    args = parser.parse_args()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.expected_config_digest):
        return fail("expected config digest is invalid")
    try:
        actual_digest, platform = inspect_image(args.image)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError, tarfile.TarError) as error:
        return fail(str(error))
    if actual_digest != args.expected_config_digest:
        return fail(
            f"loaded image config digest mismatch: {args.image}: "
            f"{actual_digest} != {args.expected_config_digest}"
        )
    if platform != args.expected_platform:
        return fail(
            f"loaded image platform mismatch: {args.image}: "
            f"{platform} != {args.expected_platform}"
        )
    print(
        f"RESULT: PASS\nIMAGE={args.image}\n"
        f"CONFIG_DIGEST={actual_digest}\nPLATFORM={platform}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
