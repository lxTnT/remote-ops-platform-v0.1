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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from .core import (
    ReleaseError,
    atomic_write as _core_atomic_write,
    read_private_json,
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
    if os.name == "posix" and stat.S_IMODE(item.st_mode) & 0o077:
        _raise("CONTROL_ENV_CHANGED", "controlled environment file is not private")
    try:
        raw = path.read_bytes()
        after = os.lstat(path)
    except OSError as exc:
        _raise("CONTROL_ENV_CHANGED", "controlled environment file cannot be read")
        raise AssertionError from exc
    if (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        _raise(
            "CONTROL_ENV_CHANGED", "controlled environment file changed while reading"
        )
    return raw, after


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
class ActionOutcome:
    status: str
    code: str = ""
    detail: str = ""
    fields: Mapping[str, str] = field(default_factory=dict)


class ControlAdapter(Protocol):
    def observe(self) -> ControlObservation | Mapping[str, Any]: ...

    def disable(self, *, reason: str) -> ActionOutcome | Mapping[str, Any] | None: ...

    def enable(self, *, reason: str) -> ActionOutcome | Mapping[str, Any] | None: ...

    def set_env_bytes(self, raw: bytes) -> None: ...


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
    return ActionOutcome(
        status, str(value.get("code", "")), str(value.get("detail", ""))
    )


class FakeControlAdapter:
    """Disposable adapter used by local tests; it records real call order."""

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
        del reason
        self.calls.append("disable")
        if self.fail_unknown_on == "disable":
            return ActionOutcome("UNKNOWN", "CONTROL_COMMIT_UNKNOWN")
        self.db_enabled = False
        self.worker_state = "STOPPED"
        self.admission = False
        return ActionOutcome("PASS", "CONTROL_CHANGED")

    def enable(self, *, reason: str) -> ActionOutcome:
        del reason
        self.calls.append("enable")
        if self.fail_unknown_on == "enable":
            return ActionOutcome("UNKNOWN", "CONTROL_COMMIT_UNKNOWN")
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
    before_sha256: str
    target_sha256: str
    disable_done: bool = False
    env_restored: bool = False
    enable_done: bool = False
    status: str = "IN_PROGRESS"
    phase: str = "PREPARED"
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
    ):
        self.adapter = adapter
        self.journal_dir = Path(journal_dir)
        self.owner_dir = Path(owner_dir)
        self._contexts: dict[str, _OperationContext] = {}
        self.fail_publication = False
        self.snapshot_loader = snapshot_loader or load_owned_snapshot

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
        )
        self._contexts[context.operation_id] = context
        self._write_journal(context)
        try:
            self._run(context)
        except ReleaseError:
            raise
        return self._result(context)

    def resume(self, operation_id: str) -> OwnerResult:
        context = self._contexts.get(operation_id)
        if context is None:
            context = self._load_context(operation_id)
            if context is None:
                _raise("CONTROL_OPERATION_NOT_FOUND", "owner operation is not known")
            self._contexts[operation_id] = context
        # Resume is deliberately observational after an unknown external action
        # or a completed control action whose owner metadata was not published.
        observed = _observation(self.adapter.observe())
        if context.status == "UNKNOWN":
            context.phase = "UNKNOWN"
            self._write_journal(context)
            return self._result(context, observed)
        if context.status == "FINALIZATION_PENDING":
            if not self._matches_final(context, observed):
                context.status = "UNKNOWN"
                context.phase = "UNKNOWN"
                self._write_journal(context)
                return self._result(context, observed)
            self._publish_owner(context)
            return self._result(context, observed)
        if context.status == "COMMITTED":
            return self._result(context, observed)
        _raise(
            "CONTROL_OPERATION_IN_PROGRESS",
            "owner operation cannot be resumed from its active process",
        )
        raise AssertionError

    def status(self, operation_id: str) -> OwnerResult:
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
        return CapabilityState(
            current_env=payload.get("current_env", b""),
            baseline=payload.get("baseline", {}),
            version_root=str(payload.get("version_root", "")),
            source_commit=str(payload.get("source_commit", "")),
            config_revision=str(payload.get("config_revision", "")),
            db_enabled=payload.get("db_enabled", payload.get("db")),
            worker_state=payload.get("worker_state", payload.get("worker", "STOPPED")),
            admission=payload.get("admission"),
            inflight=bool(payload.get("inflight", False)),
            env_path=Path(payload["env_path"]) if payload.get("env_path") else None,
        )

    def _prepare(
        self,
        state: CapabilityState,
        final_state: str,
        *,
        operation_id: str | None,
        parent_lock: HeldLock | None,
        journal_path: Path | None,
    ) -> _OperationContext:
        self._validate_state(state)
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
        return _OperationContext(
            operation_id=operation,
            state=state,
            final_state=final_state,
            target_enabled=target_enabled,
            initial=initial,
            before_sha256=_digest(state.current_env),
            target_sha256=_digest(target_raw),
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
        if not context.env_restored:
            self._restore_bytes(context)
        target_on = context.final_state == "preserve" and bool(initial.admission)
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
        else:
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
        outcome = _outcome(self.adapter.disable(reason="V2_OWNER_RESTORE", **kwargs))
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
        target = _replace_capability(context.state.current_env, context.target_enabled)
        if _without_capability(target) != _without_capability(
            context.state.baseline.raw
        ):
            _raise(
                "CONTROL_INPUT_CHANGED",
                "capability restore would change non-capability bytes",
            )
        if context.state.env_path is not None:
            actual, info = _read_file(context.state.env_path)
            if actual != context.state.current_env:
                _raise(
                    "CONTROL_INPUT_CHANGED", "environment file drifted before restore"
                )
            _atomic_file_write(context.state.env_path, target, info, expected=actual)
        setter = getattr(self.adapter, "set_env_bytes", None)
        if setter is None and context.state.env_path is None:
            _raise(
                "CONTROL_ENV_RESTORE_FAILED",
                "control adapter cannot restore capability bytes",
            )
        if setter is not None:
            try:
                setter(target)
            except Exception as exc:
                _raise("CONTROL_ENV_RESTORE_FAILED", "capability restore failed")
                raise AssertionError from exc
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
        outcome = _outcome(self.adapter.enable(reason="V2_OWNER_RESTORE", **kwargs))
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

    def _publish_owner(self, context: _OperationContext) -> None:
        if context.owner_published:
            context.status = "COMMITTED"
            context.phase = "COMMITTED"
            self._write_journal(context)
            return
        if self.fail_publication or getattr(self.adapter, "fail_publication", False):
            context.status = "FINALIZATION_PENDING"
            context.phase = "FINALIZATION_PENDING"
            self._write_journal(context)
            return
        self.owner_dir.mkdir(parents=True, exist_ok=True)
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        try:
            target_raw = _replace_capability(
                context.state.current_env, context.target_enabled
            )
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
            "before_sha256": context.before_sha256,
            "target_sha256": context.target_sha256,
            "raw_hex": target_raw.hex(),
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
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "operation_id": context.operation_id,
            "operation": "owner-restore",
            "high_lock_path": str(
                context.parent_lock.path
                if context.parent_lock is not None
                else Path("/run/lock/remote-ops-v2-operations.lock")
            ),
            "status": context.status,
            "phase": context.phase,
            "final_state": context.final_state,
            "target_enabled": context.target_enabled,
            "version_root": context.state.version_root,
            "source_commit": context.state.source_commit,
            "config_revision": context.state.config_revision,
            "before_sha256": context.before_sha256,
            "target_sha256": context.target_sha256,
            "admission_before": context.initial.admission,
            "disable_done": context.disable_done,
            "env_restored": context.env_restored,
            "enable_done": context.enable_done,
            "owner_published": context.owner_published,
            "env_path": str(context.state.env_path)
            if context.state.env_path is not None
            else None,
        }
        _write_json(self.journal_dir / f"{context.operation_id}.json", payload)

    def _load_context(self, operation_id: str) -> _OperationContext | None:
        path = self.journal_dir / f"{operation_id}.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, UnicodeError, ValueError, TypeError):
            return None
        if (
            payload.get("operation_id") != operation_id
            or payload.get("operation") != "owner-restore"
        ):
            return None
        target_enabled = payload.get("target_enabled")
        if type(target_enabled) is not bool:
            return None
        # Resume after an external action or a publication failure is metadata
        # only.  The original raw bytes are deliberately not reconstructed
        # from JSON; hashes and the observed runtime facts are sufficient for
        # the finalization check.
        baseline = OwnedCapabilitySnapshot(
            key=CONTROL_CAPABILITY_KEY,
            value=target_enabled,
            raw=b"",
            version_root=str(payload.get("version_root", "")),
            source_commit=str(payload.get("source_commit", "")),
            config_revision=str(payload.get("config_revision", "")),
            trusted=True,
            completed=True,
            producer="owner_restore",
            accepted=True,
            owner_uid=0,
        )
        env_path = Path(str(payload["env_path"])) if payload.get("env_path") else None
        current_env = b""
        if env_path is not None:
            try:
                current_env, _ = _read_file(env_path)
            except ReleaseError:
                current_env = b""
        state = CapabilityState(
            current_env=current_env,
            baseline=baseline,
            version_root=str(payload.get("version_root", "")),
            source_commit=str(payload.get("source_commit", "")),
            config_revision=str(payload.get("config_revision", "")),
            db_enabled=None,
            worker_state=None,
            admission=payload.get("admission_before"),
            env_path=env_path,
        )
        initial = ControlObservation(
            env_enabled=None,
            db_enabled=None,
            worker_state=None,
            admission=payload.get("admission_before"),
            inflight=False,
        )
        return _OperationContext(
            operation_id=operation_id,
            state=state,
            final_state=str(payload.get("final_state", "preserve")),
            target_enabled=target_enabled,
            initial=initial,
            before_sha256=str(payload.get("before_sha256", "")),
            target_sha256=str(payload.get("target_sha256", "")),
            disable_done=bool(payload.get("disable_done", False)),
            env_restored=bool(payload.get("env_restored", False)),
            enable_done=bool(payload.get("enable_done", False)),
            status=str(payload.get("status", "UNKNOWN")),
            phase=str(payload.get("phase", "UNKNOWN")),
            owner_published=bool(payload.get("owner_published", False)),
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
        )


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


__all__ = [
    "ActionOutcome",
    "CapabilityState",
    "ControlAdapter",
    "ControlObservation",
    "CONTROL_CAPABILITY_KEY",
    "FakeControlAdapter",
    "OwnedCapabilitySnapshot",
    "OwnerController",
    "OwnerResult",
    "load_owned_snapshot",
]
