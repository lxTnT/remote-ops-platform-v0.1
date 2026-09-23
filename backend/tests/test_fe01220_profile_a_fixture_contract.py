"""Local checks for the two corrected Profile A test fixtures.

The Linux reader and controlled Bash entrypoint are exercised in isolated L2/L4.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from fixtures.fe01220_isolated.docker_adapter import PLAN_SCHEMA, resolve_response
from test_fe01220_linux_entrypoints import (
    HEX64_PATTERN,
    UUID_PATTERN,
    _admin_step,
    _compose_prefix,
    _control_steps,
)

TEST_SOURCE = Path(__file__).with_name("test_fe01220_linux_entrypoints.py")
SYNTHETIC_UUID = "11111111-2222-4333-8444-555555555555"


def _test_function(name: str) -> ast.FunctionDef:
    nodes = [
        node
        for node in ast.parse(TEST_SOURCE.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    assert len(nodes) == 1
    return nodes[0]


def _calls(function: ast.FunctionDef, method: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == method
    ]


def _concrete_argv(patterns: list[object]) -> list[str]:
    result = []
    for item in patterns:
        if isinstance(item, str):
            result.append(item)
            continue
        assert isinstance(item, dict) and set(item) == {"regex"}
        pattern = item["regex"]
        concrete = (
            pattern.replace(UUID_PATTERN, SYNTHETIC_UUID)
            .replace(HEX64_PATTERN, "a" * 64)
            .replace(r"\.", ".")
            .replace("[0-9]+", "123")
        )
        assert re.fullmatch(pattern, concrete)
        result.append(concrete)
    return result


def _actual_disable_plan(package: Path) -> list[dict[str, object]]:
    function = _test_function(
        "test_l4_disable_applies_fence_without_platform_health_or_worker_identity"
    )
    begin = next(
        index
        for index, node in enumerate(function.body)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "steps" for target in node.targets)
    )
    end = next(
        index
        for index, node in enumerate(function.body)
        if index > begin
        and isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "_install_docker_plan"
    )
    module = ast.fix_missing_locations(ast.Module(body=function.body[begin:end], type_ignores=[]))
    scope = {
        "package_root": package,
        "_control_steps": _control_steps,
        "_admin_step": _admin_step,
    }
    exec(compile(module, str(TEST_SOURCE), "exec"), scope)
    return scope["steps"]


def test_open_inode_positive_fixture_retains_one_link_and_negative_unlinks():
    positive = _test_function("test_l2_real_trusted_reader_keeps_open_inode_after_path_replacement")
    negative = _test_function("test_l2_real_trusted_reader_rejects_unlinked_open_inode")
    renames = _calls(positive, "rename")
    assert len(renames) == 1
    assert ast.unparse(renames[0].func.value) == "env_path"
    assert ast.unparse(renames[0].args[0]) == "saved_original"
    assert not any(
        ast.unparse(call.func.value) == "env_path" for call in _calls(positive, "unlink")
    )
    assert any(ast.unparse(call.func.value) == "env_path" for call in _calls(negative, "unlink"))
    assert _calls(positive, "symlink_to") and _calls(negative, "symlink_to")


def test_worker_unknown_fixture_matches_actual_adapter_steps():
    package = Path("/synthetic/profile-a-package")
    steps = _actual_disable_plan(package)
    plan = {"schema": PLAN_SCHEMA, "steps": steps}
    for index, kind, kwargs in (
        (4, "inspect", {"mode": "schema"}),
        (5, "apply", {}),
    ):
        expected = _admin_step(
            package,
            kind,
            worker_id="UNKNOWN",
            worker_env_state="UNKNOWN",
            **kwargs,
        )
        actual_argv = _concrete_argv(expected["argv"])
        response = resolve_response(plan, actual_argv, index)
        assert not response["denied"]
        assert response["exit_code"] == 0
        assert steps[index]["argv"] == expected["argv"]
    assert steps[5]["stdout"].splitlines() == [
        "RESULT: PASS",
        "CODE: CONTROL_CHANGED",
        "FENCE_STATE: CONFIRMED_FALSE",
        "DRAIN_STATE: NOT_ATTEMPTED",
    ]
    assert steps[3]["argv"] == _compose_prefix(package) + [
        "ps",
        "-aq",
        "proxmox-refresh-worker",
    ]
