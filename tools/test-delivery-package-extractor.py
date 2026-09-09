from __future__ import annotations

import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
EXTRACTOR = REPO / "deploy" / "p2-003" / "scripts" / "extract-delivery-package.py"


def run(archive: Path, destination: Path, expected: int) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, str(EXTRACTOR), str(archive), str(destination)],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != expected:
        raise AssertionError(f"unexpected result {result.returncode}: {result.stdout}{result.stderr}")
    return result


with tempfile.TemporaryDirectory(prefix="fe012-extractor-") as temporary:
    root = Path(temporary)

    valid = root / "valid.zip"
    with zipfile.ZipFile(valid, "w") as archive:
        archive.writestr("docs/中文说明.md", "ok\n")
    destination = root / "valid-output"
    result = run(valid, destination, 0)
    assert "RESULT: PASS" in result.stdout
    assert (destination / "docs" / "中文说明.md").read_text(encoding="utf-8") == "ok\n"

    traversal = root / "traversal.zip"
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("../escape.txt", "blocked")
    run(traversal, root / "traversal-output", 1)

    non_normalized = root / "non-normalized.zip"
    with zipfile.ZipFile(non_normalized, "w") as archive:
        archive.writestr("docs//escape.txt", "blocked")
    run(non_normalized, root / "non-normalized-output", 1)

    symlink = root / "symlink.zip"
    link = zipfile.ZipInfo("link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(symlink, "w") as archive:
        archive.writestr(link, "target")
    run(symlink, root / "symlink-output", 1)

print("RESULT: PASS")
print("CHECK: delivery-package-extractor")
