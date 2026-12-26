"""Fixed browser ingress. Never derive a command or an outbound URL from a draft."""

import http.client
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from .config import CONTROLLED_CAPABILITY_KEY, parse_env, validate_browser_target
from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, read_private_json, sha256
from .https_store import _host

FIELDS = ("APP_CORS_ORIGINS", "GATEWAY_BROWSER_ALLOWED_ORIGINS", "GATEWAY_GUACAMOLE_BROWSER_ORIGIN")


def require(ok, code="HTTPS_UNAVAILABLE"):
    if not ok:
        raise ReleaseError(code)


def publish(path, data, *, expected=None, mode=0o600):
    if os.name == "posix":
        atomic_write(path, data, mode=mode, expected=expected, replace=expected is not None)
        return
    # Local Windows acceptance only. Host publications use the durable POSIX primitive.
    require((not path.exists()) if expected is None else path.read_bytes() == expected,
            "HTTPS_CONFLICT")
    tmp = path.with_name(uuid.uuid4().hex)
    with tmp.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def lookup(host, address):
    name, numeric = _host(host)
    if numeric:
        return "IP" if name == address else "MISMATCH"
    try:
        values = {row[4][0] for row in socket.getaddrinfo(name + ".", 443, type=socket.SOCK_STREAM)}
    except OSError:
        return "UNKNOWN"
    return "MATCH" if values == {address} else "MISMATCH" if values else "UNKNOWN"


def directives(raw):
    text = raw.decode("utf-8")
    result = {}
    for key in ("server_name", "ssl_certificate", "ssl_certificate_key"):
        matches = re.findall(r"(?m)^[ \t]*" + key + r"[ \t]+([^;\s]+);[ \t]*$", text)
        require(len(matches) == (2 if key == "server_name" else 1) and len(set(matches)) == 1)
        result[key] = matches[0]
    host = result["server_name"]
    require(_host(host)[0] == host and text.count("return 308 https://" + host + "$request_uri;") == 1)
    return host, Path(result["ssl_certificate"]), Path(result["ssl_certificate_key"])


def render(raw, host, paths):
    old, _, _ = directives(raw)
    require(_host(host)[0] == host, "HTTPS_INVALID_INPUT")
    text = raw.decode("utf-8")
    for key, value in zip(("server_name", "ssl_certificate", "ssl_certificate_key"),
                          (host, *paths)):
        if isinstance(value, Path):
            require(value.is_absolute() and ".." not in value.parts)
            value = value.as_posix()
        require(re.fullmatch(r"(?:[A-Za-z]:/)?[a-zA-Z0-9./_-]+", value) is not None)
        text = re.sub(r"(?m)^([ \t]*" + key + r"[ \t]+)[^;\s]+;",
                      lambda m: m[1] + str(value) + ";", text)
    text = text.replace("return 308 https://" + old + "$request_uri;",
                        "return 308 https://" + host + "$request_uri;")
    result = text.encode()
    require(directives(result) == (host, *paths))
    return result


def nginx_command(action):
    command = {"test": ["/usr/sbin/nginx", "-t"],
               "reload": ["/usr/bin/systemctl", "reload", "nginx"]}[action]
    subprocess.run(command, timeout=25, check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Nginx:
    def __init__(self, config, ca_file, *, port=443, runner=None):
        self.config, self.ca_file = Path(config), ca_file
        self.port, self.run = port, runner or nginx_command

    def probe(self, host, *, health=False, expected_status=200, trusted_pem=None):
        if trusted_pem is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cadata=trusted_pem)
        else:
            context = ssl.create_default_context()
            if self.ca_file:
                context.load_verify_locations(cafile=str(self.ca_file))
        context.hostname_checks_common_name = False
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as conn:
            with context.wrap_socket(conn, server_hostname=host) as tls:
                fingerprint = sha256(tls.getpeercert(binary_form=True))
                if health:
                    tls.sendall(b"GET /api/health HTTP/1.1\r\nHost: " + host.encode("ascii")
                                + b"\r\nConnection: close\r\n\r\n")
                    response = http.client.HTTPResponse(tls)
                    response.begin()
                    require(response.status == expected_status, "HTTPS_APPLY_FAILED")
                    response.close()
                return fingerprint

    def replace(self, old, new):
        require(read_ordinary(self.config) == old, "HTTPS_CONFLICT")
        publish(self.config, new, expected=old, mode=stat.S_IMODE(self.config.stat().st_mode))
        self.run("test")
        self.run("reload")

    def verify(self, host, fingerprint):
        for _ in range(12):
            try:
                if self.probe(host, health=True) == fingerprint:
                    return
            except (OSError, ReleaseError, http.client.HTTPException):
                pass
            time.sleep(0.25)
        raise ReleaseError("HTTPS_APPLY_FAILED")

    def verify_gate(self, host, fingerprint):
        # A successful reload signal alone does not prove a new worker serves the gate.
        for _ in range(16):
            try:
                if self.probe(host, health=True, expected_status=503) == fingerprint:
                    return
            except (OSError, ReleaseError, http.client.HTTPException):
                pass
            time.sleep(0.25)
        raise ReleaseError("HTTPS_APPLY_BLOCKED")

    def rotate(self, expected, replacement, host, fingerprint, previous_fingerprint):
        require(expected != replacement and read_ordinary(self.config) == expected, "HTTPS_CONFLICT")
        try:
            self.replace(expected, replacement)
            self.verify(host, fingerprint)
        except Exception:
            if read_ordinary(self.config) == replacement:
                self.replace(replacement, expected)
            self.verify(host, previous_fingerprint)
            raise ReleaseError("HTTPS_APPLY_FAILED") from None


def origins(host):
    address = "https://" + _host(host)[0]
    return {k: json.dumps([address]) if k != FIELDS[-1] else address for k in FIELDS}


def address_from_config(values):
    validate_browser_target(values)
    require(values["BROWSER_TRANSPORT_MODE"] == "https")
    host = values[FIELDS[-1]].removeprefix("https://")
    return _host(host)[0]


class DomainTransition:
    """A separate, explicitly armed maintenance path for a changed origin."""

    def __init__(self, app, directory, nginx):
        self.app, self.directory, self.nginx = app, directory, nginx
        self.units = ("remote-ops-resource-onboarding.service",
                      "remote-ops-vm-power@" + self.app.environment + ".service")
        self.original_units = None

    def idle(self, *, drained):
        from .schema_native import NativeSchemaTransition

        app = self.app
        base = app.store.read_revision(app.store.current().revision)
        head = "20261224_0040"
        gateway = {"head": "0004_fe010_collaboration"}
        spec = dict(version=2, mode="retained_rollback",
                    source=dict(root=str(app.version_root), head=head), target=dict(head=head),
                    gateway=dict(source=gateway, target=gateway))
        engine = NativeSchemaTransition(
            SimpleNamespace(project=base.values["COMPOSE_PROJECT_NAME"],
                            metadata={"schema_transition": spec}), self.directory / "inspection")
        for section, role in [(spec, "app-mysql"), (spec["gateway"], "gateway-db")]:
            section["database"] = engine.identity(engine.service(role))
        daemon = engine.service("guacd")
        spec["guacd_replacement"] = {
            "source": {"object": engine.identity(daemon), "tag": daemon["Config"]["Image"]},
            "guac_db": engine.identity(engine.service("guac-db"))}
        require(engine.schema()["head"] == head)
        engine.gateway().assert_no_activity()
        require(engine.sql(
            "SELECT COUNT(*) FROM workspace_lease_slots;"
            "SELECT COUNT(*) FROM workspace_leases WHERE status NOT IN ('EXPIRED','RELEASED','FORCE_RELEASED');"
            "SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL;"
            "SELECT COUNT(*) FROM file_transfer_records WHERE status NOT IN ('COMPLETED','FAILED','CANCELLED');"
            "SELECT COUNT(*) FROM workspace_collaborations WHERE state<>'closed' OR active_parent_id IS NOT NULL OR release_after_close<>0 "
            "OR (activated_at IS NOT NULL AND (stop_generation IS NULL OR stop_operation_id IS NULL "
            "OR close_witness_id IS NULL OR close_runtime_generation IS NULL));"
            "SELECT COUNT(*) FROM resource_onboarding_operations WHERE active_reservation=1;"
            "SELECT COUNT(*) FROM workspace_lease_acquisitions WHERE lease_id IS NULL AND result_error_code='WORKSPACE_STARTING';"
            "SELECT COUNT(*) FROM vm_power_operations WHERE state NOT IN ('SUCCEEDED','FAILED');"
            "SELECT COUNT(*) FROM vm_snapshot_operations WHERE active_instance_id IS NOT NULL OR state NOT IN ('SUCCEEDED','FAILED');"
            "SELECT COUNT(*) FROM sync_runs WHERE status NOT IN ('SUCCEEDED','PARTIAL','SOURCE_UNAVAILABLE','FAILED');"
            "SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE phase<>'IDLE' OR holder_operation_id IS NOT NULL;"
        ).splitlines() == [b"0"] * 11, "HTTPS_APPLY_BLOCKED")
        if drained:
            self._wait_heartbeat(engine)
            engine.assert_no_activity()

    def _wait_heartbeat(self, engine):
        # The existing schema gate deliberately rejects enabled workers with a
        # heartbeat in the last 90 seconds. Never forge dates or disable an asset.
        deadline = time.monotonic() + 100
        while True:
            result = engine.sql(
                "SELECT COUNT(*) FROM vm_power_controls WHERE enabled=1 "
                "AND capability_observed_at>=UTC_TIMESTAMP(6)-INTERVAL 90 SECOND;"
            ).splitlines()
            if result == [b"0"]:
                return
            require(len(result) == 1 and result[0].isdigit() and time.monotonic() < deadline
                    and self.unit_state(self.units[1]) == "inactive", "HTTPS_APPLY_BLOCKED")
            time.sleep(2)

    def _baseline(self, name):
        current = self.app.store.current()
        require(current and current.revision == name, "HTTPS_CONFLICT")
        revision = self.app.store.read_revision(name)
        active = self.app.store.read_active_selection()
        require(active and active["version_root"] == revision.source.version_root
                == str(self.app.version_root)
                and active["source_commit"] == revision.source.source_commit
                and active["project"] == revision.values["COMPOSE_PROJECT_NAME"]
                and current.config_digest == revision.config_digest, "HTTPS_CONFLICT")
        values = parse_env(read_ordinary(self.app.version_root / ".env", private=True).decode())
        require(values.get(CONTROLLED_CAPABILITY_KEY) in ("true", "false")
                and {k: v for k, v in values.items() if k != CONTROLLED_CAPABILITY_KEY}
                == dict(revision.values), "HTTPS_CONFLICT")
        return revision, values

    def plan(self, host):
        app = self.app
        base = app.store.current().revision
        revision, values = self._baseline(base)
        require(address_from_config(values) != host, "HTTPS_CONFLICT")
        values.update(origins(host))
        require(address_from_config(values) == host)
        name = "https-" + uuid.uuid4().hex
        file = self.directory / (name + ".json")
        snapshot = dict(environment=app.environment, source=revision.source.to_mapping(), values=values,
                        role_values={k: v.to_mapping() for k, v in revision.role_values.items()},
                        pve_host_mapping=revision.pve_host_mapping,
                        sampled_at=datetime.now(timezone.utc).isoformat())
        publish(file, canonical_bytes(snapshot))
        try:
            imported = app.config_import(snapshot=file, revision=name)
            require(imported["status"] == "IMPORTED" and imported["revision"] == name)
        finally:
            file.unlink(missing_ok=True)
        target = app.store.read_revision(name)
        require(target.source == revision.source
                and target.pve_host_mapping == revision.pve_host_mapping
                and dict(target.values) == {**revision.values, **origins(host)}
                and set(target.role_values) == set(revision.role_values)
                and all(role.volumes == target.role_values[key].volumes
                        for key, role in revision.role_values.items()), "HTTPS_CONFLICT")
        plan = app.configplan(base_revision=base, target_revision=name, allowed_fields=FIELDS)
        op = plan["operation_plan"]
        require(op["kind"] == "config" and op["version_root"] == str(app.version_root)
                and op["source_commit"] == revision.source.source_commit
                and op["project"] == revision.values["COMPOSE_PROJECT_NAME"]
                and op["environment"] == app.environment and op["target_revision"] == name
                and op["base_revision"] == base and not op["need_drain"]
                and not op["metadata"]["secret_recreate_services"]
                and set(plan["config_plan"]["allowed_fields"]) == set(FIELDS)
                and set(op["services"]) == {
                    "api", "gateway", "revoke-worker", "gateway-worker", "sync-worker"
                }, "HTTPS_APPLY_BLOCKED")
        publish(self.directory / (name + ".plan"), canonical_bytes(plan))
        return plan

    def unit_state(self, unit):
        require(unit in self.units)
        result = subprocess.run(
            ["/usr/bin/systemctl", "show", "--property=ActiveState", "--value", unit],
            check=True, timeout=10, capture_output=True, stdin=subprocess.DEVNULL,
        )
        state = result.stdout.decode("ascii").strip()
        require(state in {"active", "inactive"}, "HTTPS_APPLY_BLOCKED")
        return state

    def services(self, command):
        require(command in ("start", "stop") and self.original_units is not None)
        for unit in self.units:
            expected = self.original_units[unit] if command == "start" else "inactive"
            observed = self.unit_state(unit)
            if observed != expected:
                require(self.original_units[unit] == "active", "HTTPS_CONFLICT")
                subprocess.run(["/usr/bin/systemctl", command, unit], check=True, timeout=90,
                               capture_output=True, stdin=subprocess.DEVNULL)
                require(self.unit_state(unit) == expected)

    def _apply(self, plan, gate, current):
        op = plan["operation_plan"]

        def last_check(actual):
            # OperationEngine invokes this after acquiring its HIGH lock, before
            # claiming the operation. Use the original plan and re-read all facts.
            require(canonical_bytes(actual.as_dict()) == canonical_bytes(op), "HTTPS_CONFLICT")
            self._baseline(op["base_revision"])
            require(read_ordinary(self.nginx.config) == gate)
            self.nginx.verify_gate(current["host"], current["fingerprint"])
            require(all(self.unit_state(u) == "inactive" for u in self.units))
            self.idle(drained=True)

        try:
            self.app.apply(plan, before_effect=last_check)
        except Exception:
            # The caller can lose the return after the final COMMITTED write.
            # Confirm the same operation rather than issuing it a second time.
            if not self._committed(op):
                raise
        require(self._committed(op), "HTTPS_UNAVAILABLE")

    def _committed(self, op):
        journal = self.app.engine._journal_path(op["operation_id"])
        if not os.path.lexists(journal):
            return False
        record = read_private_json(journal)
        return (record.get("status") == record.get("phase") == "COMMITTED"
                and record.get("effect_completed") is True and record.get("current_published") is True
                and record.get("operation_id") == op["operation_id"]
                and canonical_bytes(record.get("plan")) == canonical_bytes(op)
                and self.app.store.current().revision == op["target_revision"])

    def _unchanged(self, op):
        """A rejected stage can be un-gated only with proof of no live writes."""
        meta = op["metadata"]
        root = self.app.version_root
        if (sha256(read_ordinary(root / ".env", private=True)) != meta["before_env_sha256"]
                or sha256(read_ordinary(root / "docker-compose.yml")) != meta["before_compose_sha256"]):
            return False
        journal = self.app.engine._journal_path(op["operation_id"])
        if not os.path.lexists(journal):
            return True
        record = read_private_json(journal)
        # With no control drain, the engine can have no service side effect
        # before publish. Keep the failed journal; never claim or replay it.
        return (record.get("status") == record.get("phase") == "FAILED"
                and record.get("operation_id") == op["operation_id"]
                and canonical_bytes(record.get("plan")) == canonical_bytes(op)
                and record.get("external_effects_confirmed") is False
                and record.get("effect_completed") is False
                and not record.get("current_published") and not record.get("service_action_intents")
                and not record.get("resume_action")
                and not os.path.lexists(journal.with_suffix("") / "service-calls"))

    def switch(self, old, new, current, target, checkpoint):
        old_host = current["host"]
        gate = old.replace(b"server {", b"server {\n    return 503; # RemoteOps HTTPS maintenance", 1)
        require(old.count(b"server {") == 2 and gate != old and old_host != target["host"]
                and directives(old)[0] == old_host and directives(new)[0] == target["host"]
                and read_ordinary(self.nginx.config) == old)
        base = self.app.store.current().revision
        require(address_from_config(self._baseline(base)[1]) == old_host)
        op = None
        issued = False
        stopping = False
        try:
            self.idle(drained=False)
            forward = self.plan(target["host"])
            op = forward["operation_plan"]
            require(op["base_revision"] == base, "HTTPS_CONFLICT")
            self._baseline(base)
            self.idle(drained=False)
            self.original_units = {unit: self.unit_state(unit) for unit in self.units}
            publish(self.directory / (op["target_revision"] + ".services.json"),
                    canonical_bytes(self.original_units))
            checkpoint("GATING", op)
            self.nginx.replace(old, gate)
            self.nginx.verify_gate(old_host, current["fingerprint"])
            self.idle(drained=False)
            stopping = True
            self.services("stop")
            self.idle(drained=True)
            checkpoint("APPLYING", op)
            issued = True
            self._apply(forward, gate, current)
            self._baseline(op["target_revision"])
            checkpoint("COMMITTED", op)
            self.nginx.verify_gate(old_host, current["fingerprint"])
            self.services("start")
            self.nginx.replace(gate, new)
            self.nginx.verify(target["host"], target["fingerprint"])
        except Exception:
            # If a config intent was issued, a changed pointer alone is not
            # proof of completion. Leave the original receipt and gate intact.
            live = read_ordinary(self.nginx.config)
            if live == new:
                self.nginx.replace(new, gate)
                self.nginx.verify_gate(old_host, current["fingerprint"])
            require(read_ordinary(self.nginx.config) in (gate, old))
            if issued and self._committed(op):
                self._baseline(op["target_revision"])
                self.services("stop")
                self.idle(drained=True)
                reverse = self.plan(old_host)
                require(reverse["operation_plan"]["base_revision"] == op["target_revision"])
                checkpoint("RESTORING", reverse["operation_plan"])
                self._apply(reverse, gate, current)
                self._baseline(reverse["operation_plan"]["target_revision"])
            else:
                if issued:
                    require(self._unchanged(op))
                self._baseline(base)
            if stopping:
                self.services("start")
            if read_ordinary(self.nginx.config) == gate:
                self.nginx.replace(gate, old)
            self.nginx.verify(old_host, current["fingerprint"])
            raise ReleaseError("HTTPS_APPLY_FAILED") from None
