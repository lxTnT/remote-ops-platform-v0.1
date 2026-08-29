#!/usr/bin/env python3
"""Exercise the Guacamole wrapper's secret translation and fail-closed cases."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "scripts/guacamole-entrypoint.sh"
MYSQL_VALUE = "a" * 64
REDEEM_VALUE = "b" * 64
ACTIVITY_VALUE = "c" * 64


def run_case(name: str, mysql_contents: str | None, expected: int) -> None:
    shell = shutil.which("sh")
    if shell is None:
        print("RESULT: SKIPPED")
        print("REASON: POSIX sh is unavailable; run this gate on the company Linux host")
        return

    with tempfile.TemporaryDirectory(prefix="fe012-entrypoint-test-") as temporary:
        root = Path(temporary)
        secrets = root / "secrets"
        secrets.mkdir()
        if mysql_contents is not None:
            (secrets / "mysql_password").write_text(mysql_contents, encoding="utf-8", newline="")
        (secrets / "poc_redeem_secret").write_text(REDEEM_VALUE + "\n", encoding="utf-8", newline="")
        (secrets / "poc_activity_secret").write_text(ACTIVITY_VALUE + "\n", encoding="utf-8", newline="")

        wrapper = (root / "entrypoint.sh")
        source = ENTRYPOINT.read_text(encoding="utf-8")
        source = source.replace("/run/secrets", str(secrets))
        stub = (
            'if [ "${MYSQL_PASSWORD:-}" != "' + MYSQL_VALUE + '" ] || '
            '[ -n "${MYSQL_PASSWORD_FILE+x}" ]; then exit 90; fi\n'
            "exit 0\n"
        )
        marker = 'exec /opt/guacamole/bin/entrypoint.sh "$@"'
        if marker not in source:
            raise AssertionError("wrapper exec marker is missing")
        wrapper.write_text(source.replace(marker, stub), encoding="utf-8", newline="")
        environment = os.environ.copy()
        environment["MYSQL_PASSWORD_FILE"] = str(secrets / "mysql_password")
        result = subprocess.run(
            [shell, str(wrapper)],
            cwd=str(root),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if result.returncode != expected:
            raise AssertionError(f"{name} returned an unexpected status")


def main() -> int:
    shell = shutil.which("sh")
    if shell is None:
        print("RESULT: SKIPPED")
        print("REASON: POSIX sh is unavailable; run this gate on the company Linux host")
        return 0

    run_case("valid secret translation", MYSQL_VALUE + "\n", 0)
    run_case("missing secret", None, 78)
    run_case("empty secret", "", 78)
    run_case("newline pollution", MYSQL_VALUE + "\nsecond-line\n", 78)
    print("RESULT: PASS")
    print("REASON: wrapper translates one-line MYSQL_PASSWORD and rejects missing, empty, and multi-line secrets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
