"""Real loopback LDAP plus safe worker/failure boundaries; never a directory target."""

import shutil
import socket
import ssl
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.auth.directory import (
    Directory,
    DirectoryConfig,
    LdapTransport,
    Outcome,
    _Stop,
    configuration,
)
from app.auth.directory_check import check_config
from app.core.config import Settings


def openssl_binary():
    found = shutil.which("openssl")
    if found:
        return found
    git = shutil.which("git")
    if git:
        found = Path(git).resolve().parents[1] / "usr/bin/openssl.exe"
        if found.is_file():
            return str(found)
    pytest.skip("OpenSSL certificate fixture tool is unavailable on this interpreter host")


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    root = tmp_path_factory.mktemp("directory-tls")
    binary = openssl_binary()

    def run(*args):
        p = subprocess.run([binary, *args], cwd=root, capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, p.stderr

    run(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        "ca.key",
        "-out",
        "ca.pem",
        "-days",
        "2",
        "-subj",
        "/CN=Directory Synthetic Test CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
    )
    run(
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        "server.key",
        "-out",
        "server.csr",
        "-subj",
        "/CN=localhost",
    )
    (root / "extensions").write_text(
        "subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n",
        encoding="ascii",
    )
    run(
        "x509",
        "-req",
        "-in",
        "server.csr",
        "-CA",
        "ca.pem",
        "-CAkey",
        "ca.key",
        "-CAcreateserial",
        "-out",
        "server.pem",
        "-days",
        "2",
        "-extfile",
        "extensions",
    )
    run(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        "other.key",
        "-out",
        "other.pem",
        "-days",
        "2",
        "-subj",
        "/CN=Unrelated Synthetic Test CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
    )
    for path in root.iterdir():
        path.chmod(0o600)
    return root


def ber(tag, body):
    size = len(body)
    length = (
        bytes([size])
        if size < 128
        else bytes([0x80 + (size.bit_length() + 7) // 8])
        + size.to_bytes((size.bit_length() + 7) // 8, "big")
    )
    return bytes([tag]) + length + body


def receive(stream):
    def exact(size):
        result = b""
        while len(result) < size:
            part = stream.recv(size - len(result))
            if not part:
                raise EOFError()
            result += part
        return result

    header = exact(2)
    size = header[1]
    if size & 0x80:
        length = exact(size & 0x7F)
        size = int.from_bytes(length, "big")
        header += length
    assert size < 65536
    body = exact(size)
    assert body[0] == 2
    id_end = 2 + body[1]
    return body[:id_end], body[id_end], header + body


@contextmanager
def directory_server(certificates=None, *, reject_tls=False, referral=None):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(5)
    events = []
    errors = []
    context = None
    if certificates is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(certificates / "server.pem"), str(certificates / "server.key"))

    def serve():
        stream = None
        try:
            stream, _ = listener.accept()
            stream.settimeout(5)
            if context is not None:
                msg_id, tag, packet = receive(stream)
                events.append(("plaintext", tag, packet))
                assert tag == 0x77  # StartTLS ExtendedRequest, with no credentials.
                result = (
                    ber(0x0A, bytes([53 if reject_tls else 0])) + ber(0x04, b"") + ber(0x04, b"")
                )
                stream.sendall(ber(0x30, msg_id + ber(0x78, result)))
                if reject_tls:
                    try:
                        _, tag, packet = receive(stream)
                        events.append(("plaintext", tag, packet))
                    except (OSError, EOFError):
                        pass
                    return
                stream = context.wrap_socket(stream, server_side=True)
            while True:
                msg_id, tag, packet = receive(stream)
                events.append(("tls" if context is not None else "plaintext", tag, packet))
                if tag == 0x42:
                    break
                if tag == 0x63 and referral is not None:
                    result = (
                        ber(0x0A, b"\x0a")
                        + ber(0x04, b"")
                        + ber(0x04, b"")
                        + ber(0xA3, ber(0x04, referral.encode()))
                    )
                    stream.sendall(ber(0x30, msg_id + ber(0x65, result)))
                    continue
                assert tag == 0x60
                stream.sendall(
                    ber(
                        0x30,
                        msg_id + ber(0x61, ber(0x0A, b"\x00") + ber(0x04, b"") + ber(0x04, b"")),
                    )
                )
        except (ssl.SSLError, EOFError, ConnectionError, OSError):
            pass  # Expected peer closure for wrong CA/hostname/StartTLS refusal.
        except BaseException as exc:
            errors.append(type(exc).__name__)
        finally:
            if stream is not None:
                stream.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], events
    finally:
        listener.close()
        thread.join(7)
        assert not thread.is_alive() and errors == []


def config(certificates, port, *, host="localhost", ca="ca.pem"):
    return DirectoryConfig(
        host,
        port,
        "synthetic.invalid",
        "OU=synthetic,DC=synthetic,DC=invalid",
        "00000000-0000-0000-0000-000000000001",
        "synthetic-query",
        "unused",
        str(certificates / ca),
        3,
        3,
        20,
    )


def test_real_starttls_is_verified_before_any_password_and_connection_closes(certificates):
    with directory_server(certificates) as (port, events):
        transport = LdapTransport(config(certificates, port), time.monotonic() + 10)
        connection = transport.connect("synthetic-user")
        assert connection.tls_started and not connection.bound
        connection.password = "TLS-only synthetic sentinel"
        assert connection.bind() and connection.bound
        transport.close(connection)
        assert connection.closed and connection.password is None
    assert events[0][0] == "plaintext" and events[0][1] == 0x77
    assert all(b"TLS-only synthetic sentinel" not in x[2] for x in events if x[0] == "plaintext")
    assert len([e for e in events if e[0] == "tls" and e[1] == 0x60]) == 1


def test_explicit_plain_mode_preflights_without_ca_and_sends_one_bind(tmp_path):
    password = tmp_path / "query-password"
    password.write_text("synthetic directory query credential", encoding="utf-8")
    password.chmod(0o600)
    with directory_server() as (port, events):
        settings = Settings(
            database_url="sqlite://",
            ldap_enabled=True,
            ldap_transport="plain",
            ldap_host="127.0.0.1",
            ldap_port=port,
            ldap_upn_suffix="synthetic.invalid",
            ldap_base_dn="DC=synthetic,DC=invalid",
            ldap_directory_id="00000000-0000-0000-0000-000000000001",
            ldap_query_username="synthetic-query",
            ldap_query_password_file=str(password),
        )
        assert check_config(settings)
        assert events == []
        assert not check_config(settings.model_copy(update={"ldap_transport": "starttls"}))
        assert not check_config(settings.model_copy(update={"ldap_transport": "Plain"}))
        assert not check_config(settings.model_copy(update={"ldap_ca_file": str(password)}))

        configured = configuration(settings)
        assert configured is not None
        transport = LdapTransport(configured, time.monotonic() + 10)
        connection = transport.connect("synthetic-user")
        try:
            assert not connection.tls_started and not connection.bound
            connection.password = "synthetic plain mode sentinel"
            assert connection.bind()
        finally:
            transport.close(connection)
    assert [(channel, tag) for channel, tag, _ in events] == [
        ("plaintext", 0x60),
        ("plaintext", 0x42),
    ]
    assert b"synthetic plain mode sentinel" in events[0][2]
    assert connection.closed and connection.password is None


def test_real_directory_referral_is_not_followed_or_rebound(certificates):
    trap = socket.socket()
    trap.bind(("127.0.0.1", 0))
    trap.listen(1)
    trap.settimeout(0.15)
    try:
        url = f"ldap://127.0.0.1:{trap.getsockname()[1]}/DC=synthetic"
        with directory_server(certificates, referral=url) as (port, events):
            transport = LdapTransport(config(certificates, port), time.monotonic() + 10)
            connection = transport.connect("synthetic-query")
            try:
                connection.password = "synthetic TLS query password"
                assert connection.bind()
                assert connection.auto_referrals is False
                with pytest.raises(_Stop):
                    transport.search(connection, "DC=synthetic", "(objectClass=*)", ["objectGUID"])
                assert connection.result["result"] == 10
                with pytest.raises(socket.timeout):
                    trap.accept()
            finally:
                transport.close(connection)
        assert len([e for e in events if e[1] == 0x60]) == 1
    finally:
        trap.close()


@pytest.mark.parametrize(
    "host,ca,reject_tls",
    [
        ("localhost", "other.pem", False),
        ("127.0.0.1", "ca.pem", False),
        ("localhost", "ca.pem", True),
    ],
)
def test_wrong_ca_hostname_or_failed_upgrade_never_bind(certificates, host, ca, reject_tls):
    from ldap3.core.exceptions import LDAPException

    with directory_server(certificates, reject_tls=reject_tls) as (port, events):
        transport = LdapTransport(
            config(certificates, port, host=host, ca=ca), time.monotonic() + 10
        )
        with pytest.raises((_Stop, LDAPException, ssl.SSLError, OSError)):
            transport.connect("synthetic-user")
    assert not any(tag == 0x60 for _, tag, _ in events)
    assert events and events[0][1] == 0x77


def test_worker_outcome_contains_no_exception_graph_or_sentinel(tmp_path):
    secret = "SENTINEL-NEVER-RETURN-OR-LOG"

    def factory(_config, _deadline):
        class Failure:
            def execute(self, *args, **kwargs):
                try:
                    raise ValueError(secret)
                except ValueError as original:
                    raise RuntimeError(secret) from original

        return Failure()

    ca = tmp_path / "ca"
    ca.write_text("fixture")
    password = tmp_path / "password"
    password.write_text("fixture")
    settings = Settings(
        database_url="sqlite://",
        ldap_enabled=True,
        ldap_host="directory.synthetic.invalid",
        ldap_upn_suffix="synthetic.invalid",
        ldap_base_dn="DC=synthetic,DC=invalid",
        ldap_directory_id="00000000-0000-0000-0000-000000000001",
        ldap_query_username="synthetic-query",
        ldap_query_password_file=str(password),
        ldap_ca_file=str(ca),
    )
    directory = Directory(transport_factory=factory)
    try:
        value = directory.perform(settings, "login", "synthetic", secret)
        assert value == Outcome("UNAVAILABLE")

        def reachable(root):
            seen = set()
            pending = [root]
            text = []
            while pending:
                obj = pending.pop()
                if id(obj) in seen:
                    continue
                seen.add(id(obj))
                if isinstance(obj, (str, bytes)):
                    text.append(str(obj))
                elif isinstance(obj, dict):
                    pending.extend(obj.keys())
                    pending.extend(obj.values())
                elif isinstance(obj, (list, tuple)):
                    pending.extend(obj)
                elif isinstance(obj, BaseException):
                    pending.extend([obj.args, obj.__cause__, obj.__context__, obj.__traceback__])
                elif hasattr(obj, "tb_frame"):
                    pending.extend([obj.tb_frame.f_locals, obj.tb_next])
                elif hasattr(obj, "__dict__"):
                    pending.append(vars(obj))
            return "\n".join(text)

        assert secret not in reachable(value)
    finally:
        directory._pool.shutdown(wait=True)


def test_timed_out_workers_keep_capacity_until_real_finish(tmp_path, monkeypatch):
    import app.auth.directory as module

    started = threading.Event()
    release = threading.Event()
    counts = {"active": 0, "maximum": 0}
    lock = threading.Lock()
    config_value = DirectoryConfig(
        "directory.synthetic.invalid",
        389,
        "synthetic.invalid",
        "synthetic",
        "id",
        "query",
        "unused",
        "unused",
        1,
        1,
        0.05,
    )
    monkeypatch.setattr(module, "configuration", lambda *args, **kwargs: config_value)

    class Transport:
        def __init__(self, *args):
            pass

        def execute(self, *args, **kwargs):
            with lock:
                counts["active"] += 1
                counts["maximum"] = max(counts["maximum"], counts["active"])
                if counts["active"] == 4:
                    started.set()
            release.wait(3)
            with lock:
                counts["active"] -= 1
            return Outcome("UNAVAILABLE")

    directory = Directory(transport_factory=Transport)
    results = []
    threads = [
        threading.Thread(
            target=lambda: results.append(directory.perform(None, "login", "synthetic", "password"))
        )
        for _ in range(8)
    ]
    try:
        for t in threads:
            t.start()
        assert started.wait(2)
        for t in threads:
            t.join(1)
        assert all(not t.is_alive() for t in threads)
        assert not directory._slots.acquire(blocking=False)
        assert counts["maximum"] == 4
        assert directory.perform(None, "login", "synthetic", "password").code == "UNAVAILABLE"
    finally:
        release.set()
        for t in threads:
            t.join(3)
        directory._pool.shutdown(wait=True)
    assert all(r.code == "UNAVAILABLE" for r in results)


@pytest.mark.parametrize(
    "condition",
    ["same", "recreated", "disabled", "missing", "error", "outside_base", "realm_changed"],
)
def test_login_stays_in_configured_base_and_rechecks_identity(tmp_path, condition):
    from uuid import UUID, uuid4

    from app.auth.directory import Subject, _Missing

    query = tmp_path / "query"
    query.write_text(" query whitespace ", encoding="utf-8")
    query.chmod(0o600)
    realm = str(uuid4())
    subject = Subject(realm, str(uuid4()), "Alice@synthetic.invalid", "Alice", True)
    settings = DirectoryConfig(
        "directory.synthetic.invalid",
        389,
        "synthetic.invalid",
        "OU=synthetic,DC=synthetic,DC=invalid",
        realm,
        "query",
        str(query),
        "unused",
        5,
        5,
        20,
    )
    connections = []
    filters = []

    class Connection:
        closed = False
        password = None
        bound = False
        result = {"result": 0}
        binds = 0

        def bind(self):
            self.binds += 1
            self.bound = True
            return True

    class Transport(LdapTransport):
        def connect(self, user):
            connection = Connection()
            connection.user = user
            connections.append(connection)
            return connection

        def close(self, connection):
            if connection:
                connection.closed = True
                connection.password = None

        def directory_id(self, connection):
            if len(connections) == 2 and condition == "realm_changed":
                return str(uuid4())
            return realm

        def search(self, connection, base, query, attributes, *, allow_missing):
            assert base == settings.base_dn and allow_missing
            filters.append(query)
            after_bind = len(connections) == 2
            if condition == "outside_base" or (after_bind and condition == "missing"):
                raise _Missing()
            if after_bind and condition == "error":
                raise RuntimeError("synthetic private low-level failure")
            guid = uuid4() if after_bind and condition == "recreated" else UUID(subject.object_guid)
            flags = b"514" if after_bind and condition == "disabled" else b"512"
            return SimpleNamespace(
                entry_attributes_as_dict={"userPrincipalName": [subject.login_name]},
                entry_raw_attributes={
                    "objectGUID": [guid.bytes_le],
                    "userAccountControl": [flags],
                    "accountExpires": [b"0"],
                },
            )

    transport = Transport(settings, time.monotonic() + 20)
    outcome = transport.execute("login", "Alice", " employee whitespace ", expected_key=subject.key)
    assert (
        outcome.code
        == {
            "same": "OK",
            "recreated": "IDENTITY_CHANGED",
            "disabled": "ACCOUNT_DISABLED",
            "missing": "NOT_FOUND",
            "error": "UNAVAILABLE",
            "outside_base": "NOT_FOUND",
            "realm_changed": "UNAVAILABLE",
        }[condition]
    )
    assert outcome.credential_attempted is (condition != "outside_base")
    assert [c.binds for c in connections] == ([1] if condition == "outside_base" else [1, 1])
    assert all(c.closed and c.password is None for c in connections)
    assert len(filters) == (1 if condition in {"outside_base", "realm_changed"} else 2)
    assert all("userPrincipalName=Alice@synthetic.invalid" in query for query in filters)
    assert "objectGUID=" not in filters[-1]


def test_expired_budget_never_starts_another_connection(tmp_path):
    class Transport(LdapTransport):
        def connect(self, user):
            self.remaining()
            pytest.fail("expired operation opened a connection")

    value = DirectoryConfig(
        "unused", 389, "unused", "unused", "unused", "unused", "unused", "unused", 5, 5, 20
    )
    assert (
        Transport(value, time.monotonic() - 1).execute("login", "Alice", "synthetic").code
        == "UNAVAILABLE"
    )


@pytest.mark.parametrize(
    "username,password", [("   ", "synthetic"), ("Alice", ""), ("Alice", "x" * 4097)]
)
def test_invalid_inputs_reject_before_even_query_bind(username, password):
    class Transport(LdapTransport):
        def connect(self, user):
            pytest.fail("invalid input reached a password connection")

    value = DirectoryConfig(
        "unused",
        389,
        "synthetic.invalid",
        "unused",
        "unused",
        "unused",
        "unused",
        "unused",
        5,
        5,
        20,
    )
    assert (
        Transport(value, time.monotonic() + 20).execute("login", username, password).code
        == "INVALID_INPUT"
    )
