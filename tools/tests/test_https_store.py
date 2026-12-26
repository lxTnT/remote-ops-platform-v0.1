"""Exercise the production OpenSSL invocation against an isolated, synthetic PKI."""

import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release import https_store
from runtime_release.core import ReleaseError, sha256
from runtime_release.https_store import HttpsStore


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    directory = tmp_path_factory.mktemp("test-pki")
    openssl = shutil.which("openssl") or "C:/Program Files/Git/usr/bin/openssl.exe"
    if not Path(openssl).is_file():
        pytest.skip("OpenSSL command line unavailable")

    def run(*args):
        subprocess.run(
            [openssl, *args], cwd=directory, capture_output=True, timeout=10, check=True,
        )

    # Do not read the machine's openssl.cnf to obtain default extensions.
    (directory / "test.cnf").write_text("[req]\ndistinguished_name=names\n[names]\n")

    def issue(label, *, parent=None, extensions="", key_name=None):
        key = directory / f"{key_name or label}.key"
        if not key.exists():
            run("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-out", key.name)
            key.chmod(0o600)
        run("req", "-new", "-config", "test.cnf", "-key", key.name, "-subj",
            f"/CN={label}.test", "-out", f"{label}.csr")
        issuer = (["-CA", f"{parent}.pem", "-CAkey", f"{parent}.key"]
                  if parent else ["-signkey", key.name])
        (directory / "ext").write_text(extensions + "\n")
        run("x509", "-req", "-in", f"{label}.csr", *issuer, "-out", f"{label}.pem",
            "-days", "6", "-extfile", "ext")
        return (directory / f"{label}.pem").read_text()

    authority = "basicConstraints=critical,CA:true\nkeyUsage=critical,keyCertSign,cRLSign"
    names = "subjectAltName=DNS:*.demo.test,IP:192.0.2.10\nbasicConstraints=critical,CA:false"
    root = issue("anchor", extensions=authority)
    intermediate = issue("middle", parent="anchor", extensions=authority)
    leaf = issue("leaf", parent="middle", extensions=names + "\nextendedKeyUsage=serverAuth")
    other = issue("other", parent="middle", extensions=names + "\nextendedKeyUsage=clientAuth")
    bundle = directory / "server.fullchain.pem"
    bundle.write_text(leaf + intermediate + root)
    return SimpleNamespace(
        openssl=openssl, root=directory/"anchor.pem", intermediate=intermediate,
        leaf=leaf, cert=bundle, key=directory/"leaf.key", other_key=directory/"other.key",
        other=other, host="app.demo.test",
    )


@pytest.fixture
def store(tmp_path, lab):
    return HttpsStore(tmp_path / "store", lab.root, openssl=lab.openssl)


def draft(lab, **extra):
    return dict({"host": lab.host, "key_mode": "CURRENT"}, **extra)


def test_public_projection_ip_wildcard_and_retained_chain(store, lab):
    current = store.inspect("192.0.2.10", lab.cert, lab.key)
    assert current["checks"] == [] and current["dns"] == "IP"
    assert current["domains"] == ["*.demo.test", "192.0.2.10"]
    assert current["subject"] == "leaf.test" and current["issuer"] == "middle.test"
    assert current["expires_at"].endswith("Z") and current["created_at"] is None
    assert len(current["fingerprint"]) == 64
    saved = store.save(draft(lab), lab.cert, lab.key)
    assert saved["checks"] == []
    assert saved["fingerprint"] == current["fingerprint"]
    assert saved["version"] != current["version"]
    chain, key = store.paths(saved["version"])
    assert chain.read_text() == lab.leaf + lab.intermediate
    assert key.read_text() == lab.key.read_text()
    if os.name == "posix":
        assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert not any(word in json.dumps(saved) for word in ("BEGIN", "PRIVATE KEY", str(store.root)))
    assert lab.cert.read_text().count("BEGIN CERTIFICATE") == 3
    assert store.entry(saved["version"])["checks"] == []
    copy = store.restore(saved["version"])
    assert copy["version"] != saved["version"] and copy["fingerprint"] == saved["fingerprint"]
    store.discard(copy["version"])
    assert not (store.versions / copy["version"]).exists() and key.exists()


def test_authority_reports_public_ca_without_private_material(store, lab):
    authority = store.authority()
    assert authority["subject"] == "anchor.test"
    assert authority["issuer"] == "anchor.test"
    assert authority["checks"] == []
    assert authority["certificate_pem"] == lab.root.read_text()
    assert len(authority["fingerprint"]) == 64
    assert authority["expires_at"].endswith("Z")
    assert "PRIVATE KEY" not in authority["certificate_pem"]


@pytest.mark.parametrize("name", ["leaf.pem", "middle.pem"])
def test_authority_rejects_leaf_or_intermediate_as_a_root(store, lab, name):
    store.ca_file = lab.root.with_name(name)
    authority = store.authority()
    assert authority["checks"] == ["INVALID_USAGE"]
    assert not authority["certificate_pem"]


def test_authority_rechecks_time_and_reports_unavailable(store, lab, monkeypatch):
    now = https_store.time.time()
    monkeypatch.setattr(https_store.time, "time", lambda: now + 7 * 86400)
    expired = store.authority()
    assert "EXPIRED" in expired["checks"] and not expired["certificate_pem"]
    monkeypatch.setattr(https_store.time, "time", lambda: now - 7 * 86400)
    assert "NOT_YET_VALID" in store.authority()["checks"]
    monkeypatch.setattr(https_store.time, "time", lambda: now)
    for wrong_file in (lab.root.with_name("missing.pem"), lab.key, lab.cert):
        store.ca_file = wrong_file
        assert store.authority() == dict(
            subject=None, issuer=None, observed_at=None, expires_at=None,
            fingerprint=None, checks=["UNAVAILABLE"], certificate_pem="",
        )


def test_no_trust_from_upload_or_missing_issuer(tmp_path, lab, store):
    no_trust = HttpsStore(tmp_path / "empty", openssl=lab.openssl)
    assert "CHAIN_INVALID" in no_trust.inspect(lab.host, lab.cert, lab.key)["checks"]
    missing = store.save(draft(lab, certificate_pem=lab.leaf), lab.cert, lab.key)
    assert "CHAIN_INVALID" in missing["checks"]
    assert "CHAIN_INVALID" in store.entry(missing["version"])["checks"]


def test_uploaded_chain_serves_a_verified_tls_handshake_without_network(store, lab):
    # Use two in-memory TLS endpoints, never bind a socket or access the network.
    item = store.save(
        draft(lab, key_mode="UPLOAD", certificate_pem=lab.cert.read_text(),
              private_key_pem=lab.key.read_text()),
        None, None,
    )
    assert item["checks"] == []
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(*store.paths(item["version"]))
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cafile=lab.root)
    to_client, to_server = ssl.MemoryBIO(), ssl.MemoryBIO()
    endpoints = [
        server.wrap_bio(to_server, to_client, server_side=True),
        client.wrap_bio(to_client, to_server, server_hostname=lab.host),
    ]
    for _ in range(10):
        for endpoint in endpoints:
            try:
                endpoint.do_handshake()
            except ssl.SSLWantReadError:
                pass
        if all(endpoint.version() is not None for endpoint in endpoints):
            break
    assert endpoints[0].version() == endpoints[1].version()
    assert sha256(endpoints[1].getpeercert(binary_form=True)) == item["fingerprint"]


def test_never_substitute_hard_link_for_key(store, lab):
    store.presets()
    link = store.preset_dir / "broken.key"
    try:
        os.link(lab.key, link)
    except OSError:
        pytest.skip("hard links unavailable")
    try:
        assert store.presets() == []
        with pytest.raises(ReleaseError, match="^HTTPS_INVALID_INPUT$"):
            store.save(draft(lab, key_mode="PRESET", preset="broken"), lab.cert, lab.key)
    finally:
        link.unlink()


@pytest.mark.parametrize("name", ["x.y.demo.test", "demo.test", "192.0.2.11", "leaf.test"])
def test_never_match_an_extra_label_a_different_ip_or_cn(store, lab, name):
    assert "NAME_MISMATCH" in store.inspect(name, lab.cert, lab.key)["checks"]


def test_mismatched_key_and_purpose(store, lab):
    wrong = store.save(draft(lab, key_mode="UPLOAD", private_key_pem=lab.other_key.read_text()),
                       lab.cert, lab.key)
    assert "KEY_MISMATCH" in wrong["checks"]
    invalid = store.save(draft(lab, certificate_pem=lab.other + lab.intermediate,
                               key_mode="UPLOAD", private_key_pem=lab.other_key.read_text()),
                         lab.cert, lab.key)
    assert "INVALID_USAGE" in invalid["checks"]


def test_presets_only_accepted_by_name_and_snapshotted(store, lab):
    assert store.presets() == []
    path = store.preset_dir / "corp_2026.key"
    shutil.copy(lab.key, path)
    (store.preset_dir / "not.a.name.key").write_text("not a key")
    assert store.presets() == ["corp_2026"]
    row = store.save(draft(lab, key_mode="PRESET", preset="corp_2026"), lab.cert, lab.other_key)
    path.unlink()
    assert not row["checks"] and store.entry(row["version"])["checks"] == []
    assert not store.presets()


@pytest.mark.parametrize("payload", [
    dict(key_mode="PRESET", preset="../bad"), dict(key_mode="PRESET", preset="C:\\bad"),
    dict(key_mode="CURRENT", private_key_pem="sensitive"), dict(key_mode="UPLOAD"),
    dict(host="https://invalid.test"), dict(host="x.test\r\ninclude bad;"),
    dict(host="host:443"), dict(host="-host"), dict(host="999.0.0.1"),
    dict(certificate_pem="-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----"),
    dict(certificate_pem="non-PEM"), dict(key_mode="UPLOAD", private_key_pem="sensitive"),
])
def test_invalid_inputs_are_never_persisted_or_echoed(store, lab, payload):
    with pytest.raises(ReleaseError, match="^HTTPS_INVALID_INPUT$"):
        store.save(draft(lab, **payload), lab.cert, lab.key)
    assert not list(store.versions.iterdir())


def test_invalid_trailing_private_data(store, lab):
    pem = lab.cert.read_text() + lab.key.read_text()
    with pytest.raises(ReleaseError, match="^HTTPS_INVALID_INPUT$"):
        store.save(draft(lab, certificate_pem=pem), lab.cert, lab.key)
    assert not list(store.versions.iterdir())


def test_time_and_drift_rechecked_on_read(store, lab, monkeypatch):
    row = store.save(draft(lab), lab.cert, lab.key)
    now = https_store.time.time()
    monkeypatch.setattr(https_store.time, "time", lambda: now + 7 * 86400)
    assert "EXPIRED" in store.entry(row["version"])["checks"]
    monkeypatch.setattr(https_store.time, "time", lambda: now - 7 * 86400)
    assert "NOT_YET_VALID" in store.entry(row["version"])["checks"]
    chain, _ = store.paths(row["version"])
    chain.write_text(lab.other + lab.intermediate)
    with pytest.raises(ReleaseError, match="^HTTPS_UNAVAILABLE$"):
        store.restore(row["version"])


def test_prepublication_failure_leaves_no_new_version(store, lab, monkeypatch):
    original = store.save(draft(lab), lab.cert, lab.key)
    before = sha256(lab.cert.read_bytes())
    write = https_store._write

    def fail(path, data):
        if path.name == "identity.json":
            raise OSError("confidential file name")
        write(path, data)

    monkeypatch.setattr(https_store, "_write", fail)
    with pytest.raises(ReleaseError, match="^HTTPS_UNAVAILABLE$"):
        store.save(draft(lab), lab.cert, lab.key)
    assert [p.name for p in store.versions.iterdir()] == [original["version"]]
    assert sha256(lab.cert.read_bytes()) == before
    assert not store.entry(original["version"])["checks"]
