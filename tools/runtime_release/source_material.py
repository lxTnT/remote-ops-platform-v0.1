"""Use the bound active material's original fixed-source verifier.

The target helper closure must not be imposed retroactively on an old source.
Only a registry SourceIdentity with its immutable material digest can use this.
"""

from __future__ import annotations
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from .core import ReleaseError, canonical_bytes, read_ordinary, sha256
from .layout import resolve_layout


def verify_bound_source(root: Path, identity):
    root = Path(root)
    if str(root) != identity.version_root or identity.material_digest is None:
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_PROOF_REQUIRED")
    layout = resolve_layout(root, expected_source=identity.source_commit)
    version = json.loads(read_ordinary(root / "VERSION.json"))
    if (
        version.get("source_commit") != identity.source_commit
        or sha256(canonical_bytes(version)) != identity.material_digest
    ):
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_CHANGED")
    entries = {}
    for line in (
        read_ordinary(root / "MANIFEST-SHA256.txt").decode("ascii").splitlines()
    ):
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
        if match is None:
            raise ReleaseError("SCHEMA_SOURCE_MANIFEST_INVALID")
        digest, relative = match.groups()
        if relative in entries or any(
            x in {"", "..", "."} for x in relative.split("/")
        ):
            raise ReleaseError("SCHEMA_SOURCE_MANIFEST_INVALID")
        entries[relative] = digest
    modules = {}
    for path in (root / "scripts" / "runtime_release").glob("*.py"):
        raw = read_ordinary(path)
        if sha256(raw) != entries.get(path.relative_to(root).as_posix()):
            raise ReleaseError("SCHEMA_SOURCE_HELPER_CHANGED")
        modules[path.name] = raw
    if not {"__init__.py", "core.py", "material.py", "layout.py"} <= set(modules):
        raise ReleaseError("SCHEMA_SOURCE_HELPER_CHANGED")
    if entries.get("VERSION.json") != sha256(read_ordinary(root / "VERSION.json")):
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_CHANGED")
    code = (
        "import json,sys\nfrom pathlib import Path\n"
        "sys.path.insert(0,sys.argv[3])\n"
        "from runtime_release.material import verify_release\n"
        "r=verify_release(Path(sys.argv[1]),expected_source=sys.argv[2])\n"
        "print(json.dumps(r.version_record,sort_keys=True))\n"
    )
    try:
        # Import only the verified .py bytes, never an old unmanifested pyc.
        with tempfile.TemporaryDirectory(
            prefix="remoteops-source-verify-"
        ) as directory:
            temporary = Path(directory).resolve()
            if temporary.parent != Path(tempfile.gettempdir()).resolve():
                raise ValueError()
            package = temporary / "runtime_release"
            package.mkdir(mode=0o700)
            for name, raw in modules.items():
                (package / name).write_bytes(raw)
            r = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    code,
                    str(root),
                    identity.source_commit,
                    str(temporary),
                ],
                capture_output=True,
                timeout=120,
            )
            if r.returncode != 0 or json.loads(r.stdout) != version:
                raise ValueError()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ReleaseError("SCHEMA_SOURCE_NATIVE_VERIFIER_FAILED") from None
    return SimpleNamespace(layout=layout, version_record=version)
