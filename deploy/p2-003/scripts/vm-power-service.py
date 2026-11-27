"""Bind the optional power worker to the running release and its private target list."""

import hashlib
import ipaddress
import json
import os
import re
import signal
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit


def require(ok, code):
    if not ok:
        raise ValueError(code)


def read_private(path):
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0 and not (info.st_mode & 0o077), "PRIVATE_FILE_INVALID")
    return json.loads(path.read_bytes())


def docker(*args):
    return subprocess.check_output(["/usr/bin/docker", *args], timeout=25, text=True,
                                   stderr=subprocess.DEVNULL).strip()


def service(project, name, release):
    ids = docker("ps", "-q", "--filter", "label=com.docker.compose.project=" + project,
                 "--filter", "label=com.docker.compose.service=" + name).split()
    require(len(ids) == 1, "ACTIVE_SERVICE_UNAVAILABLE")
    row, = json.loads(docker("inspect", ids[0]))
    require(row["Config"]["Labels"]["com.docker.compose.project.working_dir"] == str(release),
            "ACTIVE_SERVICE_VERSION_MISMATCH")
    return row


def network(project, service_row, role):
    for name in service_row["NetworkSettings"]["Networks"]:
        labels = json.loads(docker("network", "inspect", "--format", "{{json .Labels}}", name))
        if (labels or {}).get("com.docker.compose.project") == project and labels.get("com.docker.compose.network") == role:
            return name
    raise ValueError("WORKER_NETWORK_MISSING")


def main(environment):
    require(os.geteuid() == 0 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,60}", environment),
            "WORKER_ENVIRONMENT_INVALID")
    root = Path(__file__).resolve().parents[1]
    registry = Path("/etc/remote-ops/environments") / environment
    private = Path("/etc/remote-ops/runtime") / environment
    active_path = registry / "active-deployment.json"
    current_path = registry / "current-config.json"
    target_path = private / "vm-power" / "targets.json"
    pointers = (active_path, current_path, target_path)
    initial = tuple(path.stat() for path in pointers)
    active = read_private(active_path)
    require(root.parent == Path("/opt/remote-ops-platform") and active["version_root"] == str(root)
            and active["source_commit"] == (root / "SOURCE-COMMIT.txt").read_text().strip(),
            "WORKER_VERSION_NOT_ACTIVE")
    current = read_private(current_path)
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", current["revision"]), "WORKER_CONFIG_INVALID")
    revision = read_private(registry / "revisions" / (current["revision"] + ".json"))
    require(revision["source"]["version_root"] == str(root)
            and revision["source"]["source_commit"] == active["source_commit"], "WORKER_CONFIG_VERSION_MISMATCH")
    env = revision["values"]
    project = env["COMPOSE_PROJECT_NAME"]
    api = service(project, "api", root)
    refresh = service(project, "proxmox-refresh-worker", root)
    require(api["Image"] == refresh["Image"] and api["Image"] == docker(
        "image", "inspect", "--format", "{{.Id}}", env["API_IMAGE"]), "WORKER_IMAGE_MISMATCH")
    targets = read_private(target_path)
    url = urlsplit(env["APP_PROXMOX_API_BASE_URL"])
    require(url.scheme == "https" and url.hostname and not url.username and not url.password
            and targets["base_url"].rstrip("/") == "https://" + url.netloc + "/api2/json"
            and targets["token_file"] == "/run/secrets/pve_vm_power_token"
            and targets["ca_file"] == "/run/secrets/proxmox_ca_bundle.crt", "WORKER_PROVIDER_MISMATCH")
    mapping = revision.get("pve_host_mapping") or {}
    address = str(ipaddress.ip_address(mapping["address"] if mapping.get("hostname") == url.hostname else url.hostname))
    token = private / "secrets" / "pve_vm_power_token"
    info = token.lstat()
    require(token.resolve() == token and stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
            and not token.samefile(env["PROXMOX_API_TOKEN_FILE"]), "WORKER_TOKEN_INVALID")
    template = root / "templates/vm-power-compose.yml"
    recorded = (root / "MANIFEST-SHA256.txt").read_text().splitlines()
    for path in (template, Path(__file__).resolve()):
        require(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + str(path.relative_to(root)) in recorded,
                "WORKER_MATERIAL_MISMATCH")
    data = {
        "API_IMAGE": api["Image"], "DB_HOST": "app-mysql", "DB_NAME": env["APP_MYSQL_DATABASE"],
        "DB_USER": env["APP_MYSQL_USER"], "DB_PASSWORD_FILE": env["APP_DB_PASSWORD_FILE"],
        "DB_NETWORK": network(project, refresh, "app-db"), "EGRESS_NETWORK": network(project, refresh, "proxmox-egress"),
        "PVE_HOST": url.hostname if url.hostname != address else "pve-power-target", "PVE_ADDRESS": address,
        "PRIVATE_CONFIG": str(target_path), "TOKEN_FILE": str(token), "CA_FILE": env["PROXMOX_CA_CERT_HOST_PATH"],
    }
    # The generated environment contains file paths only. Secrets are mounted read-only in this service.
    compose_env = {"PATH": "/usr/bin:/bin", **{"VM_POWER_" + k: v for k, v in data.items()}}
    cmd = ["/usr/bin/docker", "compose", "--env-file", "/dev/null", "--project-directory", str(root),
           "-p", project + "-vm-power", "-f", str(template)]
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    child = subprocess.Popen([*cmd, "up", "--no-build", "--pull", "never", "--abort-on-container-exit",
                              "--exit-code-from", "vm-power-worker"], env=compose_env)
    changed = False
    try:
        while not stopping:
            try:
                return child.wait(timeout=2) or 1
            except subprocess.TimeoutExpired:
                for path, was in zip(pointers, initial):
                    now = path.stat()
                    if (was.st_ino, was.st_mtime_ns) != (now.st_ino, now.st_mtime_ns):
                        changed = True
                        break
                if changed:
                    break
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=35)
            except subprocess.TimeoutExpired:
                subprocess.run([*cmd, "stop", "--timeout", "25", "vm-power-worker"], check=True,
                               timeout=35, env=compose_env)
                child.wait(timeout=10)
    return 1 if changed else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except (IndexError, KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        code = str(error)
        print(code if re.fullmatch(r"[A-Z_]+", code) else "VM_POWER_SERVICE_UNAVAILABLE", file=sys.stderr)
        sys.exit(1)
