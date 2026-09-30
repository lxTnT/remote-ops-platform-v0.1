"""Local rollback phase checks from original scripts; no business execution."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import test_fe01220_linux_entrypoints as fixture
from fixtures.fe01220_isolated.docker_adapter import DENIED_EXIT, PLAN_SCHEMA, resolve_response


def packages(tmp_path):
    roots = []
    for role in ("current", "previous"):
        root = tmp_path / role / "deploy/p2-003"
        images = root / "offline-images"
        images.mkdir(parents=True)
        refs = [
            fixture.CONTROL_IMAGE,
            fixture.GATEWAY_IMAGE,
            "mysql:synthetic",
            "guacd:synthetic",
            "guacamole:synthetic",
            "nginx:synthetic",
        ]
        (images / "MANIFEST.json").write_text(
            json.dumps(
                [
                    {"image": ref, "image_id": "sha256:" + str(i) * 64}
                    for i, ref in enumerate(refs, 1)
                ]
            ),
            encoding="utf-8",
        )
        (images / "SOURCE-COMMIT.txt").write_text(fixture.FROZEN_SOURCE_SHA, encoding="ascii")
        for i in range(6):
            (images / f"{i}.tar").write_bytes(b"synthetic plan input, not an image archive")
        (root / ".env").write_text(
            f"API_IMAGE={refs[0]}\nGATEWAY_IMAGE={refs[1]}\n", encoding="utf-8"
        )
        roots.append(root)
    return roots


def source_tail(current, previous):
    scripts = fixture.ROOT / "deploy/p2-003/scripts"
    deploy = (scripts / "ubuntu-deploy.sh").read_text(encoding="utf-8")
    branch = re.search(r"(?m)^  rollback\)\n(.*?)^    ;;", deploy, re.S).group(1)
    assert "run_preflight" not in branch and 'scripts/rollback.sh" "$previous"' in branch
    source = (scripts / "rollback.sh").read_text(encoding="utf-8")
    host_loop = source[
        source.index("for role in backend gateway;") : source.index(
            "done", source.index("for role in backend gateway;")
        )
    ]
    assert host_loop.count('scripts/fe012-21-contract-preflight.sh" SERVICE --host-preflight') == 1
    # Digest/approval checks precede the only current-package Compose calls.
    assert (
        source.index(host_loop)
        < source.index("actual_manifest_sha=")
        < source.index("actual_jar_sha=")
        < source.index("COMPOSE=")
    )
    tail = source[source.index("COMPOSE=") : source.index('echo "RESULT: PASS"')]
    bash = "bash" if os.name != "nt" else "C:/Program Files/Git/bin/bash.exe"
    result = subprocess.run(
        [
            bash,
            "-c",
            'ROOT_DIR="$1"; previous_root="$2"; rollback_mode=legacy-r2; '
            "current_binder=/synthetic/binder; previous_package_dir=/synthetic/previous; "
            "fail() { exit 97; }; "
            'docker() { printf "DOCKER\\0"; printf "%s\\0" "$@"; printf "END\\0"; }; '
            'bash() { if [[ "$1" == ./scripts/ubuntu-deploy.sh ]]; then '
            'printf "NESTED\\0%s\\0END\\0" "$2"; fi; }; '
            + tail,
            "rollback-source-check",
            current.as_posix(),
            previous.as_posix(),
        ],
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    tokens = result.stdout.decode().rstrip("\0").split("\0")
    # Represent captured Linux path tokens using the local Path flavour for
    # comparison with the portable Python plan. Flags/order stay untouched.
    tokens = [str(Path(t)) if t.startswith(current.as_posix()) else t for t in tokens]
    records = []
    while tokens:
        end = tokens.index("END")
        records.append(tokens[:end])
        tokens = tokens[end + 1 :]
    assert [r[0] for r in records] == ["DOCKER", "DOCKER", "NESTED", "NESTED", "NESTED"]
    assert [r[1] for r in records[2:]] == ["deploy", "status", "validate"]
    return records[0][1:], records[1][1:]


def expected(current, previous, failure, barriers=None):
    kill, down = source_tail(current, previous)
    host = fixture._profile_b_preflight_steps(current)[:4]
    steps = [*host, {"argv": kill}, {"argv": down}]
    if failure == "rollback-kill-switch":
        return steps[:5]
    if failure == "rollback-down":
        return steps
    nested = fixture._profile_b_preflight_steps(previous)
    steps.extend(nested)
    steps.extend(
        fixture._docker_load_steps(previous, fail_at_first=failure == "rollback-nested-deploy-load")
    )
    if failure == "rollback-nested-deploy-load":
        return steps
    steps.extend(fixture._loaded_image_inspection_steps(previous))
    steps.append(fixture._compose_up_step(previous, guarded=True))
    if failure == "rollback-nested-deploy-up":
        return steps
    steps.extend(nested)
    steps.append({"argv": fixture._compose_prefix(previous) + ["ps", "-a"]})
    if failure == "rollback-nested-status":
        return steps
    steps.extend(nested)
    if failure == "rollback-nested-validate":
        steps.extend(fixture._loaded_image_inspection_steps(previous))
        steps.extend(
            [
                {"argv": fixture._validate_compose_prefix(previous) + ["config", "--quiet"]},
                {"argv": fixture._validate_compose_prefix(previous) + ["ps", "-a"]},
            ]
        )
    else:
        steps.extend(fixture._ubuntu_validate_docker_steps(previous))
        # Empty-db cleanup/up/run/cleanup follows the real runtime validator.
        # Its unchanged tail is checked separately against the original helper.
    return steps


@pytest.mark.parametrize(
    "failure",
    [
        "rollback-kill-switch",
        "rollback-down",
        "rollback-nested-deploy-load",
        "rollback-nested-deploy-up",
        "rollback-nested-status",
        "rollback-nested-validate",
    ],
)
def test_rollback_failure_phase_order_and_strict_first_boundary(tmp_path, failure):
    current, previous = packages(tmp_path)
    plan = fixture._l5_rollback_plan(current, previous, failure_case=failure)
    source_steps = expected(current, previous, failure)
    assert [s["argv"] for s in plan] == [s["argv"] for s in source_steps]
    assert plan[-1]["exit_code"] == 1
    contract = {"schema": PLAN_SCHEMA, "steps": plan}
    kill, down = source_tail(current, previous)
    hit = resolve_response(contract, kill, 4)
    assert hit["denied"] is False and hit["exit_code"] == (
        1 if failure == "rollback-kill-switch" else 0
    )
    for wrong in (["compose", "version"], [*kill, "--illegal"], down):
        rejected = resolve_response(contract, wrong, 4)
        assert rejected["denied"] is True and rejected["exit_code"] == DENIED_EXIT
    # Reproduce the actual baseline mistake: full current preflight before kill.
    old = {
        "schema": PLAN_SCHEMA,
        "steps": [*fixture._profile_b_preflight_steps(current), *plan[4:]],
    }
    rejected = resolve_response(old, kill, 4)
    assert rejected["denied"] is True and rejected["exit_code"] == DENIED_EXIT


def test_full_rollback_keeps_three_nested_preflights(tmp_path):
    current, previous = packages(tmp_path)
    barriers = {
        role: {"socket": "/synthetic/" + role, "event": role}
        for role in ("deploy", "status", "validate")
    }
    plan = fixture._l5_rollback_success_plan(current, previous, barriers=barriers)
    source_steps = expected(current, previous, None)
    assert [s["argv"] for s in plan[:-4]] == [s["argv"] for s in source_steps]
    nested = fixture._profile_b_preflight_steps(previous)
    starts = [i for i, s in enumerate(plan) if s["argv"] == nested[1]["argv"]]
    assert len(starts) == 6  # two host render calls per deploy/status/validate
    for i in starts[::2]:
        assert plan[i - 1 : i + 6] == nested
    assert [s["barrier"] for s in plan if "barrier" in s] == list(barriers.values())
    kill, _down = source_tail(current, previous)
    assert resolve_response({"schema": PLAN_SCHEMA, "steps": plan}, kill, 4)["denied"] is False


def test_digest_rejection_plan_stops_after_four_host_calls(tmp_path):
    current, previous = packages(tmp_path)
    source_tail(current, previous)
    # Obtain the actual assignment from the original business case, without
    # executing its SQL/guard/process/receipt code or changing any assertion.
    import ast

    tree = ast.parse(Path(fixture.__file__).read_text(encoding="utf-8"))
    case = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef)
        and n.name == "test_l5_rollback_rejects_previous_manifest_jar_digest_before_down"
    )
    assignment = next(
        n
        for n in case.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "steps" for t in n.targets)
    )
    namespace = {**fixture.__dict__, "current_root": current}
    exec(
        compile(ast.Module(body=[assignment], type_ignores=[]), "digest-plan-assignment", "exec"),
        namespace,
    )
    steps = namespace["steps"]
    assert steps == fixture._profile_b_preflight_steps(current)[:4] and len(steps) == 4
    kill, _down = source_tail(current, previous)
    rejected = resolve_response({"schema": PLAN_SCHEMA, "steps": steps}, kill, 4)
    assert rejected["denied"] is True and rejected["exit_code"] == DENIED_EXIT
