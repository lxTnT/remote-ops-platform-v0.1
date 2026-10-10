"""Production facade for the bounded V2 runtime commands.

The facade owns request validation and trusted registry/version-root selection.
The CLI can remain a thin argument parser while this module keeps typed config
revisions, immutable plan identities, controlled owner recovery, and safe
result projections together.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .config import (
    ActualConfigSnapshot,
    CONTROLLED_CAPABILITY_KEY,
    ConfigPlan,
    ConfigRevision,
    CurrentConfigStore,
    SourceIdentity,
    SubprocessComposeRenderer,
    build_compose_render,
    create_plan,
    reconcile_config,
    validate_plan,
)
from .layout import resolve_layout
from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, read_private_json, sha256
from .operations import ActionAdapter, ActionOutcome, OperationEngine, OperationPlan, SubprocessActionAdapter
from .owner import CapabilityState, ControlObservation, OwnedCapabilitySnapshot, OwnerController, load_owned_snapshot


_COMMANDS = {
    "status", "logs", "config import", "config plan", "config apply",
    "config reconcile", "deploy plan", "deploy apply", "deploy resume",
    "pve status", "pve enable", "pve disable", "pve restore-preserve", "pve restore-off",
}
_HEX40 = re.compile(r"[0-9a-f]{40}\Z")


def _fail(code: str) -> None:
    raise ReleaseError(code)


def _trusted_directory(path: Path, *, code: str = "REGISTRY_ROOT_INVALID") -> Path:
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        _fail(code)
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        item = current.lstat()
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
            _fail(code)
        if os.name == "posix" and (item.st_uid != 0 or stat.S_IMODE(item.st_mode) & 0o022):
            _fail(code)
    return path


def _trusted_file(path: Path, *, code: str = "VERSION_ROOT_INVALID") -> Path:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        _fail(code)
    _trusted_directory(path.parent, code=code)
    item = path.lstat()
    if not stat.S_ISREG(item.st_mode) or item.st_nlink != 1:
        _fail(code)
    return path


def _plain(value: Any) -> Any:
    if hasattr(value, "as_mapping") and callable(value.as_mapping):
        return _plain(value.as_mapping())
    if hasattr(value, "to_mapping") and callable(value.to_mapping):
        return _plain(value.to_mapping())
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _redact_projection(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key).upper()
            if any(token in name for token in ("PASSWORD", "SECRET", "TOKEN", "PRIVATE_KEY")):
                result[str(key)] = "REDACTED"
            else:
                result[str(key)] = _redact_projection(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact_projection(item) for item in value]
    return _plain(value)


def _write_private_json(path: Path, value: Mapping[str, Any]) -> None:
    if not path.is_absolute():
        _fail("OUTPUT_PATH_INVALID")
    _trusted_directory(path.parent, code="OUTPUT_PATH_INVALID")
    atomic_write(path, canonical_bytes(value), mode=0o600, replace=False)


class _PlanningAdapter:
    """No-runtime adapter used only while producing immutable plans."""

    child_acquires_control_lock = False

    def _fail(self) -> None:
        _fail("RUNTIME_ADAPTER_REQUIRED")

    def observe(self):
        self._fail()

    def read_admission(self):
        self._fail()

    def disable(self, *, reason: str, **kwargs: Any):
        del reason, kwargs
        self._fail()

    def enable(self, *, reason: str, **kwargs: Any):
        del reason, kwargs
        self._fail()

    def up(self, services: Sequence[str], *, root: Path, project: str):
        del services, root, project
        self._fail()

    def logs(self, services: Sequence[str], *, root: Path, project: str):
        del services, root, project
        self._fail()


class _OwnedCapabilityResolver:
    def __init__(
        self,
        *,
        environment: str,
        snapshot_path: Path,
        loader: Callable[[str | os.PathLike[str]], OwnedCapabilitySnapshot],
    ):
        self.environment = environment
        self.snapshot_path = snapshot_path
        self.loader = loader

    def resolve(
        self,
        *,
        environment: str,
        version_root: str,
        source_commit: str,
        config_revision: str | None,
    ):
        if environment != self.environment:
            _fail("CAPABILITY_INPUT_IDENTITY_MISMATCH")
        snapshot = self.loader(self.snapshot_path)
        if (
            snapshot.key != CONTROLLED_CAPABILITY_KEY
            or snapshot.version_root != version_root
            or snapshot.source_commit != source_commit
            or config_revision is not None and snapshot.config_revision != config_revision
            or snapshot.accepted is not True
            or snapshot.owner_uid != 0
        ):
            _fail("CAPABILITY_OBSERVATION_STALE")
        from .config import CapabilityObservation

        return CapabilityObservation(
            key=CONTROLLED_CAPABILITY_KEY,
            value=snapshot.value,
            resolver="inherit_active",
            validated=True,
            source_commit=source_commit,
            config_revision=config_revision,
        )


class RuntimeApplication:
    """Finite production command facade used by the thin CLI."""

    def __init__(
        self,
        registry_root: Path,
        environment: str,
        version_root: Path | None = None,
        *,
        renderer: Any | None = None,
        adapter: ActionAdapter | None = None,
        snapshot_loader: Callable[[str | os.PathLike[str]], OwnedCapabilitySnapshot] = load_owned_snapshot,
    ) -> None:
        base_root = _trusted_directory(Path(registry_root))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", environment):
            _fail("ENVIRONMENT_INVALID")
        self.environment = environment
        self.registry_root = self._trusted_environment_root(base_root / environment)
        self.store = CurrentConfigStore(self.registry_root, environment=environment)
        self.snapshot_loader = snapshot_loader
        self.version_root = self._select_version_root(version_root)
        self.renderer = renderer or SubprocessComposeRenderer()
        self.adapter = adapter
        snapshot_path = self.registry_root / "owner" / "current.json"
        self.resolver = _OwnedCapabilityResolver(
            environment=environment,
            snapshot_path=snapshot_path,
            loader=snapshot_loader,
        )
        self.owner_controller: OwnerController | None = None
        self._runtime_ready = False
        if adapter is not None:
            self._init_runtime(adapter, project=environment)
        else:
            self.engine = OperationEngine(
                root=self.version_root,
                environment=environment,
                project=environment,
                adapter=_PlanningAdapter(),
                journal_dir=self.registry_root / "journal",
                revision_store=self.store,
                active_store=self.store,
            )

    def _trusted_environment_root(self, path: Path) -> Path:
        if not path.is_absolute() or path.is_symlink() or not path.is_dir():
            _fail("REGISTRY_ENVIRONMENT_INVALID")
        item = path.lstat()
        if os.name == "posix" and (item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o700):
            _fail("REGISTRY_ENVIRONMENT_INVALID")
        return _trusted_directory(path, code="REGISTRY_ENVIRONMENT_INVALID")

    def _init_runtime(self, adapter: ActionAdapter, *, project: str) -> None:
        self.adapter = adapter
        self.owner_controller = OwnerController(
            adapter=adapter,
            journal_dir=self.registry_root / "journal",
            owner_dir=self.registry_root / "owner",
            snapshot_loader=self.snapshot_loader,
        )
        self.engine = OperationEngine(
            root=self.version_root,
            environment=self.environment,
            project=project,
            adapter=adapter,
            journal_dir=self.registry_root / "journal",
            revision_store=self.store,
            active_store=self.store,
            file_publisher=self._publish_config_files,
            owner_controller=self.owner_controller,
        )
        self._runtime_ready = True

    def _ensure_runtime(self) -> None:
        if self._runtime_ready:
            return
        adapter, project = self._build_adapter()
        self._init_runtime(adapter, project=project)

    def _select_version_root(self, requested: Path | None) -> Path:
        if requested is not None:
            root = _trusted_directory(Path(requested))
            layout = resolve_layout(root, allow_legacy=False)
            current = self.store.current()
            if current is not None:
                revision = self.store.read_revision(current.revision)
                if layout.source_commit != revision.source.source_commit:
                    _fail("SOURCE_COMMIT_MISMATCH")
            return layout.root
        active = self.store.read_active_selection()
        if not isinstance(active, Mapping):
            _fail("VERSION_ROOT_UNAVAILABLE")
        value = active.get("version_root", active.get("package_root"))
        if not isinstance(value, str):
            _fail("VERSION_ROOT_UNAVAILABLE")
        root = _trusted_directory(Path(value))
        layout = resolve_layout(root, allow_legacy=False)
        return layout.root

    def _build_adapter(self) -> tuple[SubprocessActionAdapter, str]:
        descriptor_path = _trusted_file(
            self.registry_root / "host-runtime.json",
            code="HOST_RUNTIME_DESCRIPTOR_MISSING",
        )
        descriptor = read_private_json(descriptor_path, expected_uid=0)
        if not isinstance(descriptor, Mapping):
            _fail("HOST_RUNTIME_DESCRIPTOR_INVALID")
        host_python = descriptor.get("python")
        host_path = descriptor.get("path")
        if (
            not isinstance(host_python, str)
            or not Path(host_python).is_absolute()
            or not isinstance(host_path, list)
            or not host_path
            or any(not isinstance(item, str) or not Path(item).is_absolute() for item in host_path)
        ):
            _fail("HOST_RUNTIME_DESCRIPTOR_INVALID")
        _trusted_file(Path(host_python), code="HOST_RUNTIME_INVALID")
        for item in host_path:
            _trusted_directory(Path(item))
        env_path = _trusted_file(self.version_root / ".env", code="CONFIG_SOURCE_INVALID")
        from .config import parse_env

        values = parse_env(
            read_ordinary(env_path, expected_uid=0, private=True).decode("utf-8"),
            schema=None,
            allow_unknown=True,
        )
        project = values.get("COMPOSE_PROJECT_NAME")
        if not project or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project):
            _fail("COMPOSE_PROJECT_INVALID")
        script = _trusted_file(
            self.version_root / "scripts" / "proxmox-refresh-control.sh",
            code="CONTROL_SCRIPT_INVALID",
        )
        return SubprocessActionAdapter(
            root=self.version_root,
            project=project,
            control_script=script,
            host_path=host_path,
        ), project

    def status(self) -> Mapping[str, Any]:
        self._ensure_runtime()
        result = dict(self.engine.status())
        result["version_root"] = str(self.version_root)
        return _redact_projection(result)

    def logs(self, services: Sequence[str] = ()) -> Mapping[str, Any]:
        self._ensure_runtime()
        return {"services": list(services), "logs": self.engine.logs(services)}

    def pve(self, action: str = "status", *, request: Mapping[str, Any] | None = None) -> Any:
        self._ensure_runtime()
        if action in {"restore-preserve", "restore-off"}:
            state = self._owner_state(request or {})
            result = self.engine.owner_restore(
                state,
                final_state="preserve" if action == "restore-preserve" else "off",
            )
            return _redact_projection(result.__dict__)
        if action not in {"status", "enable", "disable"}:
            _fail("PVE_ACTION_INVALID")
        return _redact_projection(self.engine.pve(action))

    def config_import(self, *, snapshot: Path, revision: str) -> Mapping[str, Any]:
        snapshot = _trusted_file(snapshot, code="CONFIG_SNAPSHOT_INVALID")
        payload = read_private_json(snapshot, expected_uid=0)
        if not isinstance(payload, Mapping):
            _fail("CONFIG_SNAPSHOT_INVALID")
        if payload.get("environment", self.environment) != self.environment:
            _fail("CONFIG_INPUT_IDENTITY_MISMATCH")
        source_payload = payload.get("source")
        values = payload.get("values")
        if not isinstance(source_payload, Mapping) or not isinstance(values, Mapping):
            _fail("CONFIG_SNAPSHOT_INVALID")
        source = SourceIdentity(
            version_root=str(source_payload.get("version_root", "")),
            source_commit=str(source_payload.get("source_commit", "")),
            material_digest=source_payload.get("material_digest"),
        )
        actual = ActualConfigSnapshot(
            environment=self.environment,
            source=source,
            values=values,
            role_values=payload.get("role_values", {}),
            sampled_at=payload.get("sampled_at"),
        )
        from .config import import_actual

        draft = import_actual(actual, environment=self.environment, source=source)
        result = ConfigRevision.from_draft(revision, draft)
        if self.store.revisions.exists() and self.store.revisions.is_symlink():
            _fail("CONFIG_REVISION_PATH_INVALID")
        self.store.revisions.mkdir(mode=0o700, exist_ok=True)
        path = self.store.revisions / f"{revision}.json"
        _write_private_json(path, result.to_mapping())
        return {"status": "IMPORTED", "revision": revision, "output_path": str(path)}

    def configplan(
        self,
        *,
        base_revision: str,
        target_revision: str,
        allowed_fields: Sequence[str],
        need_drain: Sequence[str] = (),
        plan_id: str | None = None,
        output: Path | None = None,
    ) -> Mapping[str, Any]:
        config_plan = self._make_config_plan(
            base_revision=base_revision,
            target_revision=target_revision,
            allowed_fields=allowed_fields,
            plan_id=plan_id,
        )
        operation_plan = self.engine.plan_config(
            config_plan=config_plan,
            need_drain=need_drain,
            project=self._project_for_revision(self.store.read_revision(config_plan.target_revision)),
            metadata={
                "requires_file_publish": True,
                "config_plan": config_plan.to_mapping(),
            },
        )
        result = {
            "config_plan": config_plan.to_mapping(),
            "operation_plan": operation_plan.as_dict(),
        }
        if output is not None:
            _write_private_json(output, result)
            return {"status": "PLANNED", "plan_id": config_plan.plan_id, "output_path": str(output)}
        return result

    def deployplan(
        self,
        *,
        target_revision: str,
        services: Sequence[str] = (),
        need_drain: Sequence[str] = ("pve",),
        version_root: Path | None = None,
        output: Path | None = None,
    ) -> Mapping[str, Any]:
        revision = self.store.read_revision(target_revision)
        root = self._select_version_root(version_root) if version_root else self.version_root
        plan = self.engine.plan_deployment(
            target_revision=revision.revision,
            version_root=str(root),
            source_commit=revision.source.source_commit,
            project=self._project_for_revision(revision),
            services=services,
            need_drain=need_drain,
        )
        result = {"operation_plan": plan.as_dict()}
        if output is not None:
            _write_private_json(output, result)
            return {"status": "PLANNED", "operation_id": plan.operation_id, "output_path": str(output)}
        return result

    def reconcile(
        self,
        *,
        base: Mapping[str, Any],
        current: Mapping[str, Any],
        target: Mapping[str, Any],
        action: str,
        fields: Sequence[str] | None = None,
    ) -> Mapping[str, Any]:
        result = reconcile_config(
            base,
            current,
            target,
            action=action,
            fields=fields,
        )
        return _redact_projection(
            {
                "values": result.values,
                "adopted": result.adopted,
                "restored": result.restored,
                "entries": [entry.__dict__ for entry in result.report.entries],
            }
        )

    def apply(self, plan: Mapping[str, Any] | OperationPlan | ConfigPlan) -> Mapping[str, Any]:
        self._ensure_runtime()
        if isinstance(plan, Mapping) and isinstance(plan.get("plan"), str):
            plan_path = Path(str(plan["plan"]))
            plan_path = _trusted_file(plan_path, code="PLAN_PATH_INVALID")
            loaded = read_private_json(plan_path, expected_uid=0)
            if not isinstance(loaded, Mapping):
                _fail("PLAN_INVALID")
            plan = loaded
        if isinstance(plan, ConfigPlan):
            operation_plan = self.engine.plan_config(
                config_plan=plan,
                project=self._project_for_revision(self.store.read_revision(plan.target_revision)),
                metadata={"requires_file_publish": True, "config_plan": plan.to_mapping()},
            )
        elif isinstance(plan, OperationPlan):
            operation_plan = plan
        else:
            operation_value = plan.get("operation_plan") if isinstance(plan, Mapping) else None
            if isinstance(operation_value, Mapping):
                operation_plan = OperationPlan.from_value(operation_value)
                config_value = plan.get("config_plan") if isinstance(plan, Mapping) else None
                if operation_plan.kind == "config":
                    if not isinstance(config_value, Mapping):
                        _fail("CONFIG_PLAN_MISSING")
                    config_plan = self._config_plan_from_mapping(config_value)
                    metadata_plan = operation_plan.metadata.get("config_plan")
                    if not isinstance(metadata_plan, Mapping) or metadata_plan.get("plan_fingerprint") != config_plan.plan_fingerprint:
                        _fail("CONFIG_PLAN_STALE")
                    if operation_plan.version_root != config_plan.source.version_root or operation_plan.source_commit != config_plan.source.source_commit:
                        _fail("CONFIG_PLAN_IDENTITY_MISMATCH")
                elif operation_plan.kind == "deploy":
                    self._select_version_root(Path(operation_plan.version_root))
            else:
                config_value = plan.get("config_plan") if isinstance(plan, Mapping) else None
                if not isinstance(config_value, Mapping):
                    _fail("PLAN_INVALID")
                config_plan = self._config_plan_from_mapping(config_value)
                operation_plan = self.engine.plan_config(
                    config_plan=config_plan,
                    project=self._project_for_revision(self.store.read_revision(config_plan.target_revision)),
                    metadata={"requires_file_publish": True, "config_plan": config_plan.to_mapping()},
                )
        return _redact_projection(self.engine.apply(operation_plan).as_dict())

    def resume(self, operation_id: str) -> Mapping[str, Any]:
        self._ensure_runtime()
        return _redact_projection(self.engine.resume(operation_id).as_dict())

    def execute(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        command = request.get("command")
        if command not in _COMMANDS:
            _fail("COMMAND_INVALID")
        if command == "status":
            return self.status()
        if command == "logs":
            return self.logs(tuple(request.get("services", ())))
        if command.startswith("pve "):
            return _plain(self.pve(command.split(" ", 1)[1], request=request))
        if command == "config import":
            return self.config_import(
                snapshot=Path(str(request["snapshot"])),
                revision=str(request["revision"]),
            )
        if command == "config plan":
            return self.configplan(
                base_revision=str(request["base_revision"]),
                target_revision=str(request["target_revision"]),
                allowed_fields=tuple(request.get("fields", ())),
                output=Path(str(request["output"])),
            )
        if command == "config apply":
            return self.apply({"plan": str(request["plan"])})
        if command == "config reconcile":
            current = self.store.current()
            if current is None:
                _fail("CONFIG_CURRENT_MISSING")
            current_revision = self.store.read_revision(current.revision)
            target_revision = self.store.read_revision(str(request["target_revision"]))
            return self.reconcile(
                base=current_revision.values,
                current=current_revision.values,
                target=target_revision.values,
                action=str(request["action_choice"]),
                fields=tuple(request.get("fields", ())),
            )
        if command == "deploy plan":
            return self.deployplan(
                target_revision=str(request["target_revision"]),
                services=tuple(request.get("services", ())),
                need_drain=tuple(request.get("need_drain", ("pve",))),
                version_root=Path(request["version_root"]) if request.get("version_root") else None,
                output=Path(str(request["output"])),
            )
        if command == "deploy apply":
            return self.apply({"plan": str(request["plan"])})
        if command == "deploy resume":
            return self.resume(str(request["operation_id"]))
        _fail("COMMAND_INVALID")
        raise AssertionError

    def _make_config_plan(
        self,
        *,
        base_revision: str,
        target_revision: str,
        allowed_fields: Sequence[str],
        plan_id: str | None,
    ) -> ConfigPlan:
        base = self.store.read_revision(base_revision)
        target = self.store.read_revision(target_revision)
        current = self.store.current()
        if current is None:
            _fail("CONFIG_CURRENT_MISSING")
        plan = create_plan(base, target, allowed_fields=allowed_fields, plan_id=plan_id)
        validate_plan(
            plan,
            current_revision=current.revision,
            current_values=base.values,
            source=base.source,
            role_values=base.role_values,
            capability_rules=base.capability_rules,
        )
        return plan

    def _config_plan_from_mapping(self, value: Mapping[str, Any]) -> ConfigPlan:
        plan = self._make_config_plan(
            base_revision=str(value["base_revision"]),
            target_revision=str(value["target_revision"]),
            allowed_fields=tuple(value.get("allowed_fields", ())),
            plan_id=str(value["plan_id"]),
        )
        if plan.plan_fingerprint != value.get("plan_fingerprint"):
            _fail("CONFIG_PLAN_STALE")
        return plan

    def _project_for_revision(self, revision: ConfigRevision) -> str:
        value = revision.values.get("COMPOSE_PROJECT_NAME")
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", value):
            _fail("COMPOSE_PROJECT_INVALID")
        return value

    def _publish_config_files(self, plan: OperationPlan, phase: str) -> ActionOutcome:
        config_payload = plan.metadata.get("config_plan")
        if not isinstance(config_payload, Mapping):
            return ActionOutcome("UNKNOWN", "CONFIG_PLAN_MISSING")
        revision = self.store.read_revision(str(config_payload["target_revision"]))
        compose_path = self.version_root / "docker-compose.yml"
        env_path = self.version_root / ".env"
        stage_dir = self.registry_root / "journal" / plan.operation_id / "files"
        metadata_path = stage_dir / "metadata.json"
        if phase == "stage":
            compose_text = read_ordinary(compose_path, expected_uid=0, private=False).decode("utf-8")
            rendered = build_compose_render(
                compose_text,
                revision,
                renderer=self.renderer,
                source=revision.source,
                environment=self.environment,
                config_revision=revision.revision,
                capability_resolver=self.resolver,
                role_values=revision.role_values,
            )
            stage_dir.mkdir(parents=True, exist_ok=True)
            stage_dir.chmod(0o700)
            env_stage = stage_dir / ".env"
            compose_stage = stage_dir / "docker-compose.yml"
            render_stage = stage_dir / "compose-render.json"
            compose_bytes = canonical_bytes(rendered.compose_json)
            for path, data in (
                (env_stage, rendered.env_text.encode("utf-8")),
                (compose_stage, compose_bytes),
                (render_stage, canonical_bytes(rendered.to_mapping())),
            ):
                if path.exists():
                    if read_ordinary(path, expected_uid=0, private=True) != data:
                        return ActionOutcome("UNKNOWN", "FILES_STAGE_EXTERNAL_DRIFT")
                else:
                    atomic_write(path, data, mode=0o600, replace=False)
            before_env = env_path.read_bytes() if env_path.exists() else None
            before_compose = compose_path.read_bytes() if compose_path.exists() else None
            metadata = {
                "version": 1,
                "operation_id": plan.operation_id,
                "target_revision": revision.revision,
                "version_root": str(self.version_root),
                "source_commit": revision.source.source_commit,
                "env_stage": str(env_stage),
                "compose_stage": str(compose_stage),
                "render_stage": str(render_stage),
                "env_sha256": sha256(env_stage.read_bytes()),
                "compose_sha256": sha256(compose_stage.read_bytes()),
                "render_sha256": sha256(render_stage.read_bytes()),
                "before_env_sha256": sha256(before_env) if before_env is not None else None,
                "before_compose_sha256": sha256(before_compose) if before_compose is not None else None,
                "status": "STAGED",
                "env_published": False,
                "compose_published": False,
            }
            atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)
            return ActionOutcome(
                "PASS",
                "FILES_STAGED",
                fields={"staged": True, "published": False, "env_sha256": metadata["env_sha256"], "compose_sha256": metadata["compose_sha256"]},
            )
        if phase != "publish":
            return ActionOutcome("FAIL", "FILES_PHASE_INVALID")
        try:
            metadata = read_private_json(metadata_path, expected_uid=0)
        except ReleaseError:
            return ActionOutcome("UNKNOWN", "FILES_STAGE_MISSING")
        if (
            not isinstance(metadata, Mapping)
            or metadata.get("operation_id") != plan.operation_id
            or metadata.get("target_revision") != plan.target_revision
            or metadata.get("version_root") != str(self.version_root)
            or metadata.get("source_commit") != plan.source_commit
            or metadata.get("status") not in {"STAGED", "PUBLISHING", "PUBLISHED"}
        ):
            return ActionOutcome("UNKNOWN", "FILES_STAGE_IDENTITY_INVALID")
        env_stage = Path(str(metadata["env_stage"]))
        compose_stage = Path(str(metadata["compose_stage"]))
        expected_stage = self.registry_root / "journal" / plan.operation_id / "files"
        render_stage = Path(str(metadata["render_stage"]))
        if env_stage.parent != expected_stage or compose_stage.parent != expected_stage or render_stage.parent != expected_stage:
            return ActionOutcome("UNKNOWN", "FILES_STAGE_PATH_INVALID")
        staged_env = read_ordinary(env_stage, expected_uid=0, private=True)
        staged_compose = read_ordinary(compose_stage, expected_uid=0, private=True)
        if sha256(staged_env) != metadata.get("env_sha256") or sha256(staged_compose) != metadata.get("compose_sha256"):
            return ActionOutcome("UNKNOWN", "FILES_STAGE_HASH_MISMATCH")
        current_env = env_path.read_bytes() if env_path.exists() else None
        current_compose = compose_path.read_bytes() if compose_path.exists() else None
        current_env_sha = sha256(current_env) if current_env is not None else None
        current_compose_sha = sha256(current_compose) if current_compose is not None else None
        if metadata.get("env_published"):
            if current_env_sha != metadata.get("env_sha256"):
                return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        elif current_env_sha != metadata.get("before_env_sha256"):
            return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        if metadata.get("compose_published"):
            if current_compose_sha != metadata.get("compose_sha256"):
                return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        elif current_compose_sha != metadata.get("before_compose_sha256"):
            return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        metadata = dict(metadata)
        metadata["status"] = "PUBLISHING"
        atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)

        def publish_one(path: Path, data: bytes, expected: bytes | None, key: str) -> bool:
            try:
                atomic_write(path, data, mode=0o600, expected=expected, replace=True)
            except ReleaseError:
                try:
                    if path.exists() and path.read_bytes() == data:
                        metadata[key] = True
                        atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)
                except OSError:
                    pass
                return False
            if not path.exists() or path.read_bytes() != data:
                return False
            metadata[key] = True
            atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)
            return True

        if not metadata.get("env_published") and not publish_one(env_path, staged_env, current_env, "env_published"):
            return ActionOutcome("UNKNOWN", "FILES_ENV_PUBLICATION_UNKNOWN")
        if not metadata.get("compose_published") and not publish_one(compose_path, staged_compose, current_compose, "compose_published"):
            return ActionOutcome("UNKNOWN", "FILES_COMPOSE_PUBLICATION_UNKNOWN")
        metadata["status"] = "PUBLISHED"
        atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)
        return ActionOutcome(
            "PASS",
            "FILES_PUBLISHED",
            fields={
                "staged": True,
                "published": True,
                "env_sha256": metadata["env_sha256"],
                "compose_sha256": metadata["compose_sha256"],
            },
        )

    def _owner_state(self, request: Mapping[str, Any]) -> CapabilityState:
        self._ensure_runtime()
        snapshot_path = request.get("snapshot_path")
        if not isinstance(snapshot_path, str) or not Path(snapshot_path).is_absolute():
            _fail("CONTROL_BASELINE_PATH_INVALID")
        snapshot = self.owner_controller.load_snapshot(snapshot_path)
        current = self.store.current()
        if current is None or current.revision != snapshot.config_revision:
            _fail("CONTROL_BASELINE_INVALID")
        env_path = _trusted_file(
            Path(request.get("env_path", self.version_root / ".env")),
            code="CONFIG_SOURCE_INVALID",
        )
        raw = read_ordinary(env_path, expected_uid=0, private=True)
        observed = self.adapter.observe()
        if not isinstance(observed, ControlObservation):
            _fail("CONTROL_STATE_UNKNOWN")
        return CapabilityState(
            current_env=raw,
            baseline=snapshot,
            version_root=snapshot.version_root,
            source_commit=snapshot.source_commit,
            config_revision=snapshot.config_revision,
            db_enabled=observed.db_enabled,
            worker_state=observed.worker_state,
            admission=observed.admission,
            inflight=observed.inflight,
            env_path=env_path,
        )


__all__ = ["RuntimeApplication"]
