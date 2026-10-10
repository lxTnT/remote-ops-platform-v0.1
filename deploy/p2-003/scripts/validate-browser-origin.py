#!/usr/bin/env python3
"""Validate the P2-003 browser-origin configuration contract.

This deliberately uses only the Python standard library so the host preflight
can run before any application image is started.  It never prints origin
values: the company origin is controlled data and diagnostics must remain
safe to return as evidence.
"""

from __future__ import annotations

import json
import hashlib
import importlib.util
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit


ORIGIN_KEYS = (
    "APP_CORS_ORIGINS",
    "GATEWAY_BROWSER_ALLOWED_ORIGINS",
    "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
)
TRANSPORT_MODE_KEY = "BROWSER_TRANSPORT_MODE"
TRANSPORT_MODES = ("http", "https")
NGINX_TEMPLATE_KEY = "BROWSER_NGINX_TEMPLATE"
NGINX_CONFIG_KEY = "BROWSER_NGINX_CONFIG_FILE"
NGINX_TEMPLATES = {
    "http": "remote-ops-p2-003-http.conf.template",
    "https": "remote-ops-p2-003.conf.template",
}
PLACEHOLDER_MARKERS = ("<", ">", "REPLACE_WITH", "approved-browser-origin")


def _trusted_parse_env():
    script_dir = Path(__file__).resolve().parent
    installed_package = script_dir / "runtime_release"
    source_root = script_dir.parents[2]
    source_package = source_root / "tools" / "runtime_release"
    if installed_package.is_dir() and (installed_package / "config.py").is_file():
        package = installed_package
        manifest = script_dir.parent / "MANIFEST-SHA256.txt"
        trusted_files: dict[str, Path] = {
            "scripts/validate-browser-origin.py": script_dir / "validate-browser-origin.py",
            "scripts/runtime_release/__init__.py": package / "__init__.py",
            "scripts/runtime_release/core.py": package / "core.py",
            "scripts/runtime_release/config.py": package / "config.py",
        }
        require_root = True
        _verify_codec_files(
            package,
            manifest,
            trusted_files,
            require_root=True,
        )
    elif (
        (source_package / "config.py").is_file()
        and (source_root / "deploy/p2-003/scripts/validate-browser-origin.py").resolve(strict=True)
        == Path(__file__).resolve(strict=True)
    ):
        package = source_package
        manifest = None
        require_root = False
        expected_script = source_root / "deploy/p2-003/scripts/validate-browser-origin.py"
        if script_dir != expected_script.parent.resolve(strict=True):
            raise ValueError("source validator path is not fixed")
        _ordinary_file(expected_script, require_root=False)
        trusted_files = {
            "tools/runtime_release/__init__.py": package / "__init__.py",
            "tools/runtime_release/core.py": package / "core.py",
            "tools/runtime_release/config.py": package / "config.py",
        }
    else:
        raise ValueError("trusted environment codec is unavailable")
    for name in tuple(sys.modules):
        if name == "runtime_release" or name.startswith("runtime_release."):
            del sys.modules[name]
    verified = _verify_codec_files(package, manifest, trusted_files, require_root=require_root)
    package_module = _load_source_module(
        "runtime_release", package / "__init__.py", verified[package / '__init__.py'], package_dir=package
    )
    core_module = _load_source_module("runtime_release.core", package / "core.py", verified[package / 'core.py'])
    module = _load_source_module("runtime_release.config", package / "config.py", verified[package / 'config.py'])
    _assert_loaded_file(package_module, package / "__init__.py")
    _assert_loaded_file(core_module, package / "core.py")
    _assert_loaded_file(module, package / "config.py")
    _verify_codec_files(package, manifest, trusted_files, require_root=require_root)
    parse_env = getattr(module, "parse_env", None)
    if not callable(parse_env):
        raise ValueError("trusted environment codec is invalid")
    return parse_env


def _ordinary_file(path: Path, *, require_root: bool) -> bytes:
    try:
        info = path.lstat()
    except OSError as error:
        raise ValueError("trusted codec file is unavailable") from error
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
        raise ValueError("trusted codec file type is invalid")
    if require_root and os.name == "posix" and info.st_uid != 0:
        raise ValueError("trusted codec owner is invalid")
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o022:
        raise ValueError("trusted codec permissions are invalid")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        payload = os.read(fd, before.st_size + 1)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) or len(payload) != before.st_size:
        raise ValueError("trusted codec file changed")
    return payload


def _trusted_directory(path: Path, *, require_root: bool) -> None:
    try:
        info = path.lstat()
    except OSError as error:
        raise ValueError("trusted codec parent is unavailable") from error
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ValueError("trusted codec parent is invalid")
    if require_root and os.name == "posix" and info.st_uid != 0:
        raise ValueError("trusted codec parent owner is invalid")
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o022:
        raise ValueError("trusted codec parent permissions are invalid")


def _verify_codec_files(
    package: Path,
    manifest: Path | None,
    files: dict[str, Path],
    *,
    require_root: bool,
) -> dict[Path, bytes]:
    _trusted_directory(package, require_root=require_root)
    _trusted_directory(package.parent, require_root=require_root)
    _trusted_directory(package.parent.parent, require_root=require_root)
    verified = {}
    if manifest is not None:
        _trusted_directory(manifest.parent, require_root=require_root)
        manifest_bytes = _ordinary_file(manifest, require_root=require_root)
        declared: dict[str, str] = {}
        try:
            lines = manifest_bytes.decode("ascii").splitlines()
        except UnicodeDecodeError as error:
            raise ValueError("trusted manifest encoding is invalid") from error
        for line in lines:
            match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
            if match is None or match.group(2) in declared:
                raise ValueError("trusted manifest syntax is invalid")
            relative = match.group(2)
            if relative == "MANIFEST-SHA256.txt" or any(
                part in {"", ".", ".."} for part in relative.split("/")
            ):
                raise ValueError("trusted manifest path is invalid")
            declared[relative] = match.group(1)
        for relative, path in files.items():
            expected = declared.get(relative)
            payload = _ordinary_file(path, require_root=require_root)
            if expected is None or hashlib.sha256(payload).hexdigest() != expected:
                raise ValueError("trusted codec manifest hash is invalid")
            verified[path] = payload
    else:
        for path in files.values():
            verified[path] = _ordinary_file(path, require_root=require_root)
    return verified


def _load_source_module(name: str, path: Path, payload: bytes, *, package_dir: Path | None = None):
    spec = importlib.util.spec_from_file_location(
        name,
        path,
        submodule_search_locations=[str(package_dir)] if package_dir is not None else None,
    )
    if spec is None or spec.loader is None:
        raise ValueError("trusted codec module cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        if package_dir is not None:
            module.__path__ = []
        exec(compile(payload, str(path), 'exec', dont_inherit=True), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _assert_loaded_file(module: object, expected: Path) -> None:
    actual = getattr(module, "__file__", None)
    if not isinstance(actual, str) or Path(actual).resolve(strict=True) != expected.resolve(strict=True):
        raise ValueError("trusted codec module path is invalid")


def load_env(path: Path) -> dict[str, str]:
    try:
        return _trusted_parse_env()(path, schema=None)
    except Exception as error:
        raise ValueError("invalid .env codec input") from error


def validate_transport_mode(value: str) -> str:
    if value not in TRANSPORT_MODES:
        raise ValueError(f"{TRANSPORT_MODE_KEY} must be exactly http or https")
    return value


def validate_nginx_template(value: str, *, expected_mode: str) -> str:
    expected_template = NGINX_TEMPLATES[expected_mode]
    if value != expected_template:
        raise ValueError(
            f"Nginx template must be {expected_template} for {expected_mode} browser transport"
        )
    return value


def validate_origin(value: str, key: str, *, expected_scheme: str) -> str:
    if not value:
        raise ValueError(f"{key} is empty")
    if value != value.strip() or any(marker in value for marker in PLACEHOLDER_MARKERS):
        raise ValueError(f"{key} contains a placeholder or surrounding whitespace")
    parsed = urlsplit(value)
    if parsed.scheme != expected_scheme or not parsed.hostname:
        raise ValueError(f"{key} must use the selected browser transport mode")
    if (
        parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"{key} must not contain credentials, path, query, or fragment")
    try:
        port = parsed.port
        if port is not None and not 1 <= port <= 65_535:
            raise ValueError("port is out of range")
    except ValueError as error:
        raise ValueError(f"{key} has an invalid port") from error
    return value


def validate(path: Path) -> None:
    values = load_env(path)
    if TRANSPORT_MODE_KEY not in values:
        raise ValueError(f"missing browser transport mode: {TRANSPORT_MODE_KEY}")
    transport_mode = validate_transport_mode(values[TRANSPORT_MODE_KEY])
    if NGINX_TEMPLATE_KEY not in values:
        raise ValueError(f"missing browser Nginx template: {NGINX_TEMPLATE_KEY}")
    validate_nginx_template(values[NGINX_TEMPLATE_KEY], expected_mode=transport_mode)
    if not values.get(NGINX_CONFIG_KEY):
        raise ValueError(f"missing browser Nginx config path: {NGINX_CONFIG_KEY}")
    missing = [key for key in ORIGIN_KEYS if key not in values]
    if missing:
        raise ValueError("missing browser-origin key: " + ", ".join(missing))

    try:
        cors_origins = json.loads(values["APP_CORS_ORIGINS"])
    except json.JSONDecodeError as error:
        raise ValueError("APP_CORS_ORIGINS must be a JSON array") from error
    if (
        not isinstance(cors_origins, list)
        or len(cors_origins) != 1
        or not isinstance(cors_origins[0], str)
    ):
        raise ValueError("APP_CORS_ORIGINS must contain exactly one origin")

    cors_origin = validate_origin(
        cors_origins[0], "APP_CORS_ORIGINS[0]", expected_scheme=transport_mode
    )
    allowed_origins = json.loads(values["GATEWAY_BROWSER_ALLOWED_ORIGINS"])
    if (
        not isinstance(allowed_origins, list)
        or len(allowed_origins) != 1
        or not isinstance(allowed_origins[0], str)
    ):
        raise ValueError("GATEWAY_BROWSER_ALLOWED_ORIGINS must contain exactly one origin")
    allowed_origin = validate_origin(
        allowed_origins[0],
        "GATEWAY_BROWSER_ALLOWED_ORIGINS[0]",
        expected_scheme=transport_mode,
    )
    guacamole_origin = validate_origin(
        values["GATEWAY_GUACAMOLE_BROWSER_ORIGIN"],
        "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
        expected_scheme=transport_mode,
    )
    if not (cors_origin == allowed_origin == guacamole_origin):
        raise ValueError("browser-origin values must match exactly")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: validate-browser-origin.py .env", file=sys.stderr)
        return 2
    try:
        validate(Path(argv[1]))
    except (OSError, ValueError) as error:
        print(f"browser-origin contract rejected: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
