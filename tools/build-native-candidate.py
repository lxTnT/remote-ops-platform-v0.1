#!/usr/bin/env python3
"""Build one complete, offline RemoteOps candidate on a Linux Docker host.

Full remains the original narrow contract. Explicit shadow/auto modes add
qualified frontend/JAR and fixed official archive reuse without pull/overwrite.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from native_build.contracts import LOCK_PATH, BuildRequest, NativeBuildError, public_error_message, validate_request
from native_build.pipeline import NativeCandidateBuilder
from native_build.transaction import NativeFileLock


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build a complete offline RemoteOps candidate natively on Linux")
    parser.add_argument("--source-commit", required=True, help="full lowercase 40-character frozen Git commit")
    parser.add_argument("--image-tag", required=True, help="new candidate image tag")
    parser.add_argument("--output-directory", required=True, type=Path, help="new absolute output directory")
    parser.add_argument("--api-baseline-image", required=True, help="fixed local API baseline image")
    parser.add_argument("--gateway-baseline-image", required=True, help="fixed local Gateway baseline image")
    parser.add_argument(
        "--patched-guacd-image-id",
        help="replace stock guacd with the exact local remote-ops/guacd candidate image ID",
    )
    parser.add_argument(
        "--legacy-reference",
        type=Path,
        help="optional approved legacy reference JSON; together with its hash selects migration-compare",
    )
    parser.add_argument(
        "--legacy-reference-sha256",
        help="optional pre-approved SHA-256 paired with --legacy-reference; neither selects native",
    )
    parser.add_argument("--plan", action="store_true", help="read-only preflight and dependency plan")
    parser.add_argument("--resume-run", help="resume one matching incomplete run by its 32-character ID")
    parser.add_argument('--reuse-mode',choices=['full','shadow','auto'],default='full')
    parser.add_argument('--reuse-from',type=Path)
    parser.add_argument('--reuse-from-sha256')
    return parser


def _request(args: argparse.Namespace) -> BuildRequest:
    return BuildRequest(
        source_commit=args.source_commit,
        image_tag=args.image_tag,
        output_directory=args.output_directory,
        api_baseline_image=args.api_baseline_image,
        gateway_baseline_image=args.gateway_baseline_image,
        repository=REPOSITORY_ROOT,
        plan=args.plan,
        resume_run=args.resume_run,
        legacy_reference=args.legacy_reference,
        legacy_reference_sha256=args.legacy_reference_sha256,
        patched_guacd_image_id=getattr(args, "patched_guacd_image_id", None),
        reuse_mode=getattr(args,'reuse_mode','full'),reuse_from=getattr(args,'reuse_from',None),reuse_from_sha256=getattr(args,'reuse_from_sha256',None),
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    request = _request(args)
    try:
        validate_request(request, require_linux=not request.plan, check_source=True)
        builder = NativeCandidateBuilder(request)
        if request.plan:
            print(json.dumps(builder.plan(), ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        with NativeFileLock(LOCK_PATH):
            result = builder.execute()
        status = str(result.get("status", "UNKNOWN"))
        print(f"RESULT: {status}")
        if request.output_directory.is_dir():
            print(f"RESULT_JSON: {request.output_directory / 'result.json'}")
        return 0 if status == "COMPLETE" else 1
    except NativeBuildError as exc:
        print(f"ERROR_CODE={exc.code}", file=sys.stderr)
        print(f"ERROR_STAGE={exc.phase or 'CLI'}", file=sys.stderr)
        print(f"ERROR={public_error_message(exc.code)}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("ERROR_CODE=INTERRUPTED", file=sys.stderr)
        print("ERROR_STAGE=CLI", file=sys.stderr)
        print(f"ERROR={public_error_message('INTERRUPTED')}", file=sys.stderr)
        return 130
    except Exception:
        # Public CLI output is deliberately fixed.  The raw exception remains
        # available only to the bounded run journal/logging layer.
        print("ERROR_CODE=UNEXPECTED_ERROR", file=sys.stderr)
        print("ERROR_STAGE=CLI", file=sys.stderr)
        print(f"ERROR={public_error_message('UNEXPECTED_ERROR')}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
