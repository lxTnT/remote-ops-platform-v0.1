"""Verify the configured external HTTPS endpoint and record the public validity dates."""

import argparse
import json
import socket
import ssl
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from runtime_release.config import CurrentConfigStore


def verified_dates(origin: str, ca_file: Path) -> tuple[datetime, datetime]:
    target = urlsplit(origin)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username
        or target.password
        or target.path not in ("", "/")
        or target.query
        or target.fragment
    ):
        raise ValueError("Expected a configured HTTPS origin")
    context = ssl.create_default_context(cafile=str(ca_file))
    with socket.create_connection(
        (target.hostname, target.port or 443), timeout=5
    ) as connection:
        with context.wrap_socket(connection, server_hostname=target.hostname) as tls:
            expires_at = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
    return datetime.now(timezone.utc), datetime.fromtimestamp(expires_at, timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment-registry", type=Path, required=True)
    parser.add_argument("--ca-file", type=Path, required=True)
    args = parser.parse_args()
    registry = args.environment_registry.resolve(strict=True)
    store = CurrentConfigStore(registry, environment=registry.name)
    selected = store.read_active_selection()
    pointer = store.read_current()
    if not selected or not pointer:
        raise RuntimeError("Missing active deployment or configuration")
    revision = store.read_revision(pointer.revision)
    if (
        revision.config_digest != pointer.config_digest
        or str(revision.source.version_root) != selected["version_root"]
        or revision.source.source_commit != selected["source_commit"]
        or revision.values.get("BROWSER_TRANSPORT_MODE") != "https"
    ):
        raise RuntimeError("Active HTTPS configuration required")
    project = revision.values["COMPOSE_PROJECT_NAME"]
    result = subprocess.check_output(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            "label=com.docker.compose.project=" + project,
            "--filter",
            "label=com.docker.compose.service=api",
        ],
        text=True,
        timeout=10,
    )
    (api,) = result.split()
    labels = json.loads(
        subprocess.check_output(
            [
                "docker",
                "inspect",
                "--format",
                "{{json .Config.Labels}}",
                api,
            ],
            text=True,
            timeout=10,
        )
    )
    if labels.get("com.docker.compose.project.working_dir") != selected["version_root"]:
        raise RuntimeError("API version directory mismatch")
    observed, expires = verified_dates(
        revision.values["GATEWAY_GUACAMOLE_BROWSER_ORIGIN"], args.ca_file
    )
    if pointer != store.read_current() or selected != store.read_active_selection():
        raise RuntimeError("Deployment changed during certificate verification")
    subprocess.run(
        [
            "docker",
            "exec",
            api,
            "/usr/local/bin/remote-ops-runtime-env",
            "python",
            "-B",
            "-m",
            "app.integration_observation",
            observed.isoformat(),
            expires.isoformat(),
        ],
        check=True,
        timeout=20,
    )
    print(
        json.dumps(
            {"observed_at": observed.isoformat(), "expires_at": expires.isoformat()}
        )
    )


if __name__ == "__main__":
    main()
