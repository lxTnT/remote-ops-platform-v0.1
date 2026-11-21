"""One finite command surface. Runtime effects live in RuntimeApplication."""

from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from .core import ReleaseError


class _InputError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's diagnostic can echo unknown arguments containing secrets.
        raise _InputError()


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="remoteops",
        description="Fixed version material, configuration and runtime actions",
    )
    parser.add_argument(
        "--registry-root", type=Path, default=Path("/etc/remote-ops/environments")
    )
    parser.add_argument("--environment")
    parser.add_argument("--version-directory", type=Path)
    commands = parser.add_subparsers(dest="family", required=True, parser_class=_Parser)
    artifact = commands.add_parser('artifact').add_subparsers(dest='action',required=True,parser_class=_Parser)
    for action in ('source','source-tags'):
        request=artifact.add_parser(action)
        request.add_argument('--role',choices=['backend-image','gateway-image','frontend-image','guacamole-extension-jar'],required=True)
    release = commands.add_parser("release").add_subparsers(
        dest="action", required=True, parser_class=_Parser
    )
    prepare = release.add_parser("prepare")
    for key in [
        "native-result",
        "source-root",
        "source-commit",
        "output-root",
        "version",
        "notes",
    ]:
        prepare.add_argument("--" + key, required=True)
    config = commands.add_parser("config").add_subparsers(
        dest="action", required=True, parser_class=_Parser
    )
    importer = config.add_parser("import")
    importer.add_argument("--snapshot", required=True)
    importer.add_argument("--revision", required=True)
    importer.add_argument('--registration-source')
    registration = commands.add_parser('registration-source').add_subparsers(
        dest='action',required=True,parser_class=_Parser)
    producer=registration.add_parser('prepare')
    producer.add_argument('--declarations',required=True)
    producer.add_argument('--state',choices=['STAGED','ACTIVE'],required=True)
    producer.add_argument('--output',required=True)
    withdrawal=registration.add_parser('revoke')
    withdrawal.add_argument('--output',required=True)
    legacy = commands.add_parser('legacy').add_subparsers(
        dest='action', required=True, parser_class=_Parser)
    register = legacy.add_parser('register')
    register.add_argument('--input', required=True)
    register.add_argument('--operation-id', required=True)
    preparation = config.add_parser('prepare')
    preparation.add_argument('--target-revision', required=True)
    preparation.add_argument('--operation-id')
    plan = config.add_parser("plan")
    plan.add_argument("--base-revision", required=True)
    plan.add_argument("--target-revision", required=True)
    plan.add_argument("--fields", nargs="+", required=True)
    plan.add_argument("--output", required=True)
    apply = config.add_parser("apply")
    apply.add_argument("--plan", required=True)
    continuation = config.add_parser('continue')
    continuation.add_argument('--approval', required=True)
    preflight = config.add_parser('resume-preflight')
    preflight.add_argument('--operation-id', required=True)
    preflight.add_argument('--approval', required=True)
    reconcile = config.add_parser("reconcile")
    reconcile.add_argument(
        "--action-choice", choices=["adopt", "restore"], required=True
    )
    reconcile.add_argument("--fields", nargs="+", required=True)
    reconcile.add_argument("--target-revision", required=True)
    deploy = commands.add_parser("deploy").add_subparsers(
        dest="action", required=True, parser_class=_Parser
    )
    plan = deploy.add_parser("plan")
    plan.add_argument("--target-revision", required=True)
    plan.add_argument("--services", nargs="+", default=[])
    plan.add_argument('--profile', choices=['ordinary', 'legacy-migrate', 'retained-rollback'], default='ordinary')
    plan.add_argument("--output", required=True)
    apply = deploy.add_parser("apply")
    apply.add_argument("--plan", required=True)
    resume = deploy.add_parser("resume")
    resume.add_argument("--operation-id", required=True)
    resume.add_argument('--restore-source',action='store_true')
    resume.add_argument('--maintenance-approval', type=Path)
    resume.add_argument('--native-controller-binding', type=Path)
    resume.add_argument('--enable-forward-approval', type=Path)
    resume.add_argument('--enable-exec-continuation', type=Path)
    resume.add_argument('--off-worker-approval', type=Path)
    resume.add_argument('--pve-preflight-approval', type=Path)
    confirm = deploy.add_parser('confirm')
    confirm.add_argument('--operation-id', required=True)
    confirm.add_argument('--approval', type=Path, required=True)
    supersede = deploy.add_parser("supersede")
    supersede.add_argument("--operation-id", required=True)
    supersede.add_argument("--approval", required=True)
    supersede.add_argument('--maintenance-approval', type=Path)
    commands.add_parser("status")
    logs = commands.add_parser("logs")
    logs.add_argument("--services", nargs="*", default=[])
    pve = commands.add_parser("pve").add_subparsers(
        dest="action", required=True, parser_class=_Parser
    )
    for action in ["status", "enable", "disable", "restore-preserve", "restore-off"]:
        pve.add_parser(action)
    return parser


def _public(value: dict[str, Any]) -> dict[str, Any]:
    # Plans/configuration themselves are private files. Only fixed operational
    # identity and outcome fields leave the facade; raw logs and env never do.
    keys = {
        "status",
        "code",
        "phase",
        "operation_id",
        "plan_id",
        "environment",
        "source_commit",
        "version",
        "version_root",
        "project",
        "revision",
        "target_revision",
        "target_source_commit",
        "target_version_root",
        "superseded_operation_id",
        "old_history_immutable",
        "original_unknown_preserved",
        "original_status",
        "original_phase",
        "supersession_status",
        "retained_data_source",
        "last_committed_revision",
        "config_revision_at_selection",
        "affected_services",
        "output_path",
        "admission",
        "env_enabled",
        "worker_state",
        "inflight",
        "log_lines_examined",
        "reason_counts",
    }
    result = {
        key: item
        for key, item in value.items()
        if key in keys and isinstance(item, (str, int, bool, type(None)))
    }
    services = value.get("affected_services")
    if isinstance(services, (list, tuple)) and all(
        isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item)
        for item in services
    ):
        result["affected_services"] = list(services)
    reasons = value.get("reason_counts")
    if isinstance(reasons, dict):
        result["reason_counts"] = {
            key: item
            for key, item in reasons.items()
            if isinstance(key, str)
            and re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", key)
            and type(item) is int
            and item >= 0
        }
    sections = {
        "actual": {
            "env_enabled",
            "db_enabled",
            "worker_state",
            "admission",
            "inflight",
        },
        "current_config": {"revision", "environment", "source_commit"},
        "active_deployment": {
            "version_root",
            "source_commit",
            "config_revision_at_selection",
            "operation_id",
        },
        "journal": {"status", "phase", "operation_id", "target_revision", "kind"},
        "supersession": {"original_operation_id", "original_status", "original_phase",
                          "original_history_preserved", "operation_id", "status", "phase"},
    }
    for name, allowed in sections.items():
        section = value.get(name)
        if isinstance(section, dict):
            result[name] = {
                key: item
                for key, item in section.items()
                if key in allowed and isinstance(item, (str, int, bool, type(None)))
            }
    supersession = value.get('supersession')
    if isinstance(supersession, dict) and isinstance(supersession.get('retained_dependencies'), dict):
        dependencies = {}
        for role, fields in supersession['retained_dependencies'].items():
            if role in {'app-mysql','gateway-db','guac-db','guacd'} and isinstance(fields, dict):
                dependencies[role] = {key: item for key,item in fields.items()
                    if key in {'material_source_commit','creation_version_root','image_id','container_source_label'}
                    and isinstance(item, (str,type(None)))}
        result.setdefault('supersession', {})['retained_dependencies'] = dependencies
    return result


def main(
    argv: list[str] | None = None,
    *,
    application_factory: Any = None,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    try:
        args = _parser().parse_args(argv)
        if args.family=='artifact':
            if args.version_directory is None:raise _InputError()
            from . import artifact_proof
            try:
                version,entries=artifact_proof.load_runtime(args.version_directory)
                entry=entries[args.role] if entries is not None else None
                if args.action=='source':
                    payload={'source_commit':entry['artifact_source_commit'] if entry else version['source_commit']}
                else:
                    payload={'source_image_tags':entry['reused_from_package']['source_image_tags']
                        if entry and entry['reused_from_package'] else []}
                print(json.dumps(payload,sort_keys=True),file=stdout);return 0
            except (artifact_proof.ProofError,OSError,ValueError,KeyError,TypeError):
                raise ReleaseError('ARTIFACT_PROOF_INVALID') from None
        if (args.family=='deploy' and args.action=='plan'
                and args.profile=='ordinary' and not args.services):
            raise _InputError()
        if args.family == "release":
            from .material import prepare_release

            result = prepare_release(
                args.native_result,
                output_root=args.output_root,
                source_commit=args.source_commit,
                version=args.version,
                source_root=args.source_root,
                change_notes=Path(args.notes),
            )
            payload = {
                "status": result.status,
                "version": args.version,
                "version_root": str(result.root),
                "source_commit": args.source_commit,
            }
        else:
            if not args.environment:
                raise _InputError()
            if application_factory is None:
                from .application import RuntimeApplication

                application_factory = RuntimeApplication
            values = vars(args).copy()
            family = values.pop("family")
            action = values.pop("action", None)
            for key in ["registry_root", "environment", "version_directory"]:
                values.pop(key, None)
            request = {"command": family + (" " + action if action else ""), **values}
            bootstrap = getattr(application_factory, 'bootstrap_request', None)
            result = bootstrap(registry_root=args.registry_root, environment=args.environment,
                               request=request) if bootstrap else None
            if result is None:
                application = application_factory(
                    registry_root=args.registry_root, environment=args.environment,
                    version_root=args.version_directory)
                result = application.execute(request)
            payload = _public(dict(result))
        print(json.dumps(payload, sort_keys=True), file=stdout)
        return 0
    except _InputError:
        print(json.dumps({"status": "FAIL", "code": "CLI_INPUT_INVALID"}), file=stderr)
        return 2
    except ReleaseError as exc:
        print(json.dumps({"status": "FAIL", "code": exc.code}), file=stderr)
        return 1
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception:
        print(
            json.dumps({"status": "FAIL", "code": "OPERATION_INTERNAL_ERROR"}),
            file=stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
