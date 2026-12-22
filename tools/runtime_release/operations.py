"""Bounded V2 operations and deployment journals.

This module owns the orchestration seam.  It does not know the business
database or a product specific schema.  A small action adapter supplies the
real PVE control and Compose observations; tests use the same interface with a
temporary fake adapter.  Read-only actions never invoke a mutating command.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from .core import (
    ReleaseError,
    atomic_write,
    canonical_bytes,
    file_identity,
    read_ordinary,
    read_private_json,
    sha256,
)
from .config import CONFIG_SCHEMA_VERSION, ConfigPlan, CurrentConfigStore, RevisionStore, decode_compose_serialized_value
from .locks import (
    DEFAULT_CONTROL_LOCK_PATH,
    DEFAULT_HIGH_LOCK_PATH,
    HeldLock,
    HighMutex,
)
from .owner import (
    ActionOutcome,
    ControlObservation,
    FakeControlAdapter,
    OwnerController,
    OwnerResult,
)


class OperationError(ReleaseError):
    pass


def _child_starttime(pid: int) -> str | None:
    if os.name != "posix":
        return None
    try:
        tail = Path(f"/proc/{pid}/stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
        return tail[19] if len(tail) > 19 else None
    except (OSError, UnicodeError, ValueError, IndexError):
        return None


def _boot_id() -> str | None:
    if os.name != "posix":
        return None
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


_HEALTH_FIELDS = ('Interval', 'Timeout', 'StartPeriod', 'StartInterval', 'Retries')


def _health_duration(value):
    if type(value) is int and 0 <= value < 2**63:
        return value
    if not isinstance(value, str):
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    units = {'ns':1, 'us':1000, 'µs':1000, 'μs':1000, 'ms':10**6, 's':10**9, 'm':60*10**9, 'h':3600*10**9}
    total = Decimal(0)
    position = 0
    for match in re.finditer(r'([0-9]+(?:\.[0-9]+)?)(ns|us|µs|μs|ms|s|m|h)', value):
        if match.start() != position:
            raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
        total += Decimal(match[1]) * units[match[2]]
        position = match.end()
    if not position or position != len(value) or total != int(total) or not 0 <= total < 2**63:
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    return int(total)


def _normalized_healthcheck(value):
    if value is None:
        value = {}
    if not isinstance(value, Mapping) or set(value) - {'Test', *_HEALTH_FIELDS}:
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    test = value.get('Test')
    if test == []:
        test = None
    if test is not None and (not isinstance(test, list) or any(not isinstance(x, str) for x in test)
            or (test != ['NONE'] and (len(test) < 2 or test[0] not in {'CMD','CMD-SHELL'} or not test[1]))):
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    result = {'Test':test}
    for key in _HEALTH_FIELDS:
        number = value.get(key, 0)
        if type(number) is not int or not 0 <= number < 2**63:
            raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
        result[key] = number
    return result


def _effective_healthcheck(service, image_config):
    expected = _normalized_healthcheck(image_config.get('Healthcheck'))
    declared = service.get('healthcheck')
    if declared is None:
        return expected
    mapping = {'interval':'Interval', 'timeout':'Timeout', 'start_period':'StartPeriod',
               'start_interval':'StartInterval', 'retries':'Retries'}
    if not isinstance(declared, Mapping) or set(declared) - {'test', 'disable', *mapping}:
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    if 'disable' in declared and type(declared['disable']) is not bool:
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    test = declared.get('test')
    if isinstance(test, str):
        test = ['CMD-SHELL', test]
    if test is not None:
        _normalized_healthcheck({'Test':test})
        # Only Compose config JSON is serialized; image/container Test is raw.
        test = [decode_compose_serialized_value(item) for item in test]
    if declared.get('disable') is True:
        test = ['NONE']
    if test:
        expected['Test'] = _normalized_healthcheck({'Test':test})['Test']
    elif test is not None and test != []:
        raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
    for key, target in mapping.items():
        if key in declared:
            number = declared[key]
            if key == 'retries':
                if type(number) is not int or not 0 <= number < 2**63:
                    raise OperationError('DEPLOY_HEALTHCHECK_UNVERIFIED')
            else:
                number = _health_duration(number)
            # Docker merges zero-valued create fields from the immutable image.
            if number:
                expected[target] = number
    return expected


CONFIG_PHASES = (
    "PREPARED",
    "FILES_STAGED",
    "QUIESCED",
    "FILES_PUBLISHED",
    "SERVICES_APPLIED",
    "FEATURES_RESTORED",
    "POINTER_PUBLISHED",
    "COMMITTED",
)
DEPLOYMENT_PHASES = (
    "PREPARED",
    "MAINTENANCE",
    "OLD_DRAINED",
    "SERVICES_SWITCHED",
    "ACTIVE_SELECTED",
    "FEATURES_RESTORED",
    "CONFIG_COMMITTED",
    "COMPLETE",
)
_READ_ONLY = {"status", "logs", "plan"}
_DRAIN_POLICIES = {"pve"}
_COMPOSE_WAIT_TIMEOUT_SECONDS = "180"


def _raise(code: str) -> None:
    raise OperationError(code)


def _outcome(value: ActionOutcome | Mapping[str, Any] | None) -> ActionOutcome:
    if value is None:
        return ActionOutcome("PASS")
    if isinstance(value, ActionOutcome):
        return value
    return ActionOutcome(
        str(value.get("status", value.get("result", "UNKNOWN"))).upper(),
        str(value.get("code", "")),
        str(value.get("detail", "")),
        value.get("fields", {}) if isinstance(value.get("fields", {}), Mapping) else {},
    )


def _observe(value: ControlObservation | Mapping[str, Any]) -> ControlObservation:
    if isinstance(value, ControlObservation):
        return value
    return ControlObservation(
        env_enabled=value.get("env_enabled", value.get("env")),
        db_enabled=value.get("db_enabled", value.get("db")),
        worker_state=value.get("worker_state", value.get("worker")),
        admission=value.get("admission"),
        inflight=value.get("inflight", False),
    )


_SUPERSESSION_CONTRACT = 'GOV-V2-04K-SUPERSESSION-v1'
_SUPERSESSION_WRITERS = {
    'frontend', 'api', 'sync-worker', 'revoke-worker', 'gateway',
    'gateway-worker', 'guacamole',
}
_SUPERSESSION_DATA = {'app-mysql', 'gateway-db', 'guac-db', 'guacd'}
DATA_ROLES_FOR_SUPERSESSION = tuple(sorted(_SUPERSESSION_DATA))


def _require_retired_supersession_successor(root, target_root, child_id, child_plan, continuing_ids):
    """Bind retired completion evidence to a later, selected deployment."""
    try:
        active = read_private_json(root.parent / 'active-deployment.json')
        successor_id = str(uuid.UUID(active['operation_id']))
        active_root = Path(active['version_root'])
        if (
            active['operation_id'] != successor_id or successor_id == child_id
            or active_root == target_root or active_root.parent != target_root.parent
            or active_root.resolve(strict=True) != active_root or not active_root.is_dir()
        ):
            raise ValueError('successor selection is not a distinct runtime')
        successor = read_private_json(root / f'{successor_id}.json')
        plan = successor['plan']
        receipt = successor.get('activation_receipt') or {}
        confirmed_continuation = (
            successor_id in continuing_ids
            and successor.get('status') in {'IN_PROGRESS', 'FINALIZATION_PENDING', 'UNKNOWN'}
            and successor.get('external_effects_confirmed') is True
            and isinstance(receipt, dict)
            and all(receipt.get(key) is True for key in (
                'source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy'
            ))
        )
        already_complete = successor.get('status') == 'COMPLETE' and successor.get('active_published') is True
        if (
            not (already_complete or confirmed_continuation)
            or successor.get('operation_id') != successor_id
            or successor.get('kind') != 'deploy'
            or successor.get('effect_completed') is not True
            or plan.get('kind') != 'deploy' or plan.get('operation_id') != successor_id
            or plan.get('environment') != active['environment_ref']
            or plan.get('environment') != child_plan.get('environment')
            or plan.get('project') != active['project'] or plan.get('project') != child_plan.get('project')
            or plan.get('version_root') != str(active_root)
            or plan.get('source_commit') != active['source_commit']
            or not re.fullmatch(r'[0-9a-f]{40}', active['source_commit'])
            or plan.get('target_revision') != active['config_revision_at_selection']
            or plan.get('metadata', {}).get('previous_version_root') != active['previous_version_root']
        ):
            raise ValueError('successor journal does not confirm the selection')
        store = CurrentConfigStore(root.parent, environment=active['environment_ref'])
        current = store.read_current()
        if current is None:
            raise ValueError('current configuration is absent')
        revision = store.read_revision(current.revision)
        if revision.config_digest != current.config_digest:
            raise ValueError('current configuration digest does not match')
        source = revision.source
        if (str(source.version_root), source.source_commit) != (str(active_root), active['source_commit']):
            previous = Path(source.version_root)
            if (
                not confirmed_continuation or current.revision != plan.get('base_revision')
                or str(previous) != active['previous_version_root'] or previous == target_root
                or previous.parent != target_root.parent or previous.resolve(strict=True) != previous
                or not previous.is_dir()
                or source.source_commit != plan.get('metadata', {}).get('previous_source_commit')
            ):
                raise ValueError('current configuration does not match the selected runtime or exact base')
    except (OSError, ReleaseError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise OperationError('SUPERSESSION_TARGET_CONFIG_INVALID') from exc


def validate_supersession_link(
    journal_dir: str | os.PathLike[str], operation_id: str, *, allow_retired_target: bool = False,
    continuing_ids: Iterable[str] = (),
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Validate the complete immutable D-122 old->child authority link.

    This function is shared by the public old-resume route and pending
    operation arbitration.  It intentionally validates the approval bytes,
    old snapshot, child plan, target/config binding and completion provenance;
    pending arbitration alone may use the sealed completion of a fully
    retired runtime, once a different completed deployment is selected or
    its exact, already confirmed deployment is being resumed.
    """
    try:
        old_id = str(uuid.UUID(str(operation_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise OperationError('OPERATION_ID_INVALID') from exc
    root = Path(journal_dir)
    old_path = root / f'{old_id}.json'
    link_path = root / old_id / 'supersession-link.json'
    for path, code in ((old_path, 'SUPERSESSION_OLD_JOURNAL_MISSING'),
                       (link_path, 'SUPERSESSION_LINK_INVALID')):
        if path.is_symlink() or not path.is_file():
            raise OperationError(code)
    try:
        old_raw = read_ordinary(old_path, private=True)
        old = json.loads(old_raw)
        link = read_private_json(link_path)
    except (OSError, ValueError, TypeError, ReleaseError) as exc:
        raise OperationError('SUPERSESSION_LINK_INVALID') from exc
    if not isinstance(old, dict) or not isinstance(link, dict):
        raise OperationError('SUPERSESSION_LINK_INVALID')
    try:
        child_id = str(uuid.UUID(str(link['child_operation_id'])))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise OperationError('SUPERSESSION_LINK_INVALID') from exc
    child_path = root / f'{child_id}.json'
    if child_path.is_symlink() or not child_path.is_file():
        raise OperationError('SUPERSESSION_CHILD_JOURNAL_MISSING')
    try:
        child = read_private_json(child_path)
    except (OSError, ValueError, TypeError, ReleaseError) as exc:
        raise OperationError('SUPERSESSION_CHILD_JOURNAL_INVALID') from exc
    if not isinstance(child, dict):
        raise OperationError('SUPERSESSION_CHILD_JOURNAL_INVALID')
    initial_ref = link.get('child_initial_snapshot')
    initial_path = root / child_id / 'initial.json'
    if (not isinstance(initial_ref, dict) or initial_ref.get('path') != str(initial_path)
            or initial_path.is_symlink() or not initial_path.is_file()):
        raise OperationError('SUPERSESSION_CHILD_JOURNAL_INVALID')
    try:
        initial_raw = read_ordinary(initial_path, private=True, expected_identity=initial_ref['identity'])
        initial = json.loads(initial_raw)
    except (OSError, ReleaseError, ValueError, KeyError) as exc:
        raise OperationError('SUPERSESSION_CHILD_JOURNAL_INVALID') from exc
    if (sha256(initial_raw) != initial_ref.get('sha256')
            or sha256(initial_raw) != link.get('child_journal_initial_sha256')
            or not isinstance(initial, dict) or initial.get('plan') != child.get('plan')
            or initial.get('approval_sha256') != child.get('approval_sha256')
            or initial.get('old_journal_sha256') != child.get('old_journal_sha256')
            or initial.get('data_receipt') != child.get('data_receipt')
            or initial.get('admission_before') != child.get('admission_before')
            or initial.get('migration_baseline') != child.get('migration_baseline')):
        raise OperationError('SUPERSESSION_CHILD_JOURNAL_INVALID')
    target = link.get('target')
    child_plan = child.get('plan')
    old_plan = old.get('plan')
    old_effects = old.get('migration_effects')
    if not isinstance(target, dict) or not isinstance(child_plan, dict) or not isinstance(old_plan, dict):
        raise OperationError('SUPERSESSION_LINK_INVALID')
    target_keys = ('revision', 'version_root', 'source_commit', 'env_sha256', 'compose_sha256')
    if (
        link.get('contract') != _SUPERSESSION_CONTRACT
        or link.get('old_operation_id') != old_id
        or link.get('child_operation_id') != child_id
        or link.get('child_journal_path') != str(child_path)
        or any(not isinstance(target.get(key), str) or not target.get(key) for key in target_keys)
        or link.get('old_journal_sha256') != sha256(old_raw)
        or link.get('old_journal_identity') != file_identity(old_path.lstat())
        or link.get('old_plan_sha256') != sha256(canonical_bytes(old_plan))
        or link.get('old_effects_sha256') != sha256(canonical_bytes(old_effects))
        or not re.fullmatch(r'[0-9a-f]{40}', str(target.get('source_commit')))
        or not Path(str(target.get('version_root'))).is_absolute()
        or not isinstance(link.get('approval_sha256'), str)
        or not isinstance(link.get('approval_identity'), dict)
        or not isinstance(link.get('child_journal_initial_sha256'), str)
        or not isinstance(link.get('child_journal_initial_identity'), dict)
    ):
        raise OperationError('SUPERSESSION_LINK_INVALID')
    if (
        child.get('kind') != 'deploy'
        or child.get('supersession_contract') != _SUPERSESSION_CONTRACT
        or child.get('operation_id') != child_id
        or child.get('superseded_operation_id') != old_id
        or child.get('old_journal_sha256') != link.get('old_journal_sha256')
        or child.get('old_plan_sha256') != link.get('old_plan_sha256')
        or child.get('old_effects_sha256') != link.get('old_effects_sha256')
        or child.get('original_unknown_preserved') is not True
        or child_plan.get('kind') != 'deploy'
        or child_plan.get('target_revision') != target.get('revision')
        or child_plan.get('version_root') != target.get('version_root')
        or child_plan.get('source_commit') != target.get('source_commit')
        or child_plan.get('metadata', {}).get('profile') != 'legacy-supersession'
        or child_plan.get('metadata', {}).get('target_env_sha256') != target.get('env_sha256')
        or child_plan.get('metadata', {}).get('target_compose_sha256') != target.get('compose_sha256')
    ):
        raise OperationError('SUPERSESSION_CHILD_PLAN_INVALID')
    child_link = child.get('supersession_link')
    child_link_target = child_link.get('target') if isinstance(child_link, dict) else None
    if (
        not isinstance(child_link, dict)
        or child_link.get('contract') != _SUPERSESSION_CONTRACT
        or child_link.get('old_operation_id') != old_id
        or child_link.get('child_operation_id') != child_id
        or child_link.get('approval_sha256') != link.get('approval_sha256')
        or child.get('phase') != 'PREPARED' and (
            child_link.get('child_journal_initial_sha256') != link.get('child_journal_initial_sha256')
            or child_link.get('child_journal_initial_identity') != link.get('child_journal_initial_identity')
        )
        or not isinstance(child_link_target, dict)
        or child_link_target.get('source_commit') != target.get('source_commit')
        or child_link_target.get('version_root') != target.get('version_root')
    ):
        raise OperationError('SUPERSESSION_LINK_INVALID')
    approval_path_value = link.get('approval_path')
    if not isinstance(approval_path_value, str) or not Path(approval_path_value).is_absolute():
        raise OperationError('SUPERSESSION_APPROVAL_INVALID')
    approval_path = Path(approval_path_value)
    if approval_path.is_symlink() or not approval_path.is_file():
        raise OperationError('SUPERSESSION_APPROVAL_INVALID')
    try:
        approval_raw = read_ordinary(approval_path, private=True)
        approval = json.loads(approval_raw)
    except (OSError, ValueError, TypeError, UnicodeError, ReleaseError) as exc:
        raise OperationError('SUPERSESSION_APPROVAL_INVALID') from exc
    if not isinstance(approval, dict):
        raise OperationError('SUPERSESSION_APPROVAL_INVALID')
    approval_old = approval.get('old')
    approval_target = approval.get('target')
    approval_current = approval.get('current')
    retained = approval.get('retained_data')
    boundary = approval.get('startup_boundary')
    from .legacy import D122_OPERATION_ID, D122_PLAN_SHA256, F2_VERSION_ROOT
    if (old_id != D122_OPERATION_ID or not isinstance(approval_old, dict)
            or approval_old.get('plan_sha256') != D122_PLAN_SHA256
            or approval_old.get('version_root') != F2_VERSION_ROOT):
        raise OperationError('SUPERSESSION_AUTHORITY_INVALID')
    if (
        link.get('approval_sha256') != sha256(approval_raw)
        or link.get('approval_identity') != file_identity(approval_path.lstat())
        or approval.get('contract') != _SUPERSESSION_CONTRACT
        or approval.get('status') != 'APPROVED'
        or approval.get('approved_by') != 'PM'
        or approval.get('operation_id') != old_id
        or approval.get('supersession_id') != child_id
        or not isinstance(approval_old, dict)
        or not isinstance(approval_target, dict)
        or not isinstance(approval_current, dict)
        or not isinstance(retained, dict)
        or not isinstance(boundary, dict)
        or approval_old.get('plan') != old_plan
        or approval_old.get('journal_sha256') != link.get('old_journal_sha256')
        or approval_old.get('journal_identity') != link.get('old_journal_identity')
        or approval_old.get('plan_sha256') != link.get('old_plan_sha256')
        or approval_old.get('effects_sha256') != link.get('old_effects_sha256')
        or not isinstance(old_effects, dict)
        or not isinstance(old_effects.get('start-writers'), dict)
        or old_effects.get('start-writers', {}).get('state') != 'UNKNOWN'
        or approval_old.get('start_effect') != old_effects.get('start-writers')
        or old_plan.get('source_commit') != '514d4e2834d66fc4c72b39226c1e37a15e550832'
        or old_plan.get('metadata', {}).get('previous_source_commit') != '1ff539a5d7bf2404860ec3a9ddf094932f763e8a'
        or approval_target.get('revision') != target.get('revision')
        or approval_target.get('version_root') != target.get('version_root')
        or approval_target.get('source_commit') != target.get('source_commit')
        or approval_target.get('env_sha256') != target.get('env_sha256')
        or approval_target.get('compose_sha256') != target.get('compose_sha256')
        or any(approval_target.get(key) != target.get(key)
               for key in ('revision_fingerprint', 'material_sha256', 'config_identity', 'config_sha256'))
        or str(Path(str(target.get('version_root'))).resolve()) == str(Path(str(old_plan.get('version_root'))).resolve())
        or target.get('source_commit') == old_plan.get('source_commit')
        or old.get('status') != 'UNKNOWN'
        or old.get('migration_phase', old.get('phase')) != 'WORKER_STAGED'
        or retained.get('receipt_sha256') != sha256(canonical_bytes(old.get('data_receipt')))
        or retained.get('objects') != (old.get('data_receipt') or {}).get('objects')
        or not isinstance(retained.get('dependencies'), dict)
        or set(retained.get('dependencies', {})) != _SUPERSESSION_DATA
        or not isinstance(approval_current.get('writers'), dict)
        or set(approval_current.get('writers', {})) != _SUPERSESSION_WRITERS
        or not isinstance(approval_current.get('writer_states'), dict)
        or set(approval_current.get('writer_states', {})) != _SUPERSESSION_WRITERS
        or approval_current.get('data_receipt_sha256') != retained.get('receipt_sha256')
        or not isinstance(approval_current.get('worker'), dict)
        or not isinstance(boundary.get('roles'), dict)
        or set(boundary.get('roles', {})) != {'api', 'sync-worker', 'gateway'}
        or not isinstance(approval.get('maintenance_window', approval.get('maintenance')), dict)
    ):
        raise OperationError('SUPERSESSION_LINK_INVALID')
    data_objects = (old.get('data_receipt') or {}).get('objects', {})
    for role in _SUPERSESSION_DATA:
        dependency = retained.get('dependencies', {}).get(role)
        actual = data_objects.get(role)
        if (
            not isinstance(dependency, dict) or not isinstance(actual, dict)
            or any(dependency.get(key) != actual.get(key)
                   for key in ('image_id', 'config_sha256', 'mounts', 'networks', 'source_commit'))
        ):
            raise OperationError('SUPERSESSION_DATA_DEPENDENCY_INVALID')
    conditions = boundary.get('current_conditions', boundary.get('conditions'))
    boundary_objects = boundary.get('current_objects')
    if not isinstance(conditions, dict) or not isinstance(boundary_objects, dict):
        raise OperationError('SUPERSESSION_CURRENT_CONDITIONS_INVALID')
    if any(conditions.get(key) is not value for key, value in {
        'active_business': False, 'unfinished_transactions': 0,
        'sync_running': 0, 'revoke_inflight': 0,
        'undelivered_outbox': 0, 'pve_off': True,
    }.items()):
        raise OperationError('SUPERSESSION_CURRENT_CONDITIONS_INVALID')
    for role in ('api', 'sync-worker', 'gateway'):
        if boundary_objects.get(role) != approval_current['writers'].get(role):
            raise OperationError('SUPERSESSION_CURRENT_OBJECT_BINDING_INVALID')
        failure = boundary['roles'].get(role)
        if (
            not isinstance(failure, dict)
            or failure.get('code') != 'LAYOUT_PARENT_INVALID'
            or failure.get('before_service') is not True
            or not isinstance(failure.get('script_sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', failure['script_sha256'])
            or not isinstance(failure.get('log_sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', failure['log_sha256'])
            or not isinstance(failure.get('log_identity'), dict)
        ):
            raise OperationError('SUPERSESSION_STARTUP_FAILURE_INVALID')
        previous = approval_current.get('writers', {}).get(role)
        if (
            not isinstance(previous, dict)
            or failure.get('old_image_id') != previous.get('image_id')
            or failure.get('old_source_commit') != previous.get('source_commit')
            or failure.get('before_state') != approval_current.get('writer_states', {}).get(role)
        ):
            raise OperationError('SUPERSESSION_STARTUP_FAILURE_INVALID')
    for role, state in approval_current['writer_states'].items():
        if (
            not isinstance(state, dict)
            or set(state) != {'status', 'running', 'pid', 'paused', 'restarting'}
            or state.get('status') not in {'running', 'restarting', 'created', 'exited'}
            or type(state.get('running')) is not bool
            or type(state.get('pid')) is not int
            or type(state.get('paused')) is not bool
            or type(state.get('restarting')) is not bool
        ):
            raise OperationError('SUPERSESSION_WRITER_BINDING_INVALID')
    old_worker = (old.get('worker_staged_receipt') or {}).get('object')
    if not isinstance(old_worker, dict) or approval_current.get('worker') != old_worker:
        raise OperationError('SUPERSESSION_WORKER_OBJECT_INVALID')
    def completion_snapshot(name):
        refs = child.get('completion_publication')
        expected = root / child_id / 'completion' / (name+'.snapshot')
        if (not isinstance(refs, dict) or set(refs) != {'active','current','owner','env','compose'}
                or not isinstance(refs.get(name), dict) or refs[name].get('path') != str(expected)
                or expected.is_symlink() or not expected.is_file()):
            raise OperationError('SUPERSESSION_COMPLETION_INVALID')
        ref = refs[name]
        try:
            raw = read_ordinary(expected, private=True, expected_identity=ref['identity'])
        except (OSError, ReleaseError, KeyError) as exc:
            raise OperationError('SUPERSESSION_COMPLETION_INVALID') from exc
        if sha256(raw) != ref.get('sha256'):
            raise OperationError('SUPERSESSION_COMPLETION_INVALID')
        return raw
    target_root = Path(str(target.get('version_root')))
    retired = False
    if allow_retired_target and child.get('status') == 'COMPLETE':
        try:
            target_root.lstat()
        except FileNotFoundError:
            _require_retired_supersession_successor(root, target_root, child_id, child_plan, continuing_ids)
            retired = True
        except OSError as exc:
            raise OperationError('SUPERSESSION_TARGET_CONFIG_INVALID') from exc
    env_path = target_root / '.env'
    compose_path = target_root / 'docker-compose.yml'
    configured_path = target_root / 'config' / 'CONFIGURED.json'
    if not retired and (
        target_root.is_symlink() or not target_root.is_dir()
        or configured_path.parent.is_symlink() or not configured_path.parent.is_dir()
        or any(path.is_symlink() or not path.is_file() for path in (env_path, compose_path, configured_path))
    ):
        raise OperationError('SUPERSESSION_TARGET_CONFIG_INVALID')
    try:
        env_raw = completion_snapshot('env') if child.get('status') == 'COMPLETE' else read_ordinary(env_path, private=True)
        compose_raw = completion_snapshot('compose') if child.get('status') == 'COMPLETE' else read_ordinary(compose_path, private=True)
        if not retired:
            configured = read_private_json(configured_path)
    except (OSError, ReleaseError, ValueError, TypeError) as exc:
        raise OperationError('SUPERSESSION_TARGET_CONFIG_INVALID') from exc
    if (
        sha256(env_raw) != target.get('env_sha256')
        or sha256(compose_raw) != target.get('compose_sha256')
    ):
        raise OperationError('SUPERSESSION_TARGET_CONFIG_INVALID')
    if not retired and (
        not isinstance(configured, dict)
        or configured.get('status') != 'CONFIGURED'
        or configured.get('target_revision') != target.get('revision')
        or configured.get('source_commit') != target.get('source_commit')
        or configured.get('version_root') != str(target_root)
        or configured.get('env_sha256') != target.get('env_sha256')
        or configured.get('compose_sha256') != target.get('compose_sha256')
        or target.get('revision_fingerprint') is not None
        and configured.get('revision_fingerprint') != target.get('revision_fingerprint')
    ):
        raise OperationError('SUPERSESSION_TARGET_CONFIG_INVALID')
    material_sha = target.get('material_sha256')
    if not retired and material_sha is not None:
        manifest_path = target_root / 'MANIFEST-SHA256.txt'
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise OperationError('SUPERSESSION_TARGET_MATERIAL_INVALID')
        if sha256(read_ordinary(manifest_path)) != material_sha:
            raise OperationError('SUPERSESSION_TARGET_MATERIAL_INVALID')
    if child.get('status') != 'COMPLETE':
        return link, old, child, approval
    registry_root = Path(journal_dir).parent
    effects_path = root / child_id / 'effects.json'
    owner_child_path = registry_root / 'owner' / f'owned-{child_id}.json'
    required_files = (effects_path, owner_child_path)
    if any(path.is_symlink() or not path.is_file() for path in required_files):
        raise OperationError('SUPERSESSION_PUBLICATION_INVALID')
    try:
        effects_value = read_private_json(effects_path)
        active_value = json.loads(completion_snapshot('active'))
        current_value = json.loads(completion_snapshot('current'))
        owner_current = json.loads(completion_snapshot('owner'))
        owner_child = read_private_json(owner_child_path)
    except (OSError, ReleaseError, ValueError, TypeError) as exc:
        raise OperationError('SUPERSESSION_PUBLICATION_INVALID') from exc
    expected_target = {
        'source_commit': target.get('source_commit'),
        'version_root': target.get('version_root'),
        'config_revision': target.get('revision'),
    }
    if (
        not isinstance(effects_value, dict)
        or effects_value.get('status') != 'EFFECTS_CONFIRMED'
        or effects_value.get('operation_id') != child_id
        or effects_value.get('source_commit') != target.get('source_commit')
        or effects_value.get('target_revision') != target.get('revision')
        or effects_value.get('version_root') != target.get('version_root')
        or not isinstance(active_value, dict)
        or active_value.get('operation_id') != child_id
        or active_value.get('source_commit') != target.get('source_commit')
        or active_value.get('version_root') != target.get('version_root')
        or active_value.get('config_revision_at_selection') != target.get('revision')
        or not isinstance(current_value, dict)
        or current_value.get('revision') != target.get('revision')
        or not isinstance(owner_current, dict)
        or not isinstance(owner_child, dict)
        or any(value.get(key) != expected_target.get(key) for value in (owner_current, owner_child) for key in ('source_commit', 'version_root', 'config_revision'))
        or owner_child.get('operation_id') != child_id
    ):
        raise OperationError('SUPERSESSION_PUBLICATION_INVALID')
    if child.get('status') == 'COMPLETE':
        public_summary = effects_value.get('supersession')
        if (
            not isinstance(public_summary, dict)
            or public_summary.get('admission_before') != child.get('admission_before')
            or public_summary.get('data_receipt') != child.get('data_receipt')
            or public_summary.get('writers_stopped_receipt') != child.get('writers_stopped_receipt')
            or public_summary.get('writers_replaced_receipt') != child.get('writers_replaced_receipt')
            or public_summary.get('worker_staged_receipt') != child.get('worker_staged_receipt')
            or public_summary.get('worker_final_receipt') != child.get('worker_final_receipt')
            or public_summary.get('database_gate_receipt') != child.get('database_gate_receipt')
        ):
            raise OperationError('SUPERSESSION_PUBLICATION_INVALID')
        effects = child.get('supersession_effects')
        if (
            child.get('effect_completed') is not True
            or child.get('active_published') is not True
            or child.get('supersession_phase') != 'COMPLETE'
            or not isinstance(effects, dict)
            or not {'supersession-stop-current-writers', 'supersession-replace-writers', 'supersession-stage-worker', 'supersession-start-writers'} <= set(effects)
            or any(not isinstance(value, dict) or value.get('state') != 'CONFIRMED' for value in effects.values())
            or child.get('admission_before') is True and (
                not isinstance(effects.get('supersession-enable'), dict)
                or effects['supersession-enable'].get('state') != 'CONFIRMED'
            )
        ):
            raise OperationError('SUPERSESSION_COMPLETION_INVALID')
    return link, old, child, approval


class ActionAdapter(Protocol):
    """Small seam for original PVE control and precise Compose operations."""

    child_acquires_control_lock: bool

    def observe(self) -> ControlObservation | Mapping[str, Any]: ...

    def read_admission(self) -> bool | None: ...

    def disable(
        self, *, reason: str, **kwargs: Any
    ) -> ActionOutcome | Mapping[str, Any] | None: ...

    def enable(
        self, *, reason: str, **kwargs: Any
    ) -> ActionOutcome | Mapping[str, Any] | None: ...

    def up(
        self, services: Sequence[str], *, root: Path, project: str,
        force_recreate: bool = False,
    ) -> ActionOutcome | Mapping[str, Any] | None: ...

    def logs(self, services: Sequence[str], *, root: Path, project: str) -> Any: ...

    def config_worker_snapshot(self, plan: 'OperationPlan', low: HeldLock) -> Mapping[str, Any]: ...

    def stage_config_worker(self, plan: 'OperationPlan', intent: Mapping[str, Any], low: HeldLock) -> ActionOutcome: ...

    def validate_deployment(self, plan: 'OperationPlan', phase: str) -> ActionOutcome: ...


@dataclass(frozen=True)
class OperationPlan:
    operation_id: str
    kind: str
    environment: str
    project: str
    target_revision: str
    version_root: str = ""
    source_commit: str = ""
    services: tuple[str, ...] = ()
    need_drain: tuple[str, ...] = ()
    base_revision: str = ""
    active_revision: str = ""
    final_state: str = "preserve"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "operation_id": self.operation_id,
            "kind": self.kind,
            "environment": self.environment,
            "project": self.project,
            "target_revision": self.target_revision,
            "version_root": self.version_root,
            "source_commit": self.source_commit,
            "services": list(self.services),
            "need_drain": list(self.need_drain),
            "base_revision": self.base_revision,
            "active_revision": self.active_revision,
            "final_state": self.final_state,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_value(cls, value: "OperationPlan | Mapping[str, Any]") -> "OperationPlan":
        if isinstance(value, OperationPlan):
            return value
        payload = dict(value)
        return cls(
            operation_id=str(payload["operation_id"]),
            kind=str(payload["kind"]),
            environment=str(payload["environment"]),
            project=str(payload.get("project", payload["environment"])),
            target_revision=str(payload["target_revision"]),
            version_root=str(payload.get("version_root", "")),
            source_commit=str(payload.get("source_commit", "")),
            services=tuple(str(item) for item in payload.get("services", ())),
            need_drain=tuple(str(item) for item in payload.get("need_drain", ())),
            base_revision=str(payload.get("base_revision", "")),
            active_revision=str(payload.get("active_revision", "")),
            final_state=str(payload.get("final_state", "preserve")),
            metadata=dict(payload.get("metadata", {})),
        )


@dataclass
class OperationResult:
    operation_id: str
    status: str
    phase: str
    kind: str
    journal_path: str
    admission_before: bool | None = None
    detail: str = ""
    values: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "status": self.status,
            "phase": self.phase,
            "kind": self.kind,
            "journal_path": self.journal_path,
            "admission_before": self.admission_before,
            "detail": self.detail,
            **self.values,
        }

    def __getitem__(self, key: str) -> Any:
        return self.as_dict()[key]


class FakeActionAdapter(FakeControlAdapter):
    """Local action adapter; all observations and calls are explicit."""

    child_acquires_control_lock = False

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self.service_argv: list[str] = []
        self.fail_unknown_on_service = False
        self.logs_calls: list[tuple[str, ...]] = []

    def disable(self, *, reason: str, **_kwargs: Any) -> ActionOutcome:
        return super().disable(reason=reason)

    def enable(self, *, reason: str, **_kwargs: Any) -> ActionOutcome:
        return super().enable(reason=reason)

    def read_admission(self) -> bool | None:
        self.calls.append("admission")
        return self.admission

    def up(self, services: Sequence[str], *, root: Path, project: str,
           force_recreate: bool = False) -> ActionOutcome:
        self.calls.append("up")
        self.service_argv = [
            "docker",
            "compose",
            "--project-name",
            project,
            "--project-directory",
            str(root),
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            _COMPOSE_WAIT_TIMEOUT_SECONDS,
            "--pull",
            "never",
            "--no-build",
            "--no-deps",
            *(["--force-recreate"] if force_recreate else []),
            *services,
        ]
        if self.fail_unknown_on_service:
            return ActionOutcome("UNKNOWN", "SERVICE_ACTION_UNKNOWN")
        return ActionOutcome("PASS", "SERVICES_APPLIED")

    def logs(self, services: Sequence[str], *, root: Path, project: str) -> list[str]:
        del root, project
        self.calls.append("logs")
        result = tuple(services)
        self.logs_calls.append(result)
        return []

    def config_worker_snapshot(self, plan, low):
        low.assert_valid()
        self.calls.append('config_worker_snapshot')
        return {'synthetic': True}

    def stage_config_worker(self, plan, intent, low):
        low.assert_valid()
        self.calls.append('stage_config_worker')
        self.worker_state = 'STOPPED'
        return ActionOutcome('PASS', 'CONFIG_WORKER_STAGED_STOPPED')


    def validate_deployment(self, plan: OperationPlan, phase: str) -> ActionOutcome:
        self.calls.append('validate_' + phase)
        return ActionOutcome('PASS', 'INJECTED_DEPLOYMENT_VERIFIED', fields={
            'source_verified': True, 'images_verified': True, 'schema_verified': True,
            'dependencies_verified': True, 'healthy': True})


@contextmanager
def _source_host_check(plan, phase, values, docker, env):
    """Resolve rebooted DB endpoints only for the old release's read-only check."""
    import tempfile
    from types import SimpleNamespace
    from .legacy import HOST_FIELDS, relocated_values
    from .config import parse_env, _render_env_text
    from .schema_native import NativeSchemaTransition

    spec = plan.metadata.get("schema_transition", {})
    root = Path(plan.version_root)
    if (phase != "before" or spec.get("mode") != "app_upgrade"
            or spec["source"]["root"] != str(root)):
        yield []
        return
    def inspect(kind, key):
        result = subprocess.run([docker, kind, "inspect", key], env=env,
                                capture_output=True, check=False, timeout=20)
        if result.returncode:
            raise ReleaseError("DB_LOCATION_UNAVAILABLE")
        row, = json.loads(result.stdout)
        return row

    def resolve():
        locations = {}
        for role, binding in (("app-mysql", spec), ("gateway-db", spec["gateway"])):
            expected = binding["database"]
            row = inspect("container", expected["id"])
            labels = row["Config"]["Labels"]
            if (NativeSchemaTransition.identity(row) != expected or not row["State"]["Running"]
                    or labels["com.docker.compose.project"] != plan.project
                    or labels["com.docker.compose.service"] != role):
                raise ReleaseError("DB_LOCATION_IDENTITY_CHANGED")
            (name, network), = row["NetworkSettings"]["Networks"].items()
            nid, host = network["NetworkID"], network["IPAddress"]
            net = inspect("network", nid)
            if (net["Id"] != nid or net["Name"] != name
                    or net["Containers"][row["Id"]]["IPv4Address"].split("/")[0] != host):
                raise ReleaseError("DB_LOCATION_NETWORK_CHANGED")
            locations[role] = dict(cid=row["Id"], network=name, network_id=nid, host=host, port=3306)
        return relocated_values(SimpleNamespace(values=values), locations)

    actual = resolve()
    target = spec["target"]
    raw = read_ordinary(Path(target["root"]) / ".env", private=True)
    desired = parse_env(raw.decode())
    if sha256(raw) != target["env_sha256"] or any(actual[k] != desired[k] for k in HOST_FIELDS.values()):
        raise ReleaseError("DB_LOCATION_TARGET_MISMATCH")
    if actual == values:
        yield []
        return
    # Only the preflight subprocess sees the location change. Its script, source
    # revision, role, secrets, and all non-location values stay source-bound.
    with tempfile.TemporaryDirectory(dir="/run", prefix="remoteops-check-") as directory:
        view = Path(directory) / "host.env"
        atomic_write(view, _render_env_text(actual).encode(), mode=0o600, replace=False)
        if parse_env(read_ordinary(view, private=True).decode()) != actual:
            raise ReleaseError("DB_LOCATION_PROJECTION_INVALID")
        yield ["/usr/bin/unshare", "--mount", "--propagation", "private", "--",
               "/usr/bin/bash", "-ec",
               '/usr/bin/mount --bind "$1" "$2"; shift 2; exec "$@"',
               "host-check", str(view), str(root / ".env")]
        if resolve() != actual:
            raise ReleaseError("DB_LOCATION_DRIFT")


class SubprocessActionAdapter:
    """Production adapter with fixed argv and no inherited operator PATH."""

    child_acquires_control_lock = True
    requires_service_receipt = True

    def __init__(
        self,
        *,
        root: str | os.PathLike[str],
        project: str,
        control_script: str | os.PathLike[str],
        docker: str = "docker",
        host_path: Sequence[str] | None = None,
        scoped_on_observer: Callable[[Any], ControlObservation | None] | None = None,
        host_runtime_descriptor: Path | None = None,
        service_runner: Callable[..., Any] | None = None,
        runner: Callable[..., Any] | None = None,
    ):
        self.root = Path(root).resolve()
        self.project = project
        self.control_script = Path(control_script).resolve()
        self.docker = docker
        self.scoped_on_observer = scoped_on_observer
        self.host_runtime_descriptor = host_runtime_descriptor
        if service_runner is not None and runner is not None:
            raise ValueError("service_runner and runner are mutually exclusive")
        self.service_runner = service_runner or runner
        self.host_path = tuple(
            host_path
            or (
                "/usr/local/sbin",
                "/usr/local/bin",
                "/usr/sbin",
                "/usr/bin",
                "/sbin",
                "/bin",
            )
        )
        self.last_argv: list[str] = []
        self.last_service_receipt: dict[str, Any] | None = None
        self.service_intent_hook: Callable[[Mapping[str, Any]], Any] | None = None

    def _run_service_action(self, argv: Sequence[str], *, durable_result: Path | None = None) -> Any:
        """Run one fixed Compose action behind a durable release gate.

        The child starts as a tiny stdlib Python gate, which gives the host a stable
        PID/starttime/boot identity before the gate releases ``exec`` of the
        immutable Compose argv.  Tests may inject ``service_runner``; the
        runner must call the supplied intent callback before it performs its
        external action and return a CompletedProcess-like value.
        """

        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": self._env(),
            "text": False,
        }
        self.last_service_receipt = None
        call_id = str(uuid.uuid4())
        target_argv = tuple(str(item) for item in argv)
        intent_committed = False
        identity_metadata: dict[str, Any] = {}

        def commit_intent(identity: Mapping[str, Any]) -> None:
            nonlocal intent_committed
            if intent_committed:
                raise OperationError("SERVICE_INTENT_DUPLICATE")
            intent = dict(identity)
            intent.update(
                {
                    "call_id": call_id,
                    "argv": list(target_argv),
                    "started_monotonic_ns": intent.get("started_monotonic_ns", time.monotonic_ns()),
                }
            )
            if (
                type(intent.get("pid")) is not int
                or intent["pid"] <= 0
                or not isinstance(intent.get("pid_starttime"), str)
                or not intent["pid_starttime"]
                or not isinstance(intent.get("boot_id"), str)
                or not intent["boot_id"]
            ):
                raise OperationError("SERVICE_INTENT_IDENTITY_UNKNOWN")
            hook = self.service_intent_hook
            if not callable(hook):
                raise OperationError("SERVICE_INTENT_REQUIRED")
            hook(intent)
            identity_metadata.update(intent)
            intent_committed = True

        def receipt_from(completed: Any, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
            values = {**identity_metadata, **dict(metadata or {})}
            stdout = getattr(completed, "stdout", b"") or b""
            stderr = getattr(completed, "stderr", b"") or b""
            if isinstance(stdout, str):
                stdout = stdout.encode()
            if isinstance(stderr, str):
                stderr = stderr.encode()
            return {
                "call_id": call_id,
                "argv": list(target_argv),
                "pid": values.get("pid"),
                "pid_starttime": values.get("pid_starttime"),
                "boot_id": values.get("boot_id"),
                "exit": getattr(completed, "returncode", None),
                "timeout": values.get("timeout") is True,
                "status": "PASS" if getattr(completed, "returncode", None) == 0 else "UNKNOWN",
                "started_monotonic_ns": values.get("started_monotonic_ns"),
                "completed_monotonic_ns": values.get("completed_monotonic_ns", time.monotonic_ns()),
                "stdout": bytes(stdout),
                "stderr": bytes(stderr),
            }

        injected_runner = self.service_runner
        if injected_runner is not None:
            try:
                if self.service_intent_hook is None:
                    # Direct adapter tests may inject a bounded CompletedProcess
                    # seam. The production OperationEngine always installs the
                    # durable intent hook before reaching this branch.
                    result = injected_runner(
                        target_argv,
                        check=False,
                        **kwargs,
                    )
                else:
                    result = injected_runner(
                        target_argv,
                        intent_callback=commit_intent,
                        check=False,
                        **kwargs,
                    )
                metadata: Mapping[str, Any] | None = None
                completed = result
                if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], Mapping):
                    completed, metadata = result
                if self.service_intent_hook is not None and not intent_committed:
                    raise OperationError("SERVICE_INTENT_REQUIRED")
                self.last_service_receipt = receipt_from(completed, metadata)
                return completed
            except (OSError, OperationError, TypeError, ValueError):
                return subprocess.CompletedProcess(target_argv, None, b"", b"")

        if os.name != "posix":
            return subprocess.CompletedProcess(target_argv, None, b"", b"")

        read_fd, release_fd = os.pipe()
        gate_source = (
            "import os,sys; "
            "fd=int(sys.argv[1]); "
            "token=os.read(fd,1); "
            "raise SystemExit(125) if not token else os.execvpe(sys.argv[2],sys.argv[2:],os.environ)"
        )
        gate_argv = [sys.executable, "-c", gate_source, str(read_fd), *target_argv]
        if durable_result is not None:
            # Only the bounded OFF-worker step uses a child-completed witness.
            # All existing service actions keep their original exec gate.
            from .off_worker import NATIVE_GATE
            gate_argv = [sys.executable, '-I', '-B', '-c', NATIVE_GATE,
                         str(read_fd), str(durable_result), *target_argv]
        process = None
        try:
            process = subprocess.Popen(
                gate_argv,
                **kwargs,
                close_fds=True,
                pass_fds=(read_fd,),
            )
            os.close(read_fd)
            read_fd = -1
            pid = int(process.pid)
            commit_intent(
                {
                    "pid": pid,
                    "pid_starttime": _child_starttime(pid),
                    "boot_id": _boot_id(),
                }
            )
            os.write(release_fd, b"release\n")
            os.close(release_fd)
            release_fd = -1
            try:
                stdout, stderr = process.communicate(timeout=240)
                completed = subprocess.CompletedProcess(target_argv, process.returncode, stdout or b"", stderr or b"")
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
                completed = subprocess.CompletedProcess(target_argv, None, stdout or b"", stderr or b"")
                self.last_service_receipt = receipt_from(
                    completed,
                    {
                        "pid": pid,
                        "pid_starttime": identity_metadata.get("pid_starttime"),
                        "boot_id": identity_metadata.get("boot_id"),
                        "started_monotonic_ns": identity_metadata.get("started_monotonic_ns"),
                        "timeout": True,
                    },
                )
                return completed
            self.last_service_receipt = receipt_from(
                completed,
                {
                    "pid": pid,
                    "pid_starttime": identity_metadata.get("pid_starttime"),
                    "boot_id": identity_metadata.get("boot_id"),
                    "started_monotonic_ns": identity_metadata.get("started_monotonic_ns"),
                },
            )
            return completed
        except (OSError, OperationError, ValueError):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            return subprocess.CompletedProcess(target_argv, None, b"", b"")
        finally:
            if read_fd >= 0:
                os.close(read_fd)
            if release_fd >= 0:
                os.close(release_fd)

    def _env(self) -> dict[str, str]:
        return {
            "PATH": os.pathsep.join(self.host_path),
            "HOME": "/root",
            "LANG": "C.UTF-8",
        }

    def _control_argv(self, action: str, reason: str) -> list[str]:
        binding = getattr(self, "native_controller_binding", None)
        if binding is not None:
            from .source_material import verify_native_controller_binding, trusted_system_bash
            descriptor = verify_native_controller_binding(binding)
            script = Path(descriptor["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
            return [trusted_system_bash()["path"], str(script), "--controller-binding", str(binding), action] + (
                [] if action in {"status", "observation"} else ["--reason", reason]
            )
        return ([str(self.control_script), action] if action in {'status', 'observation'}
                else [str(self.control_script), action, '--reason', reason])

    def native_execution_identity(self):
        from .source_material import trusted_system_bash
        interpreter = trusted_system_bash() if getattr(self, "native_controller_binding", None) else None
        host_runtime = None
        if self.host_runtime_descriptor is not None:
            from .application import _trusted_directory
            path = Path(self.host_runtime_descriptor)
            _trusted_directory(path.parent)
            for item in self.host_path:
                _trusted_directory(Path(item))
            host_raw = read_ordinary(path, private=True)
            if json.loads(host_raw).get("path") != list(self.host_path):
                _raise("HOST_RUNTIME_DESCRIPTOR_INVALID")
            host_runtime = {"path": str(path), "sha256": sha256(host_raw), "identity": file_identity(path.lstat())}
        return {"interpreter": interpreter, "host_runtime": host_runtime, "host_path": list(self.host_path)}

    def _control(
        self,
        action: str,
        *,
        reason: str,
        parent_lock: HeldLock | None = None,
        journal_path: Path | None = None,
    ) -> ActionOutcome:
        argv = self._control_argv(action, reason)
        pass_fds: tuple[int, ...] = ()
        if parent_lock is not None:
            argv.extend(["--parent-fd", str(parent_lock.fd)])
            if journal_path is None:
                _raise("PARENT_JOIN_UNTRUSTED")
            argv.extend(["--parent-journal", str(journal_path)])
            pass_fds = (parent_lock.fd,)
        self.last_argv = argv
        execution_identity = self.native_execution_identity()
        interpreter, host_runtime = execution_identity["interpreter"], execution_identity["host_runtime"]
        if getattr(self, "native_controller_binding", None) is not None:
            from .source_material import verify_native_controller_binding
            if argv[:2] != [interpreter["path"], str(Path(verify_native_controller_binding(self.native_controller_binding)["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh")]:
                _raise("NATIVE_BASH_IDENTITY_INVALID")
        actual_script = argv[1] if interpreter else argv[0]
        if getattr(self, "exec_continuation_context", None) is not None and self.exec_continuation_context["execution_identity"] != execution_identity:
            _raise("EXEC_CONTINUATION_EXECUTOR_CHANGED")
        capture = None
        if action in {"enable", "disable"} and journal_path is not None:
            from .application import _trusted_directory
            _trusted_directory(journal_path.parent)
            token = getattr(self, "native_capture_id", None) or str(uuid.uuid4())
            if str(uuid.UUID(token)) != token:
                _raise("CONTROL_CAPTURE_ID_INVALID")
            capture_parent = journal_path.parent / journal_path.stem
            for directory in (capture_parent, capture_parent / "native-control-captures"):
                directory.mkdir(mode=0o700, exist_ok=True)
                _trusted_directory(directory)
            capture = capture_parent / "native-control-captures" / token
            execution = getattr(self, "exec_continuation_context", None)
            if execution is not None:
                if action != "enable" or not capture.is_dir():
                    _raise("EXEC_CONTINUATION_CAPTURE_INVALID")
                capture = capture / "exec-continuation" / "capture"
            capture.mkdir(mode=0o700, exist_ok=False)
            _trusted_directory(capture)
            parent_raw = read_ordinary(journal_path, private=True)
            parent = json.loads(parent_raw)
            atomic_write(capture / "intent.json", canonical_bytes({
                "argv": argv, "action": action, "root": str(self.root),
                "actual_script": str(actual_script), "actual_script_sha256": sha256(read_ordinary(Path(actual_script).resolve())),
                "interpreter": interpreter, "host_runtime": host_runtime,
                "exec_continuation": execution,
                "native_controller_binding": str(getattr(self, "native_controller_binding", "")),
                "parent_journal": str(journal_path),
                "parent_sha256": sha256(parent_raw),
                "source_commit": parent.get("plan", {}).get("source_commit"),
                "plan_sha256": sha256(canonical_bytes(parent.get("plan", {}))),
                "phase": parent.get("schema_phase", parent.get("phase")),
                "high_lock_path": str(parent_lock.path) if parent_lock else None,
                "control_lock_path": str(DEFAULT_CONTROL_LOCK_PATH),
                "parent_fd": parent_lock.fd if parent_lock else None,
                "issued_at_ns": time.time_ns(),
            }), replace=False)
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": self._env(),
            "check": False,
            "text": False,
        }
        if os.name == "posix":
            kwargs["pass_fds"] = pass_fds
        try:
            completed = subprocess.run(argv, timeout=240, **kwargs)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if capture is not None:
                def raw(value):
                    return value.encode() if isinstance(value, str) else value or b""
                stdout, stderr = raw(getattr(exc, "stdout", None)), raw(getattr(exc, "stderr", None))
                atomic_write(capture / "stdout.private", stdout, replace=False)
                atomic_write(capture / "stderr.private", stderr, replace=False)
                atomic_write(capture / "outcome.json", canonical_bytes({
                    "status": "UNKNOWN", "code": "CONTROL_EXECUTION_UNKNOWN",
                    "exit": None, "timeout": isinstance(exc, subprocess.TimeoutExpired),
                    "exception": type(exc).__name__, "parent_journal": str(journal_path),
                    "stdout_sha256": sha256(stdout), "stderr_sha256": sha256(stderr),
                    "stdout_path": str(capture / "stdout.private"), "stderr_path": str(capture / "stderr.private"),
                    "ended_at_ns": time.time_ns(), "interpreter": interpreter, "host_runtime": host_runtime,
                    "exec_continuation": execution,
                }), replace=False)
            return ActionOutcome("UNKNOWN", "CONTROL_EXECUTION_UNKNOWN")
        def raw_bytes(value):
            return value.encode() if isinstance(value, str) else value or b""
        stdout, stderr = raw_bytes(completed.stdout), raw_bytes(completed.stderr)
        fields: dict[str, str] = {}
        malformed = False
        try:
            protocol = stdout.decode("utf-8", errors="strict")
        except UnicodeError:
            protocol, malformed = "", True
        for line in protocol.splitlines():
            if not line.strip():
                continue
            key, separator, value = line.partition(":")
            key, value = key.strip(), value.strip()
            if not separator or key in fields or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or not value:
                malformed = True
            else:
                fields[key] = value
        result = fields.get("RESULT", "FAIL")
        allowed_fields = {"RESULT", "CODE", "CONTROL_CODE", "FENCE_STATE", "DRAIN_STATE", "RESIDUAL_PRESENT", "OBSERVATION"}
        allowed_codes = {
            "CONTROL_NOT_ROOT", "CONTROL_REQUEST_INVALID", "CONTROL_PRECONDITION_CHANGED",
            "CONTROL_LOCK_BUSY", "CONTROL_LOCK_LOST", "CONTROL_INPUT_CHANGED",
            "CONTROL_IMAGE_IDENTITY_INVALID", "CONTROL_WORKER_IDENTITY_UNKNOWN", "CONTROL_TIMEOUT",
            "CONTROL_STATE_UNAVAILABLE", "CONTROL_SCHEMA_UNAVAILABLE", "CONTROL_ATTESTATION_REQUIRED",
            "CONTROL_ATTESTATION_INVALID", "CONTROL_REQUEST_CONFLICT", "CONTROL_REJECTED",
            "CONTROL_ALREADY_ENABLED", "CONTROL_CHANGED", "CONTROL_NOOP", "CONTROL_COMMIT_UNKNOWN",
            "CONTROL_OPERATION_UNKNOWN", "MYSQL_REQUIRED", "RESIDUAL_GATE_BLOCKED", "STATUS_OK",
            "ENABLE_CONFIRMED", "DISABLE_DRAIN_CONFIRMED", "DISABLE_DRAIN_BLOCKED",
            "DISABLE_DRAIN_PENDING", "DISABLE_DRAIN_UNKNOWN", "DISABLE_DRAIN_TIMEOUT",
            "CONTROL_ENV_RESTORE_FAILED", "CONTROL_HOST_RUNTIME_INVALID", "CONTROL_HOST_PREFLIGHT_FAILED",
            "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE", "PARENT_JOIN_UNTRUSTED",
        }
        malformed = malformed or not set(fields) <= allowed_fields or fields.get("CODE") not in allowed_codes
        status = (
            "PASS"
            if completed.returncode == 0 and result == "PASS" and not malformed
            else (
                "UNKNOWN"
                if fields.get("CODE")
                in {"CONTROL_COMMIT_UNKNOWN", "CONTROL_OPERATION_UNKNOWN"}
                else "FAIL"
            )
        )
        outcome = ActionOutcome(
            status,
            fields.get("CODE", "CONTROL_STATE_UNAVAILABLE"),
            "CONTROL_COMMAND_FAILED" if completed.returncode != 0 else "",
            fields,
        )
        if capture is not None:
            atomic_write(capture / "stdout.private", stdout, replace=False)
            atomic_write(capture / "stderr.private", stderr, replace=False)
            atomic_write(capture / "outcome.json", canonical_bytes({
                "status": outcome.status, "code": outcome.code, "fields": fields,
                "exit": completed.returncode, "timeout": False,
                "stdout_sha256": sha256(stdout), "stderr_sha256": sha256(stderr),
                "stdout_path": str(capture / "stdout.private"), "stderr_path": str(capture / "stderr.private"),
                "parent_journal": str(journal_path), "ended_at_ns": time.time_ns(),
                "interpreter": interpreter, "host_runtime": host_runtime,
                "exec_continuation": execution,
            }), replace=False)
        sink = getattr(self, 'control_receipt_sink', None)
        if sink is not None and outcome.status == 'PASS' and action in {'enable','disable'}:
            sink(action, journal_path, outcome, sha256(stdout))
        return outcome

    def observe(self) -> ControlObservation:
        observer = getattr(self, 'scoped_on_observer', None)
        if observer is not None:
            scoped = observer(self)
            if scoped is not None:
                return scoped
        outcome = self._control("observation", reason="STATUS")
        if outcome.status != "PASS":
            return ControlObservation(None, None, None, None, True)
        raw = outcome.fields.get("OBSERVATION")
        if not isinstance(raw, str):
            return ControlObservation(None, None, None, None, True)
        try:
            fields = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return ControlObservation(None, None, None, None, True)
        if not isinstance(fields, dict) or set(fields) != {
            "env_enabled",
            "db_enabled",
            "worker_state",
            "admission",
            "inflight",
        }:
            return ControlObservation(None, None, None, None, True)
        if any(
            value is not None and type(value) is not bool
            for value in (
                fields["env_enabled"],
                fields["db_enabled"],
                fields["admission"],
                fields["inflight"],
            )
        ):
            return ControlObservation(None, None, None, None, True)
        worker_state = fields["worker_state"]
        if worker_state not in {"UNKNOWN", "NONE", "STOPPED", "RUNNING", "ENABLED"}:
            return ControlObservation(None, None, None, None, True)
        return ControlObservation(
            env_enabled=fields["env_enabled"],
            db_enabled=fields["db_enabled"],
            worker_state=worker_state,
            admission=fields["admission"],
            inflight=fields["inflight"],
        )

    def disable(self, *, reason: str, **kwargs: Any) -> ActionOutcome:
        return self._control("disable", reason=reason, **kwargs)

    def enable(self, *, reason: str, **kwargs: Any) -> ActionOutcome:
        return self._control("enable", reason=reason, **kwargs)

    def read_admission(self) -> bool | None:
        """Return only an admission observation supplied by the control path."""
        return self.observe().admission

    def config_worker_snapshot(self, plan, low):
        from .legacy import MigrationRuntime
        return MigrationRuntime(self, plan, self.root).config_worker_snapshot(low)

    def stage_config_worker(self, plan, intent, low):
        from .legacy import MigrationRuntime
        return MigrationRuntime(self, plan, self.root).stage_config_worker(intent, low)

    def up(self, services: Sequence[str], *, root: Path, project: str,
           force_recreate: bool = False) -> ActionOutcome:
        if not services or any(
            not service or service.startswith("-") for service in services
        ):
            return ActionOutcome("FAIL", "SERVICE_TARGET_INVALID")
        argv = [
            self.docker,
            "compose",
            "--project-name",
            project,
            "--project-directory",
            str(root),
            "--env-file",
            str(root / ".env"),
            "-f",
            str(root / "docker-compose.yml"),
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            _COMPOSE_WAIT_TIMEOUT_SECONDS,
            "--pull",
            "never",
            "--no-build",
            "--no-deps",
            *(["--force-recreate"] if force_recreate else []),
            *services,
        ]
        self.last_argv = argv
        try:
            completed = self._run_service_action(argv)
        except OSError:
            return ActionOutcome("UNKNOWN", "SERVICE_ACTION_UNKNOWN")
        receipt = self.last_service_receipt
        fields = {}
        if isinstance(receipt, Mapping):
            fields = {
                "service_call_id": receipt.get("call_id"),
                "service_pid": receipt.get("pid"),
                "service_pid_starttime": receipt.get("pid_starttime"),
                "service_boot_id": receipt.get("boot_id"),
                "service_exit": receipt.get("exit"),
                "service_timeout": receipt.get("timeout") is True,
                "service_status": receipt.get("status"),
                "service_started_monotonic_ns": receipt.get("started_monotonic_ns"),
                "service_completed_monotonic_ns": receipt.get("completed_monotonic_ns"),
                "service_argv_sha256": sha256(canonical_bytes(receipt.get("argv", [])))
                if isinstance(receipt.get("argv"), list)
                else None,
                "service_stdout_length": len(receipt.get("stdout", b"")),
                "service_stderr_length": len(receipt.get("stderr", b"")),
                "service_stdout_sha256": sha256(receipt.get("stdout", b"")),
                "service_stderr_sha256": sha256(receipt.get("stderr", b"")),
            }
        return (
            ActionOutcome("PASS", "SERVICES_APPLIED", fields=fields)
            if completed.returncode == 0
            else ActionOutcome("UNKNOWN", "SERVICE_ACTION_UNKNOWN", fields=fields)
        )

    def logs(self, services: Sequence[str], *, root: Path, project: str) -> list[str]:
        argv = [
            self.docker,
            "compose",
            "--project-name",
            project,
            "--project-directory",
            str(root),
            "--env-file",
            str(root / ".env"),
            "-f",
            str(root / "docker-compose.yml"),
            "logs",
            "--no-color",
            "--tail",
            "100",
            *services,
        ]
        self.last_argv = argv
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._env(),
                check=False,
                text=True,
            )
        except OSError:
            return []
        return (
            [
                "LOGS_READ",
                f"LINES={len((completed.stdout or '').splitlines())}",
            ]
            if completed.returncode == 0
            else ["LOGS_READ_FAILED"]
        )


    def validate_deployment(self, plan: OperationPlan, phase: str) -> ActionOutcome:
        from .material import verify_release
        from .config import parse_env, SubprocessComposeRenderer, RUNTIME_ROLE_NAMES
        root = Path(plan.version_root)
        try:
            source_verifier=getattr(self,'bound_source_material_verifier',verify_release)
            source_verifier(root,expected_source=plan.source_commit)
            values = parse_env(read_ordinary(root / '.env', private=True).decode('utf-8'))
            rendered = SubprocessComposeRenderer(self.docker, command_path=self.host_path).render_json(
                read_ordinary(root / 'docker-compose.yml', private=True).decode('utf-8'),
                values, project_directory=str(root))
            if not set(RUNTIME_ROLE_NAMES) <= set(rendered.get('services', {})):
                return ActionOutcome('UNKNOWN', 'DEPLOY_ROLE_DEPENDENCY_UNVERIFIED')
            manifest = json.loads(read_ordinary(root / 'offline-images/MANIFEST.json'))
            expected_images = {row['image']: row['image_id'] for row in manifest}
            for image, image_id in expected_images.items():
                loaded = subprocess.run([self.docker, 'image', 'inspect', '--format', '{{.Id}}', image],
                    env=self._env(), capture_output=True, text=True, timeout=20)
                if loaded.returncode != 0 or loaded.stdout.strip() != image_id:
                    return ActionOutcome('UNKNOWN', 'DEPLOY_IMAGE_IDENTITY_UNVERIFIED')
            from .config import validate_rendered_runtime_secrets
            validate_rendered_runtime_secrets(rendered)
            # Existing physical volumes must be present; this interface never
            # creates an empty replacement DB volume during migration.
            for volume in rendered.get('volumes', {}).values():
                name = volume.get('name')
                if not isinstance(name, str) or not name:
                    return ActionOutcome('UNKNOWN', 'DEPLOY_DEPENDENCY_UNVERIFIED')
                checked = subprocess.run([self.docker, 'volume', 'inspect', '--format', '{{.Name}}', name],
                    env=self._env(), capture_output=True, text=True, timeout=20)
                if checked.returncode != 0 or checked.stdout.strip() != name:
                    return ActionOutcome('UNKNOWN', 'DEPLOY_DEPENDENCY_UNVERIFIED')
            h = root / 'scripts/fe012-21-contract-preflight.sh'
            with _source_host_check(plan, phase, values, self.docker, self._env()) as prefix:
                for role in ('backend', 'gateway'):
                    gate = subprocess.run([*prefix, str(h), 'SERVICE', '--host-preflight'],
                        cwd=root, env=self._h_env(role), capture_output=True, timeout=90)
                    lines = gate.stdout.decode('utf-8').splitlines()
                    if (gate.returncode != 0
                            or f'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE={role}' not in lines):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_SCHEMA_UNVERIFIED')
            if phase == 'after':
                for service in RUNTIME_ROLE_NAMES:
                    if service == 'proxmox-refresh-worker':
                        continue
                    if plan.metadata.get('profile') == 'legacy-supersession' and service in DATA_ROLES_FOR_SUPERSESSION:
                        continue  # These four use the bound dependency reader below.
                    ids = subprocess.run([self.docker, 'ps', '-aq', '--no-trunc', '--filter',
                        'label=com.docker.compose.project=' + plan.project, '--filter',
                        'label=com.docker.compose.service=' + service], env=self._env(),
                        capture_output=True, text=True, timeout=20)
                    rows = ids.stdout.splitlines()
                    if ids.returncode != 0 or len(rows) != 1 or not re.fullmatch(r'[0-9a-f]{64}', rows[0]):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    image = rendered['services'][service]['image']
                    raw_object = subprocess.run([self.docker, 'inspect', rows[0]], env=self._env(),
                                                capture_output=True, text=True, timeout=20)
                    if raw_object.returncode != 0:
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    object_rows = json.loads(raw_object.stdout)
                    if (not isinstance(object_rows, list) or len(object_rows) != 1
                            or not isinstance(object_rows[0], Mapping)):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    obj = object_rows[0]
                    state = obj.get('State')
                    config = obj.get('Config')
                    if (not isinstance(state, Mapping) or not isinstance(config, Mapping)
                            or not isinstance(config.get('Labels'), Mapping)
                            or not isinstance(state.get('Status'), str)):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    health = state.get('Health')
                    if health is not None and (not isinstance(health, Mapping)
                            or not isinstance(health.get('Status'), str)):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    labels = config['Labels']
                    if (obj.get('Id') != rows[0] or obj.get('Image') != expected_images.get(image)
                            or state['Status'] != 'running'
                            or labels.get('com.docker.compose.project') != plan.project
                            or labels.get('com.docker.compose.service') != service):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    from .config import effective_container_commands
                    raw_image = subprocess.run([self.docker, 'image', 'inspect', image], env=self._env(),
                                               capture_output=True, text=True, timeout=20)
                    if raw_image.returncode != 0:
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    image_rows = json.loads(raw_image.stdout)
                    if (not isinstance(image_rows, list) or len(image_rows) != 1
                            or not isinstance(image_rows[0], Mapping)
                            or image_rows[0].get('Id') != expected_images[image]
                            or not isinstance(image_rows[0].get('Config'), Mapping)):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_IDENTITY_UNVERIFIED')
                    try:
                        expected_health = _effective_healthcheck(rendered['services'][service], image_rows[0]['Config'])
                        actual_health = _normalized_healthcheck(config.get('Healthcheck'))
                    except OperationError:
                        return ActionOutcome('UNKNOWN', 'DEPLOY_HEALTHCHECK_UNVERIFIED')
                    needs_health = expected_health['Test'] not in (None, ['NONE'])
                    if (actual_health != expected_health
                            or (health['Status'] if health is not None else 'none') != ('healthy' if needs_health else 'none')):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_HEALTHCHECK_UNVERIFIED')
                    ep, cmd = effective_container_commands(rendered['services'][service], image_rows[0].get('Config') or {})
                    if (object_rows[0]['Config'].get('Entrypoint') != ep
                            or object_rows[0]['Config'].get('Cmd') != cmd):
                        return ActionOutcome('UNKNOWN', 'DEPLOY_OBJECT_CONFIG_UNVERIFIED')
                plan_metadata = getattr(plan, 'metadata', {}) or {}
                if plan_metadata.get('profile') == 'legacy-supersession':
                    context = getattr(self, 'supersession_context', None)
                    if (not isinstance(context, Mapping) or context.get('plan') != plan.as_dict()
                            or context.get('operation_id') != plan.operation_id):
                        return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_RECEIPT_REQUIRED')
                    retained = context.get('data_receipt')
                    objects = retained.get('objects') if isinstance(retained, Mapping) else None
                    if not isinstance(objects, Mapping) or not set(DATA_ROLES_FOR_SUPERSESSION) <= set(objects):
                        return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_RECEIPT_REQUIRED')
                    for role in DATA_ROLES_FOR_SUPERSESSION:
                        expected = objects[role]
                        if not isinstance(expected, Mapping):
                            return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_RECEIPT_INVALID')
                        cid = expected.get('id')
                        if not isinstance(cid, str) or not re.fullmatch(r'[0-9a-f]{64}', cid):
                            return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_IDENTITY_INVALID')
                        checked = subprocess.run([self.docker, 'inspect', cid], env=self._env(),
                            capture_output=True, text=True, timeout=20)
                        if checked.returncode != 0:
                            return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_IDENTITY_INVALID')
                        rows = json.loads(checked.stdout)
                        if not isinstance(rows, list) or len(rows) != 1:
                            return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_IDENTITY_INVALID')
                        row = rows[0]; state = row.get('State') or {}; config = row.get('Config') or {}
                        labels = config.get('Labels') or {}
                        if (row.get('Id') != cid or row.get('Image') != expected.get('image_id')
                                or labels.get('com.docker.compose.project') != plan.project
                                or labels.get('com.docker.compose.service') != role
                                or state.get('Running') is not True
                                or role != 'guacd' and state.get('Health', {}).get('Status') != 'healthy'):
                            return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_IDENTITY_INVALID')
                        mounts = sorted(({'type': item.get('Type'),
                            'source': item.get('Name') if item.get('Type') == 'volume' else item.get('Source'),
                            'target': item.get('Destination'), 'rw': item.get('RW')}
                            for item in row.get('Mounts') or []), key=lambda item: item['target'])
                        networks = {name: {'id': value.get('NetworkID', '')}
                                    for name, value in sorted((row.get('NetworkSettings', {}).get('Networks') or {}).items())}
                        if mounts != expected.get('mounts') or networks != expected.get('networks'):
                            return ActionOutcome('UNKNOWN', 'SUPERSESSION_RETAINED_DATA_DEFINITION_CHANGED')
                    retained_verified = True
                else:
                    retained_verified = False
            else:
                retained_verified = False
            return ActionOutcome('PASS', 'DEPLOYMENT_VERIFIED', fields={
                'source_verified': True, 'images_verified': True, 'schema_verified': True,
                'dependencies_verified': True, 'healthy': True,
                'retained_data_verified': retained_verified})
        except (OSError, ValueError, KeyError, TypeError, ReleaseError, subprocess.TimeoutExpired):
            return ActionOutcome('UNKNOWN', 'DEPLOYMENT_VALIDATION_UNKNOWN')

    def _h_env(self, role: str) -> dict[str, str]:
        if role not in {'backend', 'gateway'}:
            _raise('DEPLOY_SCHEMA_ROLE_INVALID')
        return {**self._env(), 'FE012_21_EVENT_CONTRACT_VERSION': 'v1',
                'FE012_21_HOST_ROLE': role}


def legacy_script_argv(script: Path, *arguments: str, expected_sha256: str | None = None,
                       expected_bash_sha256: str | None = None) -> list[str]:
    """Fixed ordinary bash reads trusted legacy scripts without chmod/eval."""
    from .application import _trusted_file
    import hashlib
    interpreter = _trusted_file(Path('/usr/bin/bash'), code='LEGACY_BASH_UNTRUSTED')
    if not interpreter.stat().st_mode & 0o111:
        _raise('LEGACY_BASH_UNTRUSTED')
    if (expected_bash_sha256 is not None
            and hashlib.sha256(read_ordinary(interpreter)).hexdigest() != expected_bash_sha256):
        _raise('LEGACY_BASH_DRIFT')
    script = _trusted_file(Path(script), code='LEGACY_SCRIPT_UNTRUSTED')
    raw = read_ordinary(script)
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        _raise('LEGACY_SCRIPT_DRIFT')
    if any(not isinstance(argument, str) or '\0' in argument for argument in arguments):
        _raise('LEGACY_SCRIPT_ARGUMENT_INVALID')
    return [str(interpreter), str(script), *arguments]


class LegacySubprocessActionAdapter(SubprocessActionAdapter):
    """Explicit adapter for immutable 1ff roots without V2 observation.

    The legacy root is read through its original six-field status contract.
    Admission must come from a caller supplied original-protocol reader; an
    absent reader leaves admission UNKNOWN.  Environment and worker facts are
    independently read and validated, so a successful legacy status command
    cannot be turned into a cached V2 PASS.
    """

    def __init__(
        self,
        *,
        root: str | os.PathLike[str],
        project: str,
        control_script: str | os.PathLike[str],
        admission_reader: Callable[[Mapping[str, str]], bool | None] | None = None,
        worker_projection: Callable[[Path, str], str | None] | None = None,
        maintenance_window_validator: Callable[[HeldLock, Path], bool] | None = None,
        docker: str = "docker",
        host_path: Sequence[str] | None = None,
    ):
        if Path(control_script).is_symlink():
            _raise('LEGACY_SCRIPT_UNTRUSTED')
        super().__init__(
            root=root,
            project=project,
            control_script=control_script,
            docker=docker,
            host_path=host_path,
        )
        self.admission_reader = admission_reader
        self.worker_projection = worker_projection or self._docker_worker_projection
        self.maintenance_window_validator = maintenance_window_validator
        from .application import _trusted_file
        self._legacy_bash_digest = __import__('hashlib').sha256(read_ordinary(
            _trusted_file(Path('/usr/bin/bash'), code='LEGACY_BASH_UNTRUSTED'))).hexdigest() if self.control_script.is_file() else None
        self._legacy_script_digest = (
            __import__('hashlib').sha256(read_ordinary(_trusted_file(self.control_script))).hexdigest()
            if self.control_script.is_file() else None
        )

    def _control_argv(self, action: str, reason: str) -> list[str]:
        if action not in {'status', 'disable', 'enable'}:
            _raise('CONTROL_ACTION_INVALID')
        return legacy_script_argv(self.control_script, action, *([] if action == 'status' else ['--reason', reason]),
                                  expected_sha256=self._legacy_script_digest,
                                  expected_bash_sha256=self._legacy_bash_digest)

    def _legacy_mutation_allowed(
        self, parent_lock: HeldLock, journal_path: Path
    ) -> bool:
        validator = self.maintenance_window_validator
        if not callable(validator):
            return False
        try:
            return validator(parent_lock, journal_path) is True
        except Exception:
            return False

    def disable(self, *, reason: str, **_kwargs: Any) -> ActionOutcome:
        parent_lock = _kwargs.get("parent_lock")
        journal_path = _kwargs.get("journal_path")
        if (
            not isinstance(parent_lock, HeldLock)
            or not (
                parent_lock.active
                and parent_lock.kind == "high"
                and parent_lock.order == 1
            )
            or not isinstance(journal_path, Path)
        ):
            return ActionOutcome("FAIL", "LEGACY_PARENT_LOCK_REQUIRED")
        if not self._legacy_mutation_allowed(parent_lock, journal_path):
            return ActionOutcome("FAIL", "LEGACY_WINDOW_REQUIRED")
        # The immutable root never receives V2 parent-fd arguments.  The
        # caller's high mutex/window validation is the only migration seam.
        return super().disable(reason=reason)

    def enable(self, *, reason: str, **_kwargs: Any) -> ActionOutcome:
        parent_lock = _kwargs.get("parent_lock")
        journal_path = _kwargs.get("journal_path")
        if (
            not isinstance(parent_lock, HeldLock)
            or not (
                parent_lock.active
                and parent_lock.kind == "high"
                and parent_lock.order == 1
            )
            or not isinstance(journal_path, Path)
        ):
            return ActionOutcome("FAIL", "LEGACY_PARENT_LOCK_REQUIRED")
        if not self._legacy_mutation_allowed(parent_lock, journal_path):
            return ActionOutcome("FAIL", "LEGACY_WINDOW_REQUIRED")
        return super().enable(reason=reason)

    def observe(self) -> ControlObservation:
        outcome = self._control("status", reason="STATUS")
        if outcome.status != "PASS":
            return ControlObservation(None, None, None, None, True)
        fields = outcome.fields
        if fields.get("RESULT") != "PASS" or fields.get("CODE") != "STATUS_OK":
            return ControlObservation(None, None, None, None, True)
        fence = fields.get("FENCE_STATE")
        db_enabled = {"CONFIRMED_TRUE": True, "CONFIRMED_FALSE": False}.get(fence)
        if db_enabled is None:
            return ControlObservation(None, None, None, None, True)
        env_enabled = self._legacy_env_enabled()
        try:
            worker_state = self.worker_projection(self.root, self.project)
        except Exception:
            worker_state = None
        admission = None
        if self.admission_reader is not None:
            try:
                admission = self.admission_reader(fields)
            except Exception:
                admission = None
        residual = fields.get("RESIDUAL_PRESENT")
        inflight = {"true": True, "false": False}.get(residual)
        return ControlObservation(
            env_enabled=env_enabled,
            db_enabled=db_enabled,
            worker_state=worker_state,
            admission=admission,
            inflight=inflight,
        )

    def _legacy_env_enabled(self) -> bool | None:
        try:
            raw = read_ordinary(self.root / ".env", expected_uid=0, private=True)
        except ReleaseError:
            return None
        matches = []
        pattern = re.compile(
            rb"^[ \t]*(?:export[ \t]+)?APP_PROXMOX_BACKGROUND_REFRESH_ENABLED[ \t]*=[ \t]*(true|false|'true'|'false'|\"true\"|\"false\")[ \t]*(?:#.*)?(?:\r?\n|$)"
        )
        for line in raw.splitlines(keepends=True):
            match = pattern.fullmatch(line)
            if match is not None:
                matches.append(match.group(1).strip(b"'\""))
        if len(matches) != 1 or matches[0] not in {b"true", b"false"}:
            return None
        return matches[0] == b"true"

    def _docker_worker_projection(self, root: Path, project: str) -> str | None:
        del root
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project):
            return None
        argv = [
            self.docker,
            "ps",
            "-a",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            "label=com.docker.compose.service=proxmox-refresh-worker",
            "--format",
            "{{.ID}}",
        ]
        try:
            result = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=self._env(),
                check=False,
                text=True,
            )
        except OSError:
            return None
        if result.returncode != 0:
            return None
        rows = [line for line in (result.stdout or "").splitlines() if line]
        if not rows:
            return 'NONE'
        if len(rows) != 1:
            return None
        identity = rows[0]
        if not re.fullmatch(r"[0-9a-f]{64}", identity):
            return None
        try:
            inspected=subprocess.run([self.docker,'inspect',identity],stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=self._env(),check=False,text=True,timeout=20)
            values=json.loads(inspected.stdout)
            if inspected.returncode!=0 or not isinstance(values,list) or len(values)!=1:return None
            item=values[0];config=item['Config'];state=item['State'];labels=config.get('Labels') or {}
            env=[value.split('=',1)[1] for value in config.get('Env',[])
                 if value.split('=',1)[0]=='APP_PROXMOX_BACKGROUND_REFRESH_ENABLED']
            if (item['Id']!=identity or not re.fullmatch(r'sha256:[0-9a-f]{64}',item['Image'])
                    or labels.get('com.docker.compose.project')!=project
                    or labels.get('com.docker.compose.service')!='proxmox-refresh-worker'
                    or labels.get('org.opencontainers.image.revision')!='1ff539a5d7bf2404860ec3a9ddf094932f763e8a'
                    or config.get('Cmd')!=['python','-m','app.tasks.proxmox_refresh_scheduler']
                    or len(env)!=1 or env[0] not in {'true','false'}
                    or state.get('Paused',False) is not False or state.get('Restarting',False) is not False):return None
            if (state.get('Status')=='running' and state.get('Running') is True
                    and type(state.get('Pid')) is int and state['Pid']>0
                    and state.get('Health',{}).get('Status')=='healthy'):return 'RUNNING'
            if (state.get('Status') in {'created','exited'} and state.get('Running') is False
                    and type(state.get('Pid')) is int and state['Pid']==0):return 'STOPPED'
        except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError,subprocess.TimeoutExpired):
            return None
        return None


class OperationEngine:
    """Plan, apply, resume and inspect bounded runtime operations."""

    def __init__(
        self,
        *,
        root: str | os.PathLike[str],
        environment: str,
        project: str,
        adapter: ActionAdapter,
        journal_dir: str | os.PathLike[str] | None = None,
        high_lock_path: str | os.PathLike[str] | None = None,
        control_lock_path: str | os.PathLike[str] | None = None,
        revision_store: RevisionStore | None = None,
        active_store: CurrentConfigStore | None = None,
        file_publisher: Callable[[OperationPlan, str], Any] | None = None,
        completion_publisher: Callable[[OperationPlan], Any] | None = None,
        effect_verifier: Callable[[OperationPlan], Any] | None = None,
        control_completion_publisher: Callable[[Mapping[str, Any]], Any] | None = None,
        control_context_provider: Callable[[], Mapping[str, Any]] | None = None,
        input_validator: Callable[[OperationPlan], Any] | None = None,
        target_adapter_factory: Callable[[OperationPlan], ActionAdapter] | None = None,
        owner_controller: OwnerController | None = None,
        migration_resolver: Callable[..., Any] | None = None,
        migration_validator: Callable[..., Any] | None = None,
        source_adapter_factory: Callable[..., Any] | None = None,
        off_worker_factory: Callable[..., Any] | None = None,
    ):
        self.root = Path(root).resolve()
        self.environment = environment
        self.project = self._validate_project(project)
        self.adapter = adapter
        self.journal_dir = (
            Path(journal_dir)
            if journal_dir is not None
            else self.root / ".runtime-release" / "journal"
        )
        self.high_lock_path = (
            Path(high_lock_path)
            if high_lock_path is not None
            else DEFAULT_HIGH_LOCK_PATH
        )
        self.control_lock_path = (
            Path(control_lock_path)
            if control_lock_path is not None
            else DEFAULT_CONTROL_LOCK_PATH
        )
        self.revision_store = revision_store
        self.active_store = active_store
        self.file_publisher = file_publisher
        self.completion_publisher = completion_publisher
        self.effect_verifier = effect_verifier
        self.control_completion_publisher = control_completion_publisher
        self.control_context_provider = control_context_provider
        self.input_validator = input_validator
        self.target_adapter_factory = target_adapter_factory
        self.owner_controller = owner_controller
        self.migration_resolver = migration_resolver
        self.migration_validator = migration_validator
        self.source_adapter_factory = source_adapter_factory
        self.off_worker_factory = off_worker_factory
        self._held_high: HeldLock | None = None
        self._bound_target: dict[str, str] | None = None

    def _bind_target(self, context: dict[str, Any]) -> None:
        plan = self._context_plan(context)
        target = {'operation_id': plan.operation_id, 'version_root': plan.version_root,
                  'source_commit': plan.source_commit, 'project': plan.project}
        if context.get('observation_target', target) != target:
            _raise('TARGET_ADAPTER_IDENTITY_INVALID')
        if 'observation_target' not in context:
            context['observation_target'] = target
            self._write_journal(context)
        adapter = self.target_adapter_factory(plan) if self.target_adapter_factory else self.adapter
        if adapter is None:
            _raise('TARGET_ADAPTER_UNKNOWN')
        if plan.metadata.get('profile') == 'legacy-supersession':
            self._assert_operation_lock()
            _link, _old, child, _approval = validate_supersession_link(
                self.journal_dir, str(plan.metadata.get('superseded_operation_id')))
            if child.get('plan') != context.get('plan') or child.get('operation_id') != plan.operation_id:
                _raise('SUPERSESSION_CHILD_PLAN_INVALID')
            adapter.supersession_context = child
        self.adapter = adapter
        self._bound_target = target

    def effect_adapter(self, plan: OperationPlan) -> ActionAdapter:
        if plan.kind == 'deploy' and self._bound_target != {
                'operation_id': plan.operation_id, 'version_root': plan.version_root,
                'source_commit': plan.source_commit, 'project': plan.project}:
            _raise('TARGET_ADAPTER_IDENTITY_INVALID')
        return self.adapter

    def _context_plan(self, context: Mapping[str, Any]) -> OperationPlan:
        from .legacy import effective_plan
        return effective_plan(context, self.revision_store)

    @contextmanager
    def _operation_lock(self):
        with HighMutex(self.high_lock_path) as high:
            self._held_high = high
            try:
                high.assert_valid()
                yield high
            finally:
                self._held_high = None

    def _assert_operation_lock(self) -> None:
        if self._held_high is None:
            _raise('OPERATION_LOCK_REQUIRED')
        self._held_high.assert_valid()

    def plan_config(
        self,
        *,
        target_revision: str | ConfigPlan = "",
        config_plan: ConfigPlan | None = None,
        need_drain: Iterable[str] = (),
        version_root: str = "",
        source_commit: str = "",
        services: Iterable[str] = (),
        base_revision: str = "",
        final_state: str = "preserve",
        metadata: Mapping[str, Any] | None = None,
        project: str | None = None,
        _preflight_permit: _ConfigPreflightPermit | None = None,
    ) -> OperationPlan:
        if config_plan is not None:
            if target_revision != config_plan.target_revision and target_revision != "":
                _raise("CONFIG_PLAN_IDENTITY_MISMATCH")
            target_revision = config_plan.target_revision
            base_revision = config_plan.base_revision
            version_root = config_plan.source.version_root
            source_commit = config_plan.source.source_commit
        elif isinstance(target_revision, ConfigPlan):
            config_plan = target_revision
            target_revision = config_plan.target_revision
            base_revision = config_plan.base_revision
            version_root = config_plan.source.version_root
            source_commit = config_plan.source.source_commit
        drains = self._normalize_drain(need_drain)
        if _preflight_permit is None:
            self._assert_no_pending()
        else:
            if not isinstance(_preflight_permit, _ConfigPreflightPermit):
                _raise('CONFIG_PREFLIGHT_APPROVAL_INVALID')
            _preflight_permit.validate(self, config_plan)
            self._assert_no_pending(exclude=_preflight_permit.operation_id)
        if metadata and metadata.get("controlled_field_drift"):
            _raise("CONTROL_FIELD_ADOPT_UNSUPPORTED")
        self._validate_runtime_identity(version_root, source_commit)
        return OperationPlan(
            operation_id=_preflight_permit.operation_id if _preflight_permit else str(uuid.uuid4()),
            kind="config",
            environment=self.environment,
            project=self._validate_project(project or self.project),
            target_revision=self._required_identity(
                str(target_revision), "target revision"
            ),
            version_root=version_root,
            source_commit=source_commit,
            services=self._normalize_services(services),
            need_drain=drains,
            base_revision=base_revision,
            final_state=final_state,
            metadata=dict(metadata or {}),
        )

    def plan_deployment(
        self,
        *,
        target_revision: str,
        version_root: str,
        source_commit: str = "",
        services: Iterable[str] = (),
        need_drain: Iterable[str] = ("pve",),
        base_revision: str = "",
        final_state: str = "preserve",
        metadata: Mapping[str, Any] | None = None,
        project: str | None = None,
    ) -> OperationPlan:
        drains = self._normalize_drain(need_drain)
        self._assert_no_pending()
        if not version_root or not Path(version_root).is_absolute():
            _raise("VERSION_ROOT_INVALID")
        self._validate_runtime_identity(version_root, source_commit)
        return OperationPlan(
            operation_id=str(uuid.uuid4()),
            kind="deploy",
            environment=self.environment,
            project=self._validate_project(project or self.project),
            target_revision=self._required_identity(target_revision, "target revision"),
            version_root=version_root,
            source_commit=source_commit,
            services=self._normalize_services(services),
            need_drain=drains,
            base_revision=base_revision,
            final_state=final_state,
            metadata=dict(metadata or {}),
        )

    def plan(self, **kwargs: Any) -> OperationPlan:
        kind = kwargs.pop("kind", kwargs.pop("operation", "config"))
        if kind == "deploy":
            return self.plan_deployment(**kwargs)
        if kind == "config":
            return self.plan_config(**kwargs)
        _raise("OPERATION_KIND_INVALID")
        raise AssertionError

    def apply(
        self, plan: OperationPlan | Mapping[str, Any],
        *, before_effect: Callable[[OperationPlan], None] | None = None,
    ) -> OperationResult:
        plan = OperationPlan.from_value(plan)
        self._validate_plan(plan)
        with self._operation_lock() as high:
            high.assert_valid()
            path = self._journal_path(plan.operation_id)
            if path.exists() or path.is_symlink():
                _raise('OPERATION_ALREADY_CLAIMED')
            self._assert_no_pending()
            # First-issue guards run under the same high lock as the normal
            # input/CAS checks. Confirmation never enters this apply path.
            if before_effect is not None:
                before_effect(plan)
            self.journal_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            context = self._initial_context(plan)
            atomic_write(path, canonical_bytes(context), mode=0o600, replace=False)
            self._execute_claimed(context, plan, high)
        return self._result(context)

    def _execute_claimed(self, context, plan, high):
        """The normal input, staging, effects and completion chain."""
        if self.input_validator is not None:
            evidence = _outcome(self.input_validator(plan))
            if evidence.status != 'PASS':
                self._unknown(context, evidence.code or 'OPERATION_INPUT_STALE')
                return
        if self._shared_metadata_plan(plan):
            try:
                self._capture_metadata_base(context, plan)
                self._write_journal(context)
            except (ReleaseError, OSError, KeyError, ValueError, TypeError):
                self._unknown(context, 'METADATA_BASE_UNVERIFIED')
                return
        if plan.kind == 'config':
            self._bind_target(context)
            self._apply_config(context, high)
        elif plan.kind == 'deploy':
            if plan.metadata.get('profile') == 'legacy-migrate':
                from .legacy import FirstMigration
                FirstMigration(self).run(context, high)
            else:
                self._apply_deployment(context, high)
        else:
            _raise('OPERATION_KIND_INVALID')

    def _apply_config_preflight(self, plan, lineage, permit, high):
        """Bind an archived no-effect predecessor before issuing normal effects."""
        high.assert_valid()
        # The permit was checked while deriving this exact plan under this lock.
        self._assert_operation_lock()
        if (permit.engine is not self or plan.operation_id != permit.operation_id
                or sha256(read_ordinary(self._journal_path(plan.operation_id), private=True)) != permit.journal_sha256):
            _raise('CONFIG_PREFLIGHT_ORIGINAL_CHANGED')
        _config_preflight_candidate(self, self._read_journal(self._journal_path(plan.operation_id)), plan.operation_id)
        self._assert_no_pending(exclude=plan.operation_id)
        self._validate_plan(plan)
        context = self._initial_context(plan)
        context['preflight_replan'] = dict(lineage)
        context['phase'] = 'PREFLIGHT_REPLAN_BOUND'
        _config_preflight_records(self,context)
        self._write_journal(context)
        self._execute_claimed(context, plan, high)
        return self._result(context)

    def apply_config(self, plan: OperationPlan | Mapping[str, Any]) -> OperationResult:
        candidate = OperationPlan.from_value(plan)
        if candidate.kind != "config":
            _raise("OPERATION_KIND_INVALID")
        return self.apply(candidate)

    def apply_deployment(
        self, plan: OperationPlan | Mapping[str, Any]
    ) -> OperationResult:
        candidate = OperationPlan.from_value(plan)
        if candidate.kind != "deploy":
            _raise("OPERATION_KIND_INVALID")
        return self.apply(candidate)

    def confirm_deployment(self, operation_id, confirmation):
        """Explicitly adopt proved native success; never dispatch an action."""
        with self._operation_lock() as high:
            context = self._read_journal(self._journal_path(operation_id))
            if context.get('operation_id') != operation_id:
                _raise('OPERATION_ID_MISMATCH')
            plan = OperationPlan.from_value(context['plan'])
            terminal = context.get('status') == 'COMPLETE'
            proof = confirmation.verify(context, plan, high, terminal=terminal)
            if terminal:
                return self._result(context)
            # This immutable witness precedes every mutation of the parent.
            confirmation.persist(context, proof)
            context['native_success_confirmation'] = confirmation.mark(proof)
            context['external_effects_confirmed'] = True
            context['status'] = 'IN_PROGRESS'
            context['phase'] = 'FEATURES_RESTORED'
            self._write_journal(context)
            self._bind_target(context)
            return self._resume_metadata(context, plan)

    def resume(self, operation_id: str, *, restore_source: bool = False) -> OperationResult:
        with self._operation_lock() as high:
            high.assert_valid()
            context = self._read_journal(self._journal_path(operation_id))
            if context.get('off_worker_recovery') is not None:
                _raise('OFF_WORKER_APPROVAL_REQUIRED')
            if context.get('operation_id') != operation_id:
                _raise('OPERATION_ID_MISMATCH')
            if context.get('kind') in {'config', 'deploy'} and context.get('status') in {'COMPLETE', 'COMMITTED'}:
                return self._result(context)
            if context.get('native_success_confirmation') is not None:
                _raise('DEPLOY_CONFIRM_APPROVAL_REQUIRED')
            self._assert_no_pending(exclude=operation_id)
            return self._resume_locked(operation_id, high,restore_source=restore_source)

    def _resume_locked(self, operation_id: str, high: HeldLock, *, restore_source: bool = False) -> OperationResult:
        path = self._journal_path(operation_id)
        context = self._read_journal(path)
        if context.get("operation_id") != operation_id:
            _raise("OPERATION_ID_MISMATCH")
        status = context.get("status")
        if context.get('kind') in {'config', 'deploy'} and status in {'COMPLETE', 'COMMITTED'}:
            return self._result(context)
        if context.get('native_success_confirmation') is not None:
            _raise('DEPLOY_CONFIRM_APPROVAL_REQUIRED')
        if context.get('plan',{}).get('metadata',{}).get('schema_transition'):
            from .schema_transition import SchemaTransition
            return SchemaTransition(self).run(context,high,restore_source=restore_source)
        if restore_source:_raise('SCHEMA_SOURCE_RESTORE_NOT_APPLICABLE')
        if context.get('plan', {}).get('metadata', {}).get('profile') == 'legacy-migrate':
            from .legacy import FirstMigration
            FirstMigration(self).run(context, high)
            return self._result(context)
        if context.get('operation') == 'owner-restore':
            if self.owner_controller is None:
                _raise('OWNER_CONTROLLER_UNAVAILABLE')
            return self.owner_controller.resume(operation_id, parent_lock=high)
        if context.get('kind') == 'pve':
            return self._resume_control(context, high)
        if context.get('kind') in {'deploy', 'config'} and context.get('observation_target'):
            try:
                self._bind_target(context)
            except (ReleaseError, OSError, ValueError):
                self._unknown(context, 'TARGET_ADAPTER_UNKNOWN')
                return self._result(context)
        plan = self._context_plan(context)
        if self.metadata_resume_candidate(context):
            return self._resume_metadata(context, plan)
        if status == "UNKNOWN":
            if (
                context.get("resume_action") == "files_publish"
                and self.file_publisher is not None
            ):
                plan = OperationPlan.from_value(context["plan"])
                try:
                    with high.control(self.control_lock_path):
                        published = self.file_publisher(plan, "publish")
                except Exception:
                    published = None
                evidence = _outcome(published)
                if (
                    evidence.status in {"PASS", "SUCCESS", "OK"}
                    and evidence.fields.get("published") is True
                ):
                    context.pop("resume_action", None)
                    context["phase"] = "FILES_PUBLISHED"
                    context["status"] = "IN_PROGRESS"
                    if not plan.need_drain and not plan.services:
                        context["phase"] = "FEATURES_RESTORED"
                        context["external_effects_confirmed"] = True
                        self._write_journal(context)
                        if self._complete_effects(context, plan):
                            self._publish_revision(context)
                    else:
                        context["status"] = "UNKNOWN"
                        context["phase"] = "UNKNOWN"
                        context["detail"] = "FILES_PUBLISHED_NEEDS_CONTINUATION"
                        self._write_journal(context)
                    return self._result(context)
            if context.get("external_effects_confirmed") is True and not context.get(
                "effect_completed"
            ):
                plan = OperationPlan.from_value(context["plan"])
                if self._complete_effects(context, plan):
                    if plan.kind == "config":
                        self._publish_revision(context, allow_retry=True)
                    else:
                        self._publish_active(context, allow_retry=True)
                        self._publish_revision(context, allow_retry=True)
                return self._result(context)
            observed = self._with_admission(_observe(self.adapter.observe()))
            return self._result(context, observed=observed)
        if status == "FINALIZATION_PENDING":
            # Only metadata finalization may be retried.  No control or Compose
            # action is replayed after an effect has become uncertain.
            requires_pve = "pve" in context.get("need_drain", ())
            observed = (
                self._with_admission(_observe(self.adapter.observe()))
                if requires_pve
                else None
            )
            if requires_pve and not self._metadata_effects_match(context, observed):
                context["status"] = "UNKNOWN"
                context["phase"] = "UNKNOWN"
                self._write_journal(context)
                return self._result(context, observed=observed)
            if not context.get("effect_completed"):
                if context.get("external_effects_confirmed") is True:
                    plan = OperationPlan.from_value(context["plan"])
                    if self._complete_effects(context, plan):
                        if plan.kind == "config":
                            self._publish_revision(context, allow_retry=True)
                        else:
                            self._publish_active(context, allow_retry=True)
                            self._publish_revision(context, allow_retry=True)
                    return self._result(context, observed=observed)
                context["detail"] = "EFFECT_COMPLETION_RECEIPT_REQUIRED"
                self._write_journal(context)
                return self._result(context, observed=observed)
            if context.get("kind") == "config":
                self._publish_revision(context, allow_retry=True)
            else:
                self._publish_active(context, allow_retry=True)
                self._publish_revision(context, allow_retry=True)
            return self._result(context, observed=observed)
        if status in {"COMMITTED", "COMPLETE"}:
            return self._result(
                context, observed=self._with_admission(_observe(self.adapter.observe()))
            )
        # An in-progress journal has no process lease in this bounded API.  Do
        # not guess which external step completed; make it an explicit hold.
        context["status"] = "UNKNOWN"
        context["phase"] = "UNKNOWN"
        self._write_journal(context)
        return self._result(
            context, observed=self._with_admission(_observe(self.adapter.observe()))
        )

    def resume_operation(self, operation_id: str) -> OperationResult:
        return self.resume(operation_id)

    def confirm_config(self, operation_id: str) -> OperationResult:
        """Finalize one proven config effect without replaying external actions.

        FE-013D's host ``confirm`` path is intentionally narrower than the
        ordinary continuation API.  It accepts only a config journal that is
        already in ``UNKNOWN``/``FINALIZATION_PENDING`` with the exact
        operation identity and an immutable proof that the external effect
        completed.  No control call, service start/stop, or file publication is
        issued here; only the existing completion receipt and revision CAS may
        run.
        """

        with self._operation_lock() as high:
            high.assert_valid()
            context = self._read_journal(self._journal_path(operation_id))
            if context.get("operation_id") != operation_id or context.get("kind") != "config":
                _raise("CONFIRMATION_REQUIRED")
            status = context.get("status")
            if status in {"COMMITTED", "COMPLETE"}:
                return self._result(context)
            if status not in {"UNKNOWN", "FINALIZATION_PENDING"} and not self.metadata_resume_candidate(context):
                self._unknown(context, 'CONFIRMATION_REQUIRED')
                return self._result(context)
            if context.get("external_effects_confirmed") is not True:
                self._unknown(context, 'CONFIRMATION_REQUIRED')
                return self._result(context)
            plan = OperationPlan.from_value(context["plan"])
            if plan.operation_id != operation_id or plan.kind != "config":
                _raise("CONFIRMATION_REQUIRED")
            if not self.service_receipt_evidence(operation_id):
                context["detail"] = "CONFIRMATION_REQUIRED"
                self._write_journal(context)
                return self._result(context)
            if self._shared_metadata_plan(plan):
                self._bind_target(context)
                context['confirmed_from'] = {'status': status, 'detail': context.get('detail', '')}
                return self._resume_metadata(context, plan)
            if not context.get("effect_completed"):
                if not self._complete_effects(context, plan):
                    return self._result(context)
            # The original action outcome remains in its immutable receipts.
            # Only its now-proven metadata/CAS tail leaves UNKNOWN here.
            context["confirmed_from"] = {"status": status, "detail": context.get("detail", "")}
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            context["detail"] = ""
            self._write_journal(context)
            self._publish_revision(context, allow_retry=True)
            return self._result(context)

    def adopt_config_effect_evidence(
        self, operation_id: str, evidence: Mapping[str, Any]
    ) -> OperationResult:
        """Persist root-owned proof before the confirm-only CAS tail."""

        required = ("caller_ended", "roles_verified", "current_verified", "effects_verified")
        if any(evidence.get(key) is not True for key in required):
            _raise("CONFIRMATION_REQUIRED")
        with self._operation_lock() as high:
            high.assert_valid()
            context = self._read_journal(self._journal_path(operation_id))
            if (
                context.get("operation_id") != operation_id
                or context.get("kind") != "config"
                or context.get("status") not in {"UNKNOWN", "FINALIZATION_PENDING"}
            ):
                _raise("CONFIRMATION_REQUIRED")
            if not self.service_receipt_evidence(operation_id):
                _raise("CONFIRMATION_REQUIRED")
            context["external_effects_confirmed"] = True
            context["effect_evidence"] = {key: True for key in required}
            self._write_journal(context)
            return self._result(context)

    def status(self) -> dict[str, Any]:
        journal = self._latest_journal()
        observed = self._with_admission(_observe(self.adapter.observe()))
        current = (
            self.revision_store.current() if self.revision_store is not None else None
        )
        active = (
            self.active_store.read_active_selection()
            if self.active_store is not None
            else None
        )
        return {
            "environment": self.environment,
            "last_committed_revision": current,
            "active_deployment": active,
            "journal": journal,
            "actual": {
                "env_enabled": observed.env_enabled,
                "db_enabled": observed.db_enabled,
                "worker_state": observed.worker_state,
                "admission": observed.admission,
                "inflight": observed.inflight,
            },
        }

    def operation_status(self) -> dict[str, Any]:
        return self.status()

    def logs(self, services: Iterable[str] = ()) -> Any:
        services_tuple = self._normalize_services(services)
        return self.adapter.logs(services_tuple, root=self.root, project=self.project)

    def pve(self, action: str = "status") -> Any:
        if action == "status":
            return self.adapter.observe()
        if action not in {"disable", "enable"}:
            _raise("PVE_ACTION_INVALID")
        operation_id = str(uuid.uuid4())
        journal = self._journal_path(operation_id)
        context: dict[str, Any] = {
            "version": 1,
            "operation_id": operation_id,
            "kind": "pve",
            "environment": self.environment,
            "status": "IN_PROGRESS",
            "phase": "PREPARED",
            "action": action,
            'project': self.project,
            'version_root': str(self.adapter.root) if isinstance(self.adapter, SubprocessActionAdapter) else str(self.root),
            "high_lock_path": str(self.high_lock_path),
        }
        with self._operation_lock() as high:
            high.assert_valid()
            self._assert_no_pending()
            if self.control_context_provider is not None:
                context.update(self.control_context_provider())
            root = Path(context['version_root'])
            if self.control_completion_publisher is not None:
                context['before_env_hex'] = read_ordinary(root / '.env', private=True).hex()
            self.journal_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(journal, canonical_bytes(context), replace=False)
            result = self._control_call(action, high, journal)
            outcome = _outcome(result)
            return self._finish_control(context,outcome,high)

    def _finish_control(self, context, outcome, high):
        """The ordinary native-result/owner tail, also used by bounded retry."""
        high.assert_valid()
        context['control_receipt'] = dict(outcome.fields)
        context['control_code'] = outcome.code
        if outcome.status == 'PASS':
            if self.control_completion_publisher is not None:
                path = Path(context['version_root'])/'.env'
                after = read_ordinary(path,private=True)
                context['target_env_hex'] = after.hex()
                context['target_env_sha256'] = sha256(after)
                info = path.lstat()
                context['target_env_identity'] = {key:getattr(info,key) for key in
                    ('st_dev','st_ino','st_uid','st_gid','st_mode','st_nlink','st_size','st_mtime_ns')}
                context['status'] = 'FINALIZATION_PENDING'
                context['phase'] = 'CONTROL_EFFECT_CONFIRMED'
                self._write_journal(context)
                self._complete_control_metadata(context,high,initial=True)
                if context['status'] != 'PASS':
                    return self._result(context)
            else:
                context['status'],context['phase'] = 'PASS','COMPLETE'
                self._write_journal(context)
        else:
            context['status'] = context['phase'] = outcome.status
            self._write_journal(context)
        return outcome

    def _complete_control_metadata(self, context, high, *, initial=False):
        high.assert_valid()
        try:
            evidence = _outcome(self.control_completion_publisher(context,parent_lock=high))
        except Exception:
            evidence = ActionOutcome('UNKNOWN','CONTROL_COMPLETION_UNKNOWN')
        if evidence.status == 'PASS':
            context['status'],context['phase'] = 'PASS','COMPLETE'
        elif evidence.status == 'UNKNOWN' and not initial:
            self._unknown(context,evidence.code or 'CONTROL_COMPLETION_UNKNOWN')
        self._write_journal(context)

    def _resume_control(self, context: dict[str, Any], high: HeldLock) -> OperationResult:
        if context.get('pve_preflight_retry') is not None:
            from .application import _PveEnablePreflightResume
            return _PveEnablePreflightResume.resume_bound(self,context,high)
        if context.get('status') == 'FINALIZATION_PENDING' and self.control_completion_publisher is not None:
            self._complete_control_metadata(context,high)
        return self._result(context)

    def pve_status(self) -> Any:
        return self.pve("status")

    def owner_restore(self, state: Any, *, final_state: str) -> OwnerResult:
        if self.owner_controller is None:
            _raise("OWNER_CONTROLLER_UNAVAILABLE")
        operation_id = str(uuid.uuid4())
        journal_path = self.owner_controller.journal_dir / f"{operation_id}.json"
        with self._operation_lock() as high:
            high.assert_valid()
            self._assert_no_pending()
            if getattr(
                self.owner_controller.adapter, "child_acquires_control_lock", False
            ):
                return self.owner_controller.restore(
                    state,
                    final_state=final_state,
                    operation_id=operation_id,
                    parent_lock=high,
                    journal_path=journal_path,
                )
            return self.owner_controller.restore(
                state, final_state=final_state, operation_id=operation_id,
                parent_lock=high, journal_path=journal_path,
            )

    def _apply_config(self, context: dict[str, Any], high: HeldLock) -> None:
        plan = OperationPlan.from_value(context["plan"])
        context["phase"] = "FILES_STAGED"
        self._write_journal(context)
        requires_file_io = bool(
            plan.metadata.get(
                "requires_file_publish",
                bool(plan.base_revision and plan.base_revision != plan.target_revision),
            )
        )
        if requires_file_io and self.file_publisher is None:
            return self._unknown(context, "FILES_PUBLISHER_REQUIRED")
        if self.file_publisher is not None and requires_file_io:
            try:
                staged = self.file_publisher(plan, "stage")
            except Exception:
                return self._unknown(context, "FILES_STAGE_UNKNOWN")
            if staged is None:
                return self._unknown(context, "FILES_STAGE_EVIDENCE_MISSING")
            evidence = _outcome(staged)
            if (
                evidence.status not in {"PASS", "SUCCESS", "OK"}
                or evidence.fields.get("staged") is not True
            ):
                return self._record_outcome(
                    context,
                    evidence,
                    "UNKNOWN" if evidence.status == "UNKNOWN" else "FAILED",
                )
        admission_before: bool | None = None
        if "pve" in plan.need_drain:
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (
                observed.admission is None
                or observed.db_enabled is None
                or observed.inflight is not False
            ):
                return self._unknown(context, "CONTROL_STATE_UNKNOWN")
            admission_before = observed.admission
            context["admission_before"] = admission_before
            context["observed_before"] = self._observation_dict(observed)
            self._write_journal(context)
            result = self._control_call(
                "disable", high, self._journal_path(plan.operation_id)
            )
            if _outcome(result).status not in {"PASS", "SUCCESS", "OK"}:
                return self._record_outcome(
                    context,
                    result,
                    "UNKNOWN" if _outcome(result).status == "UNKNOWN" else "FAILED",
                )
            after_disable = self._with_admission(_observe(self.adapter.observe()))
            if (
                after_disable.db_enabled is not False
                or after_disable.admission is not False
                or after_disable.inflight is not False
                or after_disable.worker_state not in {"STOPPED", "NONE"}
            ):
                return self._unknown(context, "CONTROL_DRAIN_UNCONFIRMED")
        context["phase"] = "QUIESCED"
        context["admission_before"] = admission_before
        self._write_journal(context)
        stage_off_worker = (admission_before is False
            and 'proxmox-refresh-worker' in plan.services
            and (plan.metadata.get('base_pve_host_mapping') is not None
                 or plan.metadata.get('target_pve_host_mapping') is not None))
        if stage_off_worker:
            try:
                with high.control(self.control_lock_path) as low:
                    context['config_worker_before'] = self.adapter.config_worker_snapshot(plan, low)
                self._write_journal(context)
            except (ReleaseError, OSError, KeyError, ValueError, TypeError, AttributeError):
                return self._unknown(context, 'CONFIG_WORKER_SNAPSHOT_UNKNOWN')
        if self.file_publisher is not None and requires_file_io:
            context["resume_action"] = "files_publish"
            self._write_journal(context)
            try:
                with high.control(self.control_lock_path):
                    published = self.file_publisher(plan, "publish")
            except Exception:
                return self._unknown(context, "FILES_PUBLISH_UNKNOWN")
            if published is None:
                return self._unknown(context, "FILES_PUBLISH_EVIDENCE_MISSING")
            evidence = _outcome(published)
            if evidence.status not in {"PASS", "SUCCESS", "OK"} or not (
                evidence.fields.get("staged") is True
                and evidence.fields.get("published") is True
            ):
                return self._record_outcome(
                    context,
                    evidence,
                    "UNKNOWN" if evidence.status == "UNKNOWN" else "FAILED",
                )
            context.pop("resume_action", None)
        context["phase"] = "FILES_PUBLISHED"
        self._write_journal(context)
        services = self._services_for_state(plan.services, admission_before)
        recreate = tuple(
            service for service in services
            if service in plan.metadata.get("secret_recreate_services", ())
        )
        ordinary = tuple(service for service in services if service not in recreate)
        for targets, force in ((ordinary, False), (recreate, True)):
            if not targets:
                continue
            with high.control(self.control_lock_path):
                result = self._service_up(
                    context,
                    plan,
                    targets,
                    force_recreate=force,
                )
            if result.status not in {"PASS", "SUCCESS", "OK"}:
                return self._record_outcome(
                    context,
                    result,
                    "UNKNOWN" if result.status == "UNKNOWN" else "FAILED",
                )
        context["phase"] = "SERVICES_APPLIED"
        self._write_journal(context)
        if stage_off_worker:
            context['config_worker_stage_intent'] = context['config_worker_before']
            self._write_journal(context)
            try:
                with high.control(self.control_lock_path) as low:
                    result = _outcome(self.adapter.stage_config_worker(
                        plan, context['config_worker_before'], low))
            except (ReleaseError, OSError, KeyError, ValueError, TypeError, AttributeError):
                return self._unknown(context, 'CONFIG_WORKER_STAGE_UNKNOWN')
            if result.status != 'PASS' or result.code != 'CONFIG_WORKER_STAGED_STOPPED':
                return self._record_outcome(context, result, 'UNKNOWN')
            context['config_worker_staged'] = dict(result.fields)
            self._write_journal(context)
        if "pve" not in plan.need_drain:
            context["pve_effect"] = "UNCHANGED_NO_DRAIN"
        elif admission_before:
            result = self._control_call(
                "enable", high, self._journal_path(plan.operation_id)
            )
            if _outcome(result).status not in {"PASS", "SUCCESS", "OK"}:
                return self._record_outcome(
                    context,
                    result,
                    "UNKNOWN" if _outcome(result).status == "UNKNOWN" else "FAILED",
                )
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (
                observed.env_enabled is not True
                or observed.db_enabled is not True
                or observed.admission is not True
                or observed.inflight is not False
                or observed.worker_state not in {"RUNNING", "ENABLED"}
            ):
                return self._unknown(context, "CONTROL_ENABLE_UNCONFIRMED")
        else:
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (
                observed.db_enabled is not False
                or observed.admission is not False
                or observed.inflight is not False
                or observed.worker_state not in {"STOPPED", "NONE"}
            ):
                return self._unknown(context, "CONTROL_OFF_STATE_CHANGED")
        context["phase"] = "FEATURES_RESTORED"
        context["external_effects_confirmed"] = True
        self._write_journal(context)
        if self._complete_effects(context, plan):
            self._publish_revision(context)

    def _apply_deployment(self, context: dict[str, Any], high: HeldLock) -> None:
        if context['plan'].get('metadata',{}).get('schema_transition'):
            from .schema_transition import SchemaTransition
            SchemaTransition(self).run(context,high)
            return
        plan = OperationPlan.from_value(context["plan"])
        context["phase"] = "MAINTENANCE"
        self._write_journal(context)
        validation = _outcome(self.adapter.validate_deployment(plan, 'before'))
        if validation.status != 'PASS' or not all(validation.fields.get(key) is True for key in
                ('source_verified', 'schema_verified', 'dependencies_verified')):
            return self._unknown(context, validation.code or 'DEPLOY_PRECONDITION_UNVERIFIED')
        context['precondition_receipt'] = dict(validation.fields)
        self._write_journal(context)
        admission_before: bool | None = None
        if "pve" in plan.need_drain:
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (
                observed.admission is None
                or observed.db_enabled is None
                or observed.inflight is not False
            ):
                return self._unknown(context, "CONTROL_STATE_UNKNOWN")
            admission_before = observed.admission
            context["admission_before"] = admission_before
            self._write_journal(context)
            result = self._control_call(
                "disable", high, self._journal_path(plan.operation_id)
            )
            if _outcome(result).status not in {"PASS", "SUCCESS", "OK"}:
                return self._record_outcome(
                    context,
                    result,
                    "UNKNOWN" if _outcome(result).status == "UNKNOWN" else "FAILED",
                )
            after_disable = self._with_admission(_observe(self.adapter.observe()))
            if (
                after_disable.db_enabled is not False
                or after_disable.admission is not False
                or after_disable.inflight is not False
                or after_disable.worker_state not in {"STOPPED", "NONE"}
            ):
                return self._unknown(context, "CONTROL_DRAIN_UNCONFIRMED")
        context["phase"] = "OLD_DRAINED"
        self._write_journal(context)
        from .off_worker import needs_stage
        off_worker = None
        if admission_before is False and needs_stage(plan):
            if self.off_worker_factory is None:
                return self._unknown(context, 'OFF_WORKER_RUNTIME_REQUIRED')
            try:
                off_worker = self.off_worker_factory(plan)
                with high.control(self.control_lock_path) as low:
                    context['off_worker_before'] = off_worker.snapshot(low)
                self._write_journal(context)
            except (ReleaseError, OSError, KeyError, ValueError, TypeError):
                return self._unknown(context, 'OFF_WORKER_SOURCE_UNVERIFIED')
        services = self._services_for_state(plan.services, admission_before)
        if services:
            with high.control(self.control_lock_path):
                result = self._service_up(context, plan, services)
            if result.status not in {"PASS", "SUCCESS", "OK"}:
                return self._record_outcome(
                    context,
                    result,
                    "UNKNOWN" if result.status == "UNKNOWN" else "FAILED",
                )
        context["phase"] = "SERVICES_SWITCHED"
        self._write_journal(context)
        try:
            self._bind_target(context)
        except (ReleaseError, OSError, ValueError):
            return self._unknown(context, 'TARGET_ADAPTER_UNKNOWN')
        if off_worker is not None:
            try:
                self._stage_off_worker(context, plan, high, off_worker)
            except (ReleaseError, OSError, KeyError, ValueError, TypeError):
                return self._unknown(context, 'OFF_WORKER_STAGE_UNCONFIRMED')
        validation = _outcome(self.adapter.validate_deployment(plan, 'after'))
        if validation.status != 'PASS' or not all(validation.fields.get(key) is True for key in
                ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy')):
            return self._unknown(context, validation.code or 'DEPLOY_EFFECT_UNVERIFIED')
        context['activation_receipt'] = dict(validation.fields)
        self._write_journal(context)
        if not admission_before:
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (observed.db_enabled is not False or observed.admission is not False
                    or observed.inflight is not False or observed.worker_state not in {'STOPPED', 'NONE'}):
                return self._unknown(context, 'CONTROL_OFF_STATE_CHANGED')
            context['external_effects_confirmed'] = True
            if not self._complete_effects(context, plan):
                return
        self._publish_active(context)
        if context.get("status") in {"UNKNOWN", "FINALIZATION_PENDING"}:
            return
        context["phase"] = "ACTIVE_SELECTED"
        self._write_journal(context)
        if admission_before:
            result = self._control_call(
                "enable", high, self._journal_path(plan.operation_id)
            )
            if _outcome(result).status not in {"PASS", "SUCCESS", "OK"}:
                return self._record_outcome(
                    context,
                    result,
                    "UNKNOWN" if _outcome(result).status == "UNKNOWN" else "FAILED",
                )
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (
                observed.env_enabled is not True
                or observed.db_enabled is not True
                or observed.admission is not True
                or observed.inflight is not False
                or observed.worker_state not in {"RUNNING", "ENABLED"}
            ):
                reason = getattr(self.adapter, 'last_observation_evidence', {}).get('reason')
                context['post_enable_observation'] = {
                    'actual': self._observation_dict(observed),
                    'reason': reason if isinstance(reason, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}', reason) else None,
                }
                return self._unknown(context, "CONTROL_ENABLE_UNCONFIRMED")
        else:
            observed = self._with_admission(_observe(self.adapter.observe()))
            if (
                observed.db_enabled is not False
                or observed.admission is not False
                or observed.inflight is not False
                or observed.worker_state not in {"STOPPED", "NONE"}
            ):
                return self._unknown(context, "CONTROL_OFF_STATE_CHANGED")
        context["phase"] = "FEATURES_RESTORED"
        context["external_effects_confirmed"] = True
        self._write_journal(context)
        if self._complete_effects(context, plan):
            self._publish_revision(context)

    def _stage_off_worker(self, context, plan, high, runtime):
        """The same single stopped-worker step for apply and explicit recovery."""
        high.assert_valid()
        with high.control(self.control_lock_path) as low:
            runtime.stage(context, self, low)

    def _complete_effects(self, context: dict[str, Any], plan: OperationPlan) -> bool:
        self._assert_operation_lock()
        if context.get("effect_completed") is True:
            return True
        if self.completion_publisher is None:
            receipt = ActionOutcome(
                "PASS", "EFFECTS_COMPLETE", fields={"effect_completed": True}
            )
        else:
            try:
                receipt = _outcome(self.completion_publisher(plan))
            except Exception:
                receipt = ActionOutcome("UNKNOWN", "EFFECT_COMPLETION_UNKNOWN")
        if (
            receipt.status not in {"PASS", "SUCCESS", "OK"}
            or receipt.fields.get("effect_completed") is not True
        ):
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            context["detail"] = receipt.code or "EFFECT_COMPLETION_RECEIPT_REQUIRED"
            self._write_journal(context)
            return False
        context["effect_completed"] = True
        context["effect_receipt"] = dict(receipt.fields)
        self._write_journal(context)
        return True

    @staticmethod
    def _shared_metadata_plan(plan):
        return (plan.kind == 'config' and not plan.metadata.get('continuation_contract') or plan.kind == 'deploy'
                and plan.metadata.get('profile') == 'ordinary'
                and not plan.metadata.get('schema_transition'))

    @classmethod
    def metadata_resume_candidate(cls, context):
        """Classify a possible metadata tail; this grants no completion authority."""
        try:
            plan = OperationPlan.from_value(context['plan'])
            return (cls._shared_metadata_plan(plan) and context.get('kind') == plan.kind
                and str(uuid.UUID(plan.operation_id)) == plan.operation_id
                and context.get('operation_id') == plan.operation_id
                and context.get('environment') == plan.environment
                and context.get('external_effects_confirmed') is True
                and context.get('status') in {'IN_PROGRESS', 'FINALIZATION_PENDING', 'UNKNOWN'}
                and context.get('phase') in {'FEATURES_RESTORED', 'FINALIZATION_PENDING',
                    'POINTER_PUBLISHED', 'CONFIG_COMMITTED', 'SERVICES_SWITCHED', 'UNKNOWN'})
        except (KeyError, TypeError, ValueError):
            return False

    @staticmethod
    def _private_proof(path):
        if not os.path.lexists(path):
            return {'raw_hex': None, 'sha256': None, 'identity': None}
        identity = file_identity(path.lstat())
        raw = read_ordinary(path, private=True, expected_identity=identity)
        return {'raw_hex': raw.hex(), 'sha256': sha256(raw), 'identity': identity}

    def _capture_metadata_base(self, context, plan):
        if self._current_metadata_evidence(plan).status != 'PASS':
            _raise('CURRENT_REVISION_DRIFT')
        context['completion_base_owner'] = self._private_proof(self.journal_dir.parent/'owner/current.json')
        if plan.kind == 'config' and self.active_store is not None:
            evidence = self.completion_selection_evidence(plan)
            if evidence.status != 'PASS':
                _raise(evidence.code)
        if plan.kind == 'deploy' and self.active_store is not None:
            proof = self.active_store.active_selection_proof()
            raw = bytes.fromhex(proof['raw_hex']) if proof['raw_hex'] is not None else None
            if plan.base_revision:
                selected = json.loads(raw) if raw is not None else {}
                base = self.revision_store.read_revision(plan.base_revision)
                if (selected.get('source_commit') != base.source.source_commit
                        or selected.get('version_root') != base.source.version_root
                        or selected.get('project') != plan.project
                        or selected.get('environment_ref') != self.environment):
                    _raise('ACTIVE_BASE_SCOPE_INVALID')
            elif raw is not None:
                _raise('ACTIVE_BASE_SCOPE_INVALID')
            context['base_active_selection'] = proof

    def _current_metadata_evidence(self, plan):
        if self.revision_store is None:
            return ActionOutcome('PASS', 'NO_REVISION_STORE')
        try:
            current = self.revision_store.current()
            if current is None:
                valid = not plan.base_revision
            elif current.revision in {plan.base_revision, plan.target_revision}:
                revision = self.revision_store.read_revision(current.revision)
                valid = current.config_digest == revision.config_digest
                expected = {'schema_version': CONFIG_SCHEMA_VERSION, 'environment': self.environment,
                    'revision': current.revision, 'config_digest': revision.config_digest}
                if hasattr(current, 'pointer_digest'):
                    valid = valid and current.pointer_digest == sha256(canonical_bytes(expected))
            else:
                valid = False
            return ActionOutcome('PASS' if valid else 'UNKNOWN', 'CURRENT_REVISION_VERIFIED' if valid else 'CURRENT_REVISION_DRIFT')
        except (OSError, ReleaseError, KeyError, ValueError, TypeError, AttributeError):
            return ActionOutcome('UNKNOWN', 'CURRENT_REVISION_DRIFT')

    def _active_selection(self, plan):
        selection = {'environment_ref': self.environment, 'project': plan.project,
            'version_root': plan.version_root, 'source_commit': plan.source_commit,
            'config_revision_at_selection': plan.target_revision,
            'previous_version_root': plan.metadata.get('previous_version_root'),
            'operation_id': plan.operation_id}
        if plan.metadata.get('profile') == 'legacy-supersession':
            selection.update({'supersession_contract': 'GOV-V2-04K-SUPERSESSION-v1',
                'superseded_operation_id': plan.metadata.get('superseded_operation_id'),
                'retained_data_source': 'APPROVED_CURRENT_DATA_RECEIPT',
                'retained_data_receipt_sha256': plan.metadata.get('retained_data_sha256')})
        return selection

    def completion_selection_evidence(self, plan):
        current = self._current_metadata_evidence(plan)
        if current.status != 'PASS' or self.active_store is None:
            return current
        try:
            context = self._read_journal(self._journal_path(plan.operation_id))
            if (context.get('plan') != plan.as_dict() or context.get('operation_id') != plan.operation_id
                    or context.get('kind') != plan.kind or context.get('environment') != self.environment
                    or context.get('target_revision') != plan.target_revision):
                _raise('METADATA_PLAN_CHANGED')
            if 'current_published' in context and type(context['current_published']) is not bool:
                return ActionOutcome('UNKNOWN', 'METADATA_PROGRESS_INVALID')
            if (context.get('current_published') is True
                    or context.get('phase') in {'POINTER_PUBLISHED', 'CONFIG_COMMITTED'}):
                state = self.revision_store.current() if self.revision_store is not None else None
                if state is None or state.revision != plan.target_revision:
                    return ActionOutcome('UNKNOWN', 'CURRENT_PUBLICATION_DRIFT')
            proof = self.active_store.active_selection_proof()
            raw = bytes.fromhex(proof['raw_hex']) if proof['raw_hex'] is not None else None
            if plan.kind == 'deploy':
                if raw == canonical_bytes(self._active_selection(plan)):
                    return ActionOutcome('PASS', 'ACTIVE_SELF_TARGET')
                if 'base_active_selection' not in context or proof != context['base_active_selection']:
                    return ActionOutcome('UNKNOWN', 'ACTIVE_SELECTION_DRIFT')
            else:
                active = json.loads(raw) if raw is not None else {}
                if (active.get('source_commit') != plan.source_commit
                        or active.get('version_root') != plan.version_root
                        or active.get('project') != plan.project
                        or active.get('environment_ref') != self.environment):
                    return ActionOutcome('UNKNOWN', 'ACTIVE_CODE_SELECTION_DRIFT')
            return ActionOutcome('PASS', 'METADATA_SELECTION_VERIFIED')
        except (OSError, ReleaseError, KeyError, ValueError, TypeError, AttributeError):
            return ActionOutcome('UNKNOWN', 'METADATA_SELECTION_UNKNOWN')

    def _resume_metadata(self, context, plan):
        if not self.service_receipt_evidence(plan.operation_id):
            self._unknown(context, 'SERVICE_CALLER_UNCONFIRMED')
            return self._result(context)
        evidence = self.completion_selection_evidence(plan)
        if evidence.status != 'PASS':
            self._unknown(context, evidence.code)
            return self._result(context)
        observed = self._with_admission(_observe(self.adapter.observe())) if 'pve' in plan.need_drain else None
        if not self._metadata_effects_match(context, observed):
            self._unknown(context, 'METADATA_CONTROL_UNVERIFIED')
            return self._result(context, observed=observed)
        if not context.get('effect_completed') and not self._complete_effects(context, plan):
            return self._result(context, observed=observed)
        if self.effect_verifier is None:
            self._unknown(context, 'EFFECT_VERIFIER_REQUIRED')
            return self._result(context, observed=observed)
        evidence = _outcome(self.effect_verifier(plan))
        if evidence.status != 'PASS':
            self._unknown(context, evidence.code or 'EFFECT_READBACK_UNKNOWN')
            return self._result(context, observed=observed)
        context['status'] = 'FINALIZATION_PENDING'
        self._write_journal(context)
        if plan.kind == 'deploy':
            self._publish_active(context, allow_retry=True)
        if context.get('status') != 'UNKNOWN':
            self._publish_revision(context, allow_retry=True)
        return self._result(context, observed=observed)

    def _publish_revision(
        self, context: dict[str, Any], *, allow_retry: bool = False
    ) -> None:
        self._assert_operation_lock()
        if context.get('status') == 'UNKNOWN':
            return
        if context.get('kind') == 'deploy' and self.active_store is not None and context.get('active_published') is not True:
            context['status'] = 'FINALIZATION_PENDING'
            context['phase'] = 'FINALIZATION_PENDING'
            self._write_journal(context)
            return
        if context.get("effect_completed") is not True:
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            context["detail"] = "EFFECT_COMPLETION_RECEIPT_REQUIRED"
            self._write_journal(context)
            return
        plan = self._context_plan(context)
        if self.effect_verifier is not None:
            evidence = _outcome(self.effect_verifier(plan))
            if evidence.status != 'PASS':
                self._unknown(context, evidence.code or 'EFFECT_READBACK_UNKNOWN')
                return
        if (
            context.get("phase")
            in {"POINTER_PUBLISHED", "COMMITTED", "CONFIG_COMMITTED", "COMPLETE"}
            and not allow_retry
        ):
            return
        try:
            if self.revision_store is not None:
                revision = self.revision_store.read_revision(plan.target_revision)
                self.revision_store.publish(
                    base_revision=plan.base_revision,
                    revision=revision,
                )
        except ReleaseError:
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            self._write_journal(context)
            return
        except Exception:
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            self._write_journal(context)
            return
        context['current_published'] = True
        if plan.kind == "config":
            context["phase"] = "POINTER_PUBLISHED"
            context["status"] = "IN_PROGRESS"
            self._write_journal(context)
            context["phase"] = "COMMITTED"
            context["status"] = "COMMITTED"
        else:
            context["phase"] = "CONFIG_COMMITTED"
            context["status"] = "IN_PROGRESS"
            self._write_journal(context)
            if plan.metadata.get('profile') == 'legacy-supersession':
                context['revision_published'] = True
                context['phase'] = 'CONFIG_COMMITTED'
                context['status'] = 'IN_PROGRESS'
            else:
                context["phase"] = "COMPLETE"
                context["status"] = "COMPLETE"
        self._write_journal(context)

    def _publish_active(
        self, context: dict[str, Any], *, allow_retry: bool = False
    ) -> None:
        self._assert_operation_lock()
        plan = self._context_plan(context)
        if self.active_store is None:
            return
        daily = self._shared_metadata_plan(plan)
        if daily:
            evidence = self.completion_selection_evidence(plan)
            if evidence.status != 'PASS':
                self._unknown(context, evidence.code)
                return
        if allow_retry and context.get('effect_completed') and self.effect_verifier is not None:
            evidence = _outcome(self.effect_verifier(plan))
            if evidence.status != 'PASS':
                self._unknown(context, evidence.code or 'EFFECT_READBACK_UNKNOWN')
                return
        elif not context.get('activation_receipt') or not all(
                context['activation_receipt'].get(key) is True for key in
                ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy')):
            self._unknown(context, 'DEPLOY_ACTIVATION_RECEIPT_REQUIRED')
            return
        try:
            selection = self._active_selection(plan)
            if daily:
                proof = self.active_store.active_selection_proof()
                target = canonical_bytes(selection).hex()
                if proof['raw_hex'] != target:
                    self.active_store.compare_and_write_active_selection(selection, context['base_active_selection'])
            else:
                self.active_store.write_active_selection(selection)
            context['active_published'] = True
            self._write_journal(context)
        except ReleaseError:
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            self._write_journal(context)
        except Exception:
            context["status"] = "FINALIZATION_PENDING"
            context["phase"] = "FINALIZATION_PENDING"
            self._write_journal(context)

    def _service_up(
        self,
        context: dict[str, Any],
        plan: OperationPlan,
        services: Sequence[str],
        *,
        force_recreate: bool = False,
    ) -> ActionOutcome:
        """Run one Compose up with a durable intent/receipt callback."""

        adapter = self.adapter
        receipt_adapter = getattr(adapter, "service_receipt_adapter", adapter)
        hook = getattr(receipt_adapter, "service_intent_hook", None)
        required = bool(getattr(adapter, "requires_service_receipt", False)) or isinstance(
            receipt_adapter, SubprocessActionAdapter
        )
        if required:
            context["service_action_evidence_required"] = True
            self._write_journal(context)
            receipt_adapter.service_intent_hook = lambda intent: self._persist_service_intent(
                context, plan, intent
            )
        try:
            result = _outcome(
                adapter.up(
                    services,
                    root=Path(plan.version_root),
                    project=plan.project,
                    **({"force_recreate": True} if force_recreate else {}),
                )
            )
        finally:
            if required:
                receipt_adapter.service_intent_hook = hook
        self._persist_service_receipt(context, adapter=receipt_adapter)
        return result

    def _persist_service_intent(
        self,
        context: dict[str, Any],
        plan: OperationPlan,
        intent: Mapping[str, Any],
    ) -> None:
        self._assert_operation_lock()
        if intent.get("call_id") in {
            item.get("call_id")
            for item in context.get("service_action_intents", [])
            if isinstance(item, Mapping)
        }:
            _raise("SERVICE_INTENT_DUPLICATE")
        argv = intent.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(item, str) or not item for item in argv)
            or intent.get("pid") is None
            or intent.get("pid_starttime") is None
            or intent.get("boot_id") is None
        ):
            _raise("SERVICE_INTENT_INVALID")
        entry = {
            "call_id": str(intent.get("call_id")),
            "operation_id": str(context["operation_id"]),
            "plan_sha256": sha256(canonical_bytes(plan.as_dict())),
            "argv": list(argv),
            "pid": intent.get("pid"),
            "pid_starttime": intent.get("pid_starttime"),
            "boot_id": intent.get("boot_id"),
            "started_monotonic_ns": intent.get("started_monotonic_ns"),
        }
        try:
            uuid.UUID(entry["call_id"])
        except (ValueError, TypeError):
            _raise("SERVICE_INTENT_INVALID")
        context.setdefault("service_action_intents", []).append(entry)
        self._write_journal(context)

    @staticmethod
    def _service_process_ended(receipt: Mapping[str, Any]) -> bool:
        if receipt.get("timeout") is True or receipt.get("exit") is None:
            return False
        if type(receipt.get("completed_monotonic_ns")) is not int:
            return False
        pid = receipt.get("pid")
        starttime = receipt.get("pid_starttime")
        boot_id = receipt.get("boot_id")
        if type(pid) is not int or pid <= 0 or not isinstance(starttime, str) or not starttime:
            return False
        if os.name != "posix":
            return True
        current_boot = _boot_id()
        if not isinstance(boot_id, str) or not boot_id or current_boot != boot_id:
            return False
        current_start = _child_starttime(pid)
        return current_start is None or current_start != starttime

    def _control_call(self, action: str, high: HeldLock, journal_path: Path) -> Any:
        high.assert_valid()
        kwargs = {"parent_lock": high, "journal_path": journal_path}
        reason = "MAINTENANCE_DISABLE" if action == "disable" else "ACTIVATION_BEGIN"
        if getattr(self.adapter, "child_acquires_control_lock", False):
            return getattr(self.adapter, action)(reason=reason, **kwargs)
        with high.control(self.control_lock_path):
            return getattr(self.adapter, action)(reason=reason)

    def _record_outcome(self, context: dict[str, Any], value: Any, status: str) -> None:
        outcome = _outcome(value)
        context["status"] = status
        context["phase"] = status
        context["detail"] = outcome.code or outcome.detail
        self._write_journal(context)

    def _persist_service_receipt(
        self,
        context: dict[str, Any],
        *,
        adapter: Any | None = None,
    ) -> None:
        receipt = getattr(adapter or self.adapter, "last_service_receipt", None)
        if not isinstance(receipt, Mapping):
            return
        call_id = receipt.get("call_id")
        if not isinstance(call_id, str):
            return
        try:
            uuid.UUID(call_id)
        except (ValueError, TypeError):
            return
        root = self.journal_dir / str(context["operation_id"]) / "service-calls" / call_id
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        stdout = receipt.get("stdout", b"")
        stderr = receipt.get("stderr", b"")
        if not isinstance(stdout, bytes) or not isinstance(stderr, bytes):
            return
        intents = context.get("service_action_intents", [])
        intent = next(
            (
                item
                for item in intents
                if isinstance(item, Mapping) and item.get("call_id") == call_id
            ),
            None,
        )
        if not isinstance(intent, Mapping):
            return
        if (
            intent.get("operation_id") != context.get("operation_id")
            or receipt.get("pid") != intent.get("pid")
            or receipt.get("pid_starttime") != intent.get("pid_starttime")
            or receipt.get("boot_id") != intent.get("boot_id")
            or receipt.get("argv") != intent.get("argv")
        ):
            return
        stdout_path = root / "stdout.bin"
        stderr_path = root / "stderr.bin"
        atomic_write(stdout_path, stdout, mode=0o600, replace=False)
        atomic_write(stderr_path, stderr, mode=0o600, replace=False)
        entry = {
            "call_id": call_id,
            "operation_id": str(context["operation_id"]),
            "plan_sha256": intent.get("plan_sha256"),
            "argv": list(intent.get("argv", [])),
            "pid": receipt.get("pid"),
            "pid_starttime": receipt.get("pid_starttime"),
            "boot_id": receipt.get("boot_id"),
            "exit": receipt.get("exit"),
            "timeout": receipt.get("timeout") is True,
            "status": receipt.get("status"),
            "started_monotonic_ns": receipt.get("started_monotonic_ns"),
            "completed_monotonic_ns": receipt.get("completed_monotonic_ns"),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "stdout_length": len(stdout),
            "stderr_length": len(stderr),
            "stdout_sha256": sha256(stdout),
            "stderr_sha256": sha256(stderr),
        }
        context.setdefault("service_action_receipts", []).append(entry)
        context["service_action_receipt"] = dict(entry)
        self._write_journal(context)

    def service_receipt_evidence(self, operation_id: str) -> bool:
        """Return structural/lifecycle validity, independent of action status."""

        return bool(self.service_receipt_projection(operation_id).get("valid"))

    def service_receipt_projection(self, operation_id: str) -> dict[str, Any]:
        try:
            context = self._read_journal(self._journal_path(operation_id))
            if context.get("operation_id") != operation_id:
                return {"valid": False, "caller_ended": False, "receipts": []}
            intents = context.get("service_action_intents", [])
            receipts = context.get("service_action_receipts", [])
            if not isinstance(intents, list) or not isinstance(receipts, list):
                return {"valid": False, "caller_ended": False, "receipts": []}
            if not intents:
                valid = context.get("service_action_evidence_required") is not True
                return {"valid": valid, "caller_ended": valid, "receipts": []}
            plan = context.get("plan")
            plan_sha = sha256(canonical_bytes(plan)) if isinstance(plan, Mapping) else None
            root = self.journal_dir / operation_id
            by_call: dict[str, Mapping[str, Any]] = {}
            for item in receipts:
                if not isinstance(item, Mapping) or not isinstance(item.get("call_id"), str):
                    return {"valid": False, "caller_ended": False, "receipts": []}
                if item["call_id"] in by_call:
                    return {"valid": False, "caller_ended": False, "receipts": []}
                by_call[item["call_id"]] = item
            projections: list[dict[str, Any]] = []
            all_valid = len(by_call) == len(intents)
            all_ended = True
            for intent in intents:
                if not isinstance(intent, Mapping):
                    all_valid = False
                    all_ended = False
                    continue
                call_id = intent.get("call_id")
                receipt = by_call.get(call_id) if isinstance(call_id, str) else None
                valid = isinstance(receipt, Mapping)
                if valid:
                    exit_code = receipt.get("exit")
                    known_exit = type(exit_code) is int
                    status_matches_exit = (
                        receipt.get("status") == "PASS"
                        if exit_code == 0
                        else receipt.get("status") == "UNKNOWN"
                    )
                    valid = (
                        receipt.get("operation_id") == operation_id
                        and receipt.get("plan_sha256") == plan_sha
                        and receipt.get("plan_sha256") == intent.get("plan_sha256")
                        and receipt.get("argv") == intent.get("argv")
                        and receipt.get("pid") == intent.get("pid")
                        and receipt.get("pid_starttime") == intent.get("pid_starttime")
                        and receipt.get("boot_id") == intent.get("boot_id")
                        and known_exit
                        and status_matches_exit
                        and receipt.get("timeout") is False
                        and self._service_process_ended(receipt)
                    )
                    if valid:
                        for path_key, length_key, digest_key in (
                            ("stdout_path", "stdout_length", "stdout_sha256"),
                            ("stderr_path", "stderr_length", "stderr_sha256"),
                        ):
                            path = Path(str(receipt.get(path_key, "")))
                            if path.is_symlink() or root.resolve() not in path.resolve().parents:
                                valid = False
                                break
                            raw = path.read_bytes()
                            if len(raw) != receipt.get(length_key) or sha256(raw) != receipt.get(digest_key):
                                valid = False
                                break
                ended = bool(isinstance(receipt, Mapping) and self._service_process_ended(receipt))
                all_valid = all_valid and valid
                all_ended = all_ended and ended
                projections.append(
                    {
                        "call_id": call_id,
                        "valid": valid,
                        "caller_ended": ended,
                        "action_status": receipt.get("status") if isinstance(receipt, Mapping) else None,
                        "exit": receipt.get("exit") if isinstance(receipt, Mapping) else None,
                    }
                )
            return {"valid": all_valid and all_ended, "caller_ended": all_ended, "receipts": projections}
        except (OSError, TypeError, ValueError, OperationError):
            return {"valid": False, "caller_ended": False, "receipts": []}

    def _unknown(self, context: dict[str, Any], detail: str) -> None:
        if context.get('phase') in {'POINTER_PUBLISHED', 'CONFIG_COMMITTED'}:
            context['current_published'] = True
        context["status"] = "UNKNOWN"
        context["phase"] = "UNKNOWN"
        context["detail"] = detail
        self._write_journal(context)

    def _result(
        self, context: Mapping[str, Any], *, observed: ControlObservation | None = None
    ) -> OperationResult:
        return OperationResult(
            operation_id=str(context["operation_id"]),
            status=str(context.get("status", "UNKNOWN")),
            phase=str(context.get("phase", "UNKNOWN")),
            kind=str(context.get("kind", "unknown")),
            journal_path=str(self._journal_path(str(context["operation_id"]))),
            admission_before=context.get("admission_before"),
            detail=str(context.get("detail", "")),
            values={
                "target_revision": context.get("target_revision", ""),
                "actual": self._observation_dict(observed)
                if observed is not None
                else {},
            },
        )

    def _initial_context(self, plan: OperationPlan) -> dict[str, Any]:
        return {
            "version": 1,
            "operation_id": plan.operation_id,
            "kind": plan.kind,
            "environment": plan.environment,
            "status": "IN_PROGRESS",
            "phase": "PREPARED",
            "high_lock_path": str(self.high_lock_path),
            "plan": plan.as_dict(),
            "target_revision": plan.target_revision,
            "need_drain": list(plan.need_drain),
            "external_effects_confirmed": False,
            "effect_completed": False,
            "effect_receipt": None,
            "admission_before": None,
            "detail": "",
        }

    def _validate_plan(self, plan: OperationPlan) -> None:
        if plan.environment != self.environment:
            _raise("ENVIRONMENT_MISMATCH")
        if plan.kind not in {"config", "deploy"}:
            _raise("OPERATION_KIND_INVALID")
        self._normalize_drain(plan.need_drain)
        self._normalize_services(plan.services)
        recreate = plan.metadata.get("secret_recreate_services", [])
        if (
            not isinstance(recreate, list)
            or any(not isinstance(role, str) for role in recreate)
            or len(set(recreate)) != len(recreate)
            or not set(recreate) <= set(plan.services)
            or (recreate and plan.kind != "config")
        ):
            _raise("SERVICE_TARGET_INVALID")
        self._validate_runtime_identity(plan.version_root, plan.source_commit)
        if plan.final_state not in {"preserve", "off"}:
            _raise("CONTROL_FINAL_STATE_INVALID")
        try:
            uuid.UUID(plan.operation_id)
        except ValueError:
            _raise("OPERATION_ID_INVALID")

    def _normalize_drain(self, values: Iterable[str]) -> tuple[str, ...]:
        drains = tuple(str(value) for value in values)
        if any(value not in _DRAIN_POLICIES for value in drains):
            _raise("DRAIN_POLICY_UNKNOWN")
        return tuple(dict.fromkeys(drains))

    def _normalize_services(self, values: Iterable[str]) -> tuple[str, ...]:
        services = tuple(str(value) for value in values)
        if any(
            not value or value.startswith("-") or "/" in value for value in services
        ):
            _raise("SERVICE_TARGET_INVALID")
        return tuple(dict.fromkeys(services))

    def _required_identity(self, value: str, _label: str) -> str:
        if not value or any(char.isspace() for char in value):
            _raise("REVISION_INVALID")
        return value

    def _validate_runtime_identity(self, version_root: str, source_commit: str) -> None:
        if not version_root or not Path(version_root).is_absolute():
            _raise("VERSION_ROOT_INVALID")
        if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
            _raise("SOURCE_COMMIT_INVALID")

    def _validate_project(self, project: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project):
            _raise("COMPOSE_PROJECT_INVALID")
        return project

    def _assert_no_pending(self, *, exclude: str | None = None) -> None:
        self._assert_no_pending_except(
            {exclude} if exclude is not None else set()
        )

    def _assert_no_pending_except(self, allowed: Iterable[str] = ()) -> None:
        """Reject live journals except an explicitly bound continuation.

        The ordinary public apply/resume path still calls ``_assert_no_pending``
        and therefore keeps its single-operation rule.  A bounded recovery
        operation may need to keep the original UNKNOWN journal immutable while
        it owns a separate continuation journal; that caller supplies the
        exact UUIDs it has already bound and nothing else is exempted.
        """
        allowed_ids = {str(value) for value in allowed}
        for path in (
            self.journal_dir.glob("*.json") if self.journal_dir.exists() else ()
        ):
            try:
                journal_id = str(uuid.UUID(path.stem))
            except ValueError:
                # Immutable plan/revision artifacts share the private journal
                # directory but are not live operation journals.
                continue
            try:
                payload = self._read_journal(path)
            except OperationError:
                # A real operation journal that cannot be read is unsafe to
                # ignore: block new actions until the caller resolves it.
                _raise("OPERATION_IN_PROGRESS")
            operation_id = payload.get("operation_id")
            try:
                if str(uuid.UUID(str(operation_id))) != journal_id:
                    raise ValueError
            except (ValueError, TypeError):
                _raise("OPERATION_IN_PROGRESS")
            if operation_id in allowed_ids:
                continue
            if payload.get('status')=='FAILED' and operation_id=='bbe2ff2f-86f1-4e39-9cb9-ab36903051a3':
                try:
                    from .config_continuation import completed_link
                    linked=completed_link(self.journal_dir,read_ordinary(path,private=True))
                except (ReleaseError,OSError,KeyError,ValueError,TypeError):
                    linked=False
                if linked:continue
            if payload.get('status') == 'UNKNOWN':
                # The link is stored beneath this exact old operation id.  We
                # never discover a child by scanning ambient journals.
                try:
                    _link, _old, child, _approval = validate_supersession_link(
                        self.journal_dir, str(operation_id), allow_retired_target=True, continuing_ids=allowed_ids,
                    )
                    linked = child.get('status') == 'COMPLETE'
                except OperationError:
                    linked = False
                if linked:
                    continue
            if payload.get('status')=='ABORTED_SOURCE_RESTORED':
                from .schema_transition import validated_source_abort
                if validated_source_abort(self.journal_dir,payload):continue
            if payload.get("status") not in {"COMMITTED", "COMPLETE", "PASS"}:
                _raise("OPERATION_IN_PROGRESS")

    def _journal_path(self, operation_id: str) -> Path:
        try:
            if str(uuid.UUID(operation_id)) != operation_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            _raise("OPERATION_ID_INVALID")
        return self.journal_dir / f"{operation_id}.json"

    def _write_journal(self, payload: Mapping[str, Any]) -> None:
        self._assert_operation_lock()
        path = self._journal_path(str(payload["operation_id"]))
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes(dict(payload))
        try:
            atomic_write(path, raw, mode=0o600, replace=True)
        except ReleaseError:
            raise

    def _read_journal(self, path: Path) -> dict[str, Any]:
        try:
            payload = read_private_json(path, expected_uid=0 if os.name == 'posix' else None)
        except ReleaseError as exc:
            raise OperationError(exc.code) from exc
        if not isinstance(payload, dict):
            _raise("INVALID_JOURNAL")
        if 'preflight_replan' in payload:
            _config_preflight_records(self,payload)
        if 'pve_preflight_retry' in payload:
            from .application import _PveEnablePreflightResume
            _PveEnablePreflightResume.records(self,payload)
        return dict(payload)

    def _latest_journal(self) -> dict[str, Any] | None:
        latest: dict[str, Any] | None = None
        for path in (
            self.journal_dir.glob("*.json") if self.journal_dir.exists() else ()
        ):
            try:
                journal_id = str(uuid.UUID(path.stem))
            except ValueError:
                continue
            try:
                value = self._read_journal(path)
            except OperationError:
                # Keep a safe identity/status projection for diagnostics; do
                # not expose parser errors or the unreadable bytes.
                value = {
                    "operation_id": journal_id,
                    "status": "UNKNOWN",
                    "phase": "UNKNOWN",
                    "kind": "unknown",
                }
            operation_id = value.get("operation_id")
            try:
                if str(uuid.UUID(str(operation_id))) != journal_id:
                    raise ValueError
            except (ValueError, TypeError):
                value = {
                    "operation_id": journal_id,
                    "status": "UNKNOWN",
                    "phase": "UNKNOWN",
                    "kind": "unknown",
                }
            if latest is None or str(value.get("operation_id")) > str(
                latest.get("operation_id")
            ):
                latest = value
        return latest

    def _metadata_effects_match(
        self, context: Mapping[str, Any], observed: ControlObservation | None
    ) -> bool:
        if "pve" not in context.get("need_drain", ()):
            return True
        if observed is None:
            return False
        before = context.get("admission_before")
        if before is True:
            return (
                observed.env_enabled is True
                and observed.db_enabled is True
                and observed.admission is True
                and observed.worker_state in {"RUNNING", "ENABLED"}
                and observed.inflight is False
            )
        if before is False:
            return (
                observed.db_enabled is False
                and observed.admission is False
                and observed.worker_state in {"STOPPED", "NONE"}
                and observed.inflight is False
            )
        return False

    def _services_for_state(
        self, services: Sequence[str], admission_before: bool | None
    ) -> tuple[str, ...]:
        """Keep an OFF controlled worker stopped during config/deploy effects."""
        if admission_before is not False:
            return tuple(services)
        return tuple(
            service for service in services if service != "proxmox-refresh-worker"
        )

    def _observation_dict(self, observed: ControlObservation | None) -> dict[str, Any]:
        if observed is None:
            return {}
        return {
            "env_enabled": observed.env_enabled,
            "db_enabled": observed.db_enabled,
            "worker_state": observed.worker_state,
            "admission": observed.admission,
            "inflight": observed.inflight,
        }

    def _with_admission(self, observed: ControlObservation) -> ControlObservation:
        reader = getattr(self.adapter, "read_admission", None)
        if not callable(reader):
            return observed
        admission = reader()
        return ControlObservation(
            env_enabled=observed.env_enabled,
            db_enabled=observed.db_enabled,
            worker_state=observed.worker_state,
            admission=admission,
            inflight=observed.inflight,
        )


# Names used by the parent integration and by older task drafts.
Operations = OperationEngine
OperationManager = OperationEngine
RealActionAdapter = SubprocessActionAdapter
LegacyActionAdapter = LegacySubprocessActionAdapter


def _config_preflight_records(engine, context):
    """Shared reader gate for explicit, ordinary and historical continuation."""
    try:
        lineage = context['preflight_replan']
        operation_id = context['operation_id']
        directory = engine.journal_dir / operation_id / 'preflight-resume'
        import stat
        for parent in (directory.parent,directory):
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or parent.resolve() != parent
                    or os.name == 'posix' and (info.st_uid != 0 or info.st_mode & 0o022)):
                raise ValueError()
        expected_keys = {'contract','operation_id','original_journal_sha256','original_plan_sha256',
                         'approval_sha256','new_plan_sha256'}
        if (not isinstance(lineage,dict) or set(lineage) != expected_keys
                or lineage['contract'] != 'CONFIG_PREFLIGHT_RESUME_V1'
                or lineage['operation_id'] != operation_id
                or read_private_json(directory/'lineage.json') != lineage):
            raise ValueError()
        values = {}
        for name,key in [('original-journal.json','original_journal_sha256'),
                         ('original-plan.json','original_plan_sha256'),
                         ('approval.json','approval_sha256'),('plan.json','new_plan_sha256')]:
            raw = read_ordinary(directory/name,private=True)
            if sha256(raw) != lineage[key]:
                raise ValueError()
            values[name] = (raw,json.loads(raw))
        original_raw,original = values['original-journal.json']
        approval = values['approval.json'][1]
        envelope = values['plan.json'][1]
        plan = envelope['operation_plan']
        config = envelope['config_plan']
        if (original['plan'] != values['original-plan.json'][1]
                or approval['original_journal'] != {'path':str(engine._journal_path(operation_id)),
                    'bytes':len(original_raw),'sha256':lineage['original_journal_sha256']}
                or approval['contract'] != lineage['contract'] or approval['approved_by'] != 'PM'
                or approval['operation_id'] != operation_id
                or approval['original_plan_sha256'] != lineage['original_plan_sha256']
                or canonical_bytes(context['plan']) != canonical_bytes(plan) or plan['operation_id'] != operation_id
                or plan['kind'] != 'config' or canonical_bytes(config) != canonical_bytes(plan['metadata']['config_plan'])
                or context['kind'] != 'config' or context['target_revision'] != plan['target_revision']
                or plan['environment'] != approval['environment'] or plan['project'] != approval['project']
                or plan['version_root'] != approval['source']['version_root']
                or plan['source_commit'] != approval['source']['source_commit']
                or plan['base_revision'] != approval['base_revision']
                or plan['target_revision'] != approval['target_revision']
                or config['source'] != approval['source']
                or config['base_revision'] != approval['base_revision']
                or config['target_revision'] != approval['target_revision']
                or config['allowed_fields'] != approval['allowed_fields']):
            raise ValueError()
        target = engine.revision_store.read_revision(plan['target_revision'])
        if target.fingerprint != approval['target_fingerprint']:
            raise ValueError()
        if context.get('status') in {'COMMITTED','COMPLETE'} and (
                context.get('effect_completed') is not True or context.get('external_effects_confirmed') is not True):
            _raise('CONFIG_PREFLIGHT_TERMINAL_UNPROVEN')
    except (OSError,KeyError,ValueError,TypeError,ReleaseError):
        _raise('CONFIG_PREFLIGHT_RECORD_CHANGED')


def _config_preflight_candidate(engine, context, operation_id):
    allowed = {'version','operation_id','kind','environment','status','phase','high_lock_path',
               'plan','target_revision','need_drain','external_effects_confirmed','effect_completed',
               'effect_receipt','admission_before','detail','completion_base_owner','observation_target'}
    if (not isinstance(context,dict) or set(context)-allowed or context.get('operation_id') != operation_id
            or context.get('kind') != 'config' or context.get('status') != 'UNKNOWN'
            or context.get('phase') != 'UNKNOWN' or context.get('detail') != 'FILES_STAGE_UNKNOWN'
            or context.get('effect_completed') is not False
            or context.get('external_effects_confirmed') is not False
            or context.get('effect_receipt') is not None or context.get('admission_before') is not None
            or not isinstance(context.get('plan'),dict)
            or context.get('plan',{}).get('kind') != 'config'):
        _raise('CONFIG_PREFLIGHT_EFFECT_POSSIBLE')
    metadata = context['plan'].get('metadata')
    normal_config_metadata = {'requires_file_publish','config_plan','secret_recreate_services',
                              'before_env_sha256','before_compose_sha256','target_compose_fingerprint',
                              'base_pve_host_mapping','target_pve_host_mapping'}
    if (not isinstance(metadata,dict) or set(metadata)-normal_config_metadata
            or metadata.get('requires_file_publish') is not True
            or not isinstance(metadata.get('config_plan'),dict)):
        _raise('CONFIG_PREFLIGHT_EFFECT_POSSIBLE')
    directory = engine.journal_dir / operation_id
    if (directory/'files').exists() or (directory/'files').is_symlink():
        _raise('CONFIG_PREFLIGHT_EFFECT_POSSIBLE')
    if directory.exists():
        if (not directory.is_dir() or directory.is_symlink()
                or any(p.name != 'preflight-resume' for p in directory.iterdir())):
            _raise('CONFIG_PREFLIGHT_EFFECT_POSSIBLE')


@dataclass(frozen=True)
class _ConfigPreflightPermit:
    engine: Any = field(repr=False)
    operation_id: str
    journal_sha256: str
    environment: str
    project: str
    source: Mapping[str, Any]
    base_revision: str
    target_revision: str
    target_content_fingerprint: str
    allowed_fields: tuple[str, ...]

    def validate(self, engine, config_plan):
        engine._assert_operation_lock()
        if self.engine is not engine or config_plan is None:
            _raise('CONFIG_PREFLIGHT_APPROVAL_INVALID')
        raw = read_ordinary(engine._journal_path(self.operation_id), private=True)
        if sha256(raw) != self.journal_sha256:
            _raise('CONFIG_PREFLIGHT_ORIGINAL_CHANGED')
        original = json.loads(raw)
        _config_preflight_candidate(engine, original, self.operation_id)
        if (config_plan.environment != self.environment
                or config_plan.base_revision != self.base_revision
                or config_plan.target_revision != self.target_revision
                or config_plan.source.to_mapping() != self.source
                or config_plan.target_fingerprint != self.target_content_fingerprint
                or tuple(config_plan.allowed_fields) != self.allowed_fields
                or original['plan']['project'] != self.project):
            _raise('CONFIG_PREFLIGHT_APPROVAL_INVALID')


__all__ = [
    "ActionAdapter",
    "ActionOutcome",
    "CONFIG_PHASES",
    "DEFAULT_CONTROL_LOCK_PATH",
    "DEFAULT_HIGH_LOCK_PATH",
    "DEPLOYMENT_PHASES",
    "FakeActionAdapter",
    "ControlObservation",
    "LegacyActionAdapter",
    "LegacySubprocessActionAdapter",
    "OperationEngine",
    "OperationError",
    "OperationManager",
    "OperationPlan",
    "OperationResult",
    "Operations",
    "RealActionAdapter",
    "SubprocessActionAdapter",
]
