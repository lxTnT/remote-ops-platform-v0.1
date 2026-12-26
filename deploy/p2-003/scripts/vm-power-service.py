"""Bind the optional power worker to the running release and its private target list."""

import hashlib
import ipaddress
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID


def require(ok, code):
    if not ok:
        raise ValueError(code)


def read_private(path):
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0 and not (info.st_mode & 0o077), "PRIVATE_FILE_INVALID")
    return json.loads(path.read_bytes())


def docker(*args, timeout=25):
    return subprocess.check_output(["/usr/bin/docker", *args], timeout=timeout, text=True,
                                   stderr=subprocess.DEVNULL).strip()


def service(project, name, release, *, timeout=25):
    ids = docker("ps", "-q", "--filter", "label=com.docker.compose.project=" + project,
                 "--filter", "label=com.docker.compose.service=" + name, timeout=timeout).split()
    require(len(ids) == 1, "ACTIVE_SERVICE_UNAVAILABLE")
    row, = json.loads(docker("inspect", ids[0], timeout=timeout))
    require(row["Config"]["Labels"]["com.docker.compose.project.working_dir"] == str(release),
            "ACTIVE_SERVICE_VERSION_MISMATCH")
    return row


def network(project, service_row, role):
    for name in service_row["NetworkSettings"]["Networks"]:
        labels = json.loads(docker("network", "inspect", "--format", "{{json .Labels}}", name))
        if (labels or {}).get("com.docker.compose.project") == project and labels.get("com.docker.compose.network") == role:
            return name
    raise ValueError("WORKER_NETWORK_MISSING")


def registered_snapshot_targets(values, api, targets):
    """Return only currently approved target digests, never the API declaration itself."""
    return set(registered_targets(values, api, targets, snapshots_only=True))


def live_registration(values, api):
    from runtime_release.c2_shared import source

    keys = ("APP_REGISTRATION_ENABLED", "APP_REGISTRATION_SOURCE_JSON")
    runtime = [item.split("=", 1) for item in api["Config"]["Env"] if item.split("=", 1)[0] in keys]
    if (len(runtime) != len(keys) or dict(runtime) != {k: values.get(k) for k in keys}
            or values.get(keys[0]) != "true"):
        return None
    try:
        return source.active_source(values[keys[1]], True)
    except source.SourceError:
        return None


def supplemental_declarations(values, api, targets):
    """Lookup keys for power only; no registration may shadow a pinned target."""
    active = live_registration(values, api)
    if active is None:
        return {}
    pinned = targets["targets"]
    result = {}
    for declared in active.declared:
        node, vmid, cid = (declared["proxmox_node"], declared["proxmox_vm_id"],
                           declared["connection_id"])
        if any(item["vm_id"] == vmid or item["connection_id"] == cid for item in pinned):
            continue
        raw = json.dumps(["registered-power-v1", targets["base_url"].rstrip("/"), node, vmid, cid])
        result[hashlib.sha256(raw.encode()).hexdigest()] = {
            "node": node, "vm_id": vmid, "connection_id": cid,
        }
    return result


def registered_targets(values, api, targets, *, snapshots_only=False):
    active = live_registration(values, api)
    if active is None:
        return {}
    allowed = {}
    for target in targets["targets"]:
        if (not snapshots_only or target["vm_id"] in targets.get("snapshot_vm_ids", [])) and active.permits(
            target["node"], target["vm_id"], target["connection_id"]
        ):
            # PowerConfig.target_digest serializes Target with its default port.
            normalized = {"rdp_port": 3389, **target}
            for key in ("instance_id", "vm_uuid"):
                normalized[key] = str(UUID(str(normalized[key])))
            try:
                normalized["rdp_host"] = str(ipaddress.ip_address(normalized["rdp_host"]))
            except ValueError:
                pass  # DNS names are retained verbatim by the application.
            raw = json.dumps([targets["base_url"].rstrip("/"), normalized], sort_keys=True)
            allowed[hashlib.sha256(raw.encode()).hexdigest()] = target
    return allowed


def current_rdp_endpoints(values, targets, root, reader, *, store=None):
    if values.get("APP_REGISTRATION_ENABLED") != "true":
        return {}
    from runtime_release.c2_shared import source
    from runtime_release.core import ReleaseError, read_ordinary
    from runtime_release.onboarding import _connection_values

    active = source.active_source(
        values.get("APP_REGISTRATION_SOURCE_JSON"), values.get("APP_REGISTRATION_ENABLED") == "true"
    )
    path = root / values["GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"]
    try:
        raw = read_ordinary(path, private=True)
        digest, identity = reader.loaded_catalog()
        require(identity and hashlib.sha256(raw).hexdigest() == digest, "WORKER_CATALOG_MISMATCH")
        endpoints = {}
        policies = {item["connection_id"]: item["certificate_policy"] for item in active.declared}
        for target in targets["targets"]:
            connection = target["connection_id"]
            if not active.permits(target["node"], target["vm_id"], connection):
                continue
            selected = store.effective(raw, connection)[0] if store else raw
            profile = _connection_values(selected, connection, policies[connection])
            key = str(UUID(target["instance_id"])) if "instance_id" in target else connection
            endpoints[key] = [profile["hostname"], profile["port"]]
        return endpoints
    except ReleaseError:
        raise ValueError("WORKER_CATALOG_UNAVAILABLE") from None


class SnapshotAdmissionServer:
    """One fixed read-only question on a root-private Unix socket."""
    def __init__(self, path, check, *, lock=nullcontext, endpoint=None):
        self.path, self.check, self.lock = path, check, lock
        self.endpoint = endpoint
        self.stopping = threading.Event()

    def __enter__(self):
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.listener.bind(str(self.path))
            os.chmod(self.path, 0o600)
            self.listener.listen(4)
            self.listener.settimeout(0.3)
            self.thread = threading.Thread(target=self.serve, daemon=True)
            self.thread.start()
        except BaseException:
            self.listener.close()
            raise
        return self

    def serve(self):
        while not self.stopping.is_set():
            try:
                client, _ = self.listener.accept()
            except (OSError, TimeoutError):
                continue
            with client:
                try:
                    deadline = time.monotonic() + 1
                    request = bytearray()
                    while len(request) < 65:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        client.settimeout(remaining)
                        part = client.recv(65 - len(request))
                        if not part:
                            break
                        request.extend(part)
                    if self.endpoint and re.fullmatch(rb"[0-9a-f]{64}\?", request):
                        with self.lock():
                            if not self.stopping.is_set():
                                value = self.endpoint(request[:-1].decode("ascii"))
                                client.sendall(json.dumps(value).encode("ascii") + b"\n")
                        continue
                    if not re.fullmatch(rb"[0-9a-f]{64}[\n+]", request):
                        client.sendall(b"0")
                        continue
                    with self.lock():
                        digest = request[:-1].decode("ascii")
                        allowed = (self.endpoint and self.endpoint(digest)) if request[-1:] == b"+" else self.check(digest)
                        if self.stopping.is_set() or not allowed:
                            client.sendall(b"0")
                            continue
                        client.sendall(b"1")
                        # Pin this authorization against controller config changes while
                        # the worker submits its single bounded PVE POST.
                        client.settimeout(8)
                        client.recv(1)
                except Exception:
                    # Unreadable state, changing configuration and lost peers all deny.
                    # Never send diagnostics or private container metadata to the caller.
                    pass

    def __exit__(self, *_):
        self.stopping.set()
        self.listener.close()
        self.thread.join(timeout=15)
        self.path.unlink(missing_ok=True)


@contextmanager
def configuration_read_lock():
    import fcntl
    from runtime_release.locks import DEFAULT_HIGH_LOCK_PATH

    fd = os.open(DEFAULT_HIGH_LOCK_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600, "WORKER_LOCK_INVALID")
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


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
    sys.path.insert(0, str(root / "scripts"))

    def admission(digest):
        from runtime_release.config import parse_env

        # Check the selected immutable revision, the files already published for
        # compose, and the API actually running. Config prepare can precede CAS.
        if (read_private(active_path) != active or read_private(current_path) != current
                or read_private(target_path) != targets):
            return False
        published = parse_env((root / ".env").read_text())
        keys = ("APP_REGISTRATION_ENABLED", "APP_REGISTRATION_SOURCE_JSON")
        if any(published.get(k) != env.get(k) for k in keys):
            return False
        actual = service(project, "api", root, timeout=2)
        return (
            actual["Image"] == api["Image"] and actual["State"]["Running"]
            and actual["State"].get("Health", {}).get("Status") == "healthy"
            and digest in registered_snapshot_targets(env, actual, targets)
        )

    # A new private directory per process prevents a replacement runner or a
    # stale worker container from inheriting an earlier socket connection.
    with tempfile.TemporaryDirectory(prefix=".snap-", dir=target_path.parent) as socket_dir:
        admission_socket = Path(socket_dir) / "admit.sock"
        from runtime_release.c2_producer import DockerSourceReader

        reader = DockerSourceReader(root, project, docker="/usr/bin/docker")
        from runtime_release.asset_store import AssetStore

        store = AssetStore(project)
        store.index()
        def resolve_endpoint(digest):
            from runtime_release.config import parse_env

            if read_private(active_path) != active or read_private(current_path) != current:
                return None
            if read_private(target_path) != targets:
                return None
            published = parse_env((root / ".env").read_text())
            if any(published.get(k) != env.get(k) for k in (
                "APP_REGISTRATION_ENABLED", "APP_REGISTRATION_SOURCE_JSON",
                "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH",
            )):
                return None
            actual = service(project, "api", root, timeout=2)
            if (actual["Id"] != api["Id"] or actual["Image"] != api["Image"]
                    or not actual["State"]["Running"]
                    or actual["State"].get("Health", {}).get("Status") != "healthy"):
                return None
            target = (registered_targets(env, actual, targets).get(digest)
                      or supplemental_declarations(env, actual, targets).get(digest))
            if not target:
                return None
            endpoints = current_rdp_endpoints(env, {"targets": [target]}, root, reader, store=store)
            key = str(UUID(target["instance_id"])) if "instance_id" in target else target["connection_id"]
            return endpoints.get(key)
        require(read_private(current_path) == current and read_private(target_path) == targets,
                "WORKER_CONFIG_CHANGED")
        worker_config = Path(socket_dir) / "power.json"
        with worker_config.open("x", encoding="utf-8") as output:
            os.fchmod(output.fileno(), 0o600)
            extra = sorted(supplemental_declarations(env, api, targets))
            json.dump({**targets, "dynamic_rdp": True, "rdp_endpoints": {},
                       "registration_digests": extra}, output)
        with SnapshotAdmissionServer(admission_socket, admission, lock=configuration_read_lock,
                                     endpoint=resolve_endpoint):
            return supervise(root, project, api, refresh, env, url, address, worker_config, token,
                             template, pointers, initial, admission_socket)


def supervise(root, project, api, refresh, env, url, address, target_path, token,
              template, pointers, initial, admission_socket):
    data = {
        "API_IMAGE": api["Image"], "DB_HOST": "app-mysql", "DB_NAME": env["APP_MYSQL_DATABASE"],
        "DB_USER": env["APP_MYSQL_USER"], "DB_PASSWORD_FILE": env["APP_DB_PASSWORD_FILE"],
        "DB_NETWORK": network(project, refresh, "app-db"), "EGRESS_NETWORK": network(project, refresh, "proxmox-egress"),
        "PVE_HOST": url.hostname if url.hostname != address else "pve-power-target", "PVE_ADDRESS": address,
        "PRIVATE_CONFIG": str(target_path), "TOKEN_FILE": str(token), "CA_FILE": env["PROXMOX_CA_CERT_HOST_PATH"],
        "ADMISSION_SOCKET": str(admission_socket),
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
