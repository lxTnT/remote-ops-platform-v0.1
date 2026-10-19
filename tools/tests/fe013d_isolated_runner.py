"""Bounded developer test runner; never install or address a business service.

Run as root inside a freshly created /tmp/remoteops-fe013d-test-* directory.
The source must be a committed archive; vendor is an offline Python test
harness. Every Docker operation below addresses only this run's exact IDs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("host", "mysql"))
    parser.add_argument("--host-scope", choices=("full", "vertical", "correction", "lifecycle"), default="full")
    parser.add_argument("--mysql-scope", choices=("full", "joined", "correction", "policy-cli", "lifecycle", "rpc-retry"), default="full")
    parser.add_argument("--joined-case", action="append", choices=("None", "staged-off", "shadow-reload", "active", "up-unknown-staged", "revoked-after-registration", "registered-ack-lost-revoked", "registered-ack-lost-password"))
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    if args.joined_case and (args.stage != "mysql" or args.mysql_scope != "joined"):
        parser.error("--joined-case requires mysql --mysql-scope joined")
    root = args.root.resolve(strict=True)
    if (
        os.geteuid() != 0
        or root.parent != Path("/tmp")
        or not re.fullmatch(r"remoteops-fe013d-test-[a-z0-9-]+", root.name)
        or args.root.is_symlink()
        or not (root / "SOURCE-SHA").is_file()
    ):
        raise SystemExit("invalid isolated test root")
    source = root / "source"
    if Path(__file__).resolve() != source / "tools/tests/fe013d_isolated_runner.py":
        raise SystemExit("runner must come from the archived source")
    sha = (root / "SOURCE-SHA").read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise SystemExit("invalid source identity")
    results = root / "results"
    results.mkdir(mode=0o700, exist_ok=True)
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONPATH": ":".join(
            (str(root / "vendor"), str(source / "tools"), str(source / "backend"))
        ),
    }

    def record(name, value):
        (results / (name + ".json")).write_text(
            json.dumps(value, sort_keys=True, indent=2) + "\n"
        )

    def run(command, *, timeout=300, name=None, process_env=None):
        result = subprocess.run(
            command,
            cwd=source,
            env=process_env or env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
        if name:
            (results / (name + ".log")).write_bytes(result.stdout)
            record(name, {"source_sha": sha, "exit": result.returncode})
        return result

    if args.stage == "host":
        (root / "tmp").mkdir(mode=0o700, exist_ok=True)
        env["TMPDIR"] = str(root / "tmp")
        env.update(
            FE013D_TEST_DOCKER="1",
            FE013D_TEST_INSTALL_NAMESPACE="1",
            REMOTEOPS_TEST_COMPOSE="/usr/bin/docker",
            C2_A60_CONTROL_SCRIPT_PATH=str(
                root
                / "historical-fixtures/deploy/p2-003/scripts/proxmox-refresh-control.sh"
            ),
        )
        names = [
            "test_runtime_release_onboarding.py",
            "test_runtime_release_onboarding_install.py",
            "test_fe013d_linux_socket.py",
            "test_fe013d_linux_install.py",
            "test_fe013d_onboarding_config.py",
            "test_fe013d_schema_transition_consumers.py",
            "test_fe013d_vertical_slice.py",
            "test_schema_transition.py",
            "test_schema_native_stop.py",
            "test_schema_source_scope.py",
            "test_runtime_release_bootstrap.py::test_fixed_bootstrap_material_and_receiver_closures_agree",
        ]
        if args.host_scope == "vertical":
            names = ["test_fe013d_vertical_slice.py"]
        elif args.host_scope == "correction":
            names = ["test_runtime_release_onboarding.py", "test_runtime_release_operations.py", "test_fe013d_vertical_slice.py"]
            names.extend(path.name for path in sorted((source / "tools/tests").glob("test_fe013d_correction*.py")))
        elif args.host_scope == "lifecycle":
            names = ["test_fe013d_lifecycle_callers.py", "test_fe013d_lifecycle_registration.py", "test_fe013d_correction_confirm.py", "test_fe013d_vertical_slice.py"]
        result = run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "/dev/null",
                "-o",
                "addopts=",
                "--rootdir=" + str(source),
                "-o",
                "cache_dir=" + str(results / "pytest-cache-host"),
                "-q",
                "--tb=short",
                "--basetemp",
                str(root / "h"),
                "--junitxml=" + str(results / "host-junit.xml"),
                *(str(source / "tools/tests" / name) for name in names),
            ],
            timeout=600,
            name="host",
            process_env=env,
        )
        record(
            "host-resources",
            {
                "source_sha": sha,
                "resources": [
                    json.loads(path.read_text())
                    for path in (root / "h").rglob("resource-evidence.json")
                ],
            },
        )
        print(
            json.dumps(
                {
                    "stage": "host",
                    "scope": args.host_scope,
                    "source_sha": sha,
                    "exit": result.returncode,
                }
            )
        )
        return result.returncode

    tag = root.name.removeprefix("remoteops-")
    label_key = "remoteops.fe013d.isolated"
    full_id = re.compile(r"[0-9a-f]{64}\Z")
    generated = {}
    password = "fe013d-synthetic-disposable-only"
    database = "fe013d_test_" + tag.replace("-", "_")
    (results / "synthetic-db-password").write_text(password)
    (results / "synthetic-db-password").chmod(0o600)

    def docker(*arguments, timeout=60, name=None):
        return run(["docker", *arguments], timeout=timeout, name=name)

    def create(name, arguments):
        result = docker(
            "create",
            "--name",
            name,
            "--label",
            label_key + "=" + tag,
            "--label",
            "com.docker.compose.project=" + tag,
            *arguments,
        )
        if result.returncode:
            raise RuntimeError("isolated container creation failed")
        cid = result.stdout.decode().strip()
        if not full_id.fullmatch(cid):
            raise RuntimeError("container identity is not a full ID")
        generated[cid] = name
        return cid

    def owned(cid):
        result = docker("inspect", cid, "--format", "{{json .Config.Labels}}")
        if result.returncode:
            return False
        labels = json.loads(result.stdout)
        return full_id.fullmatch(cid) and labels.get(label_key) == tag

    exit_code = 1
    try:
        mysql = create(
            tag + "-mysql",
            [
                "--pull=never",
                "--network=none",
                "--tmpfs",
                "/var/lib/mysql:rw,nosuid,nodev,size=1g",
                "--env",
                "MYSQL_ROOT_PASSWORD=" + password,
                "--env",
                "MYSQL_DATABASE=" + database,
                "mysql:8.4",
                "--character-set-server=utf8mb4",
                "--collation-server=utf8mb4_0900_ai_ci",
            ],
        )
        if docker("start", mysql).returncode:
            raise RuntimeError("isolated MySQL start failed")
        deadline = time.monotonic() + 90
        while True:
            # The temporary initialization server has no TCP listener.
            # Wait for the final server used by the sibling test container.
            ping = docker(
                "exec",
                mysql,
                "mysqladmin",
                "ping",
                "--protocol=TCP",
                "--host=127.0.0.1",
                "-uroot",
                "-p" + password,
            )
            if ping.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("isolated MySQL readiness timeout")
            time.sleep(1)
        test = create(
            tag + "-backend",
            [
                "--pull=never",
                "--network",
                "container:" + mysql,
                "--entrypoint",
                "python",
                "--workdir",
                "/work",
                "--mount",
                "type=bind,src=" + str(source) + ",dst=/work,readonly",
                "--mount",
                "type=bind,src=" + str(root / "vendor") + ",dst=/vendor,readonly",
                "--mount",
                "type=bind,src=" + str(results) + ",dst=/results",
                "--env",
                "PYTHONPATH=/vendor:/work/backend:/work/tools",
                "--env",
                "PYTHONDONTWRITEBYTECODE=1",
                "--env",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
                "--env",
                "APP_DATABASE_USER=root",
                "--env",
                "APP_DATABASE_HOST=127.0.0.1",
                "--env",
                "APP_DATABASE_NAME=" + database,
                "--env",
                "APP_RUNTIME_DB_PASSWORD_FILE=/results/synthetic-db-password",
                "--env",
                "APP_DATABASE_URL=mysql+pymysql://root:"
                + password
                + "@127.0.0.1:3306/"
                + database,
                "--env",
                "FE013D_TEST_MYSQL_URL=mysql+pymysql://root:"
                + password
                + "@127.0.0.1:3306/"
                + database,
                "remote-ops/api:v0.12.0-rc.4",
                "-c",
                "import time;time.sleep(600)",
            ],
        )
        if docker("start", test).returncode:
            raise RuntimeError("isolated backend runtime start failed")
        test_nodes = [
            "backend/tests/test_fe013d_mysql.py",
            "backend/tests/test_fe013d_onboarding.py",
            "backend/tests/test_fe013d_schema_consumers.py",
            "tools/tests/test_fe013d_joined_chain.py",
            "tools/tests/test_fe013d_vertical_slice.py::test_backend_projection_keeps_status_monotonic_for_three_phases",
        ]
        if args.mysql_scope == "joined":
            test_nodes = ["tools/tests/test_fe013d_joined_chain.py"]
            if args.joined_case:
                test_nodes = ["tools/tests/test_fe013d_joined_chain.py::test_joined_api_rpc_host_producer_config_and_cli[" + case + "]" for case in args.joined_case]
        elif args.mysql_scope == "correction":
            test_nodes = [
                "backend/tests/test_fe013d_mysql.py",
                "backend/tests/test_fe013d_onboarding.py",
                "backend/tests/test_fe013d_body_limit.py",
                "backend/tests/test_fe013d_cli_correction.py",
                "tools/tests/test_fe013d_joined_chain.py",
            ]
        elif args.mysql_scope == "policy-cli":
            test_nodes = ["backend/tests/test_fe013d_onboarding.py::test_complete_rejects_final_source_drift_without_registration"]
        elif args.mysql_scope == "rpc-retry":
            test_nodes = [
                "backend/tests/test_fe013d_mysql.py::test_mysql_default_update_marker_retry_reuses_db_reservation_without_pve_replay",
                "backend/tests/test_fe013d_mysql.py::test_mysql_confirm_relocks_fresh_authority_after_api_row_lock",
            ]
        elif args.mysql_scope == "lifecycle":
            test_nodes = [
                "backend/tests/test_fe013d_mysql.py::test_mysql_submit_rpc_relocks_after_api_transaction_is_closed",
                "backend/tests/test_fe013d_mysql.py::test_mysql_default_update_marker_retry_reuses_db_reservation_without_pve_replay",
                "backend/tests/test_fe013d_mysql.py::test_mysql_confirm_relocks_fresh_authority_after_api_row_lock",
                "backend/tests/test_fe013d_mysql.py::test_mysql_same_actor_key_is_one_operation_and_secret_free",
                "backend/tests/test_fe013d_lifecycle_db_result.py",
                "backend/tests/test_fe013d_onboarding.py::test_terminal_credential_hmac_conflict_preserves_completed_state",
                "backend/tests/test_fe013d_onboarding.py::test_terminal_credential_submit_unreachable_is503_but_state_stays_completed",
                "backend/tests/test_fe013d_onboarding.py::test_completed_db_replay_accepts_valid_lagging_framed_root_ack",
                "backend/tests/test_fe013d_onboarding.py::test_api_get_reconciles_root_attention_and_preserves_state_on_bad_poll",
                "backend/tests/test_fe013d_onboarding.py::test_initial_durable_zero_sequence_ack_is_accepted_without_regressing_later_report",
                "backend/tests/test_fe013d_onboarding.py::test_confirm_lagging_root_ack_preserves_domain_progress",
                "tools/tests/test_fe013d_joined_chain.py::test_joined_api_rpc_host_producer_config_and_cli[registered-ack-lost-revoked]",
                "tools/tests/test_fe013d_joined_chain.py::test_joined_api_rpc_host_producer_config_and_cli[registered-ack-lost-password]",
            ]
        result = docker(
            "exec",
            test,
            "python",
            "-m",
            "pytest",
            "-c",
            "/dev/null",
            "-o",
            "addopts=",
            "--rootdir=/work",
            "-o",
            "cache_dir=/results/pytest-cache-backend",
            "-q",
            "--tb=short",
            "--basetemp",
            "/results/backend-temp",
            "--junitxml=/results/mysql-junit.xml",
            *test_nodes,
            timeout=600,
            name="mysql",
        )
        exit_code = result.returncode
        if exit_code == 0:
            seed_code = """
import json,os,sys
os.environ['APP_DATABASE_URL']=os.environ['FE013D_TEST_MYSQL_URL']
sys.path.insert(0,'/work/backend/tests')
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.core.config import get_settings
from test_fe013d_mysql import _seed,_create_operation
get_settings.cache_clear()
config=Config('/work/backend/alembic.ini')
config.set_main_option('script_location','/work/backend/alembic')
command.upgrade(config,'head')
factory=sessionmaker(bind=create_engine(os.environ['FE013D_TEST_MYSQL_URL']),expire_on_commit=False)
seed=_seed(factory)
operation=_create_operation(factory,seed)
print(json.dumps({'operation_id':str(operation.id),'actor_user_id':str(seed.user_id)}))
"""
            seeded = docker("exec", test, "python", "-c", seed_code, name="cli-seed")
            if seeded.returncode:
                raise RuntimeError("isolated fixed CLI seed failed")
            info = json.loads(seeded.stdout.decode().splitlines()[-1])
            sys.path.insert(0, str(source / "tools"))
            from runtime_release.onboarding import (
                FixedDomainCli,
                OnboardingEffectUnknown,
            )

            cli = FixedDomainCli(container_id=test)
            op = info["operation_id"]
            inspected = cli.invoke("inspect", op, {})
            assert inspected.get("operation", {}).get("id") == op
            reported = cli.invoke(
                "report",
                op,
                {
                    "sequence": 1,
                    "status": "QUEUED",
                    "stage": "ACCEPTED",
                    "reason_code": "NONE",
                    "credentials_received": True,
                },
            )
            begun = cli.invoke("begin-maintenance", op, {})
            generation = begun.get("generation")
            assert type(generation) is int and generation > 0
            assert (
                cli.invoke("inspect", op, {"generation": generation}).get("generation")
                == generation
            )
            try:
                cli.invoke("end-maintenance", op, {"generation": generation})
            except OnboardingEffectUnknown as error:
                assert error.code == "CONFIRMATION_REQUIRED", "premature end must fail at the actual domain precondition"
                blocked = True
            else:
                blocked = False
            assert blocked, "fixed CLI must not complete before atomic registration"
            record(
                "fixed-cli",
                {
                    "source_sha": sha,
                    "operation_id": op,
                    "inspect": {key: value for key, value in inspected.items() if not key.startswith("_")},
                    "report": {key: value for key, value in reported.items() if not key.startswith("_")},
                    "begin": {key: value for key, value in begun.items() if not key.startswith("_")},
                    "premature_end_rejected": blocked,
                    "premature_end_reason": "CONFIRMATION_REQUIRED",
                    "exit": 0,
                },
            )
    except Exception as error:
        exit_code = 1
        record("mysql-error", {"source_sha": sha, "error_type": type(error).__name__})
        raise
    finally:
        cleanup = []
        for cid, name in reversed(list(generated.items())):
            if not owned(cid):
                cleanup.append(
                    {"id": cid, "name": name, "status": "IDENTITY_UNCONFIRMED"}
                )
                continue
            removed = docker("rm", "--force", "--volumes", cid)
            after = docker("inspect", cid)
            cleanup.append(
                {
                    "id": cid,
                    "name": name,
                    "remove_exit": removed.returncode,
                    "absent": after.returncode != 0,
                }
            )
        record(
            "mysql-resources",
            {"source_sha": sha, "generated": generated, "cleanup": cleanup},
        )
        if any(item.get("absent") is not True for item in cleanup):
            exit_code = 1
        record("mysql-stage", {"source_sha": sha, "exit": exit_code, "scope": args.mysql_scope, "joined_cases": args.joined_case})
    print(json.dumps({"stage": "mysql", "source_sha": sha, "exit": exit_code}))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
