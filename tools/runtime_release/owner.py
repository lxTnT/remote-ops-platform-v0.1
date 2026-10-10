"""Finite, owner-only recovery for the PVE capability flag.

The controlled capability is intentionally a narrow interface.  Callers can
request ``preserve`` or ``off``; they cannot select an arbitrary key/value.
The adapter supplies the real control state and admission observation.  The
filesystem work preserves every non-capability byte and records only hashes in
the owner journal.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from .core import (
    ReleaseError,
    atomic_write as _core_atomic_write,
    read_private_json,
    read_ordinary,
    sha256 as _core_sha256,
)
from .config import CONTROLLED_CAPABILITY_KEY
from .locks import HeldLock


CONTROL_CAPABILITY_KEY = CONTROLLED_CAPABILITY_KEY
_ASSIGNMENT = re.compile(
    rb"^(?P<prefix>[ \t]*(?:export[ \t]+)?APP_PROXMOX_BACKGROUND_REFRESH_ENABLED[ \t]*=[ \t]*)(?P<value>true|false|'true'|'false'|\"true\"|\"false\")(?P<tail>[ \t]*(?:#.*)?(?:\r\n|\n)?)$"
)
_VALID_FINAL_STATES = {"preserve", "off"}
_VALID_PRODUCERS = {
    "initial_import",
    "config_apply",
    "control_complete",
    "owner_restore",
}


def _digest(raw: bytes) -> str:
    return str(_core_sha256(raw))


def _raise(code: str, message: str | None = None, **details: Any) -> None:
    del message, details
    raise ReleaseError(code)


def _bool_from_value(raw: bytes) -> bool:
    value = raw.strip().strip(b"'\"")
    if value == b"true":
        return True
    if value == b"false":
        return False
    _raise("CONTROL_ENV_CHANGED", "controlled capability value is invalid")


def _parse_capability(raw: bytes) -> tuple[int, bytes, bool]:
    lines = raw.splitlines(keepends=True)
    matches: list[tuple[int, re.Match[bytes]]] = []
    for index, line in enumerate(lines):
        match = _ASSIGNMENT.fullmatch(line)
        if match is not None:
            matches.append((index, match))
    if len(matches) != 1:
        _raise("CONTROL_ENV_CHANGED", "controlled capability must occur exactly once")
    index, match = matches[0]
    return index, lines[index], _bool_from_value(match.group("value"))


def _replace_capability(raw: bytes, enabled: bool) -> bytes:
    lines = raw.splitlines(keepends=True)
    index, line, _current = _parse_capability(raw)
    match = _ASSIGNMENT.fullmatch(line)
    assert match is not None
    value = b"true" if enabled else b"false"
    lines[index] = match.group("prefix") + value + match.group("tail")
    return b"".join(lines)


def _without_capability(raw: bytes) -> bytes:
    lines = raw.splitlines(keepends=True)
    index, _line, _value = _parse_capability(raw)
    del lines[index]
    return b"".join(lines)


def _read_file(path: Path) -> tuple[bytes, os.stat_result]:
    try:
        item = os.lstat(path)
    except OSError as exc:
        _raise("CONTROL_ENV_CHANGED", "controlled environment file is unavailable")
        raise AssertionError from exc
    if (
        not stat.S_ISREG(item.st_mode)
        or stat.S_ISLNK(item.st_mode)
        or item.st_nlink != 1
    ):
        _raise("CONTROL_ENV_CHANGED", "controlled environment file is not regular")
    if os.name == "posix" and (
        item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600
    ):
        _raise("CONTROL_ENV_CHANGED", "controlled environment file is not root-private")
    try:
        raw = read_ordinary(path, expected_uid=0, private=True)
        after = os.lstat(path)
    except (OSError, ReleaseError) as exc:
        _raise("CONTROL_ENV_CHANGED", "controlled environment file cannot be read")
        raise AssertionError from exc
    before_signature = (
        item.st_dev,
        item.st_ino,
        item.st_uid,
        item.st_gid,
        item.st_mode,
        item.st_nlink,
        item.st_size,
        item.st_mtime_ns,
        item.st_ctime_ns,
    )
    after_signature = (
        after.st_dev,
        after.st_ino,
        after.st_uid,
        after.st_gid,
        after.st_mode,
        after.st_nlink,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )
    if before_signature != after_signature:
        _raise(
            "CONTROL_ENV_CHANGED", "controlled environment file changed while reading"
        )
    return raw, after


def _file_identity(metadata: os.stat_result) -> tuple[int, ...]:
    """Return the target identity pinned across metadata-only resume."""
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_uid,
        metadata.st_gid,
        stat.S_IMODE(metadata.st_mode),
    )


def _atomic_file_write(
    path: Path, raw: bytes, source: os.stat_result, *, expected: bytes
) -> None:
    _core_atomic_write(
        path,
        raw,
        mode=stat.S_IMODE(source.st_mode),
        expected=expected,
    )


@dataclass(frozen=True)
class OwnedCapabilitySnapshot:
    key: str = CONTROL_CAPABILITY_KEY
    value: bool = False
    raw: bytes = b""
    version_root: str = ""
    source_commit: str = ""
    config_revision: str = ""
    trusted: bool = False
    completed: bool = False
    raw_sha256: str = ""
    producer: str = ""
    accepted: bool = False
    owner_uid: int | None = None

    def __post_init__(self) -> None:
        if not self.raw_sha256:
            object.__setattr__(self, "raw_sha256", _digest(self.raw))

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "OwnedCapabilitySnapshot":
        if not isinstance(value, Mapping):
            _raise("CONTROL_BASELINE_INVALID", "owned snapshot must be an object")
        raw = value.get("raw", b"")
        if type(raw) is not bytes or not raw:
            _raise("CONTROL_BASELINE_INVALID", "owned snapshot raw bytes are required")
        key = value.get("key", CONTROL_CAPABILITY_KEY)
        current_value = value.get("value")
        trusted = value.get("trusted")
        completed = value.get("completed")
        producer = value.get("producer")
        accepted = value.get("accepted")
        owner_uid = value.get("owner_uid")
        if (
            type(key) is not str
            or type(current_value) is not bool
            or type(trusted) is not bool
            or type(completed) is not bool
            or type(producer) is not str
            or type(accepted) is not bool
            or type(owner_uid) is not int
        ):
            _raise(
                "CONTROL_BASELINE_INVALID",
                "owned snapshot provenance types are invalid",
            )
        return cls(
            key=key,
            value=current_value,
            raw=raw,
            version_root=str(value.get("version_root", "")),
            source_commit=str(value.get("source_commit", "")),
            config_revision=str(value.get("config_revision", "")),
            trusted=trusted,
            completed=completed,
            raw_sha256=str(value.get("raw_sha256", "")),
            producer=producer,
            accepted=accepted,
            owner_uid=owner_uid,
        )


def load_owned_snapshot(path: str | os.PathLike[str]) -> OwnedCapabilitySnapshot:
    """Load an accepted root-owned snapshot; caller flags cannot replace proof."""
    payload = read_private_json(Path(path), expected_uid=0)
    if not isinstance(payload, dict):
        _raise("CONTROL_BASELINE_INVALID", "owned snapshot is not an object")
    raw_hex = payload.get("raw_hex")
    if type(raw_hex) is not str:
        _raise("CONTROL_BASELINE_INVALID", "owned snapshot raw_hex is missing")
    try:
        raw = bytes.fromhex(raw_hex)
    except ValueError:
        _raise("CONTROL_BASELINE_INVALID", "owned snapshot raw_hex is invalid")
    payload = dict(payload)
    payload["raw"] = raw
    return OwnedCapabilitySnapshot.from_mapping(payload)


@dataclass
class CapabilityState:
    current_env: bytes
    baseline: OwnedCapabilitySnapshot | Mapping[str, Any]
    version_root: str
    source_commit: str
    config_revision: str
    db_enabled: bool | None
    worker_state: str | None = "STOPPED"
    admission: bool | None = False
    inflight: bool = False
    env_path: Path | None = None
    current_sha256: str = ""
    environment: str = ""
    project: str = ""
    source_manifest_sha256: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.baseline, OwnedCapabilitySnapshot):
            self.baseline = OwnedCapabilitySnapshot.from_mapping(self.baseline)
        if isinstance(self.current_env, str):
            self.current_env = self.current_env.encode("utf-8")
        if not self.current_sha256:
            self.current_sha256 = _digest(self.current_env)


@dataclass(frozen=True)
class ControlObservation:
    env_enabled: bool | None
    db_enabled: bool | None
    worker_state: str | None
    admission: bool | None
    inflight: bool | None = False


@dataclass(frozen=True)
class SourceVerification:
    """Read-only proof of the selected runtime source material."""

    version_root: str
    source_commit: str
    manifest_sha256: str


@dataclass(frozen=True)
class ActionOutcome:
    status: str
    code: str = ""
    detail: str = ""
    fields: Mapping[str, str] = field(default_factory=dict)


class ControlAdapter(Protocol):
    child_acquires_control_lock: bool

    def observe(self) -> ControlObservation | Mapping[str, Any]: ...

    def disable(self, *, reason: str) -> ActionOutcome | Mapping[str, Any] | None: ...

    def enable(self, *, reason: str) -> ActionOutcome | Mapping[str, Any] | None: ...

    def set_env_bytes(self, raw: bytes) -> None: ...


class ControlLockFactory(Protocol):
    """Acquire the original control lock for the narrow file-recovery step."""

    def __call__(self, parent_lock: HeldLock) -> AbstractContextManager[HeldLock]: ...


class SourceVerifier(Protocol):
    """Verify source bytes without invoking the control adapter or root action."""

    def __call__(self, state: CapabilityState) -> SourceVerification: ...


def _observation(value: ControlObservation | Mapping[str, Any]) -> ControlObservation:
    if isinstance(value, ControlObservation):
        return value
    return ControlObservation(
        env_enabled=value.get("env_enabled", value.get("env")),
        db_enabled=value.get("db_enabled", value.get("db")),
        worker_state=value.get("worker_state", value.get("worker")),
        admission=value.get("admission"),
        inflight=value.get("inflight", False),
    )


def _outcome(value: ActionOutcome | Mapping[str, Any] | None) -> ActionOutcome:
    if value is None:
        return ActionOutcome("PASS")
    if isinstance(value, ActionOutcome):
        return value
    status = str(value.get("status", value.get("result", "UNKNOWN"))).upper()
    raw_fields = value.get("fields", {})
    fields = (
        {str(key): str(item) for key, item in raw_fields.items()}
        if isinstance(raw_fields, Mapping)
        else {}
    )
    return ActionOutcome(
        status, str(value.get("code", "")), str(value.get("detail", "")), fields
    )


class FakeControlAdapter:
    """Disposable adapter used by local tests; it records real call order."""

    child_acquires_control_lock = False

    def __init__(
        self,
        *,
        db_enabled: bool = False,
        env_enabled: bool = False,
        worker_state: str | None = None,
        admission: bool | None = None,
    ):
        self.db_enabled = db_enabled
        self.env_enabled = env_enabled
        self.worker_state = worker_state or ("RUNNING" if db_enabled else "STOPPED")
        self.admission = db_enabled if admission is None else admission
        self.calls: list[str] = []
        self.reasons: list[tuple[str, str]] = []
        self.fail_unknown_on: str | None = None
        self.fail_publication = False

    def observe(self) -> ControlObservation:
        self.calls.append("observe")
        return ControlObservation(
            env_enabled=self.env_enabled,
            db_enabled=self.db_enabled,
            worker_state=self.worker_state,
            admission=self.admission,
            inflight=False,
        )

    def disable(self, *, reason: str) -> ActionOutcome:
        self.calls.append("disable")
        self.reasons.append(("disable", reason))
        if self.fail_unknown_on == "disable":
            return ActionOutcome("UNKNOWN", "CONTROL_COMMIT_UNKNOWN")
        self.db_enabled = False
        self.worker_state = "STOPPED"
        self.admission = False
        return ActionOutcome("PASS", "CONTROL_CHANGED")

    def enable(self, *, reason: str) -> ActionOutcome:
        self.calls.append("enable")
        self.reasons.append(("enable", reason))
        if self.fail_unknown_on == "enable":
            return ActionOutcome("UNKNOWN", "CONTROL_COMMIT_UNKNOWN")
        # The original enable owns the capability write on the ON route.
        self.env_enabled = True
        self.db_enabled = True
        self.worker_state = "RUNNING"
        self.admission = True
        return ActionOutcome("PASS", "CONTROL_CHANGED")

    def set_env_bytes(self, raw: bytes) -> None:
        _index, _line, value = _parse_capability(raw)
        self.env_enabled = value


@dataclass
class OwnerResult:
    operation_id: str
    status: str
    phase: str
    env_enabled: bool | None = None
    db_enabled: bool | None = None
    owner_published: bool = False
    admission_before: bool | None = None
    detail: str = ""


@dataclass
class _OperationContext:
    operation_id: str
    state: CapabilityState
    final_state: str
    target_enabled: bool
    initial: ControlObservation
    before_raw: bytes
    target_raw: bytes
    before_sha256: str
    target_sha256: str
    before_mode: int | None = None
    before_uid: int | None = None
    before_gid: int | None = None
    before_identity: tuple[int, ...] | None = None
    target_mode: int | None = None
    target_uid: int | None = None
    target_gid: int | None = None
    target_identity: tuple[int, ...] | None = None
    environment: str = ""
    project: str = ""
    source_manifest_sha256: str = ""
    disable_done: bool = False
    env_restored: bool = False
    enable_done: bool = False
    status: str = "IN_PROGRESS"
    phase: str = "PREPARED"
    detail: str = ""
    disable_receipt: Mapping[str, str] = field(default_factory=dict)
    high_lock_path: str = ""
    owner_published: bool = False
    parent_lock: HeldLock | None = None
    journal_path: Path | None = None


class OwnerController:
    """Execute only the frozen finite restore-preserve/off decision table."""

    def __init__(
        self,
        *,
        adapter: ControlAdapter,
        journal_dir: str | os.PathLike[str],
        owner_dir: str | os.PathLike[str],
        snapshot_loader: Any | None = None,
        environment: str | None = None,
        project: str | None = None,
        control_lock_factory: ControlLockFactory | None = None,
        source_verifier: SourceVerifier | None = None,
    ):
        self.adapter = adapter
        self.journal_dir = Path(journal_dir)
        self.owner_dir = Path(owner_dir)
        self._contexts: dict[str, _OperationContext] = {}
        self.fail_publication = False
        self.snapshot_loader = snapshot_loader or load_owned_snapshot
        self.environment = environment or ""
        self.project = project or ""
        self.control_lock_factory = control_lock_factory
        self.source_verifier = source_verifier

    def load_snapshot(self, path: str | os.PathLike[str]) -> OwnedCapabilitySnapshot:
        return self.snapshot_loader(path)

    def adopt(self, _state: CapabilityState | Mapping[str, Any]) -> OwnerResult:
        _raise(
            "CONTROL_FIELD_ADOPT_UNSUPPORTED", "controlled capability cannot be adopted"
        )
        raise AssertionError

    def restore_preserve(
        self, state: CapabilityState | Mapping[str, Any]
    ) -> OwnerResult:
        return self.restore(state, final_state="preserve")

    def restore_off(self, state: CapabilityState | Mapping[str, Any]) -> OwnerResult:
        return self.restore(state, final_state="off")

    def restore(
        self,
        state: CapabilityState | Mapping[str, Any],
        *,
        final_state: str,
        operation_id: str | None = None,
        parent_lock: HeldLock | None = None,
        journal_path: str | os.PathLike[str] | None = None,
        environment: str | None = None,
        project: str | None = None,
    ) -> OwnerResult:
        state = self._coerce_state(state)
        if final_state not in _VALID_FINAL_STATES:
            _raise("CONTROL_FINAL_STATE_INVALID", "final-state must be preserve or off")
        context = self._prepare(
            state,
            final_state,
            operation_id=operation_id,
            parent_lock=parent_lock,
            journal_path=Path(journal_path) if journal_path is not None else None,
            environment=environment,
            project=project,
        )
        self._contexts[context.operation_id] = context
        self._write_journal(context)
        try:
            self._run(context)
        except ReleaseError:
            raise
        return self._result(context)

    def resume(
        self,
        operation_id: str,
        *,
        parent_lock: HeldLock | None = None,
    ) -> OwnerResult:
        self._validate_operation_id(operation_id)
        context = self._contexts.get(operation_id)
        if context is None:
            context = self._load_context(operation_id)
            if context is None:
                _raise("CONTROL_OPERATION_NOT_FOUND", "owner operation is not known")
            self._contexts[operation_id] = context
        if parent_lock is not None:
            self._assert_parent_high(parent_lock)
            if context.high_lock_path and context.high_lock_path != str(parent_lock.path):
                _raise("CONTROL_PARENT_JOURNAL_INVALID", "parent high lock identity changed")
            # A fresh context receives the live parent only for this call.  No
            # descriptor or fake fd is serialized in the owner journal.
            context.parent_lock = parent_lock
        # Resume is deliberately observational after an unknown external action
        # or a completed control action whose owner metadata was not published.
        observed = _observation(self.adapter.observe())
        if context.status == "UNKNOWN":
            context.phase = "UNKNOWN"
            self._write_journal(context)
            return self._result(context, observed)
        if context.status == "FINALIZATION_PENDING":
            if not self._matches_final_facts(context, observed):
                context.status = "UNKNOWN"
                context.phase = "UNKNOWN"
                self._write_journal(context)
                return self._result(context, observed)
            if self.adapter.child_acquires_control_lock:
                if parent_lock is None:
                    _raise(
                        "CONTROL_LOCK_REQUIRED",
                        "production owner resume requires parent high lock",
                    )
                self._resume_finalize_under_control_lock(context, observed, parent_lock)
            else:
                try:
                    self._assert_resume_metadata(context, observed)
                except ReleaseError as error:
                    if error.code in {
                        "CONTROL_OWNER_EFFECT_DRIFT",
                        "CONTROL_OWNER_IDENTITY_CHANGED",
                        "CONTROL_SOURCE_VERIFICATION_FAILED",
                    }:
                        context.status = "UNKNOWN"
                        context.phase = "UNKNOWN"
                        context.detail = error.code
                        self._write_journal(context)
                        return self._result(context, observed)
                    raise
                self._publish_owner(context)
            return self._result(context, observed)
        if context.status == "COMMITTED":
            return self._result(context, observed)
        _raise(
            "CONTROL_OPERATION_IN_PROGRESS",
            "owner operation cannot be resumed from its active process",
        )
        raise AssertionError

    @staticmethod
    def _assert_parent_high(parent_lock: HeldLock) -> None:
        if not (
            isinstance(parent_lock, HeldLock)
            and parent_lock.active
            and parent_lock.kind == "high"
            and parent_lock.order == 1
        ):
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "parent high lock is invalid")
        try:
            parent_lock.assert_valid()
        except ReleaseError:
            raise
        except Exception as exc:
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "parent high lock is invalid")
            raise AssertionError from exc

    def _resume_finalize_under_control_lock(
        self,
        context: _OperationContext,
        observed: ControlObservation,
        parent_lock: HeldLock,
    ) -> None:
        factory = self.control_lock_factory
        if factory is None:
            _raise("CONTROL_LOCK_REQUIRED", "owner resume requires original lock")
        try:
            with factory(parent_lock) as control_lock:
                if not (
                    isinstance(control_lock, HeldLock)
                    and control_lock.active
                    and control_lock.kind == "control"
                    and control_lock.order == 2
                ):
                    _raise(
                        "CONTROL_LOCK_REQUIRED",
                        "original control lock identity is invalid",
                    )
                control_lock.assert_valid()
                try:
                    self._assert_resume_metadata(context, observed)
                except ReleaseError as error:
                    if error.code in {
                        "CONTROL_OWNER_EFFECT_DRIFT",
                        "CONTROL_OWNER_IDENTITY_CHANGED",
                        "CONTROL_SOURCE_VERIFICATION_FAILED",
                    }:
                        context.status = "UNKNOWN"
                        context.phase = "UNKNOWN"
                        context.detail = error.code
                        self._write_journal(context)
                        return
                    raise
                self._publish_owner(context)
        except ReleaseError:
            raise
        except Exception as exc:
            _raise("CONTROL_LOCK_REQUIRED", "original control lock unavailable")
            raise AssertionError from exc

    def status(self, operation_id: str) -> OwnerResult:
        self._validate_operation_id(operation_id)
        context = self._contexts.get(operation_id) or self._load_context(operation_id)
        if context is None:
            _raise("CONTROL_OPERATION_NOT_FOUND", "owner operation is not known")
        return self._result(context, _observation(self.adapter.observe()))

    def _coerce_state(
        self, value: CapabilityState | Mapping[str, Any]
    ) -> CapabilityState:
        if isinstance(value, CapabilityState):
            return value
        payload = dict(value)
        environment = payload.get("environment", "")
        project = payload.get("project", "")
        source_manifest_sha256 = payload.get("source_manifest_sha256", "")
        if type(environment) is not str or type(project) is not str:
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "operation identity is invalid")
        if type(source_manifest_sha256) is not str:
            _raise("CONTROL_OWNER_IDENTITY_CHANGED", "source manifest identity is invalid")
        inflight = payload.get("inflight", False)
        if type(inflight) is not bool:
            _raise("CONTROL_STATE_UNKNOWN", "inflight state is not boolean")
        return CapabilityState(
            current_env=payload.get("current_env", b""),
            baseline=payload.get("baseline", {}),
            version_root=str(payload.get("version_root", "")),
            source_commit=str(payload.get("source_commit", "")),
            config_revision=str(payload.get("config_revision", "")),
            db_enabled=payload.get("db_enabled", payload.get("db")),
            worker_state=payload.get("worker_state", payload.get("worker", "STOPPED")),
            admission=payload.get("admission"),
            inflight=inflight,
            env_path=Path(payload["env_path"]) if payload.get("env_path") else None,
            environment=environment,
            project=project,
            source_manifest_sha256=source_manifest_sha256,
        )

    @staticmethod
    def _validate_operation_id(operation_id: str) -> None:
        if type(operation_id) is not str:
            _raise("CONTROL_OPERATION_ID_INVALID", "operation id must be a UUID")
        try:
            if str(uuid.UUID(operation_id)) != operation_id:
                raise ValueError
        except ValueError:
            _raise("CONTROL_OPERATION_ID_INVALID", "operation id must be a UUID")

    def _prepare(
        self,
        state: CapabilityState,
        final_state: str,
        *,
        operation_id: str | None,
        parent_lock: HeldLock | None,
        journal_path: Path | None,
        environment: str | None,
        project: str | None,
    ) -> _OperationContext:
        self._validate_state(state)
        if parent_lock is not None and not (
            isinstance(parent_lock, HeldLock)
            and parent_lock.active
            and parent_lock.kind == "high"
            and parent_lock.order == 1
        ):
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "parent high lock is invalid")
        if state.inflight is not False:
            _raise(
                "CONTROL_OPERATION_IN_PROGRESS",
                "an original control operation is still inflight",
            )
        initial = _observation(self.adapter.observe())
        if (
            initial.inflight is not False
            or initial.db_enabled is None
            or initial.admission is None
        ):
            _raise("CONTROL_STATE_UNKNOWN", "database or admission state is unknown")
        if initial.worker_state in {None, "UNKNOWN"}:
            _raise("CONTROL_WORKER_IDENTITY_UNKNOWN", "worker identity is unknown")
        baseline = state.baseline.value
        _current_index, _current_line, current = _parse_capability(state.current_env)
        if (
            baseline is False
            and current is True
            and initial.db_enabled is True
            and final_state == "preserve"
        ):
            _raise(
                "CONTROL_BASELINE_CONFLICT",
                "preserve cannot reconcile false baseline with live ON state",
            )
        target_enabled = baseline
        operation = operation_id or str(uuid.uuid4())
        try:
            operation = str(uuid.UUID(operation))
        except ValueError:
            _raise("CONTROL_OPERATION_ID_INVALID", "operation id must be a UUID")
        target_raw = _replace_capability(state.current_env, target_enabled)
        before_raw = state.current_env
        before_mode: int | None = None
        before_uid: int | None = None
        before_gid: int | None = None
        before_identity: tuple[int, ...] | None = None
        if state.env_path is not None:
            if not state.env_path.is_absolute():
                _raise("CONTROL_ENV_CHANGED", "controlled environment path is not absolute")
            actual, metadata = _read_file(state.env_path)
            if actual != before_raw:
                _raise("CONTROL_INPUT_CHANGED", "environment file drifted before restore")
            before_mode = stat.S_IMODE(metadata.st_mode)
            before_uid = metadata.st_uid
            before_gid = metadata.st_gid
            before_identity = _file_identity(metadata)
        effective_environment = environment or state.environment or self.environment
        effective_project = project or state.project or self.project
        if type(effective_environment) is not str or type(effective_project) is not str:
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "operation identity is invalid")
        if state.source_manifest_sha256 and not re.fullmatch(
            r"[0-9a-f]{64}", state.source_manifest_sha256
        ):
            _raise("CONTROL_OWNER_IDENTITY_CHANGED", "source manifest identity is invalid")
        if parent_lock is not None and (
            not effective_environment or not effective_project
        ):
            _raise(
                "CONTROL_PARENT_JOURNAL_INVALID",
                "parent-bound owner operation requires environment and project",
            )
        if effective_environment and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", effective_environment
        ):
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "environment identity is invalid")
        if effective_project and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", effective_project
        ):
            _raise("CONTROL_PARENT_JOURNAL_INVALID", "project identity is invalid")
        return _OperationContext(
            operation_id=operation,
            state=state,
            final_state=final_state,
            target_enabled=target_enabled,
            initial=initial,
            before_raw=before_raw,
            target_raw=target_raw,
            before_sha256=_digest(before_raw),
            target_sha256=_digest(target_raw),
            before_mode=before_mode,
            before_uid=before_uid,
            before_gid=before_gid,
            before_identity=before_identity,
            target_mode=before_mode,
            target_uid=before_uid,
            target_gid=before_gid,
            environment=effective_environment,
            project=effective_project,
            source_manifest_sha256=state.source_manifest_sha256,
            high_lock_path=str(
                parent_lock.path
                if parent_lock is not None
                else Path("/run/lock/remote-ops-v2-operations.lock")
            ),
            parent_lock=parent_lock,
            journal_path=journal_path,
        )

    def _validate_state(self, state: CapabilityState) -> None:
        baseline = state.baseline
        if (
            baseline.key != CONTROL_CAPABILITY_KEY
            or not baseline.raw
            or baseline.producer not in _VALID_PRODUCERS
            or baseline.accepted is not True
            or baseline.completed is not True
            or baseline.owner_uid != 0
            or baseline.version_root != state.version_root
            or baseline.source_commit != state.source_commit
            or baseline.config_revision != state.config_revision
            or baseline.raw_sha256 != _digest(baseline.raw)
        ):
            _raise(
                "CONTROL_BASELINE_INVALID",
                "owned capability snapshot is not trusted for this input",
            )
        _index, _line, current = _parse_capability(state.current_env)
        _baseline_index, _baseline_line, baseline_value = _parse_capability(
            baseline.raw
        )
        if baseline_value != baseline.value:
            _raise(
                "CONTROL_BASELINE_INVALID",
                "owned snapshot value does not match its bytes",
            )
        if _without_capability(state.current_env) != _without_capability(baseline.raw):
            _raise("CONTROL_INPUT_CHANGED", "non-capability bytes drifted")
        if state.db_enabled is not None and type(state.db_enabled) is not bool:
            _raise("CONTROL_STATE_UNKNOWN", "database state is not boolean")

    def _run(self, context: _OperationContext) -> None:
        current_value = _parse_capability(context.state.current_env)[2]
        initial = context.initial
        needs_disable = (
            context.final_state == "off" and bool(initial.db_enabled)
        ) or current_value != context.target_enabled
        # A controlled repair always obtains the original disable confirmation
        # before touching the capability file, including an already-OFF state.
        if needs_disable or current_value != context.target_enabled:
            self._disable_and_verify(context)
            if context.status != "IN_PROGRESS":
                return
        target_on = (
            context.final_state == "preserve"
            and context.target_enabled
            and bool(initial.admission)
        )
        if target_on:
            if (
                context.target_enabled
                and current_value is False
                and not context.enable_done
            ):
                if not context.disable_done and bool(initial.db_enabled):
                    _raise(
                        "CONTROL_PRECONDITION_CHANGED",
                        "enable would bypass the disable fence",
                    )
                self._enable_and_verify(context)
                if context.status != "IN_PROGRESS":
                    return
            else:
                observed = _observation(self.adapter.observe())
                if (
                    observed.db_enabled is not True
                    or observed.env_enabled is not True
                    or observed.admission is not True
                    or observed.worker_state not in {"RUNNING", "ENABLED"}
                    or observed.inflight is not False
                ):
                    context.status = "UNKNOWN"
                    context.phase = "UNKNOWN"
                    self._write_journal(context)
                    return
            # The original enable owns the ON write.  Do not run the narrow
            # file restore after it; only the verified observation is carried
            # into the owner completion record.
            context.env_restored = True
        else:
            if not context.env_restored:
                self._restore_bytes(context)
                if context.status != "IN_PROGRESS":
                    return
            observed = _observation(self.adapter.observe())
            if (
                not self._target_bytes_match(context, observed)
                or (
                    context.state.env_path is None
                    and observed.env_enabled is not context.target_enabled
                )
                or observed.db_enabled is not False
                or observed.admission is not False
                or observed.worker_state not in {"STOPPED", "NONE"}
                or observed.inflight is not False
            ):
                context.status = "UNKNOWN"
                context.phase = "UNKNOWN"
                self._write_journal(context)
                return
            if context.final_state == "preserve" and bool(initial.admission):
                _raise("CONTROL_STATE_UNKNOWN", "preserve admission was not restored")
        self._publish_owner(context)

    def _disable_and_verify(self, context: _OperationContext) -> None:
        if context.disable_done:
            return
        context.phase = "DISABLE_STARTED"
        self._write_journal(context)
        kwargs: dict[str, Any] = {}
        if context.parent_lock is not None:
            kwargs["parent_lock"] = context.parent_lock
            kwargs["journal_path"] = context.journal_path
        outcome = _outcome(
            self.adapter.disable(reason="MAINTENANCE_DISABLE", **kwargs)
        )
        receipt = {
            key: outcome.fields[key]
            for key in (
                "CONTROL_CODE",
                "FENCE_STATE",
                "DRAIN_STATE",
                "RESIDUAL_PRESENT",
            )
            if key in outcome.fields
        }
        context.disable_receipt = receipt
        self._write_journal(context)
        if outcome.status not in {"PASS", "SUCCESS", "OK"}:
            context.status = "UNKNOWN" if outcome.status == "UNKNOWN" else "FAILED"
            context.phase = context.status
            self._write_journal(context)
            if context.status == "UNKNOWN":
                return
            _raise(
                outcome.code or "CONTROL_DISABLE_FAILED",
                outcome.detail or "disable failed",
            )
        if self.adapter.child_acquires_control_lock and (
            receipt.get("FENCE_STATE") != "CONFIRMED_FALSE"
            or receipt.get("DRAIN_STATE") != "CONFIRMED"
            or receipt.get("RESIDUAL_PRESENT") != "false"
        ):
            context.status = "UNKNOWN"
            context.phase = "UNKNOWN"
            context.detail = "CONTROL_DRAIN_UNCONFIRMED"
            self._write_journal(context)
            return
        observed = _observation(self.adapter.observe())
        if (
            observed.db_enabled is not False
            or observed.admission is not False
            or observed.worker_state not in {"STOPPED", "NONE"}
            or observed.inflight is not False
        ):
            context.status = "UNKNOWN"
            context.phase = "UNKNOWN"
            self._write_journal(context)
            return
        context.disable_done = True
        context.phase = "DISABLED_CONFIRMED"
        self._write_journal(context)

    def _restore_bytes(self, context: _OperationContext) -> None:
        target = context.target_raw
        if _without_capability(target) != _without_capability(
            context.state.baseline.raw
        ):
            _raise(
                "CONTROL_INPUT_CHANGED",
                "capability restore would change non-capability bytes",
            )

        def publish() -> None:
            if context.state.env_path is not None:
                actual, info = _read_file(context.state.env_path)
                if actual != context.state.current_env:
                    _raise(
                        "CONTROL_INPUT_CHANGED", "environment file drifted before restore"
                    )
                # Persist this operation's exact before bytes and metadata before
                # replacing the file.  A fresh resume must never derive a new
                # baseline from whatever happens to be on disk later.
                context.before_raw = actual
                context.before_sha256 = _digest(actual)
                context.before_mode = stat.S_IMODE(info.st_mode)
                context.before_uid = info.st_uid
                context.before_gid = info.st_gid
                context.target_mode = context.before_mode
                context.target_uid = context.before_uid
                context.target_gid = context.before_gid
                self._write_journal(context)
                _atomic_file_write(
                    context.state.env_path, target, info, expected=actual
                )
                published, target_info = _read_file(context.state.env_path)
                if published != target:
                    _raise("CONTROL_INPUT_CHANGED", "published owner bytes changed")
                context.target_mode = stat.S_IMODE(target_info.st_mode)
                context.target_uid = target_info.st_uid
                context.target_gid = target_info.st_gid
                context.target_identity = _file_identity(target_info)
            if context.state.env_path is None:
                try:
                    self.adapter.set_env_bytes(target)
                except Exception as exc:
                    _raise("CONTROL_ENV_RESTORE_FAILED", "capability restore failed")
                    raise AssertionError from exc

        child_owns_lock = self.adapter.child_acquires_control_lock
        try:
            if child_owns_lock and context.parent_lock is not None:
                factory = self.control_lock_factory
                if factory is None:
                    _raise("CONTROL_LOCK_REQUIRED", "OFF restore requires original lock")
                try:
                    with factory(context.parent_lock) as control_lock:
                        if not (
                            isinstance(control_lock, HeldLock)
                            and control_lock.active
                            and control_lock.kind == "control"
                            and control_lock.order == 2
                        ):
                            _raise(
                                "CONTROL_LOCK_REQUIRED",
                                "original control lock identity is invalid",
                            )
                        publish()
                except ReleaseError:
                    raise
                except Exception as exc:
                    _raise("CONTROL_LOCK_REQUIRED", "original control lock unavailable")
                    raise AssertionError from exc
            else:
                publish()
        except ReleaseError as error:
            if error.code == "PUBLICATION_UNKNOWN":
                context.status = "UNKNOWN"
                context.phase = "UNKNOWN"
                context.detail = error.code
                self._write_journal(context)
                return
            if error.code == "PRIVATE_WRITE_FAILED":
                context.status = "FAILED"
                context.phase = "FAILED"
                context.detail = error.code
                self._write_journal(context)
            raise
        context.env_restored = True
        context.phase = "CAPABILITY_RESTORED"
        self._write_journal(context)

    def _enable_and_verify(self, context: _OperationContext) -> None:
        context.phase = "ENABLE_STARTED"
        self._write_journal(context)
        kwargs: dict[str, Any] = {}
        if context.parent_lock is not None:
            kwargs["parent_lock"] = context.parent_lock
            kwargs["journal_path"] = context.journal_path
        outcome = _outcome(self.adapter.enable(reason="ACTIVATION_BEGIN", **kwargs))
        if outcome.status not in {"PASS", "SUCCESS", "OK"}:
            context.status = "UNKNOWN" if outcome.status == "UNKNOWN" else "FAILED"
            context.phase = context.status
            self._write_journal(context)
            if context.status == "UNKNOWN":
                return
            _raise(
                outcome.code or "CONTROL_ENABLE_FAILED",
                outcome.detail or "enable failed",
            )
        observed = _observation(self.adapter.observe())
        if (
            observed.db_enabled is not True
            or observed.env_enabled is not True
            or not self._target_bytes_match(context, observed)
            or observed.worker_state not in {"RUNNING", "ENABLED"}
            or observed.admission is not True
            or observed.inflight is not False
        ):
            context.status = "UNKNOWN"
            context.phase = "UNKNOWN"
            self._write_journal(context)
            return
        context.enable_done = True
        context.phase = "FEATURES_RESTORED"
        self._write_journal(context)

    def _matches_final(
        self, context: _OperationContext, observed: ControlObservation
    ) -> bool:
        if not self._matches_final_facts(context, observed):
            return False
        return self._target_bytes_match(context, observed)

    def _matches_final_facts(
        self, context: _OperationContext, observed: ControlObservation
    ) -> bool:
        if observed.inflight is not False:
            return False
        if context.final_state == "off":
            return (
                observed.db_enabled is False
                and observed.admission is False
                and observed.worker_state in {"STOPPED", "NONE"}
            )
        if context.initial.admission:
            return (
                observed.db_enabled is True
                and observed.env_enabled is True
                and observed.admission is True
                and observed.worker_state in {"RUNNING", "ENABLED"}
            )
        return (
            observed.db_enabled is False
            and observed.admission is False
            and observed.worker_state in {"STOPPED", "NONE"}
        )

    def _assert_resume_metadata(
        self, context: _OperationContext, observed: ControlObservation
    ) -> None:
        """Recheck durable owner inputs while the caller holds the low lock."""
        try:
            if self.adapter.child_acquires_control_lock:
                if context.target_identity is None:
                    _raise(
                        "CONTROL_OWNER_IDENTITY_CHANGED",
                        "target file identity is not persisted",
                    )
                verifier = self.source_verifier
                if verifier is None or not context.source_manifest_sha256:
                    _raise(
                        "CONTROL_SOURCE_VERIFICATION_REQUIRED",
                        "source material proof is required for owner resume",
                    )
                verification = verifier(context.state)
                if not isinstance(verification, SourceVerification):
                    _raise(
                        "CONTROL_SOURCE_VERIFICATION_FAILED",
                        "source verifier returned an invalid proof",
                    )
                if (
                    type(verification.version_root) is not str
                    or type(verification.source_commit) is not str
                    or type(verification.manifest_sha256) is not str
                    or not verification.version_root
                    or not re.fullmatch(r"[0-9a-f]{40}", verification.source_commit)
                    or not re.fullmatch(r"[0-9a-f]{64}", verification.manifest_sha256)
                ):
                    _raise(
                        "CONTROL_SOURCE_VERIFICATION_FAILED",
                        "source verifier returned an invalid identity",
                    )
                if (
                    Path(verification.version_root).resolve()
                    != Path(context.state.version_root).resolve()
                    or verification.source_commit != context.state.source_commit
                    or verification.manifest_sha256 != context.source_manifest_sha256
                ):
                    _raise(
                        "CONTROL_SOURCE_VERIFICATION_FAILED",
                        "source material identity changed",
                    )
            if not self._matches_final(context, observed):
                _raise("CONTROL_OWNER_EFFECT_DRIFT", "owner target facts changed")
            if (
                not context.state.version_root
                or not context.state.source_commit
                or not context.state.config_revision
                or context.state.baseline.version_root != context.state.version_root
                or context.state.baseline.source_commit != context.state.source_commit
                or context.state.baseline.config_revision != context.state.config_revision
            ):
                _raise("CONTROL_OWNER_IDENTITY_CHANGED", "owner source identity changed")
            if (
                _digest(context.before_raw) != context.before_sha256
                or _digest(context.target_raw) != context.target_sha256
                or _without_capability(context.before_raw)
                != _without_capability(context.target_raw)
            ):
                _raise("CONTROL_OWNER_EFFECT_DRIFT", "owner target bytes changed")
            if context.disable_done and self.adapter.child_acquires_control_lock:
                if (
                    context.disable_receipt.get("FENCE_STATE") != "CONFIRMED_FALSE"
                    or context.disable_receipt.get("DRAIN_STATE") != "CONFIRMED"
                    or context.disable_receipt.get("RESIDUAL_PRESENT") != "false"
                ):
                    _raise("CONTROL_OWNER_EFFECT_DRIFT", "disable receipt is unconfirmed")
        except ReleaseError:
            raise

    def _target_bytes_match(
        self, context: _OperationContext, observed: ControlObservation
    ) -> bool:
        """Prove the persisted target bytes before metadata-only completion."""
        path = context.state.env_path
        if path is None:
            # Disposable adapters have no file seam.  Production state always
            # supplies env_path; the observation remains the only typed fact
            # available to these local adapters.
            return observed.env_enabled is context.target_enabled
        try:
            actual, metadata = _read_file(path)
        except ReleaseError:
            return False
        if actual != context.target_raw or _digest(actual) != context.target_sha256:
            return False
        current_identity = _file_identity(metadata)
        if (
            context.target_identity is not None
            and current_identity != context.target_identity
        ):
            return False
        if context.target_identity is None:
            context.target_identity = current_identity
        for expected, actual_value in (
            (context.target_mode, stat.S_IMODE(metadata.st_mode)),
            (context.target_uid, metadata.st_uid),
            (context.target_gid, metadata.st_gid),
        ):
            if expected is not None and expected != actual_value:
                return False
        return True

    def _publish_owner(self, context: _OperationContext) -> None:
        if context.owner_published:
            context.status = "COMMITTED"
            context.phase = "COMMITTED"
            self._write_journal(context)
            return
        if self.fail_publication:
            context.status = "FINALIZATION_PENDING"
            context.phase = "FINALIZATION_PENDING"
            self._write_journal(context)
            return
        _ensure_private_directory(self.owner_dir)
        _ensure_private_directory(self.journal_dir)
        try:
            target_raw = context.target_raw
        except ReleaseError:
            context.status = "FINALIZATION_PENDING"
            context.phase = "FINALIZATION_PENDING"
            context.detail = "CONTROL_ENV_BYTES_REQUIRED_FOR_FINALIZATION"
            self._write_journal(context)
            return
        payload = {
            "version": 1,
            "operation_id": context.operation_id,
            "key": CONTROL_CAPABILITY_KEY,
            "value": context.target_enabled,
            "version_root": context.state.version_root,
            "source_commit": context.state.source_commit,
            "config_revision": context.state.config_revision,
            "revision": context.state.config_revision,
            "environment": context.environment,
            "project": context.project,
            "source_manifest_sha256": context.source_manifest_sha256,
            "before_sha256": context.before_sha256,
            "target_sha256": context.target_sha256,
            "raw_hex": target_raw.hex(),
            "raw_sha256": context.target_sha256,
            "producer": "owner_restore",
            "accepted": True,
            "owner_uid": 0,
            "trusted": True,
            "completed": True,
            "status": "COMMITTED",
        }
        try:
            _write_json(self.owner_dir / f"owned-{context.operation_id}.json", payload)
            _write_json(self.owner_dir / "current.json", payload)
        except OSError:
            context.status = "FINALIZATION_PENDING"
            context.phase = "FINALIZATION_PENDING"
            self._write_journal(context)
            return
        context.owner_published = True
        context.status = "COMMITTED"
        context.phase = "COMMITTED"
        self._write_journal(context)

    def _write_journal(self, context: _OperationContext) -> None:
        _ensure_private_directory(self.journal_dir)
        payload = {
            "version": 1,
            "operation_id": context.operation_id,
            "operation": "owner-restore",
            "kind": "owner",
            "action": "restore-" + context.final_state,
            "environment": context.environment,
            "project": context.project,
            "source_manifest_sha256": context.source_manifest_sha256,
            "high_lock_path": context.high_lock_path
            or str(
                context.parent_lock.path
                if context.parent_lock is not None
                else Path("/run/lock/remote-ops-v2-operations.lock")
            ),
            "status": context.status,
            "phase": context.phase,
            "detail": context.detail,
            "final_state": context.final_state,
            "target_enabled": context.target_enabled,
            "version_root": context.state.version_root,
            "source_commit": context.state.source_commit,
            "config_revision": context.state.config_revision,
            "revision": context.state.config_revision,
            "before_raw_hex": context.before_raw.hex(),
            "target_raw_hex": context.target_raw.hex(),
            "before_sha256": context.before_sha256,
            "target_sha256": context.target_sha256,
            "before_mode": context.before_mode,
            "before_uid": context.before_uid,
            "before_gid": context.before_gid,
            "before_identity": list(context.before_identity)
            if context.before_identity is not None
            else None,
            "target_mode": context.target_mode,
            "target_uid": context.target_uid,
            "target_gid": context.target_gid,
            "target_identity": list(context.target_identity)
            if context.target_identity is not None
            else None,
            "admission_before": context.initial.admission,
            "disable_done": context.disable_done,
            "env_restored": context.env_restored,
            "enable_done": context.enable_done,
            "disable_receipt": dict(context.disable_receipt),
            "owner_published": context.owner_published,
            "env_path": str(context.state.env_path)
            if context.state.env_path is not None
            else None,
        }
        _write_json(self.journal_dir / f"{context.operation_id}.json", payload)

    def _load_context(self, operation_id: str) -> _OperationContext | None:
        path = self.journal_dir / f"{operation_id}.json"
        try:
            payload = _read_trusted_private_json(path)
        except (FileNotFoundError, OSError, UnicodeError, ValueError, TypeError, ReleaseError):
            return None
        if not isinstance(payload, dict):
            return None
        if (
            payload.get("operation_id") != operation_id
            or payload.get("operation") != "owner-restore"
            or payload.get("kind") != "owner"
        ):
            return None
        target_enabled = payload.get("target_enabled")
        final_state = payload.get("final_state")
        if type(target_enabled) is not bool or final_state not in _VALID_FINAL_STATES:
            return None

        def raw_field(name: str) -> bytes | None:
            encoded = payload.get(name)
            if type(encoded) is not str or not encoded:
                return None
            try:
                raw = bytes.fromhex(encoded)
            except ValueError:
                return None
            return raw or None

        before_raw = raw_field("before_raw_hex")
        target_raw = raw_field("target_raw_hex")
        before_sha256 = payload.get("before_sha256")
        target_sha256 = payload.get("target_sha256")
        if (
            before_raw is None
            or target_raw is None
            or type(before_sha256) is not str
            or type(target_sha256) is not str
            or _digest(before_raw) != before_sha256
            or _digest(target_raw) != target_sha256
        ):
            return None
        try:
            _parse_capability(before_raw)
            if _parse_capability(target_raw)[2] is not target_enabled:
                return None
        except ReleaseError:
            return None
        version_root = payload.get("version_root")
        source_commit = payload.get("source_commit")
        config_revision = payload.get("config_revision")
        revision = payload.get("revision")
        if not all(
            type(item) is str and bool(item)
            for item in (version_root, source_commit, config_revision, revision)
        ):
            return None
        if revision != config_revision:
            return None
        environment = payload.get("environment", "")
        project = payload.get("project", "")
        high_lock_path = payload.get("high_lock_path")
        source_manifest_sha256 = payload.get("source_manifest_sha256", "")
        if type(environment) is not str or type(project) is not str:
            return None
        if type(source_manifest_sha256) is not str or (
            source_manifest_sha256
            and not re.fullmatch(r"[0-9a-f]{64}", source_manifest_sha256)
        ):
            return None
        if type(high_lock_path) is not str or (
            os.name == "posix" and not Path(high_lock_path).is_absolute()
        ):
            return None
        if environment and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", environment
        ):
            return None
        if project and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project):
            return None
        admission_before = payload.get("admission_before")
        if admission_before is not None and type(admission_before) is not bool:
            return None

        def exact_bool(name: str, default: bool = False) -> bool | None:
            value = payload.get(name, default)
            return value if type(value) is bool else None

        disable_done = exact_bool("disable_done")
        env_restored = exact_bool("env_restored")
        enable_done = exact_bool("enable_done")
        owner_published = exact_bool("owner_published")
        if None in {disable_done, env_restored, enable_done, owner_published}:
            return None

        receipt_payload = payload.get("disable_receipt", {})
        if not isinstance(receipt_payload, dict) or any(
            type(key) is not str
            or key
            not in {"CONTROL_CODE", "FENCE_STATE", "DRAIN_STATE", "RESIDUAL_PRESENT"}
            or type(value) is not str
            for key, value in receipt_payload.items()
        ):
            return None

        def optional_int(name: str) -> int | None:
            value = payload.get(name)
            return value if type(value) is int else None

        def optional_identity(name: str) -> tuple[int, ...] | None:
            value = payload.get(name)
            if value is None:
                return None
            if (
                not isinstance(value, list)
                or len(value) != 8
                or any(type(item) is not int for item in value)
            ):
                return None
            return tuple(value)

        before_identity = optional_identity("before_identity")
        target_identity = optional_identity("target_identity")

        # Resume after an external action or a publication failure is metadata
        # only.  The original target bytes and the operation's before bytes
        # are read from the private journal; current disk bytes are never made
        # into a new baseline.
        baseline = OwnedCapabilitySnapshot(
            key=CONTROL_CAPABILITY_KEY,
            value=target_enabled,
            raw=target_raw,
            version_root=version_root,
            source_commit=source_commit,
            config_revision=config_revision,
            trusted=True,
            completed=True,
            producer="owner_restore",
            accepted=True,
            owner_uid=0,
        )
        env_path = Path(str(payload["env_path"])) if payload.get("env_path") else None
        if env_path is not None and not env_path.is_absolute():
            return None
        current_env = b""
        if env_path is not None:
            try:
                current_env, _ = _read_file(env_path)
            except ReleaseError:
                current_env = b""
        state = CapabilityState(
            current_env=current_env,
            baseline=baseline,
            version_root=version_root,
            source_commit=source_commit,
            config_revision=config_revision,
            db_enabled=None,
            worker_state=None,
            admission=admission_before,
            env_path=env_path,
            environment=environment,
            project=project,
            source_manifest_sha256=source_manifest_sha256,
        )
        initial = ControlObservation(
            env_enabled=None,
            db_enabled=None,
            worker_state=None,
            admission=admission_before,
            inflight=False,
        )
        return _OperationContext(
            operation_id=operation_id,
            state=state,
            final_state=final_state,
            target_enabled=target_enabled,
            initial=initial,
            before_raw=before_raw,
            target_raw=target_raw,
            before_sha256=before_sha256,
            target_sha256=target_sha256,
            before_mode=optional_int("before_mode"),
            before_uid=optional_int("before_uid"),
            before_gid=optional_int("before_gid"),
            before_identity=before_identity,
            target_mode=optional_int("target_mode"),
            target_uid=optional_int("target_uid"),
            target_gid=optional_int("target_gid"),
            target_identity=target_identity,
            environment=environment,
            project=project,
            source_manifest_sha256=source_manifest_sha256,
            disable_receipt=receipt_payload,
            high_lock_path=high_lock_path,
            disable_done=disable_done,
            env_restored=env_restored,
            enable_done=enable_done,
            status=str(payload.get("status", "UNKNOWN")),
            phase=str(payload.get("phase", "UNKNOWN")),
            detail=str(payload.get("detail", "")),
            owner_published=owner_published,
            journal_path=path,
        )

    def _result(
        self, context: _OperationContext, observed: ControlObservation | None = None
    ) -> OwnerResult:
        observed = observed or _observation(self.adapter.observe())
        return OwnerResult(
            operation_id=context.operation_id,
            status=context.status,
            phase=context.phase,
            env_enabled=observed.env_enabled,
            db_enabled=observed.db_enabled,
            owner_published=context.owner_published,
            admission_before=context.initial.admission,
            detail=context.detail,
        )


def _read_trusted_private_json(path: Path) -> Any:
    """Read a root-owned private journal through the safe core reader."""
    path = Path(path)
    if os.name == "posix":
        if not path.is_absolute():
            raise ReleaseError("UNSAFE_FILE")
        current = Path(path.anchor)
        for part in path.parts[1:-1]:
            current = current / part
            info = os.lstat(current)
            if (
                not stat.S_ISDIR(info.st_mode)
                or stat.S_ISLNK(info.st_mode)
                or info.st_uid != 0
                or (
                    stat.S_IMODE(info.st_mode) & 0o022
                    and not (stat.S_IMODE(info.st_mode) & stat.S_ISVTX)
                )
            ):
                raise ReleaseError("UNSAFE_FILE")
    return read_private_json(path, expected_uid=0)


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _ensure_private_directory(path.parent)
    if path.exists():
        try:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise OSError("unsafe existing metadata path")
        except OSError:
            raise
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        try:
            directory_fd = os.open(
                path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
        except OSError:
            directory_fd = -1
        if directory_fd >= 0:
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def _ensure_private_directory(path: Path) -> None:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise OSError("unsafe metadata directory")
    if os.name == "posix" and (
        info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise OSError("unsafe metadata directory")


__all__ = [
    "ActionOutcome",
    "CapabilityState",
    "ControlAdapter",
    "ControlLockFactory",
    "ControlObservation",
    "CONTROL_CAPABILITY_KEY",
    "FakeControlAdapter",
    "OwnedCapabilitySnapshot",
    "OwnerController",
    "OwnerResult",
    "SourceVerification",
    "SourceVerifier",
    "load_owned_snapshot",
]
