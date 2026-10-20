"""Focused FE-013D policy bridge: real CLI, root freeze, C2 and config phases."""

from __future__ import annotations

import io
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

TOOLS = Path(__file__).parents[1]
ROOT = Path(__file__).parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(TOOLS))

from runtime_release.config import CONTROLLED_CAPABILITY_KEY, ConfigRevision, parse_env  # noqa: E402
from runtime_release.onboarding import (  # noqa: E402
    ExecutionContext,
    FixedDomainCli,
    JobStore,
    OnboardingEffectUnknown,
    ProductionOnboardingAdapter,
    RuntimeApplicationConfigWorkflow,
)
from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.operations import FakeActionAdapter  # noqa: E402

from test_c2_sources import Reader  # noqa: E402
from test_fe013d_vertical_slice import (  # noqa: E402
    _OnboardingRenderer,
    _ensure_owner_snapshot,
    prepared_package as _prepared_package,
)


POLICY_KEY = "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"
APPROVAL = "COMPANY-TEST-RDP-EXCEPTION-20261020"


def _guarded_mysql_url() -> str | None:
    value = os.environ.get("FE013D_TEST_MYSQL_URL", "")
    try:
        from sqlalchemy.engine import make_url

        parsed = make_url(value)
    except Exception:
        return None
    if (
        parsed.drivername != "mysql+pymysql"
        or parsed.host not in {"127.0.0.1", "localhost", "::1"}
        or not parsed.port
        or parsed.database is None
        or not re.fullmatch(r"fe013d_test_[a-z0-9_]+", parsed.database)
        or "unix_socket" in parsed.query
    ):
        return None
    return value


pytestmark = pytest.mark.skipif(
    os.name != "posix" or _guarded_mysql_url() is None,
    reason="requires Linux and guarded loopback MySQL",
)


@pytest.fixture
def policy_package(tmp_path, monkeypatch):
    factory = getattr(_prepared_package, "__wrapped__", _prepared_package)
    generator = factory(tmp_path, monkeypatch)
    try:
        package = next(generator)
    except StopIteration:
        return
    try:
        yield package
    finally:
        try:
            next(generator)
        except StopIteration:
            pass


class _PolicyRenderer(_OnboardingRenderer):
    def render_json(self, compose_text, env, *, project_directory=None):
        rendered = super().render_json(
            compose_text, env, project_directory=project_directory
        )
        if POLICY_KEY in env:
            rendered["services"].setdefault("api", {}).setdefault("environment", {})[
                POLICY_KEY
            ] = env[POLICY_KEY]
        return rendered


class _PolicyReader:
    def __init__(self, reader: Reader, root: Path):
        self.inner = reader
        self.root = root
        self.project = "synthetic"

    def bindings(self):
        return self.inner.bindings()

    def loaded_catalog(self):
        values = parse_env(
            (self.root / ".env").read_text(encoding="utf-8"),
            schema=None,
            allow_unknown=True,
        )
        raw_path = values.get("GUACAMOLE_CONNECTION_CATALOG_HOST_PATH")
        path = Path(raw_path) if isinstance(raw_path, str) else self.inner.path
        if not path.is_absolute():
            path = self.root / path
        from runtime_release.core import sha256

        return sha256(path.read_bytes()), {"id": "c" * 64, "image_id": "d" * 64}

    def service(self, role):
        values = parse_env((self.root / ".env").read_text(encoding="utf-8"), schema=None, allow_unknown=True)
        env = []
        if role == "api":
            for key in (
                "APP_REGISTRATION_SOURCE_JSON",
                "APP_REGISTRATION_ENABLED",
                "APP_PROXMOX_API_BASE_URL",
                POLICY_KEY,
            ):
                if key in values:
                    env.append(f"{key}={values[key]}")
        return {
            "Config": {
                "Env": env,
                "Labels": {
                    "com.docker.compose.project": "synthetic",
                    "com.docker.compose.service": role,
                    "com.docker.compose.project.working_dir": str(self.root),
                    "org.opencontainers.image.revision": self.source_commit,
                },
            },
            "State": {"Running": True},
        }

    @property
    def source_commit(self):
        return self._source_commit

    @source_commit.setter
    def source_commit(self, value):
        self._source_commit = value


def _source(marker: str, declarations: list[dict[str, object]]) -> str:
    return json.dumps(
        {
            "version": 1,
            "state": "ACTIVE",
            "source_version_marker": marker,
            "declarations": declarations,
        },
        separators=(",", ":"),
    )


def _decl(cid: str, node: str, vm_id: int, policy: str) -> dict[str, object]:
    return {
        "provider": "primary",
        "proxmox_node": node,
        "proxmox_vm_id": vm_id,
        "connection_id": cid,
        "certificate_policy": policy,
    }


def test_real_cli_root_freeze_c2_three_phases_and_revocation(
    policy_package, tmp_path, monkeypatch
):
    """Bridge actual app.cli output through root and real config consumers."""

    mysql_url = _guarded_mysql_url()
    assert mysql_url is not None
    for module_name in list(sys.modules):
        if module_name == "app" or module_name.startswith("app."):
            del sys.modules[module_name]
    sys.path.insert(0, str(BACKEND))

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from pydantic import SecretStr
    from app.cli import resource_onboarding_command
    from app.core.config import Settings
    from app.db.models import (
        EnvironmentType,
        Hospital,
        RemoteEnvironment,
        RemoteEnvironmentStatus,
        GuacamoleMaintenanceFence,
        User,
        UserRole,
        UserStatus,
        WorkspacePolicy,
        WorkspacePool,
    )
    from app.workspaces.onboarding import create_operation

    engine = create_engine(mysql_url, pool_pre_ping=True)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    alembic = Config(str(BACKEND / "alembic.ini"))
    alembic.set_main_option("sqlalchemy.url", mysql_url)
    command.upgrade(alembic, "head")
    marker = str(uuid4())
    old_decl = _decl("bound", "bound-node", 900, "STRICT")
    source_raw = _source(marker, [old_decl])
    monkeypatch.setattr("app.cli._session_local", lambda: session_factory)
    from app.registration_source import selection_marker

    observations = [
        SimpleNamespace(node="synthetic-node", vm_id=value,
                        name=f"Synthetic Windows fixture {value}",
                        status=SimpleNamespace(value="STOPPED"))
        for value in (901, 902)
    ]
    monkeypatch.setattr(
        "app.proxmox.provider.HttpProxmoxProvider",
        lambda settings: SimpleNamespace(discover_vms=lambda: observations),
    )

    def dynamic_settings():
        values = parse_env(
            (policy_package.root / ".env").read_text(encoding="utf-8"),
            schema=None,
            allow_unknown=True,
        )
        source = values.get("APP_REGISTRATION_SOURCE_JSON") or source_raw
        enabled = values.get(POLICY_KEY, "false") == "true"
        return Settings(
            database_url=SecretStr(mysql_url),
            registration_source_json=source,
            registration_enabled=values.get("APP_REGISTRATION_ENABLED", "false") == "true",
            company_test_rdp_certificate_exception_enabled=enabled,
        )

    monkeypatch.setattr("app.cli.get_settings", dynamic_settings)
    monkeypatch.setattr("app.workspaces.registration.get_settings", dynamic_settings)

    with session_factory() as session:
        user = User(id=uuid4(), name="policy-admin", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        pool = WorkspacePool(id=uuid4(), name="policy-pool", compatibility_key="rdp-default", enabled=True)
        hospital = Hospital(
            id=uuid4(),
            external_hospital_id="policy-hospital",
            feishu_record_id="policy-record",
            name="policy-hospital",
        )
        environment = RemoteEnvironment(
            id=uuid4(),
            hospital_id=hospital.id,
            name="policy-pool-environment",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool.id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add_all([user, pool, hospital, environment])
        session.flush()
        operation = create_operation(
            session,
            actor_user_id=user.id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node="synthetic-node",
            proxmox_vm_id=901,
            pve_selection_marker=selection_marker("synthetic-node", 901, observations[0].name, "STOPPED"),
            pool_id=pool.id,
            dedicated_environment_id=None,
            compatibility_key="rdp-default",
            instance_id=None,
            retry_of=None,
        )
        session.commit()
        operation_id = str(operation.id)
        operation2 = create_operation(
            session,
            actor_user_id=user.id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node="synthetic-node",
            proxmox_vm_id=902,
            pve_selection_marker=selection_marker("synthetic-node", 902, observations[1].name, "STOPPED"),
            pool_id=pool.id,
            dedicated_environment_id=None,
            compatibility_key="rdp-default",
            instance_id=None,
            retry_of=None,
        )
        session.commit()
        operation2_id = str(operation2.id)

    package = policy_package
    base = package.revision
    original_controlled_value = parse_env((package.root / ".env").read_text(), schema=None, allow_unknown=True)[CONTROLLED_CAPABILITY_KEY]
    values = dict(base.values)
    values.update(
        {
            "APP_REGISTRATION_SOURCE_JSON": source_raw,
            "APP_REGISTRATION_ENABLED": "true",
            POLICY_KEY: "true",
        }
    )
    api = base.role_values["api"]
    api_env = dict(api.environment)
    api_env.update(
        {
            "APP_REGISTRATION_SOURCE_JSON": source_raw,
            "APP_REGISTRATION_ENABLED": "true",
            POLICY_KEY: "true",
        }
    )
    roles = dict(base.role_values)
    from dataclasses import replace

    roles["api"] = replace(api, environment=api_env)
    revision = ConfigRevision.from_values(
        "policy-base",
        base.environment,
        base.source,
        values,
        parent_revision=base.revision,
        role_values=roles,
        capability_rules=base.capability_rules,
    )
    package.store.bootstrap(revision)
    package.revision = revision
    (package.root / ".env").write_text("".join(f"{key}={value}\n" for key, value in sorted({**values, CONTROLLED_CAPABILITY_KEY: original_controlled_value}.items())))

    application = RuntimeApplication(
        package.registry,
        "synthetic",
        package.root,
        renderer=_PolicyRenderer(),
        adapter=FakeActionAdapter(db_enabled=True, env_enabled=True),
    )
    _ensure_owner_snapshot(application, package)
    workflow = RuntimeApplicationConfigWorkflow(
        application=application,
        catalog_path=package.inputs / "catalog.properties",
    )
    old_catalog = package.inputs / "catalog.properties"
    raw_reader = Reader(old_catalog)
    raw_reader.root = package.root
    raw_reader.provider_values.update(
        {key: values[key] for key in raw_reader.provider_values if key in values}
    )
    reader = _PolicyReader(raw_reader, package.root)
    reader.source_commit = base.source.source_commit

    cli_actions: list[str] = []
    cli_source_markers: list[str | None] = []

    def runner(argv, *, input, stdout, stderr, timeout, check):
        del stdout, stderr, timeout, check
        action = argv[9]
        received_id = argv[11]
        cli_actions.append(action)
        live_values = parse_env(
            (package.root / ".env").read_text(encoding="utf-8"),
            schema=None,
            allow_unknown=True,
        )
        live_source = live_values.get("APP_REGISTRATION_SOURCE_JSON")
        cli_source_markers.append(
            json.loads(live_source)["source_version_marker"] if live_source else None
        )
        request_in = type("Input", (), {"buffer": io.BytesIO(input)})()
        out, err = io.StringIO(), io.StringIO()
        old_in, old_out, old_err = sys.stdin, sys.stdout, sys.stderr
        try:
            sys.stdin = request_in
            sys.stdout, sys.stderr = out, err
            code = resource_onboarding_command(action, received_id)
        finally:
            sys.stdin, sys.stdout, sys.stderr = old_in, old_out, old_err
        return SimpleNamespace(returncode=code, stdout=out.getvalue().encode(), stderr=err.getvalue().encode())

    cli = FixedDomainCli(container_id="a" * 64, runner=runner)
    adapter = ProductionOnboardingAdapter(
        runtime_root=package.root,
        environment="synthetic",
        source_commit=base.source.source_commit,
        catalog_path=old_catalog,
        cli=cli,
        reader=reader,
        provider_values=raw_reader.provider_values,
        config_workflow=workflow,
    )
    trusted_before = adapter._trusted_policy_snapshot()
    legacy_update = adapter._target_policy(
        {
            "mode": "CREDENTIAL_UPDATE",
            "proxmox_node": "bound-node",
            "proxmox_vm_id": 900,
            "connection_id": "bound",
        },
        trusted_before,
    )
    assert legacy_update["certificate_policy"] == "STRICT"
    credentials = {
        "hostname": "synthetic.invalid",
        "port": 3389,
        "username": "Administrator",
        "password": "synthetic-password",
        "domain": None,
    }
    accepted = adapter.authorize_submission(operation_id, credentials)
    assert accepted is not None
    acceptance = accepted["authorization"]
    assert acceptance["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
    assert acceptance["certificate_exception_approval"] == APPROVAL
    store = JobStore(tmp_path / "jobs", require_root=False)
    job, replay = store.create_or_replay(operation_id, credentials, frozen_policy=acceptance)
    assert replay is False and job["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"

    result = adapter.execute(
        store.load_job(operation_id), credentials, ExecutionContext(store, operation_id)
    )
    assert result.status == "PASS", result
    assert {"authorize", "begin-maintenance", "inspect", "complete", "end-maintenance"} <= set(cli_actions)
    assert len({marker for marker in cli_source_markers if marker is not None}) >= 3
    final_job = store.load_job(operation_id)
    phase_markers = []
    formal_ids = []
    for key in ("staged_off_output_path", "shadow_output_path", "active_output_path"):
        output_path = Path(final_job[key])
        values_for_phase = json.loads(output_path.read_text())
        phase_markers.append(json.loads(values_for_phase["APP_REGISTRATION_SOURCE_JSON"])["source_version_marker"])
    for key in ("formal_operation_id", "active_formal_operation_id"):
        if isinstance(final_job.get(key), str):
            formal_ids.append(final_job[key])
    assert len(set(phase_markers)) == 3
    assert len(formal_ids) == 2 and len(set(formal_ids)) == 2
    assert final_job["source_version_marker"] == marker
    assert final_job["current_source_version_marker"] == phase_markers[-1]
    assert isinstance(final_job.get("result_instance_id"), str)
    with session_factory() as session:
        from app.db.models import WorkspaceInstance

        registered = session.scalar(
            select(WorkspaceInstance).where(
                WorkspaceInstance.guacamole_connection_id == final_job["connection_id"]
            )
        )
        fence = session.scalar(select(GuacamoleMaintenanceFence))
        assert registered is not None and registered.status.value == "MAINTENANCE"
        assert fence is not None and fence.phase == "IDLE"

    inspect = cli.invoke("inspect", operation_id, {})
    assert inspect["authorization"]["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
    revoked_values = dict(application.store.read_revision(application.store.current().revision).values)
    revoked_values[POLICY_KEY] = "false"
    revoked = ConfigRevision.from_values(
        "policy-revoked", base.environment, base.source, revoked_values,
        parent_revision=application.store.current().revision,
        role_values=application.store.read_revision(application.store.current().revision).role_values,
        capability_rules=application.store.read_revision(application.store.current().revision).capability_rules,
    )
    application.store.bootstrap(revoked)
    (package.root / ".env").write_text("".join(f"{key}={value}\n" for key, value in sorted({**revoked.values, CONTROLLED_CAPABILITY_KEY: original_controlled_value}.items())))
    inspect_after_revoke = cli.invoke("inspect", operation_id, {})
    assert inspect_after_revoke["authorization"]["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
    with pytest.raises(OnboardingEffectUnknown):
        adapter.authorize_submission(operation2_id, credentials)

    engine.dispose()
