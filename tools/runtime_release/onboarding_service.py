"""Fixed profile runner for the FE-013D root onboarding service.

The deployment wrapper may invoke this module as ``python3 -I -B
scripts/remoteops-onboarding.py --profile <root600-json>``.  The profile is a
root-owned private file; no socket, container, command, or effect parameters
are accepted from the command line.  Domain actions use the existing
``remote-ops-runtime-env`` loader inside the verified API container.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:  # pragma: no cover - exercised by the unit file
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from runtime_release.core import ReleaseError
    from runtime_release.c2_producer import DockerSourceReader
    from runtime_release.onboarding import (
        DockerApiIdentityProvider,
        FixedDomainCli,
        OnboardingHostService,
        ProcPeerIdentityVerifier,
        ProductionOnboardingAdapter,
    )
else:
    from .core import ReleaseError
    from .c2_producer import DockerSourceReader
    from .onboarding import (
        DockerApiIdentityProvider,
        FixedDomainCli,
        OnboardingHostService,
        ProcPeerIdentityVerifier,
        ProductionOnboardingAdapter,
    )


_PROFILE_KEYS = frozenset(
    {
        "version",
        "socket_path",
        "job_root",
        "hmac_key_path",
        "registry_root",
        "runtime_root",
        "environment",
        "source_commit",
        "catalog_path",
        "api_project",
        "api_working_dir",
        "api_uid",
        "api_gid",
        "socket_gid",
        "provider_values",
        "pve_host_mapping",
        "docker",
    }
)


def _private_profile(path: Path) -> dict[str, Any]:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    item = path.lstat()
    if os.name == "posix" and (item.st_uid != 0 or item.st_mode & 0o077):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError):
        raise ReleaseError("HOST_SOURCE_MISMATCH") from None
    if not isinstance(value, dict) or set(value) != _PROFILE_KEYS or value.get("version") != 1:
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    return value


def _absolute(value: Any) -> Path:
    if not isinstance(value, str):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    return path


def build_service(profile_path: Path) -> OnboardingHostService:
    profile = _private_profile(profile_path)
    source_commit = profile["source_commit"]
    if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    for key in ("api_uid", "api_gid"):
        if type(profile[key]) is not int or profile[key] < 0:
            raise ReleaseError("HOST_SOURCE_MISMATCH")
    if type(profile["socket_gid"]) is not int or profile["socket_gid"] <= 0:
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    runtime_root = _absolute(profile["runtime_root"])
    catalog_path = _absolute(profile["catalog_path"])
    registry_root = _absolute(profile["registry_root"])
    socket_path = _absolute(profile["socket_path"])
    job_root = _absolute(profile["job_root"])
    hmac_key_path = _absolute(profile["hmac_key_path"])
    project = profile["api_project"]
    working_dir = _absolute(profile["api_working_dir"])
    environment = profile["environment"]
    if not isinstance(project, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    if not isinstance(environment, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", environment):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    provider = DockerApiIdentityProvider(
        project=project,
        working_dir=working_dir,
        expected_uid=profile["api_uid"],
        expected_gid=profile["api_gid"],
        expected_source_commit=source_commit,
        docker=profile["docker"],
    )
    identity = provider()
    if identity.container_id is None:
        raise ReleaseError("HOST_IDENTITY_UNAVAILABLE")
    cli = FixedDomainCli(container_provider=provider)
    from .application import RuntimeApplication

    application = RuntimeApplication(registry_root, environment, runtime_root)
    current = application.store.current()
    if current is None:
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    revision = application.store.read_revision(current.revision)
    if (
        Path(revision.source.version_root).resolve() != runtime_root.resolve()
        or revision.source.source_commit != source_commit
    ):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    provider_keys = (
        "APP_PROXMOX_API_BASE_URL",
        "PROXMOX_API_TOKEN_FILE",
        "PROXMOX_CA_CERT_HOST_PATH",
        "APP_MYSQL_DATABASE",
        "APP_MYSQL_USER",
        "APP_MYSQL_VOLUME_NAME",
    )
    profile_provider_values = profile["provider_values"]
    if not isinstance(profile_provider_values, dict) or set(profile_provider_values) != set(provider_keys):
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    bound_provider_values = {key: revision.values.get(key) for key in provider_keys}
    if any(not isinstance(value, str) for value in bound_provider_values.values()) or profile_provider_values != bound_provider_values:
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    bound_mapping = dict(revision.pve_host_mapping or {})
    if profile["pve_host_mapping"] != bound_mapping:
        raise ReleaseError("HOST_SOURCE_MISMATCH")
    from .asset_store import AssetStore
    assets = AssetStore(project)
    assets.index()
    adapter = ProductionOnboardingAdapter(
        asset_store=assets,
        runtime_root=runtime_root,
        environment=environment,
        source_commit=source_commit,
        catalog_path=catalog_path,
        cli=cli,
        reader=DockerSourceReader(runtime_root, project),
        provider_values=bound_provider_values,
        pve_host_mapping=bound_mapping,
        application=application,
    )
    return OnboardingHostService(
        socket_path=socket_path,
        job_root=job_root,
        hmac_key_path=hmac_key_path,
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(provider),
        require_root=True,
        socket_gid=profile["socket_gid"],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="remoteops-onboarding")
    parser.add_argument("--profile", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        service = build_service(args.profile)
        try:
            service.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            service.stop()
        return 0
    except (ReleaseError, OSError, ValueError, TypeError):
        print(json.dumps({"status": "FAIL", "code": "HOST_SOURCE_MISMATCH"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_service", "main"]
