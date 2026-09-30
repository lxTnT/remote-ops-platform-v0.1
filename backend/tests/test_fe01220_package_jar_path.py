"""Portable file-reference checks from the real fixture AST and real JAR validator."""

from __future__ import annotations

import ast
import hashlib
import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "backend/tests/test_fe01220_linux_entrypoints.py"


def execute(nodes, namespace):
    module = ast.Module(
        body=[
            ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
            *nodes,
        ],
        type_ignores=[],
    )
    exec(compile(ast.fix_missing_locations(module), str(SOURCE), "exec"), namespace)


def assignment(node, name):
    return isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == name for t in node.targets
    )


def package_from_fixture(tmp_path, previous):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    fixture = functions["_prepare_profile_b_package"]
    package_dir = tmp_path / ("previous" if previous else "current")
    package_root = package_dir / "deploy/p2-003"
    package_root.mkdir(parents=True)
    namespace = {
        "Path": Path,
        "os": os,
        "hashlib": hashlib,
        "io": io,
        "zipfile": zipfile,
        "package_dir": package_dir,
        "package_root": package_root,
        "source_commit": "7263ab32b2875415fcbd53b3f635941f3577707a",
        "backend_url": "NOT_A_DATABASE_URL",
        "gateway_url": "NOT_A_DATABASE_URL",
    }
    execute(
        [functions[name] for name in ("_write_file", "_sha256", "_write_package_manifest")],
        namespace,
    )
    for node in tree.body:
        if any(
            assignment(node, name)
            for name in ("CONTROL_IMAGE", "GATEWAY_IMAGE", "CONTROL_SOURCE_PATHS")
        ):
            execute([node], namespace)
    for relative in namespace["CONTROL_SOURCE_PATHS"]:
        destination = package_root / Path(relative).relative_to("deploy/p2-003")
        namespace["_write_file"](
            destination,
            (ROOT / relative).read_bytes(),
            0o555 if relative.endswith(".sh") else 0o444,
        )
    start = next(i for i, n in enumerate(fixture.body) if assignment(n, "jar_bytes_io"))
    end = next(i for i, n in enumerate(fixture.body) if assignment(n, "secret_names"))
    execute(fixture.body[start:end], namespace)
    # Run the original secret-file producer, not files invented from env references.
    execute(fixture.body[end : end + 3], namespace)
    assert "secret_paths" in namespace
    catalog = next(
        n
        for n in fixture.body
        if isinstance(n, ast.Expr)
        and isinstance(n.value, ast.Call)
        and "guac-connection-catalog.json" in ast.unparse(n)
    )
    execute([catalog], namespace)
    # Certificate content is a placeholder; only original producer filenames are checked here.
    tls = functions["_write_synthetic_tls_pair"]
    for service in ("api", "gateway"):
        namespace["service"] = service
        execute(tls.body[:3], namespace)
        namespace["_write_file"](namespace["cert"], b"synthetic certificate location only", 0o444)
        namespace["_write_file"](namespace["key"], b"synthetic key location only", 0o600)
        tail = next(i for i, n in enumerate(tls.body) if assignment(n, "cert_payload"))
        execute(tls.body[tail:], namespace)
    browser = next(i for i, n in enumerate(fixture.body) if assignment(n, "nginx_template"))
    egress = next(i for i, n in enumerate(fixture.body) if assignment(n, "egress"))
    execute(fixture.body[browser:egress], namespace)
    execute(fixture.body[egress : egress + 3], namespace)
    env_node = next(n for n in fixture.body if assignment(n, "env_rows"))
    execute([env_node], namespace)
    provenance = next(
        n for n in functions["_write_synthetic_image_bundle"].body
        if isinstance(n, ast.Expr) and "PACKAGE-PROVENANCE.txt" in ast.unparse(n)
    )
    execute([provenance], namespace)
    namespace["_write_file"](
        package_dir / "SOURCE-COMMIT.txt", (namespace["source_commit"] + "\n").encode(), 0o444
    )
    namespace["_write_package_manifest"](package_dir, package_root, previous=previous)
    return package_dir, package_root, namespace


@pytest.mark.parametrize("previous", [False, True])
def test_fixture_jar_path_and_real_validator_agree(tmp_path, previous):
    package_dir, package_root, ns = package_from_fixture(tmp_path, previous)
    rows = ns["env_rows"]
    expected = package_dir / "extensions/remote-ops-guacamole.jar"
    old = package_root / "extensions/remote-ops-guacamole.jar"
    configured = (package_root / rows["GUACAMOLE_EXTENSION_JAR_HOST_PATH"]).resolve()
    assert not old.exists()
    assert configured == expected.resolve() and configured.is_file()
    digest = hashlib.sha256(configured.read_bytes()).hexdigest()
    sidecar = expected.with_name(expected.name + ".sha256")
    assert sidecar.read_text().split() == [digest, expected.name]
    manifest = (package_dir / "MANIFEST-SHA256.txt").read_text().splitlines()
    assert f"{digest}  extensions/remote-ops-guacamole.jar" in manifest
    assert rows["GUACAMOLE_EXTENSION_JAR_SHA256"] == digest == ns["jar_sha"]
    bash = shutil.which("bash") or str(Path("C:/Program Files/Git/bin/bash.exe"))
    assert Path(bash).is_file(), "Git Bash is required for this bounded local validator check"
    env_file = package_root / ".env"
    env_file.write_bytes("".join(f"{key}={value}\n" for key, value in rows.items()).encode())
    good = subprocess.run(
        [bash, "scripts/validate-extension-jar.sh"],
        cwd=package_root,
        capture_output=True,
        timeout=10,
    )
    assert good.returncode == 0, good.stderr
    old_rows = {**rows, "GUACAMOLE_EXTENSION_JAR_HOST_PATH": "extensions/remote-ops-guacamole.jar"}
    env_file.write_bytes("".join(f"{key}={value}\n" for key, value in old_rows.items()).encode())
    bad = subprocess.run(
        [bash, "scripts/validate-extension-jar.sh"],
        cwd=package_root,
        capture_output=True,
        timeout=10,
    )
    assert bad.returncode != 0


def test_common_fixture_other_file_references_match_their_producers(tmp_path):
    package_dir, package_root, ns = package_from_fixture(tmp_path, False)
    rows = ns["env_rows"]
    keys = [key for key in rows if key.endswith(("_FILE", "_HOST_PATH"))]
    keys += ["BROWSER_NGINX_CONFIG_FILE"] if "BROWSER_NGINX_CONFIG_FILE" not in keys else []
    for key in keys:
        target = (package_root / rows[key]).resolve()
        assert target.is_file(), key
        assert target.is_relative_to(package_dir.resolve()), key
    assert (package_root / "nginx" / rows["BROWSER_NGINX_TEMPLATE"]).is_file()
