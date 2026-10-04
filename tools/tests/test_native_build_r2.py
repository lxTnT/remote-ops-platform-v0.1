"""R2 independent expected/actual boundaries; no Docker/network execution."""

from __future__ import annotations

import copy
import hashlib
import json
import sys
import subprocess
import tarfile
import io
import os
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from native_build.contracts import BuildRequest, NativeBuildError, validate_request  # noqa: E402


def expectations():
    from native_build import expected

    return expected


def request(tmp_path, **kwargs):
    return BuildRequest(
        source_commit="a" * 40,
        image_tag="r2",
        output_directory=tmp_path / "out",
        api_baseline_image="api:base",
        gateway_baseline_image="gw:base",
        repository=tmp_path,
        **kwargs,
    )


def test_native_without_reference_is_valid_request(tmp_path):
    value = validate_request(request(tmp_path), check_source=False)
    assert value.validation_profile == "native"
    assert value.as_input_dict()["validation_profile"] == "native"


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(legacy_reference=Path("/missing")),
        dict(legacy_reference_sha256="a" * 64),
        dict(legacy_reference=Path(""), legacy_reference_sha256=""),
        dict(legacy_reference_sha256=""),
    ],
)
def test_reference_pair_cannot_silently_become_native(tmp_path, kwargs):
    with pytest.raises(NativeBuildError):
        validate_request(request(tmp_path, **kwargs), check_source=False)


def rows(expected):
    return [
        {"path": path, **value, "nlink": 2 if value["kind"] == "directory" else 1}
        for path, value in expected.items()
    ]


@pytest.fixture
def source_expectation(tmp_path):
    ctx = tmp_path / "context"
    (ctx / "backend/app").mkdir(parents=True)
    (ctx / "backend/app/main.py").write_bytes(b"CONTROLLED_SOURCE")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "source_commit": "a" * 40,
                "files": {
                    "app/main.py": hashlib.sha256(b"CONTROLLED_SOURCE").hexdigest()
                },
            }
        )
    )
    for name in ["entry", "runtime", "preflight", "verifier"]:
        (ctx / name).write_bytes(name.encode())
    return ctx, manifest


def make_source_expected(value):
    ctx, manifest = value
    return expectations().source_expected(
        ctx / "backend",
        {"app/main.py": 0o755},
        manifest,
        {
            "/usr/local/bin/entry": (ctx / "entry", 0o555),
            "/usr/local/bin/runtime": (ctx / "runtime", 0o555),
            "/usr/local/bin/preflight": (ctx / "preflight", 0o555),
            "/usr/local/lib/verifier": (ctx / "verifier", 0o644),
        },
        "/workspace/backend",
        "/usr/local/share/source-manifest.json",
    )


def test_source_expected_comes_from_frozen_bytes_and_git_modes(source_expectation):
    value = make_source_expected(source_expectation)
    assert value["/workspace/backend/app/main.py"]["mode"] == 0o755
    assert value["/workspace/backend/app"]["mode"] == 0o755
    expectations().validate_view(rows(value), value)


@pytest.mark.parametrize(
    "fault", ["bytes", "mode", "owner", "nlink", "type", "missing", "extra", "manifest"]
)
def test_source_final_view_rejects_drift_with_other_preconditions_valid(
    source_expectation, fault
):
    value = make_source_expected(source_expectation)
    actual = rows(value)
    target = next(r for r in actual if r["path"] == "/workspace/backend/app/main.py")
    if fault == "bytes":
        target["sha256"] = "f" * 64
    elif fault == "mode":
        next(r for r in actual if r["kind"] == "directory")["mode"] = 0o700
    elif fault == "owner":
        target["gid"] = 2
    elif fault == "nlink":
        target["nlink"] = 2
    elif fault == "type":
        target["kind"] = "symlink"
    elif fault == "missing":
        actual.remove(target)
    elif fault == "extra":
        actual.append({**target, "path": "/workspace/backend/unknown.py"})
    else:
        next(r for r in actual if "semantic_sha256" in r)["semantic_sha256"] = "f" * 64
    with pytest.raises(NativeBuildError):
        expectations().validate_view(actual, value)


def test_frontend_dist_overrides_baseline_and_complete_sets(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_bytes(b"DIST")
    nginx = tmp_path / "nginx.conf"
    nginx.write_bytes(b"NEW_CONFIGURATION")
    baseline = {
        "/usr/share/nginx/html": dict(
            kind="directory", mode=0o755, uid=0, gid=0, nlink=2, sha256=None
        ),
        "/usr/share/nginx/html/index.html": dict(
            kind="file", mode=0o644, uid=0, gid=0, nlink=1, sha256="a" * 64
        ),
        "/usr/share/nginx/html/50x.html": dict(
            kind="file", mode=0o644, uid=0, gid=0, nlink=1, sha256="b" * 64
        ),
        "/etc/nginx/nginx.conf": dict(
            kind="file", mode=0o644, uid=0, gid=0, nlink=1, sha256="c" * 64
        ),
        "/etc/nginx/conf.d/default.conf": dict(
            kind="file", mode=0o644, uid=0, gid=0, nlink=1, sha256="d" * 64
        ),
    }
    expected = expectations().frontend_expected(
        dist, nginx, list({"path": k, **v} for k, v in baseline.items())
    )
    assert (
        expected["/usr/share/nginx/html/index.html"]["sha256"]
        == hashlib.sha256(b"DIST").hexdigest()
    )
    assert expected["/usr/share/nginx/html/50x.html"]["sha256"] == "b" * 64
    expectations().validate_view(rows(expected), expected)
    drift = rows(expected)
    next(r for r in drift if r["path"].endswith("index.html"))["sha256"] = "a" * 64
    with pytest.raises(NativeBuildError):
        expectations().validate_view(drift, expected)


@pytest.mark.parametrize(
    "fault",
    [
        "Env",
        "User",
        "Entrypoint",
        "Cmd",
        "WorkingDir",
        "Volumes",
        "StopSignal",
        "Shell",
        "OnBuild",
        "NetworkDisabled",
        "ExposedPorts",
        "Healthcheck",
        "Labels",
        "RootFS",
    ],
)
def test_frontend_effective_configuration_rejects_drift(fault):
    baseline = {"Config": {}, "RootFS": {"Type": "layers", "Layers": ["fixed"]}}
    actual = {
        "Config": {
            "ExposedPorts": {"8080/tcp": {}},
            "Healthcheck": {
                "Test": [
                    "CMD-SHELL",
                    "wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1",
                ],
                "Interval": 10000000000,
                "Timeout": 3000000000,
                "Retries": 12,
            },
            "Labels": {
                "org.opencontainers.image.title": "RemoteOps frontend",
                "org.opencontainers.image.description": "Frozen Vue production frontend",
                "org.opencontainers.image.revision": "a" * 40,
                "com.remoteops.build.mode": "online",
            },
        },
        "RootFS": {"Type": "layers", "Layers": ["fixed", "new"]},
    }
    expectations().validate_frontend_config(baseline, actual, "a" * 40)
    changed = copy.deepcopy(actual)
    if fault == "RootFS":
        changed["RootFS"]["Layers"] = ["wrong", "new"]
    else:
        changed["Config"][fault] = (
            {} if fault in {"Labels", "ExposedPorts", "Healthcheck"} else "unexpected"
        )
    with pytest.raises(NativeBuildError):
        expectations().validate_frontend_config(baseline, changed, "a" * 40)


def test_real_probe_includes_extra_paths_and_link_count_without_generating_bytecode(
    tmp_path,
):
    from native_build.images import _metadata_probe_script

    (tmp_path / "app.py").write_text("value=1\n")
    command = [
        "-c",
        "import subprocess,sys; subprocess.run([sys.executable,'-c','import app'],check=True)",
    ]
    result = subprocess.run(
        [sys.executable, "-c", _metadata_probe_script([], command, [str(tmp_path)])],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    actual = json.loads(result.stdout)
    assert {row["path"] for row in actual} == {str(tmp_path), str(tmp_path / "app.py")}
    assert next(row for row in actual if row["kind"] == "file")["nlink"] == 1
    assert not (tmp_path / "__pycache__").exists()


@pytest.mark.parametrize("fault", ["hash", "source", "baseline", "approval", "field"])
def test_bad_reference_remains_comparison_and_is_rejected(tmp_path, fault):
    from native_build.images import load_legacy_reference

    document = {
        "schema_version": 1,
        "source_commit": "a" * 40,
        "platform": "linux/amd64",
        "approval_id": "PM-fixed",
        "status": "APPROVED",
        "baseline_image_ids": {
            "api": "sha256:" + "1" * 64,
            "gateway": "sha256:" + "2" * 64,
        },
        "reference_image_ids": {
            key: "sha256:" + "3" * 64 for key in ["api", "gateway", "frontend"]
        },
        "components": {
            key: {
                "/bound": {
                    "kind": "file",
                    "mode": 0o644,
                    "uid": 0,
                    "gid": 0,
                    "sha256": "b" * 64,
                }
            }
            for key in ["api", "gateway", "frontend"]
        },
        "source_evidence_sha256": "c" * 64,
    }
    if fault == "source":
        document["source_commit"] = "d" * 40
    elif fault == "baseline":
        document["baseline_image_ids"]["api"] = "bad"
    elif fault == "approval":
        document["status"] = "PENDING"
    elif fault == "field":
        document["extra"] = "unsupported"
    path = tmp_path / "reference.json"
    path.write_text(json.dumps(document))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    value = request(
        tmp_path,
        legacy_reference=path,
        legacy_reference_sha256="f" * 64 if fault == "hash" else digest,
    )
    assert value.validation_profile == "migration-compare"
    with pytest.raises(NativeBuildError):
        load_legacy_reference(path, value.legacy_reference_sha256, "a" * 40)


def test_archive_executable_semantics_and_link_rejection(tmp_path):
    from native_build.source import (
        _extract_git_archive,
        archive_file_modes,
        _source_tree_digest,
    )

    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as stream:
        for name, mode in [("backend/app/main.py", 0o664), ("backend/command", 0o775)]:
            member = tarfile.TarInfo(name)
            member.mode = mode
            member.size = 1
            stream.addfile(member, io.BytesIO(b"x"))
    context = tmp_path / "context"
    context.mkdir()
    _extract_git_archive(archive, context)
    modes = archive_file_modes(archive)
    assert modes == {"backend/app/main.py": 0o644, "backend/command": 0o755}
    before = _source_tree_digest(context, modes, modes)
    assert len(before) == 64
    os.link(context / "backend/app/main.py", context / "duplicate")
    with pytest.raises(NativeBuildError):
        _source_tree_digest(context, modes, modes)
