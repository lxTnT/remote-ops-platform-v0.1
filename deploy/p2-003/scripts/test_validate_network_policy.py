"""Synthetic behavior matrix; Linux cases use private fixtures and a fake Docker.

No test accesses a business daemon. Real network acceptance is a separate,
fixed-commit, read-only company window documented in the execution evidence.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location(
    "network_policy", HERE / "validate-network-policy.py"
)
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)
CANARY = "SYNTHETIC_PRIVATE_DIAGNOSTIC_CANARY"
EXPECTED_ALIASES = {
    "app-db",
    "gateway-db",
    "guac-backend",
    "remote-ops-control",
    "guac-extension-control",
    "api-ingress",
    "gateway-ingress",
    "operator-ingress",
    "frontend-ingress",
    "feishu-egress",
    "rdp-egress",
    "proxmox-egress",
}
EXPECTED_POLICIES = {
    "guac-extension-control": (True, {}),
    **{
        alias: (
            False,
            {
                "com.docker.network.bridge.enable_ip_masquerade": "false",
                "com.docker.network.bridge.enable_icc": "false",
            },
        )
        for alias in [
            "api-ingress",
            "gateway-ingress",
            "operator-ingress",
            "frontend-ingress",
        ]
    },
    **{
        alias: (
            False,
            {
                "com.docker.network.bridge.enable_ip_masquerade": "true",
                "com.docker.network.bridge.enable_icc": "false",
            },
        )
        for alias in ["feishu-egress", "rdp-egress", "proxmox-egress"]
    },
}


def fixture(*, external=True, frontend=True):
    policies = EXPECTED_POLICIES
    networks, objects = {}, {}
    for index, alias in enumerate(sorted(EXPECTED_ALIASES)):
        if alias == "frontend-ingress" and not frontend:
            continue
        internal, options = policies.get(alias, (True, {}))
        name = "fixture_" + alias
        networks[alias] = {"name": name, "external": external}
        if not external:
            networks[alias].update(
                internal=internal, driver_opts=copy.deepcopy(options)
            )
        objects[name] = [
            {
                "Id": f"{index + 1:064x}",
                "Name": name,
                "Driver": "bridge",
                "Scope": "local",
                "Internal": internal,
                "Options": copy.deepcopy(options),
            }
        ]
    # The H integration below separately covers exact service membership.
    services = {"reference-fixture": {"networks": {n: {} for n in networks}}}
    return {"networks": networks, "services": services}, objects


class PolicyMatrix(unittest.TestCase):
    def check(self, config, objects, *, frontend=True):
        return M.validate(
            config,
            frontend_enabled=frontend,
            inspect=lambda name: copy.deepcopy(objects[name]),
        )

    def rejected(self, config, objects, reason=None, *, frontend=True):
        with self.assertRaises(M.Rejected) as error:
            self.check(config, objects, frontend=frontend)
        if reason:
            self.assertEqual(error.exception.reason, reason)

    def test_external_correct_and_two_exact_name_samples(self):
        config, objects = fixture()
        calls = []

        def inspect(name):
            calls.append(name)
            return copy.deepcopy(objects[name])

        value = M.validate(config, frontend_enabled=True, inspect=inspect)
        self.assertEqual(value["policy_count"], 8)
        self.assertEqual(value["external_count"], 12)
        self.assertEqual(calls, list(objects) * 2)
        self.assertEqual(value["samples"][0], value["samples"][1])

    def test_managed_correct_does_not_inspect_even_before_installation(self):
        config, _ = fixture(external=False)
        result = M.validate(
            config,
            frontend_enabled=True,
            inspect=lambda _: self.fail(
                "managed install must not inspect nonexistent networks"
            ),
        )
        self.assertEqual(result["external_count"], 0)

    def test_managed_and_external_mixed(self):
        config, objects = fixture()
        managed, _ = fixture(external=False)
        for alias in list(config["networks"])[::2]:
            config["networks"][alias] = managed["networks"][alias]
        self.assertEqual(self.check(config, objects)["external_count"], 6)

    def test_frontend_disabled_does_not_create_a_requirement(self):
        config, objects = fixture(frontend=False)
        self.assertEqual(self.check(config, objects, frontend=False)["policy_count"], 7)
        self.rejected(config, objects, "NETWORK_REFERENCE_MISSING", frontend=True)

    def test_policy_negative_matrix_each_class_and_each_checked_option(self):
        for external in [False, True]:
            for alias, (internal, options) in EXPECTED_POLICIES.items():
                for key, value in [("Internal", not internal)] + [
                    (k, "false" if v == "true" else "true") for k, v in options.items()
                ]:
                    with self.subTest(external=external, alias=alias, key=key):
                        config, objects = fixture(external=external)
                        row = (
                            objects[config["networks"][alias]["name"]][0]
                            if external
                            else config["networks"][alias]
                        )
                        if key == "Internal":
                            row["Internal" if external else "internal"] = value
                        else:
                            row["Options" if external else "driver_opts"][key] = value
                        self.rejected(config, objects)

    def test_options_missing_null_bad_type_or_noncanonical_value(self):
        for external in [False, True]:
            for value in [None, True, False, 0, "FALSE", "", {}, []]:
                config, objects = fixture(external=external)
                alias = "proxmox-egress"
                row = (
                    objects[config["networks"][alias]["name"]][0]
                    if external
                    else config["networks"][alias]
                )
                row["Options" if external else "driver_opts"][M.ICC] = value
                with self.subTest(external=external, value=value):
                    self.rejected(config, objects, "NETWORK_OPTION_MISSING_OR_INVALID")
            config, objects = fixture(external=external)
            row = (
                objects[config["networks"][alias]["name"]][0]
                if external
                else config["networks"][alias]
            )
            del row["Options" if external else "driver_opts"][M.MASQUERADE]
            self.rejected(config, objects, "NETWORK_OPTION_MISSING_OR_INVALID")

    def test_external_declarations_cannot_substitute_for_physical_policy(self):
        config, objects = fixture()
        row = config["networks"]["proxmox-egress"]
        row.update(internal=False, driver_opts={M.MASQUERADE: "true", M.ICC: "false"})
        objects[row["name"]][0]["Options"][M.ICC] = "true"
        self.rejected(config, objects, "NETWORK_OPTION_MISMATCH")

    def test_inspect_missing_multiple_or_bad_object_types(self):
        for value in [None, {}, [], [None], ["private"], [{}, {}]]:
            config, objects = fixture()
            objects[next(iter(objects))] = value
            with self.subTest(value=value):
                self.rejected(config, objects, "NETWORK_INSPECT_OBJECT_INVALID")

    def test_inspect_identity_and_fields_matrix(self):
        cases = [
            ("Id", None),
            ("Id", "a" * 12),
            ("Id", "G" * 64),
            ("Id", 0),
            ("Name", CANARY),
            ("Name", None),
            ("Driver", "overlay"),
            ("Scope", "swarm"),
            ("Driver", None),
            ("Scope", 0),
            ("Internal", None),
            ("Internal", "true"),
            ("Internal", 1),
            ("Options", None),
            ("Options", []),
        ]
        for key, value in cases:
            config, objects = fixture()
            objects[next(iter(objects))][0][key] = value
            with self.subTest(key=key, value=value):
                self.rejected(config, objects)

    def test_compose_identity_reference_and_types_matrix(self):
        cases = [
            ("external", "true"),
            ("external", None),
            ("name", None),
            ("name", ""),
            ("name", "-option"),
            ("name", "bad\nname"),
            ("name", 0),
        ]
        for key, value in cases:
            config, objects = fixture()
            config["networks"]["api-ingress"][key] = value
            with self.subTest(key=key, value=value):
                self.rejected(config, objects)
        config, objects = fixture()
        del config["networks"]["proxmox-egress"]
        self.rejected(config, objects, "NETWORK_REFERENCE_MISSING")
        config, objects = fixture()
        del config["services"]["reference-fixture"]["networks"]["proxmox-egress"]
        self.rejected(config, objects, "NETWORK_REFERENCE_MISSING")
        for value in [None, [], "private"]:
            config, objects = fixture()
            config["services"]["reference-fixture"]["networks"] = value
            self.rejected(config, objects, "NETWORK_COMPOSE_INVALID")
        config, objects = fixture()
        config["services"]["reference-fixture"]["networks"]["proxmox-egress"] = True
        self.rejected(config, objects, "NETWORK_REFERENCE_MISSING")

    def test_role_collision_by_physical_id_or_resolved_name(self):
        config, objects = fixture()
        names = list(objects)
        objects[names[1]][0]["Id"] = objects[names[0]][0]["Id"]
        self.rejected(config, objects, "NETWORK_ROLE_COLLISION")
        config, objects = fixture()
        config["networks"]["gateway-db"]["name"] = config["networks"]["app-db"]["name"]
        self.rejected(config, objects, "NETWORK_ROLE_COLLISION")

    def test_two_sample_identity_or_policy_changes_fail(self):
        for key, value in [
            ("Id", "f" * 64),
            ("Name", CANARY),
            ("Driver", "overlay"),
            ("Scope", "swarm"),
            ("Internal", True),
            (M.ICC, "true"),
            (M.MASQUERADE, "false"),
        ]:
            config, objects = fixture()
            name = config["networks"]["proxmox-egress"]["name"]
            calls = {}

            def inspect(n):
                calls[n] = calls.get(n, 0) + 1
                row = copy.deepcopy(objects[n])
                if n == name and calls[n] == 2:
                    if key in [M.ICC, M.MASQUERADE]:
                        row[0]["Options"][key] = value
                    else:
                        row[0][key] = value
                return row

            with self.subTest(key=key), self.assertRaises(M.Rejected):
                M.validate(config, frontend_enabled=True, inspect=inspect)

    def test_invalid_json_duplicates_nonfinite_and_size(self):
        for raw in [
            b"{",
            b"\xff",
            b'{"networks":{},"networks":{}}',
            b'{"x":NaN}',
            b"x" * (M.INPUT_LIMIT + 1),
        ]:
            with self.subTest(raw=raw[:20]), self.assertRaises(M.Rejected):
                M.parse_json(raw)

    def test_docker_errors_timeout_and_safe_argv(self):
        for failure, reason in [
            (OSError(CANARY), "NETWORK_INSPECT_FAILED"),
            (
                subprocess.TimeoutExpired([CANARY], 10, output=CANARY, stderr=CANARY),
                "NETWORK_INSPECT_TIMEOUT",
            ),
        ]:
            with (
                patch.object(M.subprocess, "run", side_effect=failure),
                self.assertRaises(M.Rejected) as error,
            ):
                M.docker_inspect("fixture_name")
            self.assertEqual(error.exception.reason, reason)
        result = subprocess.CompletedProcess([], 1, CANARY.encode(), CANARY.encode())
        with (
            patch.object(M.subprocess, "run", return_value=result) as call,
            self.assertRaises(M.Rejected),
        ):
            M.docker_inspect("fixture_name")
        self.assertEqual(
            call.call_args.args[0],
            ["docker", "network", "inspect", "--", "fixture_name"],
        )
        self.assertEqual(call.call_args.kwargs["timeout"], 10)
        self.assertNotIn("shell", call.call_args.kwargs)
        for raw in [b"bad private JSON", b"null", b'{"Id":"private"}']:
            with patch.object(
                M.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, raw, b""),
            ):
                if raw.startswith(b"bad"):
                    with self.assertRaises(M.Rejected):
                        M.docker_inspect("fixture_name")

    def test_public_cli_never_leaks_canary_or_traceback(self):
        for raw in [
            CANARY.encode(),
            json.dumps(
                {
                    "networks": {CANARY: {"name": CANARY}},
                    "services": {CANARY: {"networks": {CANARY: {}}}},
                }
            ).encode(),
        ]:
            p = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(HERE / "validate-network-policy.py"),
                    "1",
                ],
                input=raw,
                capture_output=True,
                timeout=5,
            )
            self.assertEqual(p.returncode, 1)
            self.assertNotIn(CANARY.encode(), p.stdout + p.stderr)
            self.assertNotIn(b"Traceback", p.stdout + p.stderr)


def wrapper_namespace(root):
    source = (HERE / "proxmox-refresh-control.sh").read_text().replace("\r\n", "\n")
    marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
    program = (
        source.split(marker, 1)[1]
        .split("\nPY\n", 1)[0]
        .split("\ntry:\n    if os.geteuid() != 0:", 1)[0]
    )
    ns = {}
    with patch.object(
        sys,
        "argv",
        [
            "wrapper",
            str(root),
            "123",
            str(root / "scripts/proxmox-refresh-control.sh"),
            "status",
        ],
    ):
        exec(compile(program, "wrapper-fixture", "exec"), ns)
    return ns


def local_bash():
    executable = shutil.which("bash")
    if executable:
        return executable
    if sys.platform == "win32":
        candidate = (
            Path(os.environ.get("ProgramFiles", "C:/Program Files"))
            / "Git/bin/bash.exe"
        )
        if candidate.is_file():
            return str(candidate)
    return None


@unittest.skipUnless(local_bash(), "requires a local real Bash")
class ShellProducerCallChain(unittest.TestCase):
    """Run exact production H producer/projection/helper bytes in real Bash.

    Only the Compose producer is a synthetic shell function. The Python JSON
    projection and managed-network helper are real, and never access Docker.
    """

    def shell_case(
        self, *, producer_exit=0, warning=False, valid_json=True, bad_policy=False
    ):
        config, _ = fixture(external=False)
        if bad_policy:
            config["networks"]["proxmox-egress"]["driver_opts"][M.ICC] = "true"
        source = (HERE / "ubuntu-preflight.sh").read_text().replace("\r\n", "\n")
        block = source.split('network_config="$(', 1)[1]
        block = 'network_config="$(' + block.split("\nif grep -nE", 1)[0]
        fail_definition = next(
            line for line in source.splitlines() if line.startswith("fail() {")
        )
        python_executable = Path(sys.executable).as_posix()
        if sys.platform == "win32":
            python_executable = (
                "/" + python_executable[0].lower() + python_executable[2:]
            )
        program = (
            "set -euo pipefail\n"
            + fail_definition
            + "\n"
            + """
python3() { "$FIXTURE_PYTHON" -I -B "$@"; }
compose_fixture() {
  printf '%s' "$FIXTURE_COMPOSE_JSON"
  if [[ "$FIXTURE_WARNING" == 1 ]]; then
    printf '%s\\n' 'SYNTHETIC_PRIVATE_RENDER_CANARY' >&2
  fi
  return "$FIXTURE_PRODUCER_EXIT"
}
COMPOSE=(compose_fixture)
ROOT_DIR="$FIXTURE_ROOT"
frontend_enabled=1
"""
            + block
            + "\nprintf '%s\\n' 'SHELL_CHAIN_COMPLETE'\n"
        )
        env = {
            **os.environ,
            "FIXTURE_PYTHON": python_executable,
            "FIXTURE_ROOT": HERE.parent.as_posix(),
            "FIXTURE_COMPOSE_JSON": json.dumps(config)
            if valid_json
            else "SYNTHETIC_INVALID_JSON",
            "FIXTURE_WARNING": "1" if warning else "0",
            "FIXTURE_PRODUCER_EXIT": str(producer_exit),
        }
        result = subprocess.run(
            [local_bash(), "--noprofile", "--norc", "-s"],
            input=program.encode(),
            env=env,
            capture_output=True,
            timeout=10,
        )
        self.assertNotIn(
            b"SYNTHETIC_PRIVATE_RENDER_CANARY", result.stdout + result.stderr
        )
        self.assertNotIn(b"Traceback", result.stdout + result.stderr)
        return result

    def test_producer_nonzero_with_valid_json_stays_rejected_and_private(self):
        result = self.shell_case(producer_exit=19, warning=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"REASON: NETWORK_COMPOSE_INVALID", result.stdout)
        self.assertNotIn(b"NETWORK_PREFLIGHT=PASS", result.stdout)

    def test_producer_nonzero_bad_json_stays_rejected_and_private(self):
        result = self.shell_case(producer_exit=19, warning=True, valid_json=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"REASON: NETWORK_COMPOSE_INVALID", result.stdout)

    def test_producer_zero_warning_is_private_and_correct_render_passes(self):
        result = self.shell_case(warning=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"NETWORK_PREFLIGHT=PASS", result.stdout)
        self.assertIn(b"SHELL_CHAIN_COMPLETE", result.stdout)
        self.assertEqual(result.stderr, b"")

    def test_correct_render_remains_accepted(self):
        result = self.shell_case()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"NETWORK_PREFLIGHT=PASS", result.stdout)

    def test_managed_network_rejection_still_propagates(self):
        result = self.shell_case(bad_policy=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"REASON=NETWORK_OPTION_MISMATCH", result.stdout)
        self.assertIn(b"REASON: NETWORK_POLICY_REJECTED", result.stdout)


@unittest.skipUnless(
    sys.platform == "linux" and os.geteuid() == 0 if hasattr(os, "geteuid") else False,
    "requires isolated Linux root fixture",
)
class LinuxTrustedClosure(unittest.TestCase):
    def test_root_trusted_input_absent_bytes_metadata_and_untrusted_mode(self):
        for mutation in ["absent", "bytes", "metadata", "writable"]:
            with (
                self.subTest(mutation=mutation),
                tempfile.TemporaryDirectory(prefix="fe014-network-trust-") as temp,
            ):
                root = Path(temp)
                ns = wrapper_namespace(root)
                for rel in ns["input_paths"]:
                    p = root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(b"SYNTHETIC")
                    p.chmod(0o600)
                p = root / "scripts/validate-network-policy.py"
                self.assertIn(
                    "scripts/validate-network-policy.py", ns["collect_inputs"]()
                )
                ns["initialize_inputs"]()
                if mutation == "absent":
                    p.unlink()
                elif mutation == "bytes":
                    p.write_bytes(b"CHANGED_SYNTHETIC")
                elif mutation == "metadata":
                    p.chmod(0o640)
                else:
                    p.chmod(0o666)
                with self.assertRaises((RuntimeError, OSError)):
                    ns["assert_inputs"]()


def h_yaml(config):
    # Minimal synthetic rendering of the unchanged service/secret/priority gates.
    nets = {
        "api": {
            "app-db": 0,
            "remote-ops-control": 0,
            "api-ingress": 0,
            "proxmox-egress": 100,
        },
        "gateway": {
            "gateway-db": 0,
            "remote-ops-control": 0,
            "guac-extension-control": 0,
            "gateway-ingress": 0,
        },
        "frontend": {"frontend-ingress": 0},
        "sync-worker": {"app-db": 0, "feishu-egress": 100},
        "revoke-worker": {"app-db": 0, "remote-ops-control": 0, "proxmox-egress": 100},
        "guacamole": {
            "guac-backend": 0,
            "operator-ingress": 0,
            "guac-extension-control": 0,
        },
        "gateway-migrate": {"gateway-db": 0},
        "guacd": {"guac-backend": 0, "rdp-egress": 100},
    }
    lines = ["services:"]
    services = {}
    for name, attachments in nets.items():
        services[name] = {
            "networks": {n: {"gw_priority": v} for n, v in attachments.items()},
            "environment": {"SYNTHETIC_SECRET_CANARY": CANARY},
        }
        lines += ["  " + name + ":", "    networks:"]
        for alias, priority in attachments.items():
            lines += ["      " + alias + ":", "        gw_priority: " + str(priority)]
        if name == "revoke-worker":
            lines += ["    secrets:"] + [
                "      - source: " + s
                for s in [
                    "app_db_password",
                    "app_gateway_key",
                    "gateway_tls_ca",
                    "proxmox_api_token",
                    "proxmox_ca_bundle.crt",
                ]
            ]
        if name == "gateway-migrate":
            lines += [
                "    depends_on:",
                "      gateway-db:",
                "        condition: service_healthy",
                "    secrets:",
            ] + [
                "      - source: " + s
                for s in [
                    "gateway_db_password",
                    "gateway_key",
                    "control_key",
                    "event_key",
                ]
            ]
    services["guac-schema"] = {"networks": {}}
    lines += ["  guac-schema:", "    user: 0:0", "    network_mode: none", "networks:"]
    for alias, row in config["networks"].items():
        lines += ["  " + alias + ":", "    name: " + row["name"], "    external: true"]
    config["services"] = services
    return "\n".join(lines) + "\n"


@unittest.skipUnless(sys.platform == "linux", "requires isolated Linux Bash fixture")
class LinuxHCallChain(unittest.TestCase):
    def test_actual_docker_subprocess_errors_timeout_and_redaction(self):
        with tempfile.TemporaryDirectory(prefix="fe014-network-cli-") as temp:
            base = Path(temp)
            config, _ = fixture()
            docker = base / "docker"
            for failure, body, reason in [
                (
                    "missing",
                    'import sys; print("'
                    + CANARY
                    + '",file=sys.stderr); raise SystemExit(1)',
                    "NETWORK_INSPECT_FAILED",
                ),
                ("json", 'print("' + CANARY + '")', "NETWORK_JSON_INVALID"),
                ("timeout", "import time; time.sleep(11)", "NETWORK_INSPECT_TIMEOUT"),
            ]:
                with self.subTest(failure=failure):
                    docker.write_text("#!" + sys.executable + "\n" + body + "\n")
                    docker.chmod(0o700)
                    p = subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            "-B",
                            str(HERE / "validate-network-policy.py"),
                            "1",
                        ],
                        input=json.dumps(config).encode(),
                        env={
                            **os.environ,
                            "PATH": str(base) + os.pathsep + os.environ["PATH"],
                        },
                        capture_output=True,
                        timeout=15,
                    )
                    self.assertEqual(p.returncode, 1)
                    self.assertIn(reason.encode(), p.stdout)
                    self.assertNotIn(CANARY.encode(), p.stdout + p.stderr)
                    self.assertNotIn(b"Traceback", p.stdout + p.stderr)

    def test_real_H_calls_helper_and_propagates_rejection_without_writer(self):
        with tempfile.TemporaryDirectory(prefix="fe014-network-H-") as temp:
            base = Path(temp)
            root = base / "deploy/p2-003"
            scripts = root / "scripts"
            scripts.mkdir(parents=True)
            binpath = base / "bin"
            binpath.mkdir()
            offline = root / "offline-images"
            offline.mkdir()
            (root / "nginx").mkdir()
            (root / "nginx/fixture.conf").write_text("SYNTHETIC")
            for file in ["ubuntu-preflight.sh", "validate-network-policy.py"]:
                shutil.copyfile(HERE / file, scripts / file)
            # All upstream unrelated gates are explicit synthetic stubs. Only
            # production H network dispatch/helper and native checks are real.
            for file in [
                "fe012-21-contract-preflight.sh",
                "validate-extension-jar.sh",
                "validate-image-provenance.sh",
            ]:
                (scripts / file).write_text("#!/usr/bin/env bash\nexit 0\n")
            for file in ["validate-browser-origin.py", "validate-nginx-browser.py"]:
                (scripts / file).write_text("raise SystemExit(0)\n")
            for file in ["nginx", "curl", "ss"]:
                p = binpath / file
                p.write_text("#!/usr/bin/env bash\nexit 0\n")
                p.chmod(0o700)
            p = binpath / "openssl"
            p.write_text('#!/usr/bin/env bash\nprintf "DNS:api DNS:gateway\\n"\n')
            p.chmod(0o700)
            config, objects = fixture()
            yaml = h_yaml(config)
            (root / "docker-compose.yml").write_text(yaml)
            (base / "config.json").write_text(json.dumps(config))
            (base / "networks.json").write_text(json.dumps(objects))
            (base / "render.yaml").write_text(yaml)
            docker = binpath / "docker"
            docker.write_text(
                "#!"
                + sys.executable
                + "\n"
                + """import json,os,sys
from pathlib import Path
p=Path(os.environ['FIXTURE_BASE']);args=sys.argv[1:]
with (p/'docker-argv.jsonl').open('a') as f:f.write(json.dumps(args)+'\\n')
if args[:2]==['compose','version']:print('Docker Compose fixture');raise SystemExit(0)
if args[0]=='compose' and 'config' in args:
 if '--quiet' in args:raise SystemExit(0)
 print((p/('config.json' if '--format' in args else 'render.yaml')).read_text());raise SystemExit(0)
if args[:3]==['network','inspect','--'] and len(args)==4:
 print(json.dumps(json.loads((p/'networks.json').read_text())[args[3]]));raise SystemExit(0)
raise SystemExit(91)
"""
            )
            docker.chmod(0o700)
            # Observe the actual H -> helper stdin privately, then execute the
            # unchanged policy helper with the identical bytes and native Python.
            python_adapter = binpath / "python3"
            python_adapter.write_text(
                "#!"
                + sys.executable
                + "\n"
                + """import json,os,subprocess,sys
from pathlib import Path
args=sys.argv[1:]
if args and args[0].endswith('/validate-network-policy.py'):
 raw=sys.stdin.buffer.read()
 with (Path(os.environ['FIXTURE_BASE'])/'helper-input.jsonl').open('a') as f:f.write(json.dumps(json.loads(raw))+'\\n')
 p=subprocess.run([sys.executable,*args],input=raw)
 raise SystemExit(p.returncode)
os.execv(sys.executable,[sys.executable,*args])
"""
            )
            python_adapter.chmod(0o700)
            entries = []
            source = "a" * 40
            for family in [
                "api",
                "gateway",
                "frontend",
                "mysql",
                "guacamole",
                "guacd",
                "nginx",
                "busybox",
            ]:
                archive = family + ".tar"
                raw = b"SYNTHETIC_ARCHIVE_" + family.encode()
                (offline / archive).write_bytes(raw)
                entries.append(
                    {
                        "image": (
                            "remote-ops/"
                            if family in ["api", "gateway", "frontend"]
                            else "fixture/"
                        )
                        + family
                        + ":fixture",
                        "archive": archive,
                        "source_commit": source,
                    }
                )
            (offline / "MANIFEST.json").write_text(json.dumps(entries, indent=2))
            (offline / "MANIFEST.sha256").write_text(
                hashlib.sha256((offline / "MANIFEST.json").read_bytes()).hexdigest()
                + "  MANIFEST.json\n"
            )
            (offline / "ARCHIVES.sha256").write_text(
                "".join(
                    hashlib.sha256((offline / e["archive"]).read_bytes()).hexdigest()
                    + "  "
                    + e["archive"]
                    + "\n"
                    for e in entries
                )
            )
            (offline / "SOURCE-COMMIT.txt").write_text(source + "\n")
            text = (HERE / "ubuntu-preflight.sh").read_text()
            secret_keys = text.split("secret_paths=(", 1)[1].split(")", 1)[0].split()
            cert_keys = text.split("cert_paths=(", 1)[1].split(")", 1)[0].split()
            values = {}
            for key in (
                secret_keys
                + cert_keys
                + [
                    "GUACAMOLE_ENTRYPOINT_HOST_PATH",
                    "GUACAMOLE_EXTENSION_JAR_HOST_PATH",
                    "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH",
                    "FE012_21_PACKAGE_PROVENANCE_FILE",
                    "BROWSER_NGINX_CONFIG_FILE",
                ]
            ):
                p = root / (key + ".fixture")
                p.write_text("#!/usr/bin/env bash\n" + key + "_" + CANARY)
                p.chmod(0o600)
                values[key] = str(p)
            values.update(
                APP_PROXMOX_API_BASE_URL="https://pve.example.invalid/api2/json",
                FE012_21_IMAGE_REVISION=source,
                FE012_21_HOST_BACKEND_DATABASE_URL="SYNTHETIC",
                FE012_21_HOST_GATEWAY_DATABASE_URL="SYNTHETIC",
                GUACAMOLE_EXTENSION_JAR_SHA256="b" * 64,
                BROWSER_NGINX_TEMPLATE="fixture.conf",
                BROWSER_TRANSPORT_MODE="http",
                API_IMAGE="remote-ops/api:fixture",
                GATEWAY_IMAGE="remote-ops/gateway:fixture",
                FRONTEND_IMAGE="remote-ops/frontend:fixture",
            )
            for key in [
                "P2_003_INGRESS_EGRESS_EVIDENCE_FILE",
                "P2_003_FEISHU_EGRESS_EVIDENCE_FILE",
                "P2_003_RDP_EGRESS_EVIDENCE_FILE",
                "P2_003_PROXMOX_EGRESS_EVIDENCE_FILE",
            ]:
                values[key] = "SYNTHETIC_NOT_RUN"
            (root / ".env").write_text(
                "".join(k + "=" + v + "\n" for k, v in values.items())
            )
            env = {
                **os.environ,
                "PATH": str(binpath) + os.pathsep + os.environ["PATH"],
                "FIXTURE_BASE": str(base),
            }
            for accepted in [True, False]:
                if not accepted:
                    objects[config["networks"]["proxmox-egress"]["name"]][0]["Options"][
                        M.ICC
                    ] = "true"
                    (base / "networks.json").write_text(json.dumps(objects))
                p = subprocess.run(
                    ["bash", str(scripts / "ubuntu-preflight.sh")],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(
                    p.returncode,
                    0 if accepted else 1,
                    p.stdout.decode() + p.stderr.decode(),
                )
                self.assertIn(
                    b"NETWORK_PREFLIGHT=PASS"
                    if accepted
                    else b"NETWORK_POLICY_REJECTED",
                    p.stdout,
                )
                self.assertNotIn(CANARY.encode(), p.stdout + p.stderr)
            calls = [
                json.loads(line)
                for line in (base / "docker-argv.jsonl").read_text().splitlines()
            ]
            self.assertTrue(any(c[:3] == ["network", "inspect", "--"] for c in calls))
            self.assertTrue(
                all(
                    c[0] == "compose"
                    and ("config" in c or "version" in c)
                    or c[:3] == ["network", "inspect", "--"]
                    for c in calls
                )
            )
            json_calls = [c for c in calls if "--format" in c]
            self.assertEqual(len(json_calls), 2)
            for line in (base / "helper-input.jsonl").read_text().splitlines():
                self.assertNotIn(CANARY, line)
                projected = json.loads(line)
                self.assertEqual(set(projected), {"networks", "services"})
                self.assertTrue(
                    all(
                        set(row) == {"networks"}
                        for row in projected["services"].values()
                    )
                )
            for c in json_calls:
                self.assertEqual(
                    c,
                    [
                        "compose",
                        "--project-directory",
                        str(root),
                        "--env-file",
                        str(root / ".env"),
                        "-f",
                        str(root / "docker-compose.yml"),
                        "config",
                        "--format",
                        "json",
                    ],
                )


if __name__ == "__main__":
    unittest.main()
