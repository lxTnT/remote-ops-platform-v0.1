#!/usr/bin/env python3
"""Fast, red-capable tests for the FE012-04A POC assembly contract.

These tests intentionally inspect the package inputs rather than starting
Docker.  They are the quick gate that catches the five v0.4 assembly defects
before a candidate package is built.  The runtime Compose smoke test remains
the authoritative executable gate when Docker is available.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "scripts/guacamole-entrypoint.sh").read_text(encoding="utf-8")
REST_SMOKE = (ROOT / "scripts/smoke-rest-tree.sh").read_text(encoding="utf-8")
PACKAGE_VALIDATOR = (ROOT / "tools/validate-poc-package.ps1").read_text(encoding="utf-8")
SOURCE_PROVIDER = (
    ROOT.parent.parent.parent
    / "gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.java"
)
PACKAGED_PROVIDER = (
    ROOT
    / "source/gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.java"
)
AUTH_PROVIDER = (SOURCE_PROVIDER if SOURCE_PROVIDER.is_file() else PACKAGED_PROVIDER).read_text(
    encoding="utf-8"
)
SOURCE_CONNECTION = (
    ROOT.parent.parent.parent
    / "gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204Connection.java"
)
PACKAGED_CONNECTION = (
    ROOT
    / "source/gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204Connection.java"
)
CONNECTION = (SOURCE_CONNECTION if SOURCE_CONNECTION.is_file() else PACKAGED_CONNECTION).read_text(
    encoding="utf-8"
)


def service_block(name: str) -> str:
    """Return the YAML block for one top-level Compose service."""

    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [a-z][a-z0-9-]*:\n|^secrets:\n)",
        COMPOSE,
    )
    if match is None:
        raise AssertionError(f"Compose service is missing: {name}")
    return match.group("body")


def rest_tree_validator() -> str:
    """Extract the exact inline JSON validator used by REST smoke."""

    match = re.search(
        r"(?ms)tree_payload=.*?python3 -c '(?P<script>.*?)'; then",
        REST_SMOKE,
    )
    if match is None:
        raise AssertionError("REST smoke must contain a JSON tree validator")
    return match.group("script")


class AssemblyContractTest(unittest.TestCase):
    def test_guacamole_has_explicit_database_network_and_mysql_has_no_host_port(self) -> None:
        mysql = service_block("mysql")
        guacamole = service_block("guacamole")
        self.assertIn("- fe012-04-poc-db", mysql)
        self.assertIn("- fe012-04-poc-db", guacamole)
        self.assertNotRegex(mysql, r"(?m)^\s+ports:\s*$")
        self.assertNotIn("fe012-04-poc-operator-ingress", mysql)
        self.assertNotIn("fe012-04-poc-rdp-egress", mysql)

    def test_guacamole_wrapper_translates_mysql_password_file_fail_closed(self) -> None:
        self.assertIn("/run/secrets/mysql_password", ENTRYPOINT)
        self.assertRegex(ENTRYPOINT, r"(?m)^export MYSQL_PASSWORD=")
        self.assertRegex(ENTRYPOINT, r"(?m)(unset|MYSQL_PASSWORD_FILE)")
        self.assertRegex(ENTRYPOINT, r"(?i)(newline|line|control)")

    def test_fresh_database_volume_mounts_locked_guacamole_schema(self) -> None:
        schema = ROOT / "schema/guacamole-auth-jdbc-mysql-1.6.0.sql"
        self.assertTrue(schema.is_file(), "locked Guacamole 1.6 schema is required")
        schema_text = schema.read_text(encoding="utf-8")
        self.assertIn("-- Schema provenance: guacamole/guacamole:1.6.0 image", schema_text)
        self.assertIn(
            "-- /opt/guacamole/extensions/guacamole-auth-jdbc/mysql/schema/001-create-schema.sql",
            schema_text,
        )
        self.assertNotRegex(schema_text, r"(?i)\bguacadmin\b")
        table_names = re.findall(r"CREATE TABLE\s+`?([a-z0-9_]+)", schema_text)
        self.assertEqual(23, len(set(table_names)))
        mysql = service_block("mysql")
        self.assertIn("/docker-entrypoint-initdb.d/01-guacamole-schema.sql", mysql)
        self.assertRegex(mysql, r"(?m)^\s+read_only:\s*true\s*$")
        self.assertIn("remote-ops-fe012-04-poc-v0-5-0-mysql-data", COMPOSE)

    def test_companion_has_one_deterministic_internal_hostname_path(self) -> None:
        companion = service_block("companion")
        guacamole = service_block("guacamole")
        self.assertIn("- fe012-04-poc-extension-control", companion)
        self.assertNotIn("- fe012-04-poc-operator-ingress", companion)
        self.assertNotIn("- fe012-04-poc-operator-ingress", guacamole)
        self.assertIn("fe012-04-poc-extension-control", guacamole)
        self.assertIn("https://companion:", guacamole)

    def test_opaque_user_grants_only_current_connection_read(self) -> None:
        self.assertIn("SimpleObjectPermissionSet", AUTH_PROVIDER)
        self.assertRegex(
            AUTH_PROVIDER,
            r"(?s)getConnectionPermissions\(\).*?return new SimpleObjectPermissionSet",
        )
        self.assertNotIn("ObjectPermission.Type.UPDATE", AUTH_PROVIDER)
        self.assertNotIn("ObjectPermission.Type.DELETE", AUTH_PROVIDER)
        self.assertNotIn("ObjectPermission.Type.ADMINISTER", AUTH_PROVIDER)

    def test_poc_connection_declares_root_parent_for_rest_tree(self) -> None:
        self.assertRegex(CONNECTION, r'setParentIdentifier\(\s*"ROOT"\s*\)')

    def test_rest_smoke_covers_handoff_token_and_filtered_root_tree(self) -> None:
        self.assertIn("/v1/browser/handoff", REST_SMOKE)
        self.assertIn("/guacamole/api/tokens", REST_SMOKE)
        self.assertIn("connectionGroups/ROOT/tree", REST_SMOKE)
        self.assertIn("permission=READ", REST_SMOKE)
        self.assertIn('identifiers != ["poc-connection"]', REST_SMOKE)
        self.assertIn("token and", REST_SMOKE)
        self.assertIn("cookie jar never leave", REST_SMOKE)

    def test_rest_tree_contract_allows_omitted_empty_group_list(self) -> None:
        script = rest_tree_validator()
        payload = {
            "identifier": "ROOT",
            "childConnections": [{"identifier": "poc-connection"}],
        }
        result = subprocess.run(
            [sys.executable, "-c", script],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            0,
            result.returncode,
            f"ROOT tree with omitted childConnectionGroups was rejected: {result.stderr}",
        )

    def test_rest_tree_contract_rejects_nonempty_or_nonlist_group_values(self) -> None:
        script = rest_tree_validator()
        for groups in ([{"identifier": "unexpected"}], {}, "unexpected", None):
            payload = {
                "identifier": "ROOT",
                "childConnections": [{"identifier": "poc-connection"}],
                "childConnectionGroups": groups,
            }
            result = subprocess.run(
                [sys.executable, "-c", script],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(0, result.returncode)

    def test_rest_tree_contract_requires_exact_single_connection(self) -> None:
        script = rest_tree_validator()
        for connections in (
            [],
            [{"identifier": "other-connection"}],
            [{"identifier": "poc-connection"}, {"identifier": "extra-connection"}],
            [{"identifier": "poc-connection"}, {}],
        ):
            payload = {"identifier": "ROOT", "childConnections": connections}
            result = subprocess.run(
                [sys.executable, "-c", script],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(0, result.returncode)

    def test_package_validator_handles_native_stderr_without_losing_exit_code(self) -> None:
        helper = re.search(
            r"(?ms)^function Invoke-NativeChecked\b.*?(?=^try \{)",
            PACKAGE_VALIDATOR,
        )
        self.assertIsNotNone(
            helper,
            "package validator must centralize native command handling",
        )
        helper_text = helper.group(0)
        self.assertIn("2>&1", helper_text)
        self.assertRegex(helper_text, r"\$nativeExitCode\s*=\s*\$LASTEXITCODE")
        self.assertRegex(helper_text, r"if\s*\(\s*\$nativeExitCode\s*-ne\s*0\s*\)")
        self.assertIn("Invoke-NativeChecked -FilePath $python.Source", PACKAGE_VALIDATOR)

    def test_package_validator_replays_native_error_records_as_messages(self) -> None:
        helper = re.search(
            r"(?ms)^function Invoke-NativeChecked\b.*?(?=^try \{)",
            PACKAGE_VALIDATOR,
        )
        self.assertIsNotNone(helper, "native command helper is required")
        helper_text = helper.group(0)
        self.assertIn("System.Management.Automation.ErrorRecord", helper_text)
        self.assertRegex(helper_text, r"\$item\.Exception\.Message")
        self.assertRegex(
            helper_text,
            r"if\s*\(\s*-not\s+\[string\]::IsNullOrEmpty\(\$message\)\s*\)",
        )
        self.assertNotIn("$message = $item.ToString()", helper_text)
        self.assertIn("Write-Output ([string]$message)", helper_text)


if __name__ == "__main__":
    unittest.main()
