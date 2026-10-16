"""Default after-validator and source recovery, with explicit external facts."""

import copy
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError
from runtime_release.config import RUNTIME_ROLE_NAMES
from runtime_release.operations import OperationPlan, SubprocessActionAdapter
import test_schema_transition as transitions

transition_case = transitions.transition_case

IMAGE_CHECK = {
    "Test": ["CMD", "/check"],
    "Interval": 30_000_000_000,
    "Timeout": 5_000_000_000,
    "StartPeriod": 0,
    "StartInterval": 0,
    "Retries": 3,
}


def default_validator(
    root,
    monkeypatch,
    *,
    declared=None,
    image_check=IMAGE_CHECK,
    actual_check=IMAGE_CHECK,
    status="healthy",
    mutation=None,
    escaped_mysql=False,
):
    root.mkdir(parents=True, exist_ok=True)
    if not (root / ".env").exists():
        (root / ".env").write_text("COMPOSE_PROJECT_NAME=synthetic\n")
    if not (root / "docker-compose.yml").exists():
        (root / "docker-compose.yml").write_text("services: {}\n")
    for file in [root / ".env", root / "docker-compose.yml"]:
        file.chmod(0o600)
    (root / "offline-images").mkdir(exist_ok=True)
    services = {role: {"image": "synthetic/" + role} for role in RUNTIME_ROLE_NAMES}
    if declared is not None:
        services["guacd"]["healthcheck"] = copy.deepcopy(declared)
    if escaped_mysql:
        for role in ("app-mysql", "gateway-db", "guac-db"):
            services[role]["healthcheck"] = {
                "test": ["CMD-SHELL", "probe $$(printf public) $$$$"]
            }
    manifest = [
        {"image": service["image"], "image_id": "sha256:" + f"{i + 1:064x}"}
        for i, service in enumerate(services.values())
    ]
    (root / "offline-images/MANIFEST.json").write_text(json.dumps(manifest))
    image_ids = {x["image"]: x["image_id"] for x in manifest}
    cids = {role: f"{i + 101:064x}" for i, role in enumerate(RUNTIME_ROLE_NAMES)}
    objects, images = {}, {}
    for role, service in services.items():
        config = {"Entrypoint": ["/entry"], "Cmd": ["serve"]}
        if role == "guacd" and image_check is not None:
            config["Healthcheck"] = copy.deepcopy(image_check)
        images[service["image"]] = {"Id": image_ids[service["image"]], "Config": config}
        actual = {
            "Entrypoint": ["/entry"],
            "Cmd": ["serve"],
            "Labels": {
                "com.docker.compose.project": "synthetic",
                "com.docker.compose.service": role,
            },
        }
        state = {"Status": "running", "Running": True}
        if escaped_mysql and role in ("app-mysql", "gateway-db", "guac-db"):
            actual["Healthcheck"] = {"Test": ["CMD-SHELL", "probe $(printf public) $$"]}
            state["Health"] = {"Status": "healthy"}
        if role == "guacd":
            if actual_check is not None:
                actual["Healthcheck"] = copy.deepcopy(actual_check)
            if status is not None:
                state["Health"] = {"Status": status}
        objects[cids[role]] = {
            "Id": cids[role],
            "Image": image_ids[service["image"]],
            "Config": actual,
            "State": state,
        }
    guacd = objects[cids["guacd"]]
    if mutation == "image-id":
        images[services["guacd"]["image"]]["Id"] = "sha256:" + "f" * 64
    if mutation == "project":
        guacd["Config"]["Labels"]["com.docker.compose.project"] = "foreign"
    if mutation == "command":
        guacd["Config"]["Cmd"] = ["unexpected"]
    rendered = {"services": services, "volumes": {"data": {"name": "synthetic-data"}}}
    monkeypatch.setattr(
        "runtime_release.material.verify_release", lambda *_, **__: NS()
    )
    monkeypatch.setattr(
        "runtime_release.config.SubprocessComposeRenderer.render_json",
        lambda *_, **__: rendered,
    )
    monkeypatch.setattr(
        "runtime_release.config.validate_rendered_runtime_secrets", lambda *_: None
    )
    original_run = __import__("subprocess").run
    calls = []

    def run(argv, **kwargs):
        argv = list(map(str, argv))
        if argv[0] == str(root / "scripts/fe012-21-contract-preflight.sh"):
            role = kwargs["env"]["FE012_21_HOST_ROLE"]
            return NS(
                returncode=0,
                stdout=f"FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE={role}\n".encode(),
                stderr=b"",
            )
        if argv[0] != "docker":
            return original_run(argv, **kwargs)
        calls.append(argv)
        if argv[1:3] == ["image", "inspect"]:
            if "--format" in argv:
                body = image_ids[argv[-1]] + "\n"
            else:
                body = json.dumps([images[argv[-1]]])
        elif argv[1:3] == ["volume", "inspect"]:
            body = "synthetic-data\n"
        elif argv[1] == "ps":
            body = cids[argv[-1].rsplit("=", 1)[-1]] + "\n"
        elif argv[1] == "inspect":
            body = json.dumps([objects[argv[-1]]])
        else:
            raise AssertionError("UNEXPECTED_DOCKER_EFFECT")
        return NS(returncode=0, stdout=body, stderr="")

    monkeypatch.setattr("runtime_release.operations.subprocess.run", run)
    adapter = SubprocessActionAdapter(
        root=root, project="synthetic", control_script=root / "control.sh"
    )
    plan = OperationPlan(
        "00000000-0000-4000-8000-000000000001",
        "deploy",
        "synthetic",
        "synthetic",
        "base",
        version_root=str(root),
        source_commit="a" * 40,
    )
    return NS(adapter=adapter, plan=plan, calls=calls)


CASES = [
    ("image-inherited", None, IMAGE_CHECK, IMAGE_CHECK, "healthy", None, True),
    (
        "test-override",
        {"test": ["CMD-SHELL", "echo ok"]},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "echo ok"]},
        "healthy",
        None,
        True,
    ),
    (
        "interval-only",
        {"interval": "1m0s"},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Interval": 60_000_000_000},
        "healthy",
        None,
        True,
    ),
    (
        "zero-inherits",
        {"interval": "0s", "retries": 0},
        IMAGE_CHECK,
        IMAGE_CHECK,
        "healthy",
        None,
        True,
    ),
    (
        "disable",
        {"disable": True},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["NONE"]},
        None,
        None,
        True,
    ),
    (
        "test-none",
        {"test": ["NONE"]},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["NONE"]},
        None,
        None,
        True,
    ),
    ("no-probe", None, None, None, None, None, True),
    ("starting", None, IMAGE_CHECK, IMAGE_CHECK, "starting", None, False),
    ("unhealthy", None, IMAGE_CHECK, IMAGE_CHECK, "unhealthy", None, False),
    ("missing-status", None, IMAGE_CHECK, IMAGE_CHECK, None, None, False),
    (
        "test-drift",
        None,
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD", "different"]},
        "healthy",
        None,
        False,
    ),
    (
        "interval-drift",
        None,
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Interval": 1},
        "healthy",
        None,
        False,
    ),
    ("invalid-test", None, {"Test": False}, None, None, None, False),
    ("image-mismatch", None, IMAGE_CHECK, IMAGE_CHECK, "healthy", "image-id", False),
    ("project-mismatch", None, IMAGE_CHECK, IMAGE_CHECK, "healthy", "project", False),
    ("command-mismatch", None, IMAGE_CHECK, IMAGE_CHECK, "healthy", "command", False),
    (
        "disabled-but-probe-survives",
        {"disable": True},
        IMAGE_CHECK,
        IMAGE_CHECK,
        "healthy",
        None,
        False,
    ),
]


CASES += [
    (
        "string-override",
        {"test": "echo ok"},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "echo ok"]},
        "healthy",
        None,
        True,
    ),
    ("invalid-status", None, IMAGE_CHECK, IMAGE_CHECK, "invalid", None, False),
    (
        "invalid-disabled-test",
        {"disable": True, "test": {}},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["NONE"]},
        None,
        None,
        False,
    ),
]


CASES += [
    (
        "serialized-array",
        {"test": ["CMD-SHELL", "probe $$(printf public) $${VAR} $$$$"]},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "probe $(printf public) ${VAR} $$"]},
        "healthy",
        None,
        True,
    ),
    (
        "serialized-string",
        {"test": "ordinary-expanded $$(printf public)"},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "ordinary-expanded $(printf public)"]},
        "healthy",
        None,
        True,
    ),
    (
        "literal-double-dollar",
        {"test": ["CMD-SHELL", "probe $$$$"]},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "probe $$"]},
        "healthy",
        None,
        True,
    ),
    (
        "reject-double-decode",
        {"test": ["CMD-SHELL", "probe $$$$"]},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "probe $"]},
        "healthy",
        None,
        False,
    ),
    (
        "reject-both-sides-decode",
        {"test": ["CMD-SHELL", "probe $$$$"]},
        IMAGE_CHECK,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "probe $$$$"]},
        "healthy",
        None,
        False,
    ),
    (
        "image-raw-dollar-inherited",
        None,
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "probe $$"]},
        {**IMAGE_CHECK, "Test": ["CMD-SHELL", "probe $$"]},
        "healthy",
        None,
        True,
    ),
]


@pytest.mark.parametrize(
    "name,declared,image,actual,status,mutation,passed",
    CASES,
    ids=[x[0] for x in CASES],
)
def test_default_after_adapter_effective_health(
    tmp_path, monkeypatch, name, declared, image, actual, status, mutation, passed
):
    c = default_validator(
        tmp_path / "source",
        monkeypatch,
        declared=declared,
        image_check=image,
        actual_check=actual,
        status=status,
        mutation=mutation,
    )
    result = c.adapter.validate_deployment(c.plan, "after")
    assert (result.status == "PASS") is passed, (name, result.code)
    assert all(x[1] in ["image", "volume", "ps", "inspect"] for x in c.calls)


@pytest.mark.skipif(
    os.name != "posix", reason="Source native parent/lock joining requires Linux"
)
@pytest.mark.parametrize(
    "cid_drift", [False, True], ids=["healthy-image-inherited", "original-cid-drift"]
)
def test_source_restore_actual_after_then_original_native_enable_boundary(
    transition_case, monkeypatch, cid_drift
):
    c = transition_case
    d = json.loads(c.state.read_text())
    d["fail_backup"] = True
    c.state.write_text(json.dumps(d))
    c.execute()
    assert (
        c.context["status"] == "UNKNOWN" and json.loads(c.state.read_text())["ddl"] == 0
    )
    # Mirror the already confirmed writers-restored phase; it may not be reissued.
    d = json.loads(c.state.read_text())
    d.update(up=True, stopped=False)
    c.state.write_text(json.dumps(d))
    c.context["schema_effects"]["source-restore-writers"] = {
        "state": "CONFIRMED",
        "intent": c.context["schema_source_baseline"]["writers"],
        "receipt": {"source_restored": True},
    }

    def forbidden(*_):
        raise AssertionError("MUST_NOT_RESTART_CONFIRMED_WRITERS")

    monkeypatch.setattr(transitions.NativeHarness, "restore_source_writers", forbidden)
    original_confirm = transitions.NativeHarness.confirm_source_writers
    confirms = []

    def confirm(self, baseline):
        confirms.append(True)
        if cid_drift:
            raise ReleaseError("SCHEMA_SOURCE_WRITER_IDENTITY_CHANGED")
        return original_confirm(self, baseline)

    monkeypatch.setattr(transitions.NativeHarness, "confirm_source_writers", confirm)
    actual = default_validator(c.old.root, monkeypatch, escaped_mysql=True)
    monkeypatch.setattr(
        c.old, "validate_deployment", actual.adapter.validate_deployment
    )
    c.execute(restore_source=True)
    assert confirms
    state = json.loads(c.state.read_text())
    if cid_drift:
        assert c.context["status"] == "UNKNOWN" and state["control_calls"] == [
            "disable"
        ]
    else:
        assert c.context["status"] == "ABORTED_SOURCE_RESTORED", c.context.get("detail")
        assert (
            state["control_calls"] == ["disable", "enable"] and state["enabled"] is True
        )
        assert (
            c.context["schema_effects"]["source-restore-enable"]["receipt"]["code"]
            == "ENABLE_CONFIRMED"
        )
    assert state["ddl"] == 0 and c.context["plan"]["version_root"] == str(c.new.root)


@pytest.mark.parametrize("case", ["inherit", "disable", "override", "interval"])
def test_effective_health_matches_actual_daemon_create_metadata(case):
    from runtime_release.operations import (
        _effective_healthcheck,
        _normalized_healthcheck,
    )

    path = os.environ.get("C2_HEALTH_METADATA_FIXTURE")
    if not path:
        pytest.skip(
            "Exact daemon metadata fixture is provided by the isolated Linux run"
        )
    records = json.loads(Path(path).read_text())
    row = next(x for x in records if x["case"] == case)
    assert row["image_id"] == row["container_image_id"]
    assert _effective_healthcheck(
        row["service"], row["image_config"]
    ) == _normalized_healthcheck(row["container_healthcheck"])
