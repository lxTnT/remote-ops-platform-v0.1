"""FE-013D vertical seams against the real runtime config consumers.

The test intentionally keeps Docker/Java at their existing adapter boundary:
``FakeActionAdapter`` records the Compose effect and the C2 ``Reader`` exposes
the same bounded source/provider facts used by the production producer.  The
three config calls themselves are the real ``RuntimeApplication`` methods.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

TOOLS = Path(__file__).parents[1]
TESTS = Path(__file__).parent
for entry in (str(TOOLS), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.config import (  # noqa: E402
    CONTROLLED_CAPABILITY_KEY,
    ConfigRevision,
    SecretReference,
    parse_env,
)
from runtime_release.c2_config import validate_proof  # noqa: E402
from runtime_release.c2_producer import produce  # noqa: E402
from runtime_release.core import canonical_bytes, sha256  # noqa: E402
from runtime_release.onboarding import (  # noqa: E402
    ExecutionContext,
    OnboardingStage,
    ProductionOnboardingAdapter,
    RuntimeApplicationConfigWorkflow,
)
from runtime_release.operations import ActionOutcome, FakeActionAdapter  # noqa: E402
from runtime_release.owner import CapabilityState, OwnedCapabilitySnapshot, OwnerController  # noqa: E402

from test_c2_sources import Reader  # noqa: E402
from test_runtime_release_bootstrap import package as _bootstrap_package  # noqa: E402
from test_runtime_release_integration import FakeRenderer  # noqa: E402


@pytest.fixture
def prepared_package(tmp_path: Path, monkeypatch):
    """Reuse the bootstrap fixture's real material/registry setup in place."""

    factory = getattr(_bootstrap_package, "__wrapped__", _bootstrap_package)
    generator = factory(tmp_path)
    try:
        value = next(generator)
    except StopIteration:
        return
    try:
        _enrich_catalog_secret(value)
        value.test_monkeypatch = monkeypatch
        yield value
    finally:
        try:
            next(generator)
        except StopIteration:
            pass


def _enrich_catalog_secret(package) -> None:
    """Import the real fixture revision with the Guacamole catalog Secret."""

    revision = package.revision
    guacamole = revision.role_values.get("guacamole")
    if guacamole is None:
        raise AssertionError("prepared runtime is missing the guacamole role")
    catalog = SecretReference.from_value("guacamole", "guac_connection_catalog")
    if any(item.compose_name == catalog.compose_name for item in guacamole.secret_refs):
        return
    guacamole = replace(
        guacamole,
        secret_refs=(*guacamole.secret_refs, catalog),
        allowed_secrets=tuple(sorted({*guacamole.allowed_secrets, catalog.compose_name})),
    )
    roles = dict(revision.role_values)
    roles["guacamole"] = guacamole
    enriched = ConfigRevision.from_values(
        "base-fe013d-catalog",
        revision.environment,
        revision.source,
        revision.values,
        parent_revision=revision.revision,
        role_values=roles,
        capability_rules=revision.capability_rules,
        pve_host_mapping=revision.pve_host_mapping,
    )
    package.store.bootstrap(enriched)
    package.revision = enriched
    configured_path = package.root / "config" / "CONFIGURED.json"
    if configured_path.is_file():
        configured = json.loads(configured_path.read_text(encoding="utf-8"))
        configured.update(
            target_revision=enriched.revision,
            revision_fingerprint=enriched.fingerprint,
        )
        configured_path.write_bytes(canonical_bytes(configured))
        configured_path.chmod(0o600)


def _declaration(connection_id: str, vm_id: int, *, node: str = "synthetic-node") -> dict[str, object]:
    return {
        "provider": "primary",
        "proxmox_node": node,
        "proxmox_vm_id": vm_id,
        "connection_id": connection_id,
        "certificate_policy": "STRICT",
    }


def _bound_reader(package, catalog: Path) -> Reader:
    reader = Reader(catalog)
    current = package.revision.values
    for key in (
        "APP_PROXMOX_API_BASE_URL",
        "PROXMOX_API_TOKEN_FILE",
        "PROXMOX_CA_CERT_HOST_PATH",
        "APP_MYSQL_DATABASE",
        "APP_MYSQL_USER",
        "APP_MYSQL_VOLUME_NAME",
    ):
        assert key in current, key
        reader.provider_values[key] = current[key]
    assert all(reader.provider_values[key] == current[key] for key in reader.provider_values)
    _attach_source_reader(package, reader)
    return reader


def _attach_source_reader(package, reader):
    """Replace only Docker observation; retain live proof/isolation validators."""
    from runtime_release import c2_producer

    reader.root = package.root

    class ObservedDockerReader:
        def bindings(self):
            return reader.bindings()

        def loaded_catalog(self):
            return reader.loaded_catalog()

        def service(self, role):
            values = parse_env((package.root / ".env").read_text(), schema=None, allow_unknown=True)
            environment = {
                key: values[key]
                for key in ("APP_REGISTRATION_SOURCE_JSON", "APP_REGISTRATION_ENABLED")
                if role == "api" and key in values
            }
            return {"Config": {"Env": [key + "=" + value for key, value in environment.items()], "Labels": {
                "com.docker.compose.project.working_dir": str(package.root),
                "org.opencontainers.image.revision": package.revision.source.source_commit,
            }}, "Mounts": []}

    def factory(root, project, **kwargs):
        assert Path(root) == package.root and project == "synthetic"
        return ObservedDockerReader()

    package.test_monkeypatch.setattr(c2_producer, "DockerSourceReader", factory)


def _ensure_owner_snapshot(application: RuntimeApplication, package) -> None:
    """Publish the owner fact through OwnerController's read/verify path."""

    env_path = package.root / ".env"
    raw = env_path.read_bytes()
    actual_values = parse_env(raw.decode("utf-8"), schema=None, allow_unknown=True)
    actual_raw_value = actual_values.get(CONTROLLED_CAPABILITY_KEY)
    assert actual_raw_value in {"true", "false"}
    actual_enabled = actual_raw_value == "true"
    current = application.store.current()
    assert current is not None
    revision = application.store.read_revision(current.revision)
    # The bootstrap fixture is intentionally seeded from the actual private
    # .env.  Align the disposable action adapter with that observed fact
    # before OwnerController takes its read-only observation; the helper must
    # never manufacture an ON proof for an OFF source (or vice versa).
    owner_adapter = application.adapter
    if not isinstance(owner_adapter, FakeActionAdapter):
        raise AssertionError("vertical owner fixture requires the bounded action adapter")
    owner_adapter.env_enabled = actual_enabled
    owner_adapter.db_enabled = actual_enabled
    owner_adapter.worker_state = "RUNNING" if actual_enabled else "STOPPED"
    owner_adapter.admission = actual_enabled
    baseline = OwnedCapabilitySnapshot(
        value=actual_enabled,
        raw=raw,
        version_root=str(package.root),
        source_commit=revision.source.source_commit,
        config_revision=current.revision,
        trusted=True,
        completed=True,
        producer="initial_import",
        accepted=True,
        owner_uid=0,
    )
    observed = owner_adapter.observe()
    controller = OwnerController(
        adapter=owner_adapter,
        journal_dir=application.registry_root / "journal",
        owner_dir=application.registry_root / "owner",
        environment="synthetic",
        project="synthetic",
        source_verifier=application._verify_owner_source,
    )
    state = CapabilityState(
        current_env=raw,
        baseline=baseline,
        version_root=str(package.root),
        source_commit=baseline.source_commit,
        config_revision=current.revision,
        db_enabled=observed.db_enabled,
        worker_state=observed.worker_state,
        admission=observed.admission,
        env_path=env_path,
        environment="synthetic",
        project="synthetic",
        source_manifest_sha256=sha256((package.root / "MANIFEST-SHA256.txt").read_bytes()),
    )
    result = controller.restore(state, final_state="preserve", operation_id=str(uuid4()))
    assert result.status == "COMMITTED", result


class _OnboardingRenderer(FakeRenderer):
    """Compose boundary seam that retains the real registration projections."""

    def render_json(self, compose_text, env, *, project_directory=None):
        rendered = super().render_json(
            compose_text,
            env,
            project_directory=project_directory,
        )
        for service in ("api",):
            environment = rendered["services"].setdefault(service, {}).setdefault("environment", {})
            # The shared renderer adds an integration-only CORS field that
            # is absent from this bootstrap fixture's observed role facts.
            environment.pop("APP_CORS_ORIGINS", None)
            for key in (
                "APP_REGISTRATION_SOURCE_JSON",
                "APP_REGISTRATION_ENABLED",
            ):
                if key in env:
                    environment[key] = env[key]
        catalog_path = env.get("GUACAMOLE_CONNECTION_CATALOG_HOST_PATH")
        if catalog_path is not None:
            guacamole = rendered["services"].setdefault("guacamole", {})
            secrets = guacamole.setdefault("secrets", [])
            if "guac_connection_catalog" not in {
                item if isinstance(item, str) else item.get("source")
                for item in secrets
            }:
                secrets.append("guac_connection_catalog")
            rendered.setdefault("secrets", {})["guac_connection_catalog"] = {"file": catalog_path}
        return rendered


@pytest.mark.skipif(os.name != "posix", reason="real private runtime publication is Linux-only")
def test_real_runtime_application_three_phase_config_chain(prepared_package):
    """Use real import/plan/apply for staged, shadow and ACTIVE phases."""

    package = prepared_package
    renderer = _OnboardingRenderer()
    action_adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
    assert action_adapter.db_enabled is True and action_adapter.env_enabled is True
    application = RuntimeApplication(
        package.registry,
        "synthetic",
        package.root,
        renderer=renderer,
        adapter=action_adapter,
    )
    lock_root = package.registry.parent / "vertical-locks"
    lock_root.mkdir(mode=0o700)
    application.engine.high_lock_path = lock_root / "high.lock"
    application.engine.control_lock_path = lock_root / "control.lock"
    _ensure_owner_snapshot(application, package)
    workflow = RuntimeApplicationConfigWorkflow(
        application=application,
        catalog_path=package.inputs / "catalog.properties",
    )

    old_catalog = package.inputs / "catalog.properties"
    old_bytes = old_catalog.read_bytes()
    reader = _bound_reader(package, old_catalog)
    old_declarations = [_declaration("bound", 900, node="bound-node")]
    new_declarations = [_declaration("new", 901)]
    shadow_declarations = old_declarations + new_declarations
    credentials = {
        "hostname": "synthetic.invalid",
        "port": 3389,
        "username": "synthetic-user",
        "password": "synthetic-password",
        "domain": None,
    }
    operation_id = str(uuid4())
    job_dir = package.inputs / "onboarding-job"
    job_dir.mkdir(mode=0o700)
    job = {"job_dir": str(job_dir)}
    adapter = ProductionOnboardingAdapter(
        runtime_root=package.root,
        environment="synthetic",
        source_commit=package.revision.source.source_commit,
        catalog_path=old_catalog,
        cli=SimpleNamespace(),
        reader=reader,
        provider_values=reader.provider_values,
        config_workflow=workflow,
    )
    authorized = {
        "mode": "CREATE",
        "target": new_declarations[0],
        "old_declarations": old_declarations,
        "new_declarations": new_declarations,
        "shadow_declarations": shadow_declarations,
        "active_declarations": shadow_declarations,
    }
    candidate, _ = adapter._write_candidate(job, credentials, authorized)
    assert old_catalog.read_bytes() == old_bytes
    assert b"connection.bound.parameter.password=synthetic-not-a-real-password\n" in candidate.read_bytes()
    assert b"connection.new.parameter.password=synthetic-password\n" in candidate.read_bytes()

    def approval(name: str, declarations: list[dict[str, object]]) -> Path:
        path = job_dir / name
        path.write_bytes(canonical_bytes({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": declarations}))
        path.chmod(0o600)
        return path

    def produce_phase(name: str, catalog: Path, declarations: list[dict[str, object]], state: str):
        return produce(
            reader=reader,
            catalog_path=catalog,
            declarations_path=approval(name + "-approval.json", declarations),
            output=job_dir / name,
            environment="synthetic",
            version_root=package.root,
            source_commit=package.revision.source.source_commit,
            state=state,
            provider_values=reader.provider_values,
        )

    staged = produce_phase("staged-off", old_catalog, old_declarations, "STAGED")
    staged_values = json.loads(Path(staged["output_path"]).read_text(encoding="utf-8"))
    drifted_provider = {**reader.provider_values, "APP_MYSQL_DATABASE": "drifted-database"}
    with pytest.raises(Exception):
        validate_proof(
            {**staged_values, **drifted_provider},
            environment="synthetic",
            version_root=package.root,
            source_commit=package.revision.source.source_commit,
        )
    staged_result = workflow.apply(
        operation_id=operation_id,
        generation=1,
        source_values=Path(staged["output_path"]),
        candidate_catalog=old_catalog,
        mode="CREATE",
        phase="staged-off",
        catalog_path=old_catalog,
    )
    assert staged_result.get("reason_code") in {"NONE", "CONFIG_FAILED", "CONFIG_EFFECT_UNKNOWN", "SOURCE_CHANGED", "CURRENT_CONFIG_PUBLISH_UNKNOWN", "EFFECT_COMPLETION_UNKNOWN"}, staged_result
    assert staged_result["status"] == "COMMITTED", staged_result
    assert staged_result["reason_code"] == "NONE", staged_result

    reader.consumed = True
    shadow = produce_phase("shadow-reload", candidate, shadow_declarations, "STAGED")
    shadow_result = workflow.apply(
        operation_id=operation_id,
        generation=1,
        source_values=Path(shadow["output_path"]),
        candidate_catalog=candidate,
        mode="CREATE",
        phase="shadow-reload",
        catalog_path=candidate,
    )
    assert shadow_result.get("reason_code") in {"NONE", "CONFIG_FAILED", "CONFIG_EFFECT_UNKNOWN", "SOURCE_CHANGED", "CURRENT_CONFIG_PUBLISH_UNKNOWN", "EFFECT_COMPLETION_UNKNOWN"}, shadow_result
    assert shadow_result["status"] == "COMMITTED", shadow_result
    assert shadow_result["reason_code"] == "NONE", shadow_result
    reader.path = candidate

    active = produce_phase("active", candidate, shadow_declarations, "ACTIVE")
    active_result = workflow.activate(
        operation_id=operation_id,
        generation=1,
        source_values=Path(active["output_path"]),
        candidate_catalog=candidate,
        mode="CREATE",
    )
    assert active_result.get("reason_code") in {"NONE", "CONFIG_FAILED", "CONFIG_EFFECT_UNKNOWN", "SOURCE_CHANGED", "CURRENT_CONFIG_PUBLISH_UNKNOWN", "EFFECT_COMPLETION_UNKNOWN"}, active_result
    assert active_result["status"] == "COMMITTED", active_result
    assert active_result["reason_code"] == "NONE", active_result
    assert old_catalog.read_bytes() == old_bytes

    registry = package.registry / "synthetic"
    staged_plan = json.loads((registry / "onboarding" / operation_id / "plan-staged-off.json").read_text())
    shadow_plan = json.loads((registry / "onboarding" / operation_id / "plan-shadow-reload.json").read_text())
    active_plan = json.loads((registry / "onboarding" / operation_id / "plan-active.json").read_text())
    staged_services = set(staged_plan["operation_plan"]["services"])
    shadow_services = set(shadow_plan["operation_plan"]["services"])
    active_services = set(active_plan["operation_plan"]["services"])
    assert "api" in staged_services
    assert "guacamole" in shadow_services
    assert active_services <= {"api"}
    for plan in (staged_plan, shadow_plan, active_plan):
        operation = plan["operation_plan"]
        assert operation["source_commit"] == package.revision.source.source_commit
        assert operation["version_root"] == str(package.root)
    assert application.store.current().revision == active_plan["operation_plan"]["target_revision"]


def test_backend_projection_keeps_status_monotonic_for_three_phases():
    """Feed the exact host sequence through the real backend projection."""

    pytest.importorskip("sqlalchemy")
    backend = Path(__file__).parents[2] / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    # Some developer environments expose an unrelated ``app`` package on
    # PYTHONPATH.  Remove that already-imported package before loading the
    # repository's backend projection seam.
    for module_name in list(sys.modules):
        if module_name == "app" or module_name.startswith("app."):
            del sys.modules[module_name]
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.db.models import Hospital, User, UserRole, UserStatus, WorkspacePool
    from app.onboarding_contract import OnboardingMode
    from app.workspaces.onboarding import apply_host_projection, create_operation

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            user = User(name="synthetic", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
            pool = WorkspacePool(name="synthetic", compatibility_key="rdp-default", enabled=True)
            hospital = Hospital(external_hospital_id="synthetic", name="synthetic")
            session.add_all([user, pool, hospital])
            session.flush()
            operation = create_operation(
                session,
                actor_user_id=user.id,
                operation_key=uuid4(),
                mode=OnboardingMode.CREATE,
                proxmox_node="synthetic-node",
                proxmox_vm_id=901,
                pve_selection_marker="a" * 64,
                pool_id=pool.id,
                dedicated_environment_id=None,
                compatibility_key="rdp-default",
                instance_id=None,
                retry_of=None,
            )
            session.commit()
            for sequence, stage in enumerate(("STAGING", "VERIFYING_JAVA", "ACTIVATING"), start=1):
                apply_host_projection(
                    session,
                    operation_id=operation.id,
                    sequence=sequence,
                    status="APPLYING",
                    stage=stage,
                    reason_code="NONE",
                )
            apply_host_projection(
                session,
                operation_id=operation.id,
                sequence=4,
                status="REGISTERING",
                stage="VERIFYING_JAVA",
                reason_code="NONE",
            )
            assert operation.status.value == "REGISTERING"
            assert operation.stage.value == "VERIFYING_JAVA"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.skipif(os.name != "posix", reason="real config journal/CAS recovery is Linux-only")
def test_real_config_unknown_before_cas_confirms_once_without_control_replay(prepared_package, monkeypatch):
    """A completed external effect may finalize its original child CAS once."""

    package = prepared_package
    action_adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
    assert action_adapter.db_enabled is True and action_adapter.env_enabled is True
    application = RuntimeApplication(
        package.registry,
        "synthetic",
        package.root,
        renderer=_OnboardingRenderer(),
        adapter=action_adapter,
    )
    lock_root = package.registry.parent / "unknown-locks"
    lock_root.mkdir(mode=0o700)
    application.engine.high_lock_path = lock_root / "high.lock"
    application.engine.control_lock_path = lock_root / "control.lock"
    _ensure_owner_snapshot(application, package)
    workflow = RuntimeApplicationConfigWorkflow(
        application=application,
        catalog_path=package.inputs / "catalog.properties",
    )
    old_catalog = package.inputs / "catalog.properties"
    reader = _bound_reader(package, old_catalog)
    job_dir = package.inputs / "unknown-job"
    job_dir.mkdir(mode=0o700)
    old_declaration = _declaration("bound", 900, node="bound-node")
    approval = job_dir / "approval.json"
    approval.write_bytes(canonical_bytes({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": [old_declaration]}))
    approval.chmod(0o600)
    produced = produce(
        reader=reader,
        catalog_path=old_catalog,
        declarations_path=approval,
        output=job_dir / "producer-staged",
        environment="synthetic",
        version_root=package.root,
        source_commit=package.revision.source.source_commit,
        state="STAGED",
        provider_values=reader.provider_values,
    )
    operation_id = str(uuid4())

    def unknown_completion(_plan):
        return ActionOutcome("UNKNOWN", "EFFECT_COMPLETION_UNKNOWN")

    with monkeypatch.context() as effect_patch:
        effect_patch.setattr(application.engine, "completion_publisher", unknown_completion)
        applied = workflow.apply(
            operation_id=operation_id,
            generation=1,
            source_values=Path(produced["output_path"]),
            candidate_catalog=old_catalog,
            mode="CREATE",
            phase="staged-off",
            catalog_path=old_catalog,
        )
    assert applied["status"] in {"FINALIZATION_PENDING", "UNKNOWN"}
    assert applied.get("reason_code") in {"EFFECT_COMPLETION_UNKNOWN", "NONE"}
    formal_id = applied["formal_operation_id"]
    plan_path = package.registry / "synthetic" / "onboarding" / operation_id / "plan-staged-off.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))["operation_plan"]
    plan_hash = sha256(canonical_bytes(plan))
    assert workflow.current_config_evidence(operation_id, formal_operation_id=formal_id, formal_plan_sha256=plan_hash)
    before_mutations = [call for call in action_adapter.calls if call in {"disable", "enable", "up"}]

    root_store = __import__("runtime_release.onboarding", fromlist=["JobStore"]).JobStore(
        package.inputs / "unknown-root-job", require_root=False
    )
    root_store.create_or_replay(
        operation_id,
        {"hostname": "synthetic.invalid", "port": 3389, "username": "synthetic", "password": "synthetic-password", "domain": None},
    )
    root_store.update_job(
        operation_id,
        status="NEEDS_ATTENTION",
        stage="APPLYING_CATALOG",
        host_phase="staged-off",
        generation=1,
        mode="CREATE",
        formal_operation_id=formal_id,
        formal_plan_sha256=plan_hash,
        catalog_base_path=str(old_catalog),
        catalog_base_sha256=sha256(old_catalog.read_bytes()),
        staged_off_output_path=str(produced["output_path"]),
        candidate_catalog=str(old_catalog),
    )
    root_context = ExecutionContext(root_store, operation_id)
    root_context.intent(
        stage=OnboardingStage.APPLYING_CATALOG.value,
        argv=["config", "import-plan-apply", "staged-off"],
        effect="normal-config-import-plan-apply",
    )
    root_context.result(
        stage=OnboardingStage.APPLYING_CATALOG.value,
        result={"formal_operation_id": formal_id},
    )
    root_adapter = ProductionOnboardingAdapter(
        runtime_root=package.root,
        environment="synthetic",
        source_commit=package.revision.source.source_commit,
        catalog_path=old_catalog,
        cli=SimpleNamespace(),
        reader=reader,
        provider_values=reader.provider_values,
        config_workflow=workflow,
    )
    proof = root_adapter._root_inspect_payload(root_store.load_job(operation_id), 1, effect_phase="staged-off")
    assert all(proof[key] is True for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified"))
    missing = dict(proof)
    missing.pop("effects_verified")
    rejected = workflow.confirm(operation_id=formal_id, generation=1, effect_proof=missing)
    assert rejected["status"] in {"UNKNOWN", "NEEDS_ATTENTION"}

    confirmed = workflow.confirm(operation_id=formal_id, generation=1, effect_proof=proof)
    assert confirmed["status"] in {"COMMITTED", "COMPLETE"}
    assert application.store.current().revision == plan["target_revision"]
    after_mutations = [call for call in action_adapter.calls if call in {"disable", "enable", "up"}]
    assert after_mutations == before_mutations


@pytest.mark.parametrize("resume_phase", ["staged-off", "shadow-reload", "active"])
@pytest.mark.skipif(os.name != "posix", reason="real three-phase restart seam is Linux-only")
def test_real_three_phase_resume_continues_only_unissued_phases(prepared_package, resume_phase):
    package = prepared_package
    action_adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
    assert action_adapter.db_enabled is True and action_adapter.env_enabled is True
    application = RuntimeApplication(
        package.registry,
        "synthetic",
        package.root,
        renderer=_OnboardingRenderer(),
        adapter=action_adapter,
    )
    lock_root = package.registry.parent / f"resume-{resume_phase}-locks"
    lock_root.mkdir(mode=0o700)
    application.engine.high_lock_path = lock_root / "high.lock"
    application.engine.control_lock_path = lock_root / "control.lock"
    _ensure_owner_snapshot(application, package)
    workflow = RuntimeApplicationConfigWorkflow(
        application=application,
        catalog_path=package.inputs / "catalog.properties",
    )
    old_catalog = package.inputs / "catalog.properties"
    reader = _bound_reader(package, old_catalog)
    old_declarations = [_declaration("bound", 900, node="bound-node")]
    new_declarations = [_declaration("new", 901)]
    shadow_declarations = old_declarations + new_declarations
    operation_id = str(uuid4())
    adapter = ProductionOnboardingAdapter(
        runtime_root=package.root,
        environment="synthetic",
        source_commit=package.revision.source.source_commit,
        catalog_path=old_catalog,
        cli=SimpleNamespace(),
        reader=reader,
        provider_values=reader.provider_values,
        config_workflow=workflow,
    )
    credentials = {
        "hostname": "synthetic.invalid",
        "port": 3389,
        "username": "synthetic-user",
        "password": "synthetic-password",
        "domain": None,
    }
    store = __import__("runtime_release.onboarding", fromlist=["JobStore"]).JobStore(
        package.inputs / f"resume-jobs-{resume_phase}", require_root=False
    )
    store.create_or_replay(operation_id, credentials)
    job_dir = store._job_dir(operation_id)
    authorized = {
        "mode": "CREATE",
        "target": new_declarations[0],
        "old_declarations": old_declarations,
        "new_declarations": new_declarations,
        "shadow_declarations": shadow_declarations,
        "active_declarations": shadow_declarations,
    }
    job = {"job_dir": str(job_dir)}
    candidate, _ = adapter._write_candidate(job, credentials, authorized)

    def approval(name: str, declarations: list[dict[str, object]]) -> Path:
        path = job_dir / name
        path.write_bytes(canonical_bytes({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": declarations}))
        path.chmod(0o600)
        return path

    def produced(name: str, catalog: Path, declarations: list[dict[str, object]], state: str):
        return produce(
            reader=reader,
            catalog_path=catalog,
            declarations_path=approval(name + "-approval.json", declarations),
            output=job_dir / name,
            environment="synthetic",
            version_root=package.root,
            source_commit=package.revision.source.source_commit,
            state=state,
            provider_values=reader.provider_values,
        )

    staged = produced("staged-off", old_catalog, old_declarations, "STAGED")
    staged_result = workflow.apply(
        operation_id=operation_id,
        generation=1,
        source_values=Path(staged["output_path"]),
        candidate_catalog=old_catalog,
        mode="CREATE",
        phase="staged-off",
        catalog_path=old_catalog,
    )
    phase_ids = {"staged-off": staged_result["formal_operation_id"]}
    if resume_phase in {"shadow-reload", "active"}:
        reader.consumed = True
        shadow = produced("shadow-reload", candidate, shadow_declarations, "STAGED")
        shadow_result = workflow.apply(
            operation_id=operation_id,
            generation=1,
            source_values=Path(shadow["output_path"]),
            candidate_catalog=candidate,
            mode="CREATE",
            phase="shadow-reload",
            catalog_path=candidate,
        )
        phase_ids["shadow-reload"] = shadow_result["formal_operation_id"]
        reader.path = candidate
    if resume_phase == "active":
        active = produced("active", candidate, shadow_declarations, "ACTIVE")
        active_output_path = str(active["output_path"])
        active_result = workflow.activate(
            operation_id=operation_id,
            generation=1,
            source_values=Path(active["output_path"]),
            candidate_catalog=candidate,
            mode="CREATE",
        )
        phase_ids["active"] = active_result["formal_operation_id"]

    result_instance_id = str(uuid4())
    source_marker = str(uuid4())
    registration_result = {
        "source": "DB_REGISTRATION_RESULT_V1",
        "operation_id": operation_id,
        "result_instance_id": result_instance_id,
        "proxmox_node": "synthetic-node",
        "proxmox_vm_id": 901,
        "connection_id": "new",
        "source_version_marker": source_marker,
    }

    class Cli:
        def __init__(self):
            self.calls: list[tuple[str, dict[str, object]]] = []

        @staticmethod
        def argv(action, operation_id):
            return ["fixed", action, operation_id]

        def invoke(self, action, received_id, payload):
            self.calls.append((action, dict(payload)))
            if action == "inspect":
                if payload.get("evidence_source") is None:
                    reader.path = candidate
                response = {"operation": {"id": received_id, "status": "REGISTERING", "stage": "VERIFYING_JAVA"}, "generation": 1, "fence": {"generation": 1}}
                if payload.get("evidence_source") is not None:
                    proof = adapter._root_inspect_payload(
                        store.load_job(received_id),
                        1,
                        effect_phase=store.load_job(received_id).get("host_phase", resume_phase),
                    )
                    response.update({key: proof[key] for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")})
                return response
            if action == "complete":
                return {"operation": {"id": received_id, "status": "REGISTERING", "stage": "REGISTERED", "result_instance_id": result_instance_id}, "generation": 1, "fence": {"generation": 1}, "registration_result": registration_result}
            if action == "end-maintenance":
                return {"operation": {"id": received_id, "status": "COMPLETED", "stage": "COMPLETED", "result_instance_id": result_instance_id}, "generation": 1, "fence": {"generation": 1}, "registration_result": registration_result, "credentials_released": True}
            if action == "report":
                return {"operation": {"id": received_id, "status": payload.get("status")}, "sequence": payload.get("sequence")}
            raise AssertionError(f"unexpected action {action}")

    cli = Cli()
    adapter.cli = cli
    formal_id = phase_ids[resume_phase]
    plan_path = package.registry / "synthetic" / "onboarding" / operation_id / f"plan-{resume_phase}.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))["operation_plan"]
    store.update_job(
        operation_id,
        status="NEEDS_ATTENTION",
        stage="APPLYING_CATALOG",
        generation=1,
        host_phase=resume_phase,
        mode="CREATE",
        staged_off_output_path=str(staged["output_path"]),
        candidate_catalog=str(candidate),
        catalog_base_path=str(old_catalog),
        catalog_base_sha256=sha256(old_catalog.read_bytes()),
        source_version_marker=source_marker,
        connection_id="new",
        old_declarations=old_declarations,
        new_declarations=new_declarations,
        shadow_declarations=shadow_declarations,
        active_declarations=shadow_declarations,
        **({"active_formal_operation_id": formal_id} if resume_phase == "active" else {"formal_operation_id": formal_id}),
        **({"active_output_path": active_output_path} if resume_phase == "active" else {}),
        **({"shadow_output_path": str(shadow["output_path"])} if resume_phase in {"shadow-reload", "active"} else {}),
        formal_plan_sha256=sha256(canonical_bytes(plan)),
    )
    context = ExecutionContext(store, operation_id)
    evidence_stage = {
        "staged-off": "APPLYING_CATALOG",
        "shadow-reload": "VERIFYING_JAVA",
        "active": "ACTIVATING",
    }[resume_phase]
    context.intent(
        stage=evidence_stage,
        argv=["test", "bounded-resume-observation"],
        effect="bounded-resume-observation",
    )
    context.result(
        stage=evidence_stage,
        result={"status": "COMPLETED", "formal_operation_id": formal_id},
    )
    result = adapter._resume_tail(store.load_job(operation_id), context)
    assert result is not None and result.status == "PASS"
    assert result.reason_code == "NONE"
    assert not any(action in {"authorize", "begin-maintenance"} for action, _payload in cli.calls)
    assert candidate.read_bytes() != old_catalog.read_bytes()
    phase_dir = package.registry / "synthetic" / "onboarding" / operation_id
    assert (phase_dir / "plan-active.json").is_file()
    if resume_phase == "staged-off":
        assert (phase_dir / "plan-shadow-reload.json").is_file()
