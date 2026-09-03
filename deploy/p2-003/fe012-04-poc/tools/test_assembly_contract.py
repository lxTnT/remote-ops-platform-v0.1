#!/usr/bin/env python3
"""Fast, red-capable tests for the FE012-04H POC assembly contract.

These tests intentionally inspect the package inputs rather than starting
Docker.  They are the quick gate that catches package assembly defects
before a candidate package is built.  The runtime Compose smoke test remains
the authoritative executable gate when Docker is available.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "scripts/guacamole-entrypoint.sh").read_text(encoding="utf-8")
COMMON = (ROOT / "scripts/common.sh").read_text(encoding="utf-8")
PREPARE = (ROOT / "scripts/prepare.sh").read_text(encoding="utf-8")
AUDIT_FAULT_ARM = (ROOT / "scripts/arm-audit-fault.sh").read_text(encoding="utf-8")
PREFLIGHT = (ROOT / "scripts/preflight.sh").read_text(encoding="utf-8")
VALIDATE = (ROOT / "scripts/validate.sh").read_text(encoding="utf-8")
REST_SMOKE = (ROOT / "scripts/smoke-rest-tree.sh").read_text(encoding="utf-8")
DEPLOY = (ROOT / "scripts/deploy.sh").read_text(encoding="utf-8")
RUNTIME_INGRESS = (
    ROOT / "scripts/assert-runtime-ingress.sh"
).read_text(encoding="utf-8") if (ROOT / "scripts/assert-runtime-ingress.sh").is_file() else ""
RUNTIME_ASSEMBLY = (
    ROOT / "scripts/smoke-runtime-assembly.sh"
).read_text(encoding="utf-8") if (ROOT / "scripts/smoke-runtime-assembly.sh").is_file() else ""
PACKAGE_RUNTIME_GATE = (
    ROOT / "tools/validate-package-runtime.ps1"
).read_text(encoding="utf-8") if (ROOT / "tools/validate-package-runtime.ps1").is_file() else ""
GUACD_MOUNT_VALIDATOR = (
    ROOT / "tools/validate_guacd_mounts.py"
).read_text(encoding="utf-8") if (ROOT / "tools/validate_guacd_mounts.py").is_file() else ""
PACKAGE_VALIDATOR = (ROOT / "tools/validate-poc-package.ps1").read_text(encoding="utf-8")
BUILDER = (ROOT / "tools/build-poc-package.ps1").read_text(encoding="utf-8")
COMPANION_DOCKERFILE = (ROOT / "companion/Dockerfile").read_text(encoding="utf-8")
PYTHON_VALIDATOR = (ROOT / "validator/fe012_04_validator.py").read_text(encoding="utf-8")
RUNBOOK = (ROOT / "COMPANY-POC-RUNBOOK.md").read_text(encoding="utf-8")
COMPANY_PROMPT = (
    ROOT / "COMPANY-AI-EXECUTION-PROMPT.md"
).read_text(encoding="utf-8") if (ROOT / "COMPANY-AI-EXECUTION-PROMPT.md").is_file() else ""
REPORT_TEMPLATE = (ROOT / "templates/POC-12-FIELDS.template.md").read_text(encoding="utf-8")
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

sys.path.insert(0, str(ROOT / "validator"))
from fe012_04_validator import ValidationError, validate_catalog_contract, validate_compose


def service_block(name: str) -> str:
    """Return the YAML block for one top-level Compose service."""

    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [a-z][a-z0-9-]*:\n|^secrets:\n)",
        COMPOSE,
    )
    if match is None:
        raise AssertionError(f"Compose service is missing: {name}")
    return match.group("body")


def network_block(name: str) -> str:
    """Return one top-level Compose network definition."""

    networks = COMPOSE.split("\nnetworks:\n", maxsplit=1)
    if len(networks) != 2:
        raise AssertionError("Compose top-level networks block is missing")
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [a-z][a-z0-9-]*:\n|\Z)",
        networks[1],
    )
    if match is None:
        raise AssertionError(f"Compose network is missing: {name}")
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
    def test_browser_ingresses_are_non_internal_and_single_member(self) -> None:
        for service in ("companion", "guacamole"):
            network_name = f"fe012-04-poc-{service}-ingress"
            ingress = network_block(network_name)
            self.assertNotRegex(ingress, r"(?m)^\s+internal:\s*true\s*$")
            self.assertIn('com.docker.network.bridge.enable_ip_masquerade: "false"', ingress)
            self.assertIn('com.docker.network.bridge.enable_icc: "false"', ingress)
            members = {
                name
                for name in ("mysql", "guacd", "companion", "guacamole")
                if f"- {network_name}" in service_block(name)
            }
            self.assertEqual({service}, members)

    def test_runtime_ingress_gate_owns_ports_before_rest_smoke(self) -> None:
        self.assertTrue(RUNTIME_INGRESS, "runtime ingress ownership gate is required")
        for marker in (
            "compose ps -q companion",
            "compose ps -q guacamole",
            ".NetworkSettings.Ports",
            "127.0.0.1",
            "remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress",
            "remote-ops-fe012-04-poc-v0-5-5-rc3-guacamole-ingress",
        ):
            self.assertIn(marker, RUNTIME_INGRESS)
        ingress_marker = "assert-runtime-ingress.sh"
        rest_marker = "smoke-rest-tree.sh"
        self.assertIn(ingress_marker, VALIDATE)
        self.assertLess(VALIDATE.index(ingress_marker), VALIDATE.index(rest_marker))

    def test_deploy_force_recreates_exact_services(self) -> None:
        self.assertRegex(
            DEPLOY,
            r"compose\s+up\s+-d\s+--force-recreate\s+mysql\s+guacd\s+companion\s+guacamole",
        )

    def test_runtime_ingress_gate_is_packaged_and_validated(self) -> None:
        marker = "scripts/assert-runtime-ingress.sh"
        for label, text in (
            ("builder", BUILDER),
            ("PowerShell package validator", PACKAGE_VALIDATOR),
            ("Python package validator", PYTHON_VALIDATOR),
        ):
            self.assertIn(marker, text, f"{label} must include the runtime ingress gate")

    def test_runbook_and_template_use_only_file_transfer_company_fields(self) -> None:
        self.assertTrue(COMPANY_PROMPT, "versioned company AI execution prompt is required")
        file_transfer_fields = (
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
        for field in file_transfer_fields:
            for label, text in (
                ("report template", REPORT_TEMPLATE),
                ("company AI prompt", COMPANY_PROMPT),
            ):
                self.assertIn(field, text, f"{label} is missing {field}")
        for stale_field in ("OWNER_CONNECT", "SAME_CONNECTION", "HANDOFF_COUNT"):
            self.assertNotIn(stale_field, RUNBOOK + REPORT_TEMPLATE + COMPANY_PROMPT)

    def test_foreign_stream_vector_is_in_company_contract(self) -> None:
        for label, text in (
            ("runbook", RUNBOOK),
            ("company AI prompt", COMPANY_PROMPT),
            ("report template", REPORT_TEMPLATE),
        ):
            for marker in ("audio", "clipboard"):
                self.assertIn(marker, text, f"{label} is missing foreign-stream marker {marker}")
        self.assertIn("未注册流", COMPANY_PROMPT)
        self.assertIn("FILE_TRANSFER_STREAM_NOT_STARTED", COMPANY_PROMPT)
        self.assertIn("client/server", COMPANY_PROMPT)
        self.assertIn("FILE_TRANSFER_STREAM_NOT_STARTED", RUNBOOK)

    def test_guacamole_has_explicit_database_network_and_mysql_has_no_host_port(self) -> None:
        mysql = service_block("mysql")
        guacamole = service_block("guacamole")
        self.assertIn("- fe012-04-poc-db", mysql)
        self.assertIn("- fe012-04-poc-db", guacamole)
        self.assertNotRegex(mysql, r"(?m)^\s+ports:\s*$")
        self.assertNotIn("-ingress", mysql)
        self.assertNotIn("fe012-04-poc-rdp-egress", mysql)

    def test_guacamole_wrapper_translates_mysql_password_file_fail_closed(self) -> None:
        self.assertIn("/run/secrets/mysql_password", ENTRYPOINT)
        self.assertRegex(ENTRYPOINT, r"(?m)^export MYSQL_PASSWORD=")
        self.assertRegex(ENTRYPOINT, r"(?m)(unset|MYSQL_PASSWORD_FILE)")
        self.assertRegex(ENTRYPOINT, r"(?i)(newline|line|control)")

    def test_audit_fault_control_is_narrow_atomic_and_unarmed_by_default(self) -> None:
        self.assertIn("FE012_04_POC_AUDIT_FAULT_HOST_PATH", COMPOSE + COMMON + PREPARE)
        self.assertIn("target: /poc-runtime/audit-fault", COMPOSE)
        self.assertIn("REMOTE_OPS_FE01204_POC_AUDIT_FAULT_GENERATION", COMPOSE + ENTRYPOINT)
        self.assertIn("read_only: true", COMPOSE)
        for marker in ("mktemp", "mv -f", "printf '%s'", "restricted ASCII", "must run as root"):
            self.assertIn(marker, AUDIT_FAULT_ARM)
        self.assertIn("scripts/arm-audit-fault.sh", BUILDER + PACKAGE_VALIDATOR + PYTHON_VALIDATOR)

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
        self.assertIn("remote-ops-fe012-04-poc-v0-5-5-rc3-mysql-data", COMPOSE)

    def test_guacd_home_tmpfs_preserves_the_container_hardening_boundary(self) -> None:
        guacd = service_block("guacd")
        self.assertEqual(1, guacd.count("target: /home/guacd"))
        self.assertEqual(2, guacd.count("mode: 01777"))
        self.assertNotRegex(guacd, r"(?m)^    tmpfs:\s*$")
        self.assertRegex(
            guacd,
            r"(?ms)^    volumes:\n"
            r"\s+- type: tmpfs\n\s+target: /tmp\n\s+tmpfs:\n\s+mode: 01777\n"
            r"\s+- type: tmpfs\n\s+target: /home/guacd\n\s+tmpfs:\n\s+mode: 01777\n",
        )
        self.assertRegex(guacd, r"(?m)^    read_only:\s*true\s*$")
        self.assertRegex(guacd, r"(?ms)^    cap_drop:\n\s+- ALL\n")
        self.assertIn("- no-new-privileges:true", guacd)
        self.assertIn("target: /transfer", guacd)
        self.assertNotRegex(guacd, r"(?m)^\s*(?:source:|target:)\s*/home/?\s*$")

    def test_rdpdr_download_directory_is_provisioned_and_preflighted(self) -> None:
        self.assertIn('ensure_download_directory()', PREPARE)
        self.assertIn('install -d -m 0750 "${download}"', PREPARE)
        self.assertIn('ensure_download_directory "${lease}"', PREPARE)
        self.assertIn('ensure_download_directory "${lease_path}"', PREPARE)
        self.assertIn('lease Download directory is a symlink', PREPARE)
        self.assertIn('lease Download directory is missing or not a real directory', PREFLIGHT)
        self.assertIn('"${download_directory}"', PREFLIGHT)

    def test_guacd_home_and_hardening_mutations_fail_closed(self) -> None:
        schema = ROOT / "schema/guacamole-auth-jdbc-mysql-1.6.0.sql"
        entrypoint = ROOT / "scripts/guacamole-entrypoint.sh"
        tls_hook = ROOT / "scripts/tomcat-tls-entrypoint.sh"

        def assert_rejected(mutated: str) -> None:
            with tempfile.TemporaryDirectory(prefix="fe012-04-compose-test-") as temporary:
                temporary_root = Path(temporary)
                compose_path = temporary_root / "docker-compose.yml"
                compose_path.write_text(mutated, encoding="utf-8", newline="")
                (temporary_root / "schema").mkdir()
                (temporary_root / "scripts").mkdir()
                shutil.copy2(schema, temporary_root / "schema" / schema.name)
                shutil.copy2(entrypoint, temporary_root / "scripts" / entrypoint.name)
                shutil.copy2(tls_hook, temporary_root / "scripts" / tls_hook.name)
                with self.assertRaises(ValidationError):
                    validate_compose(compose_path)

        short_syntax = COMPOSE.replace(
            "    volumes:\n      - type: tmpfs\n        target: /tmp\n"
            "        tmpfs:\n          mode: 01777\n"
            "      - type: tmpfs\n        target: /home/guacd\n"
            "        tmpfs:\n          mode: 01777\n",
            "    tmpfs:\n      - /tmp\n      - /home/guacd\n    volumes:\n",
            1,
        )
        assert_rejected(short_syntax)
        assert_rejected(COMPOSE.replace(
            "        target: /home/guacd\n",
            "        target: /home/guacd\n        target: /home/guacd\n",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "        target: /home/guacd\n        tmpfs:\n          mode: 01777\n",
            "        target: /home/guacd\n",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "          mode: 01777\n",
            "          mode: 0755\n",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "          mode: 01777\n",
            "          mode: 01777\n          size: 1m\n",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "        target: /home/guacd\n",
            "        target: /home\n",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "      - type: tmpfs\n        target: /home/guacd\n",
            "      - type: tmpfs\n        source: /host/home\n        target: /home/guacd\n",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "${FE012_04_POC_TRANSFER_ROOT_HOST_PATH:?set FE012_04_POC_TRANSFER_ROOT_HOST_PATH}",
            "${FE012_04_POC_RUNTIME_ROOT_HOST_PATH:?set FE012_04_POC_RUNTIME_ROOT_HOST_PATH}",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "        source: ${FE012_04_POC_TRANSFER_ROOT_HOST_PATH:?set FE012_04_POC_TRANSFER_ROOT_HOST_PATH}\n"
            "        target: /transfer\n"
            "        read_only: false\n"
            "        bind:\n"
            "          create_host_path: false\n",
            "        source: ${FE012_04_POC_TRANSFER_ROOT_HOST_PATH:?set FE012_04_POC_TRANSFER_ROOT_HOST_PATH}\n"
            "        target: /transfer\n"
            "        read_only: false\n"
            "        bind:\n"
            "          create_host_path: true\n",
        ))
        assert_rejected(COMPOSE.replace(
            "    read_only: true\n    cap_drop:",
            "    cap_drop:",
            1,
        ))
        assert_rejected(COMPOSE.replace(
            "    cap_drop:\n      - ALL\n    security_opt:\n      - no-new-privileges:true\n",
            "    security_opt:\n      - no-new-privileges:true\n",
            1,
        ))

    def test_companion_has_one_deterministic_internal_hostname_path(self) -> None:
        companion = service_block("companion")
        guacamole = service_block("guacamole")
        self.assertIn("- fe012-04-poc-extension-control", companion)
        self.assertIn("- fe012-04-poc-companion-ingress", companion)
        self.assertNotIn("- fe012-04-poc-guacamole-ingress", companion)
        self.assertIn("- fe012-04-poc-guacamole-ingress", guacamole)
        self.assertNotIn("- fe012-04-poc-companion-ingress", guacamole)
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

    def test_package_validator_disables_python_bytecode_side_effects(self) -> None:
        self.assertGreaterEqual(
            PACKAGE_VALIDATOR.count("'-B'"),
            4,
            "every bundled Python validation command must avoid creating __pycache__",
        )

    def test_validate_runs_runtime_assembly_before_rest_tree(self) -> None:
        runtime_marker = "smoke-runtime-assembly.sh"
        rest_marker = "smoke-rest-tree.sh"
        self.assertIn(runtime_marker, VALIDATE)
        self.assertIn(rest_marker, VALIDATE)
        self.assertLess(VALIDATE.index(runtime_marker), VALIDATE.index(rest_marker))

    def test_runtime_assembly_checks_services_schema_and_jdbc_errors(self) -> None:
        self.assertTrue(RUNTIME_ASSEMBLY, "runtime assembly smoke script is required")
        for service in ("mysql", "guacd", "guacamole", "companion"):
            self.assertRegex(
                RUNTIME_ASSEMBLY,
                rf"(?m)\b{service}\b",
                f"runtime assembly must check the {service} service",
            )
        self.assertIn("/run/secrets/mysql_root_password", RUNTIME_ASSEMBLY)
        self.assertIn("information_schema.tables", RUNTIME_ASSEMBLY)
        self.assertRegex(RUNTIME_ASSEMBLY, r"(?m)\b23\b")
        self.assertRegex(
            RUNTIME_ASSEMBLY,
            re.compile(r"grep\s+-Eiq.*(?:JDBC|SQLException|database|schema)", re.I | re.S),
        )

    def test_runtime_assembly_proves_guacamole_to_mysql_dns_and_tcp(self) -> None:
        self.assertIn("compose exec -T guacamole", RUNTIME_ASSEMBLY)
        self.assertRegex(RUNTIME_ASSEMBLY, r"getent\s+hosts\s+mysql")
        self.assertRegex(RUNTIME_ASSEMBLY, r"timeout\s+5\s+/usr/bin/bash")
        self.assertIn("/dev/tcp/mysql/3306", RUNTIME_ASSEMBLY)
        self.assertIn("network.error", RUNTIME_ASSEMBLY)

    def test_runtime_assembly_validates_guacd_mounts_and_hardening(self) -> None:
        self.assertIn("compose ps -q guacd", RUNTIME_ASSEMBLY)
        self.assertIn("docker inspect", RUNTIME_ASSEMBLY)
        self.assertIn("guacd.inspect.json", RUNTIME_ASSEMBLY)
        self.assertIn("validate_guacd_mounts.py", RUNTIME_ASSEMBLY)
        self.assertIn("/home/guacd", GUACD_MOUNT_VALIDATOR)
        self.assertIn("ReadonlyRootfs", GUACD_MOUNT_VALIDATOR)
        self.assertIn("CapDrop", GUACD_MOUNT_VALIDATOR)
        self.assertIn("SecurityOpt", GUACD_MOUNT_VALIDATOR)
        for marker in (
            "FE012_04_POC_TRANSFER_ROOT_HOST_PATH",
            "--transfer-source",
            "--expected-network",
            "remote-ops-fe012-04-poc-v0-5-5-rc3-guac-backend",
            "remote-ops-fe012-04-poc-v0-5-5-rc3-rdp-egress",
            "NetworkSettings",
        ):
            self.assertIn(marker, RUNTIME_ASSEMBLY + GUACD_MOUNT_VALIDATOR)

    def test_guacd_mount_validator_is_packaged_and_validated(self) -> None:
        for label, text in (
            ("builder", BUILDER),
            ("PowerShell package validator", PACKAGE_VALIDATOR),
            ("Python package validator", PYTHON_VALIDATOR),
        ):
            self.assertIn(
                "tools/validate_guacd_mounts.py",
                text,
                f"{label} must include the guacd mount validator",
            )

    def test_runtime_assembly_fails_closed_without_printing_captured_logs_or_secret(self) -> None:
        self.assertTrue(RUNTIME_ASSEMBLY, "runtime assembly smoke script is required")
        self.assertRegex(RUNTIME_ASSEMBLY, r"(?m)\bfail\s+['\"]")
        self.assertRegex(RUNTIME_ASSEMBLY, r"(?m)\bmktemp\b")
        self.assertNotRegex(
            RUNTIME_ASSEMBLY,
            r"(?m)^\s*(?:cat|printf|echo)\s+[^\n]*(?:mysql_root_password|guacamole_log|db_error)",
        )

    def test_daemon_unavailable_emits_runtime_pending_before_failure(self) -> None:
        marker = "LOCAL_RUNTIME_PENDING=PENDING"
        daemon_reason = "Docker daemon is not accessible"
        self.assertIn(marker, COMMON)
        self.assertIn(daemon_reason, COMMON)
        self.assertLess(COMMON.index(marker), COMMON.index(daemon_reason))

    def test_package_contract_includes_runtime_assembly_smoke(self) -> None:
        marker = "scripts/smoke-runtime-assembly.sh"
        for label, text in (
            ("builder", BUILDER),
            ("PowerShell package validator", PACKAGE_VALIDATOR),
            ("Python package validator", PYTHON_VALIDATOR),
        ):
            self.assertIn(marker, text, f"{label} must include the runtime assembly smoke script")

    def test_candidate_zip_runtime_gate_is_mandatory_and_uses_real_package_runtime(self) -> None:
        self.assertTrue(PACKAGE_RUNTIME_GATE, "candidate ZIP runtime gate is required")
        for marker in (
            "Expand-Archive",
            "images\\remote-ops-fe012-04-poc-images.tar",
            "docker load",
            "docker compose",
            "guacd",
            "--no-deps",
            "docker inspect",
            "validate_guacd_mounts.py",
            "finally",
            "cleanup",
        ):
            self.assertIn(marker, PACKAGE_RUNTIME_GATE)
        self.assertIn("validate-package-runtime.ps1", BUILDER)
        self.assertIn("validate-package-runtime.ps1", PACKAGE_VALIDATOR)
        self.assertIn("tools/validate-package-runtime.ps1", PYTHON_VALIDATOR)
        self.assertNotRegex(PACKAGE_RUNTIME_GATE, r"(?i)SKIP|PENDING")
        self.assertIn("Write-Utf8Lf $inspectPath", PACKAGE_RUNTIME_GATE)
        self.assertNotIn("1> $inspectPath", PACKAGE_RUNTIME_GATE)

    def test_candidate_zip_runtime_gate_rejects_missing_daemon_and_cleanup_residue(self) -> None:
        self.assertTrue(PACKAGE_RUNTIME_GATE, "candidate ZIP runtime gate is required")
        self.assertRegex(PACKAGE_RUNTIME_GATE, r"(?i)docker\s+info")
        self.assertRegex(PACKAGE_RUNTIME_GATE, r"(?i)docker\s+compose\s+version")
        self.assertRegex(PACKAGE_RUNTIME_GATE, r"(?i)remove-orphans")
        self.assertRegex(PACKAGE_RUNTIME_GATE, r"(?i)residual|residue|leftover|remaining")

    def test_guacd_runtime_gate_proves_uid1000_write_and_cleanup_for_both_tmpfs(self) -> None:
        for marker in ("--user", "1000:1000", "stat", "create", "remove", "/tmp", "/home/guacd"):
            self.assertIn(marker, PACKAGE_RUNTIME_GATE)
        for marker in ("--user", "1000:1000", "stat", "create", "remove", "/tmp", "/home/guacd"):
            self.assertIn(marker, RUNTIME_ASSEMBLY)

    def test_windows_runtime_gate_uses_single_line_shell_probe_before_exec(self) -> None:
        invoke_probe = "'/bin/sh', '-c', $guacdWriteProbe"
        for marker in ("$guacdWriteProbe = 'set -eu;", invoke_probe):
            self.assertIn(marker, PACKAGE_RUNTIME_GATE)
        self.assertNotIn("@'\nset -eu", PACKAGE_RUNTIME_GATE)
        self.assertNotIn("'cp', $guacdWriteProbePath", PACKAGE_RUNTIME_GATE)

    def test_builder_uses_local_stable_repo_digest_refs_for_build_images(self) -> None:
        maven_digest = re.search(r"\$mavenDigest = '(sha256:[0-9a-f]{64})'", BUILDER)
        python_digest = re.search(r"\$pythonDigest = '(sha256:[0-9a-f]{64})'", BUILDER)
        self.assertIsNotNone(maven_digest)
        self.assertIsNotNone(python_digest)
        self.assertIn('$mavenImage = "maven@$mavenDigest"', BUILDER)
        self.assertIn(
            '$mavenImageRecord = "maven:3.9-eclipse-temurin-8@$mavenDigest"', BUILDER
        )
        self.assertIn('$pythonImage = "python@$pythonDigest"', BUILDER)
        self.assertIn(
            '$pythonImageRecord = "python:3.12-alpine@$pythonDigest"', BUILDER
        )
        self.assertIn('"maven-image=$mavenImageRecord"', BUILDER)
        self.assertIn('"python-image=$pythonImageRecord"', BUILDER)
        self.assertIn("'--build-arg', \"PYTHON_BASE_IMAGE=$pythonImage\"", BUILDER)
        self.assertRegex(
            COMPANION_DOCKERFILE,
            rf"(?m)^ARG PYTHON_BASE_IMAGE=python@{re.escape(python_digest.group(1))}$",
        )
        self.assertIn("FROM ${PYTHON_BASE_IMAGE}", COMPANION_DOCKERFILE)

    def test_runtime_cleanup_aggregates_independent_checks_and_retains_diagnostics(self) -> None:
        self.assertTrue(PACKAGE_RUNTIME_GATE, "candidate ZIP runtime gate is required")
        cleanup_start = PACKAGE_RUNTIME_GATE.index("finally")
        cleanup = PACKAGE_RUNTIME_GATE[cleanup_start:]
        down = cleanup.index("candidate runtime cleanup")
        containers = cleanup.index("candidate container residue check")
        networks = cleanup.index("Assert-NetworkAbsent -Docker $docker -NetworkName $network")
        self.assertLess(down, containers)
        self.assertLess(containers, networks)
        self.assertIn("function Assert-NetworkAbsent", PACKAGE_RUNTIME_GATE)
        self.assertIn("function Reduce-DiagnosticStage", PACKAGE_RUNTIME_GATE)
        self.assertIn("diagnostic stage reduction", cleanup)
        self.assertGreaterEqual(cleanup.count("cleanupErrors.Add"), 3)
        self.assertIn("RUNTIME_GATE_DIAGNOSTIC_STAGE=", cleanup)
        self.assertRegex(cleanup, r"\$cleanupErrors\.Count\s+-eq\s+0")
        stage_delete = cleanup.rfind("Remove-Item -LiteralPath $stage")
        self.assertGreater(stage_delete, cleanup.index("$cleanupErrors.Count -eq 0"))

    def test_builder_runtime_failure_cleans_candidate_before_formal_promotion(self) -> None:
        self.assertIn("$candidateZipPath", BUILDER)
        self.assertIn("$candidateShaPath", BUILDER)
        runtime_gate = BUILDER.index("-PackagePath $candidateZipPath")
        promotion = BUILDER.index("Move-Item -LiteralPath $candidateZipPath")
        self.assertLess(runtime_gate, promotion)
        self.assertLess(BUILDER.rfind("Assert-CleanTree"), promotion)
        self.assertIn("Move-Item -LiteralPath $candidateShaPath", BUILDER)
        self.assertRegex(
            BUILDER,
            r"(?s)finally\s*\{.*?Remove-Item -LiteralPath \$candidateZipPath.*?Remove-Item -LiteralPath \$candidateShaPath",
        )
        self.assertIn("$formalZipCreated", BUILDER)
        self.assertIn("$formalShaCreated", BUILDER)

    def test_catalog_security_contract_is_fixed_and_mutation_safe(self) -> None:
        security_line = "connection.poc-connection.parameter.security=nla"
        ignore_cert_line = "connection.poc-connection.parameter.ignore-cert=true"
        port_line = "connection.poc-connection.parameter.port=3389"
        self.assertEqual(1, PREPARE.count("printf '" + security_line + "\\n'"))
        self.assertEqual(1, PREPARE.count("printf '" + ignore_cert_line + "\\n'"))
        self.assertEqual(1, PREPARE.count("printf '" + port_line + "\\n'"))
        self.assertIn("security_count=", PREFLIGHT)
        self.assertIn("ignore_cert_count=", PREFLIGHT)
        self.assertIn("port_count=", PREFLIGHT)
        self.assertIn(security_line, PREFLIGHT)
        self.assertIn(ignore_cert_line, PREFLIGHT)
        self.assertIn(port_line, PREFLIGHT)
        valid = "\n".join(
            [
                "connection.poc-connection.protocol=rdp",
                security_line,
                ignore_cert_line,
                port_line,
                "connection.poc-connection.parameter.guacd-host=guacd",
            ]
        )
        validate_catalog_contract(valid)
        for mutated in (
            valid.replace(security_line + "\n", ""),
            valid.replace(security_line, "connection.poc-connection.parameter.security=rdp"),
            valid + "\n" + security_line,
            valid.replace(ignore_cert_line + "\n", ""),
            valid.replace(ignore_cert_line, "connection.poc-connection.parameter.ignore-cert=false"),
            valid + "\n" + ignore_cert_line,
            valid.replace(port_line + "\n", ""),
            valid.replace(port_line, "connection.poc-connection.parameter.port=3389\n" + port_line),
            valid.replace(port_line, "connection.poc-connection.parameter.port=3380"),
        ):
            with self.assertRaises(ValidationError):
                validate_catalog_contract(mutated)

    def test_runbook_cleanup_uses_versioned_v055rc3_resources(self) -> None:
        self.assertIn("remote-ops-fe012-04-poc-v0-5-5-rc3", RUNBOOK)
        stale_compose_project = "remote-ops-fe012-04-poc-v0-5-" + "4"
        self.assertNotIn(stale_compose_project, RUNBOOK)
        self.assertNotIn(
            "只操作显式 `remote-ops-fe012-04-poc` Compose 资源",
            RUNBOOK,
        )


if __name__ == "__main__":
    unittest.main()
