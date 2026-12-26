"""One host, one durable HTTPS pointer. No client-supplied path or command."""

import json
import os
import re
import socket
import stat
import threading
import uuid
from pathlib import Path

from .config import parse_env
from .core import ReleaseError, canonical_bytes, read_ordinary, read_private_json, sha256
from .https_ingress import (
    DomainTransition, Nginx, address_from_config, directives, lookup, publish, render, require,
)
from .https_store import HttpsStore, _directory, _host, _utc

ROOT = Path("/var/lib/remote-ops-pki/browser-ingress/managed")
CONF = Path("/etc/nginx/conf.d/remote-ops-p2-003.conf")
PROFILE = Path("/etc/remote-ops/resource-onboarding/profile.json")
SOCKET = Path("/run/remote-ops-onboarding/https.sock")
POLICY = Path("/etc/remote-ops/https-publication.json")
LIMIT = 256 * 1024
INVALID = "HTTPS_INVALID_INPUT"
CONFLICT = "HTTPS_CONFLICT"
BLOCKED = "HTTPS_APPLY_BLOCKED"
FIELDS = {
    "get": set(), "windows-package": set(), "discard": set(), "check": set(), "apply": {"confirm_host"},
    "restore": {"version"},
    "draft": {"host", "key_mode", "private_key_pem", "preset", "certificate_pem"},
}


def checked(request):
    require(type(request) is dict and set(request) == {"action", "actor_id", "payload"}, INVALID)
    action, actor, data = (request[k] for k in ("action", "actor_id", "payload"))
    require(type(action) is str and action in FIELDS and type(actor) is str
            and re.fullmatch("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", actor), INVALID)
    require(type(data) is dict and all(type(v) is str for v in data.values()), INVALID)
    keys = set(data)
    if action not in ("get", "windows-package"):
        require(re.fullmatch("[a-f0-9]{64}", data.get("revision", "")), INVALID)
        keys.remove("revision")
    if action == "draft":
        require({"host", "key_mode"} <= keys <= FIELDS[action], INVALID)
        _host(data["host"])
    else:
        require(keys == FIELDS[action], INVALID)
    return action, actor, data


def enrich(entry, address):
    entry["dns"] = lookup(entry["host"], address)
    if entry["dns"] in ("UNKNOWN", "MISMATCH"):
        entry["checks"].append("DNS_PENDING" if entry["dns"] == "UNKNOWN" else "DNS_MISMATCH")
    return entry


class Controller:
    def __init__(self, store, nginx, address, binding, permitted, transition=None):
        self.store, self.nginx, self.address = store, nginx, address
        self.binding, self.permitted, self.transition = binding, permitted, transition
        self.pointer = store.root / "state.json"
        self.worker = None

    def state(self):
        if not self.pointer.exists():
            return dict(draft=None, history=[], active=None, pending=None, base=None), None
        raw = read_ordinary(self.pointer, private=True)
        return json.loads(raw), raw

    def commit(self, state, previous):
        publish(self.pointer, canonical_bytes(state), expected=previous)

    def observe(self, state):
        raw = read_ordinary(self.nginx.config)
        host, cert, key = directives(raw)
        current = self.store.inspect(host, cert, key)
        if state["active"]:
            active = self.store.entry(state["active"])
            require(self.store.paths(state["active"]) == (cert, key) and active["host"] == host)
            current = active
        anchor = self.binding(host)
        base = sha256(canonical_bytes([anchor, sha256(raw), current["fingerprint"]]))
        try:
            if self.nginx.probe(host) != current["fingerprint"]:
                current["checks"].append("DRIFT")
        except (OSError, ReleaseError):
            current["checks"].append("UNAVAILABLE")
        return enrich(current, self.address), base, raw, cert, key

    def view(self, state, observation):
        current, base = observation[:2]
        draft = enrich(self.store.entry(state["draft"]), self.address) if state["draft"] else None
        revision = sha256(canonical_bytes([base, state]))
        reason = None
        if state["pending"]:
            reason = "BUSY" if self.worker and self.worker.is_alive() else "RECOVERY_REQUIRED"
        elif not draft:
            reason = "NO_DRAFT"
        elif state["base"] != base or current["checks"]:
            reason = "CHECK_FAILED"
        elif draft["dns"] not in ("IP", "MATCH"):
            reason = "DOMAIN_PENDING"
        elif draft["checks"]:
            reason = "CHECK_FAILED"
        elif not self.permitted(revision, draft["host"] != current["host"]):
            reason = "VALIDATION_REQUIRED"
        return dict(revision=revision, current=current, draft=draft,
                    history=[self.store.entry(v) for v in state["history"]],
                    presets=self.store.presets()[:256], operation=state["pending"],
                    authority=self.store.authority(),
                    can_apply=reason is None, block_reason=reason)

    def dispatch(self, request):
        action, actor, data = checked(request)
        state, previous = self.state()
        observation = self.observe(state)
        view = self.view(state, observation)
        if action == "get":
            return view
        if action == "windows-package":
            current, authority = view["current"], view["authority"]
            require(not state["pending"] and current["dns"] == "IP"
                    and current["host"] == self.address and not current["checks"]
                    and not authority["checks"] and authority["certificate_pem"])
            require(self.nginx.probe(current["host"], trusted_pem=authority["certificate_pem"])
                    == current["fingerprint"])
            return view
        require(view["revision"] == data["revision"], CONFLICT)
        require(not state["pending"], BLOCKED)
        if action == "check":
            return view
        current, base, raw, cert, key = observation
        if action == "apply":
            require(view["can_apply"] and data["confirm_host"] == view["draft"]["host"], BLOCKED)
            directory = self.store.root / uuid.uuid4().hex
            directory.mkdir(mode=0o700)
            original = state["active"] or self.store.save(
                dict(host=current["host"], key_mode="CURRENT"), cert, key)["version"]
            require(self.store.entry(original)["fingerprint"] == current["fingerprint"], CONFLICT)
            replacement = render(raw, view["draft"]["host"], self.store.paths(state["draft"]))
            publish(directory / "original.conf", raw)
            publish(directory / "target.conf", replacement)
            publish(directory / "intent.json", canonical_bytes(dict(
                revision=view["revision"], actor=actor, original=original, target=state["draft"],
                before=sha256(raw), after=sha256(replacement), created=_utc())))
            state["pending"] = directory.name
            self.commit(state, previous)
            self.worker = threading.Thread(target=self.apply, args=(directory,), daemon=False)
            self.worker.start()
            return dict(view, operation=directory.name, can_apply=False, block_reason="BUSY",
                        revision=sha256(canonical_bytes([base, state])))
        old = state["draft"]
        if action == "draft":
            entry = self.store.save(data, cert, key)
        elif action == "restore":
            require(data["version"] in state["history"], INVALID)
            entry = self.store.restore(data["version"])
        else:
            require(old, CONFLICT)
            entry = None
        state.update(draft=entry["version"] if entry else None, base=base if entry else None,
                     change=uuid.uuid4().hex)
        result = self.view(state, observation)
        require(len(canonical_bytes(dict(ok=True, view=result))) <= LIMIT, INVALID)
        self.commit(state, previous)
        if old:
            self.store.discard(old)
        return result

    def operation(self, directory):
        state, previous = self.state()
        require(state["pending"] == directory.name, CONFLICT)
        intent = read_private_json(directory / "intent.json")
        old, new = [read_ordinary(directory / name, private=True)
                    for name in ("original.conf", "target.conf")]
        require(sha256(old) == intent["before"] and sha256(new) == intent["after"]
                and intent["target"] == state["draft"], CONFLICT)
        return state, previous, intent, old, new

    def reconcile(self, directory):
        """Only settle an evidenced outcome. Never re-submit an operation."""
        state, previous, intent, old, new = self.operation(directory)
        actual = read_ordinary(self.nginx.config)
        require(actual in (old, new), CONFLICT)
        applied = actual == new
        live = self.store.entry(intent["target" if applied else "original"])
        host, cert, key = directives(actual)
        inspected = self.store.inspect(host, cert, key)
        require(host == live["host"] and not live["checks"] and not inspected["checks"]
                and inspected["fingerprint"] == live["fingerprint"])
        self.binding(host)
        self.nginx.verify(host, live["fingerprint"])
        if applied:
            state.update(history=[intent["original"], *state["history"]][:12],
                         active=state["draft"], draft=None, base=None)
        receipt = directory / "receipt.json"
        if receipt.exists():
            require(read_private_json(receipt)["applied"] is applied)
        else:
            publish(receipt, canonical_bytes(dict(applied=applied, recorded=_utc())))
        state.update(pending=None, change=uuid.uuid4().hex)
        self.commit(state, previous)
        return applied

    def apply(self, directory):
        from .locks import DEFAULT_HIGH_LOCK_PATH, HighMutex

        def checkpoint(name, op):
            publish(directory / name, canonical_bytes({"id": op["operation_id"], "at": _utc()}))

        try:
            state, _, intent, old, new = self.operation(directory)
            domain = directives(old)[0] != directives(new)[0]
            from contextlib import nullcontext
            with nullcontext() if domain else HighMutex(DEFAULT_HIGH_LOCK_PATH):
                current, base, raw, *_ = self.observe(state)
                target = enrich(self.store.entry(state["draft"]), self.address)
                require(raw == old and state["base"] == base and not current["checks"]
                        and not target["checks"] and self.permitted(intent["revision"], domain))
                try:
                    if domain:
                        self.transition.switch(old, new, current, target, checkpoint)
                    else:
                        self.nginx.rotate(old, new, current["host"], target["fingerprint"],
                                          current["fingerprint"])
                except ReleaseError as exc:
                    if exc.code != "HTTPS_APPLY_FAILED":
                        raise
                    require(read_ordinary(self.nginx.config) == old)
                self.reconcile(directory)
        except Exception:
            # Pending survives the process. Only the CLI may settle an unknown result.
            print("HTTPS_RECOVERY_REQUIRED", flush=True)


def connect_runtime(root, *, initialize=False):
    from .application import RuntimeApplication
    from .onboarding import DockerApiIdentityProvider, ProcPeerIdentityVerifier
    from .onboarding_service import _private_profile

    profile = _private_profile(PROFILE)
    source = json.loads(read_ordinary(root / "VERSION.json"))["source_commit"]
    require(str(root) == profile["runtime_root"] == profile["api_working_dir"]
            and profile["source_commit"] == source
            and profile["socket_path"] == str(SOCKET.with_name("control.sock")))
    identity = DockerApiIdentityProvider(
        project=profile["api_project"], working_dir=root, expected_uid=profile["api_uid"],
        expected_gid=profile["api_gid"], expected_source_commit=source, docker=profile["docker"])
    identity()
    app = RuntimeApplication(Path(profile["registry_root"]), profile["environment"], root)

    def binding(host):
        active = app.store.read_active_selection()
        current = app.store.current()
        revision = app.store.read_revision(current.revision)
        values = parse_env(read_ordinary(root / ".env", private=True).decode())
        require(active["version_root"] == revision.source.version_root == str(root)
                and active["source_commit"] == revision.source.source_commit == source
                and current.config_digest == revision.config_digest
                and address_from_config(values) == address_from_config(revision.values) == host)
        return [source, active["operation_id"], current.pointer_digest]

    def permitted(revision, domain):
        # A publication requires a separate, root-installed systemd override AND
        # an approval for precisely this source, draft and kind of transition.
        if os.environ.get("REMOTEOPS_HTTPS_PUBLICATION") != "approved" or not POLICY.exists():
            return False
        return read_private_json(POLICY) == dict(source=source, revision=revision, domain=domain)

    _directory(ROOT, create=initialize)
    baseline = ROOT / "origin.json"
    if initialize and not baseline.exists():
        host, cert, _ = directives(read_ordinary(CONF))
        require(_host(host)[1])
        binding(host)
        ca = cert.parent / "ca.crt"
        publish(baseline, canonical_bytes(dict(address=host, anchor=str(ca),
                                               digest=sha256(read_ordinary(ca)))))
    data = read_private_json(baseline)
    ca = Path(data["anchor"])
    require(sha256(read_ordinary(ca)) == data["digest"] and _host(data["address"])[1])
    nginx = Nginx(CONF, ca)
    ctrl = Controller(HttpsStore(ROOT, ca, ca_digest=data["digest"]), nginx, data["address"], binding, permitted,
                      DomainTransition(app, ROOT, nginx))
    return ctrl, ProcPeerIdentityVerifier(identity), profile["socket_gid"]


def exact(conn, count):
    require(0 < count <= LIMIT, INVALID)
    data = bytearray()
    while len(data) < count:
        part = conn.recv(count - len(data))
        require(part, INVALID)
        data.extend(part)
    return data


def handle(conn, verifier, ctrl):
    from .onboarding import read_socket_peer
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), INVALID)
        return result

    conn.settimeout(6)
    try:
        peer = read_socket_peer(conn)
        verifier.verify(peer)
        data = exact(conn, int.from_bytes(exact(conn, 4), "big"))
        request = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        verifier.verify(peer)
        response = canonical_bytes({"ok": True, "view": ctrl.dispatch(request)})
        require(len(response) <= LIMIT)
    except Exception as exc:
        code = getattr(exc, "code", "")
        if code not in (INVALID, CONFLICT, BLOCKED, "HTTPS_APPLY_FAILED"):
            code = "HTTPS_UNAVAILABLE"
        response = canonical_bytes({"ok": False, "code": code})
    conn.sendall(len(response).to_bytes(4, "big") + response)


def serve(ctrl, verifier, gid):
    _directory(SOCKET.parent, private=False)
    require(SOCKET.parent.stat().st_gid == gid and gid > 0)
    if SOCKET.exists():
        info = SOCKET.lstat()
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid == 0)
        SOCKET.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(SOCKET))
        os.chown(SOCKET, 0, gid)
        SOCKET.chmod(0o660)
        server.listen(8)
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    handle(conn, verifier, ctrl)
                except OSError:
                    pass


def main(root, args):
    try:
        import fcntl
        require(os.geteuid() == 0 and args and args[0] in ("prepare", "serve", "verify", "recover"))
        ctrl, verifier, gid = connect_runtime(root, initialize=args == ["prepare"])
        if args in (["prepare"], ["verify"]):
            view = ctrl.dispatch(dict(action="get", actor_id=str(uuid.UUID(int=0)), payload={}))
            require(not view["current"]["checks"] and not view["operation"])
            print(json.dumps(dict(status="VERIFIED", fingerprint=view["current"]["fingerprint"],
                                  dns=view["current"]["dns"], can_apply=view["can_apply"])))
            return 0
        with os.fdopen(os.open(ROOT / "host.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW,
                                0o600), "wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args == ["serve"]:
                serve(ctrl, verifier, gid)
            require(len(args) == 2 and args[0] == "recover" and re.fullmatch("[a-f0-9]{32}", args[1]))
            applied = ctrl.reconcile(ROOT / args[1])
            print(json.dumps(dict(status="RECONCILED", applied=applied)))
            return 0
    except Exception:
        print('{"status":"FAIL","code":"HTTPS_UNAVAILABLE"}')
        return 1
