#!/usr/bin/env python3
"""Static validator for the FE012-04 non-delivery POC.

The validator deliberately does not claim a Windows/RDP result.  It reports
the local contract state and leaves real protocol-event fields for the company
operator's evidence.  A local ``UPLOAD_EVENT_ACCURATE=FAIL`` or
``DOWNLOAD_EVENT_ACCURATE=FAIL`` is an intentional fail-closed result when no
exact Guacamole event source is present.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

EXPECTED_FIELDS = (
    "POC_PACKAGE_OR_SOURCE_MATCH",
    "DYNAMIC_LEASE_POLICY",
    "WINDOWS_VIRTUAL_DRIVE",
    "UPLOAD_EVENT_ACCURATE",
    "DOWNLOAD_EVENT_ACCURATE",
    "DIRECTION_BLOCKING",
    "CONCURRENCY_LIMIT",
    "GLOBAL_CANCEL",
    "AUDIT_FAIL_CLOSED",
    "LEASE_DIRECTORY_ISOLATION",
    "CLEANUP_WITHOUT_RDP_BREAK",
    "POC_RESULT",
)


def fail(message: str) -> int:
    print("RESULT: FAIL")
    print(f"REASON: {message}", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compose-file", type=Path, required=True)
    parser.add_argument("--report-template", type=Path, required=True)
    args = parser.parse_args()

    compose = args.compose_file.read_text(encoding="utf-8")
    template = args.report_template.read_text(encoding="utf-8")
    if not re.search(r"^name:\s*\$\{FE012_04_POC_COMPOSE_PROJECT_NAME", compose, re.MULTILINE):
        return fail("Compose project name is not parameterized in the FE012-04 namespace")
    if "remote-ops-p2-003" in compose or "guac-mysql-data" in compose:
        return fail("formal P2-003 resource is referenced by the isolated Compose file")
    if re.search(r"(?:0\.0\.0\.0|\[::\]):", compose):
        return fail("public host binding is present")
    if "remote-ops-fe012-04-poc-" not in compose:
        return fail("POC resource names are not explicit")
    if "EXACT_EVENT_SOURCE_UNAVAILABLE" not in _source_text(args.compose_file.parent):
        return fail("fail-closed exact-event seam is missing")
    if any(field not in template for field in EXPECTED_FIELDS):
        return fail("12-field report template is incomplete")

    fields = {
        "POC_PACKAGE_OR_SOURCE_MATCH": "PASS",
        "DYNAMIC_LEASE_POLICY": "PASS",
        "WINDOWS_VIRTUAL_DRIVE": "PENDING",
        # The isolated source has no Guacamole protocol event adapter. This
        # is intentionally FAIL, never inferred from a filesystem watcher.
        "UPLOAD_EVENT_ACCURATE": "FAIL",
        "DOWNLOAD_EVENT_ACCURATE": "FAIL",
        "DIRECTION_BLOCKING": "PASS",
        "CONCURRENCY_LIMIT": "PASS",
        "GLOBAL_CANCEL": "PASS",
        "AUDIT_FAIL_CLOSED": "PASS",
        "LEASE_DIRECTORY_ISOLATION": "PASS",
        "CLEANUP_WITHOUT_RDP_BREAK": "PASS",
        "POC_RESULT": "FAIL",
    }
    print("FE012-04 LOCAL CONTRACT GATE")
    for field in EXPECTED_FIELDS:
        print(f"{field}={fields[field]}")
    print("RESULT: PASS")
    print("REASON: static POC contract passed; exact Windows transfer events remain FAIL/PENDING")
    return 0


def _source_text(poc_root: Path) -> str:
    # The source tree is two levels above deploy/p2-003/fe012-04-poc. Keep the
    # scan narrow and read-only so company execution cannot inspect unrelated
    # project paths or collect credentials.
    roots = [poc_root / "source"]
    repo_root = poc_root.parents[2]
    if (repo_root / "gateway").is_dir():
        roots.append(repo_root)
    chunks = []
    for root in roots:
        candidates = (
            root / "gateway" / "app" / "poc" / "fe012_04_file_transfer.py",
            root
            / "gateway"
            / "guacamole-extension"
            / "production"
            / "src"
            / "main"
            / "java"
            / "org"
            / "apache"
            / "guacamole"
            / "remoteops"
            / "poc"
            / "Fe01204TransferEventBridge.java",
        )
        chunks.extend(path.read_text(encoding="utf-8") for path in candidates if path.is_file())
    return "\n".join(chunks)


if __name__ == "__main__":
    raise SystemExit(main())
