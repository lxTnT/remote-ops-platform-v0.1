"""Shared publication seams, real Linux processes; only external IO is synthetic."""

import json
import io
import os
import subprocess
import sys
import unittest
import tempfile
import pytest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
import test_runtime_release_deploy_control_scope as owner_fixture  # noqa: E402
import test_runtime_release_public_chain as public_fixture  # noqa: E402
from runtime_release import application, config, operations  # noqa: E402
from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.core import ReleaseError, atomic_write, canonical_bytes, sha256  # noqa: E402
from runtime_release.onboarding import RuntimeApplicationConfigWorkflow  # noqa: E402
from runtime_release.operations import FakeActionAdapter, OperationPlan, SubprocessActionAdapter  # noqa: E402
from test_fe013d_vertical_slice import (  # noqa: E402
    prepared_package as prepared_bridge,
    test_real_runtime_application_three_phase_config_chain as check_workflow_bridge,
)


def snapshot(app, op):
    paths = [
        app.store.pointer_path,
        app.store.active_selection_path,
        app.registry_root / "owner/current.json",
        app.registry_root / "owner" / f"owned-{op}.json",
        app.registry_root / "journal" / op / "effects.json",
    ]
    paths.extend((app.registry_root / "config-origins").glob("*.json"))
    return {
        str(p): (sha256(p.read_bytes()), p.stat().st_ino, p.stat().st_mtime_ns)
        if p.exists()
        else None
        for p in paths
    }


@unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "isolated root Linux required")
class SharedRecoveryTests(unittest.TestCase):
    @contextmanager
    def deploy(self):
        f = owner_fixture.DeployControlScopeTests("test_ordinary_owner_legal_new_process_resume")
        try:
            f.setUp()
            yield f
        finally:
            f.doCleanups()

    @contextmanager
    def configuration(self, controlled=False):
        f = public_fixture.PublicProductionChainTests(
            "test_new_material_public_configuration_and_deployment_commit"
        )
        try:
            f.setUp()
            f.deploy()
            if controlled:
                with f.enable_with_original_env_producer():
                    f.command("pve", "enable")
            payload = json.loads(f.snapshot.read_text())
            payload["values"] = config.parse_env((f.target / ".env").read_text())
            field = (
                "APP_PROXMOX_BACKGROUND_REFRESH_INTERVAL_SECONDS" if controlled else "APP_LOG_LEVEL"
            )
            payload["values"][field] = "20" if controlled else "DEBUG"
            f.snapshot.write_text(json.dumps(payload))
            target = "onboarding-11111111-1111-4111-8111-111111111111-active"
            f.command("config", "import", "--snapshot", str(f.snapshot), "--revision", target)
            path = f.root / "config-plan.json"
            f.command(
                "config",
                "plan",
                "--base-revision",
                "r1",
                "--target-revision",
                target,
                "--fields",
                field,
                "--output",
                str(path),
            )
            f.plan_payload = json.loads(path.read_text())
            f.plan = OperationPlan.from_value(f.plan_payload["operation_plan"])
            f.app.engine.high_lock_path = f.root / "high.lock"
            f.app.engine.control_lock_path = f.root / "control.lock"
            yield f
        finally:
            f.doCleanups()

    def pending(self, f, stage, *, flavor, soft=False):
        app = f.app
        plan = f.plan
        store_writer = app.store._writer
        writer = application.atomic_write
        journal_writer = operations.atomic_write
        effect = app.registry_root / "journal" / plan.operation_id / "effects.json"
        current_owner = app.registry_root / "owner/current.json"
        origin = app.registry_root / "config-origins" / (plan.target_revision + ".json")

        def fail():
            if soft:
                raise ReleaseError("SYNTHETIC_METADATA_IO")
            raise SystemExit(stage)

        def files(path, *args, **kwargs):
            if (
                stage == "owned-only"
                and path == current_owner
                or stage == "current-before-effects"
                and path == effect
                or stage == "origin-before"
                and path == origin
            ):
                fail()
            value = writer(path, *args, **kwargs)
            if (
                stage == "effects-before-flag"
                and path == effect
                or stage == "origin-after"
                and path == origin
            ):
                fail()
            return value

        def stored(path, *args, **kwargs):
            if path == app.store.pointer_path and stage == "pointer-before":
                fail()
            value = store_writer(path, *args, **kwargs)
            if (
                path == app.store.pointer_path
                and stage == "pointer-after"
                or path == app.store.active_selection_path
                and stage == "active-after"
            ):
                fail()
            return value

        def journal(path, raw, *args, **kwargs):
            if path == app.engine._journal_path(plan.operation_id):
                body = json.loads(raw)
                if stage == "flag-after" and body.get("effect_completed") is True:
                    fail()
                if stage == "terminal-before" and body.get("status") in {"COMPLETE", "COMMITTED"}:
                    fail()
            return journal_writer(path, raw, *args, **kwargs)

        try:
            app.store._writer = stored
            with (
                patch("runtime_release.application.atomic_write", side_effect=files),
                patch("runtime_release.operations.atomic_write", side_effect=journal),
            ):
                if soft:
                    self.assertEqual(
                        app.apply(f.plan_payload if flavor == "config" else plan)["status"],
                        "FINALIZATION_PENDING",
                    )
                else:
                    with self.assertRaises(SystemExit):
                        app.apply(f.plan_payload if flavor == "config" else plan)
        finally:
            app.store._writer = store_writer
        context = app.engine._read_journal(app.engine._journal_path(plan.operation_id))
        self.assertEqual(context["status"], "FINALIZATION_PENDING" if soft else "IN_PROGRESS")
        return context

    def child(self, f, *, flavor="deploy", entry="resume", history=False):
        payload = {
            "root": str(f.root),
            "registry": str(f.registry),
            "target": str(f.target),
            "op": f.plan.operation_id,
            "flavor": flavor,
            "entry": entry,
            "history": history,
        }
        if flavor == "deploy":
            payload.update(
                old=str(f.old), world={**f.world, "root": str(f.world["root"])}, actions=f.actions
            )
        else:
            payload["control"] = {
                "db_enabled": f.adapter.db_enabled,
                "env_enabled": f.adapter.env_enabled,
            }
        binding = f.root / "shared-resume.json"
        atomic_write(binding, canonical_bytes(payload), mode=0o600)
        p = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--child", str(binding)],
            capture_output=True,
            text=True,
            timeout=90,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        value = json.loads(p.stdout)
        self.assertNotEqual(value["pid"], os.getpid())
        if flavor == "deploy":
            self.assertEqual(value["actions"], f.actions)
        else:
            self.assertFalse(any(x in {"up", "disable", "enable"} for x in value["actions"]))
        print(json.dumps({"shared_recovery": flavor, "entry": entry, **value}, sort_keys=True))
        return value

    def test_deploy_metadata_crash_writers_and_active_claim(self):
        for stage in (
            "owned-only",
            "current-before-effects",
            "effects-before-flag",
            "flag-after",
            "pointer-before",
            "pointer-after",
            "terminal-before",
        ):
            with self.subTest(stage=stage), self.deploy() as f:
                self.pending(f, stage, flavor="deploy")
                if stage in {
                    "effects-before-flag",
                    "flag-after",
                    "pointer-before",
                    "pointer-after",
                }:
                    self.assertTrue(
                        (
                            f.app.registry_root / "journal" / f.plan.operation_id / "effects.json"
                        ).exists()
                    )
                before = snapshot(f.app, f.plan.operation_id)
                result = self.child(f)
                self.assertEqual(result["result"]["status"], "COMPLETE", result)
                self.assertEqual(result["current"], f.plan.target_revision)
                if stage in {"pointer-after", "terminal-before"}:
                    self.assertEqual(snapshot(f.app, f.plan.operation_id), before)
                elif stage in {"effects-before-flag", "flag-after", "pointer-before"}:
                    after = snapshot(f.app, f.plan.operation_id)
                    for p in before:
                        if p != str(f.app.store.pointer_path):
                            self.assertEqual(after[p], before[p])

    def test_deploy_active_writer_lost_flag_has_no_control_authority(self):
        with self.deploy() as f:
            context = self.pending(f, "active-after", flavor="deploy")
            self.assertFalse(context["external_effects_confirmed"])
            active = f.app.store.active_selection_path
            before = active.read_bytes()
            result = self.child(f)
            self.assertEqual(result["result"]["status"], "UNKNOWN")
            self.assertEqual(f.actions, ["disable", "up"])
            self.assertEqual(active.read_bytes(), before)
        # A metadata-only writer loss, after proven effects, can be claimed
        # without rewriting the already exact same-op selection.
        with self.deploy() as f:
            f.fake_old.db_enabled = False
            f.fake_old.admission = False
            f.fake_old.worker_state = "STOPPED"
            f.world.update(on=False, worker=False)
            context = self.pending(f, "active-after", flavor="deploy")
            self.assertTrue(context["external_effects_confirmed"] and context["effect_completed"])
            active = f.app.store.active_selection_path
            before = (active.read_bytes(), active.stat().st_ino, active.stat().st_mtime_ns)
            self.assertEqual(self.child(f)["result"]["status"], "COMPLETE")
            self.assertEqual(
                (active.read_bytes(), active.stat().st_ino, active.stat().st_mtime_ns), before
            )

    def test_foreign_active_and_current_reject_before_any_active_write(self):
        for drift in (
            "foreign-active",
            "third-current",
            "current-digest",
            "missing-base-proof",
            "journal-header",
        ):
            with self.subTest(drift=drift), self.deploy() as f:
                f._owner_pending("cas")
                if drift == "foreign-active":
                    f.app.store.write_active_selection(
                        {
                            "operation_id": "foreign",
                            "version_root": "/foreign",
                            "source_commit": "c" * 40,
                        }
                    )
                elif drift == "third-current":
                    revision = replace(f.app.store.read_revision("r2"), revision="r3")
                    f.app.store._write_immutable_revision(revision)
                    f.app.store.bootstrap(revision)
                elif drift == "current-digest":
                    pointer = json.loads(f.app.store.pointer_path.read_text())
                    pointer["config_digest"] = "0" * 64
                    atomic_write(f.app.store.pointer_path, canonical_bytes(pointer), mode=0o600)
                elif drift == "journal-header":
                    ctx = f.app.engine._read_journal(
                        f.app.engine._journal_path(f.plan.operation_id)
                    )
                    ctx["kind"] = "config"
                    with f.app.engine._operation_lock():
                        f.app.engine._write_journal(ctx)
                else:
                    ctx = f.app.engine._read_journal(
                        f.app.engine._journal_path(f.plan.operation_id)
                    )
                    proof = ctx.pop("base_active_selection")
                    raw = bytes.fromhex(proof["raw_hex"])
                    atomic_write(f.app.store.active_selection_path, raw, mode=0o600)
                    with f.app.engine._operation_lock():
                        f.app.engine._write_journal(ctx)
                before = snapshot(f.app, f.plan.operation_id)
                value = self.child(f)
                self.assertEqual(value["result"]["status"], "UNKNOWN", value)
                self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_action_unknown_and_historical_terminal_are_zero_replay(self):
        with self.deploy() as f:
            f.enable_unknown = True
            self.assertEqual(f.app.apply(f.plan)["status"], "UNKNOWN")
            self.assertEqual(self.child(f)["result"]["status"], "UNKNOWN")
        with self.deploy() as f:
            f.finish()
            revision = replace(f.app.store.read_revision("r2"), revision="r3")
            f.app.store._write_immutable_revision(revision)
            f.app.store.bootstrap(revision)
            f.app.store.write_active_selection(
                {"operation_id": "newer", "source_commit": "c" * 40, "version_root": "/newer"}
            )
            before = snapshot(f.app, f.plan.operation_id)
            result = self.child(f, history=True)
            self.assertEqual(result["result"]["status"], "COMPLETE")
            self.assertEqual(result["reads"], 0)
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_admission_is_persisted_before_disable(self):
        with self.deploy() as f:
            disable = f.fake_old.disable

            def checked(**kwargs):
                ctx = f.app.engine._read_journal(f.app.engine._journal_path(f.plan.operation_id))
                self.assertIs(ctx["admission_before"], True)
                self.assertIn("base_active_selection", ctx)
                self.assertIn("completion_base_owner", ctx)
                return disable(**kwargs)

            f.fake_old.disable = checked
            f.finish()

    def test_config_origin_and_pointer_writers_resume_real_public_apply(self):
        for stage in (
            "owned-only",
            "current-before-effects",
            "effects-before-flag",
            "origin-before",
            "origin-after",
            "flag-after",
            "pointer-before",
            "pointer-after",
            "terminal-before",
        ):
            with self.subTest(stage=stage), self.configuration() as f:
                before_active = snapshot(f.app, f.plan.operation_id)[
                    str(f.app.store.active_selection_path)
                ]
                context = self.pending(f, stage, flavor="config")
                self.assertIsNone(context["admission_before"])
                result = self.child(f, flavor="config")
                self.assertEqual(result["result"]["status"], "COMMITTED", result)
                origin = f.app.registry_root / "config-origins" / (f.plan.target_revision + ".json")
                self.assertTrue(origin.exists())
                self.assertEqual(
                    snapshot(f.app, f.plan.operation_id)[str(f.app.store.active_selection_path)],
                    before_active,
                )
                self.assertEqual(
                    f.app.store.read_active_selection()["config_revision_at_selection"], "r1"
                )

    def test_active_conditional_write_refuses_an_interleaved_foreign_writer(self):
        with self.deploy() as f:
            writer = f.app.store._writer
            foreign = canonical_bytes(
                {"operation_id": "foreign", "source_commit": "c" * 40, "version_root": "/foreign"}
            )

            def racing(path, raw, *args, **kwargs):
                if path == f.app.store.active_selection_path:
                    writer(path, foreign, mode=0o600)
                return writer(path, raw, *args, **kwargs)

            f.app.store._writer = racing
            self.assertEqual(f.app.apply(f.plan)["status"], "FINALIZATION_PENDING")
            f.app.store._writer = writer
            self.assertEqual(f.app.store.active_selection_path.read_bytes(), foreign)
            self.assertEqual(f.app.store.current().revision, "r1")
            self.assertEqual(f.actions, ["disable", "up"])

    def test_busy_lock_and_missing_admission_are_safe_stops(self):
        with self.deploy() as f:
            f._owner_pending("cas")
            before = snapshot(f.app, f.plan.operation_id)
            with f.app.engine._operation_lock():
                self.assertEqual(
                    self.child(f)["result"], {"status": "STOP", "code": "OPERATION_LOCK_BUSY"}
                )
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)
            ctx = f.app.engine._read_journal(f.app.engine._journal_path(f.plan.operation_id))
            ctx.pop("admission_before")
            with f.app.engine._operation_lock():
                f.app.engine._write_journal(ctx)
            self.assertEqual(self.child(f)["result"]["status"], "UNKNOWN")
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_recorded_pointer_publication_cannot_be_rolled_back_to_base(self):
        with self.deploy() as f:
            base = f.app.store.pointer_path.read_bytes()
            ctx = self.pending(f, "terminal-before", flavor="deploy")
            self.assertTrue(ctx["current_published"])
            self.assertEqual(ctx["phase"], "CONFIG_COMMITTED")
            atomic_write(f.app.store.pointer_path, base, mode=0o600)
            before = snapshot(f.app, f.plan.operation_id)
            first = self.child(f)
            self.assertEqual(first["result"]["detail"], "CURRENT_PUBLICATION_DRIFT")
            self.assertEqual(first["result"]["status"], "UNKNOWN")
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)
            # The failed readback must retain this progress when phase becomes UNKNOWN.
            self.assertEqual(self.child(f)["result"]["detail"], "CURRENT_PUBLICATION_DRIFT")
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_config_origin_owner_effects_drift_and_workflow_confirm(self):
        for drift in (
            "origin-conflict",
            "confirmed-origin-missing",
            "owner",
            "partial-owner",
            "effects",
        ):
            with self.subTest(drift=drift), self.configuration() as f:
                stage = (
                    "origin-before"
                    if drift == "origin-conflict"
                    else "current-before-effects"
                    if drift == "partial-owner"
                    else "pointer-before"
                )
                self.pending(f, stage, flavor="config", soft=True)
                origin = f.app.registry_root / "config-origins" / (f.plan.target_revision + ".json")
                if drift == "origin-conflict":
                    atomic_write(origin, canonical_bytes({"foreign": True}), mode=0o600)
                elif drift == "confirmed-origin-missing":
                    origin.unlink()
                elif drift in {"owner", "partial-owner"}:
                    path = f.app.registry_root / "owner/current.json"
                    payload = json.loads(path.read_text())
                    payload["trusted"] = False
                    atomic_write(path, canonical_bytes(payload), mode=0o600)
                else:
                    path = f.app.registry_root / "journal" / f.plan.operation_id / "effects.json"
                    payload = json.loads(path.read_text())
                    payload.pop("control_observation")
                    atomic_write(path, canonical_bytes(payload), mode=0o600)
                before = snapshot(f.app, f.plan.operation_id)
                result = self.child(f, flavor="config", entry="workflow-confirm")
                self.assertNotIn(result["result"]["status"], {"COMPLETE", "COMMITTED"}, result)
                self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_workflow_confirm_and_completed_config_history(self):
        with self.configuration() as f:
            # The real workflow consumes the actual config child created by
            # RuntimeApplication.apply, not a mock completion/verifier.
            original = f.app.store._writer

            def fail(path, *args, **kwargs):
                if path == f.app.store.pointer_path:
                    raise ReleaseError("SYNTHETIC_CAS_INTERRUPTED")
                return original(path, *args, **kwargs)

            f.app.store._writer = fail
            self.assertEqual(f.app.apply(f.plan_payload)["status"], "FINALIZATION_PENDING")
            f.app.store._writer = original
            self.assertEqual(
                self.child(f, flavor="config", entry="workflow-confirm")["result"]["status"],
                "COMMITTED",
            )
            data = json.loads(f.snapshot.read_text())
            data["values"] = config.parse_env((f.target / ".env").read_text())
            data["values"]["APP_LOG_LEVEL"] = "WARNING"
            f.snapshot.write_text(json.dumps(data))
            f.command("config", "import", "--snapshot", str(f.snapshot), "--revision", "later")
            next_plan = f.root / "later.json"
            f.command(
                "config",
                "plan",
                "--base-revision",
                f.plan.target_revision,
                "--target-revision",
                "later",
                "--fields",
                "APP_LOG_LEVEL",
                "--output",
                str(next_plan),
            )
            self.assertEqual(
                f.command("config", "apply", "--plan", str(next_plan))["status"], "COMMITTED"
            )
            before = snapshot(f.app, f.plan.operation_id)
            self.assertEqual(
                self.child(f, flavor="config", entry="workflow-confirm", history=True)["result"][
                    "status"
                ],
                "COMMITTED",
            )
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_required_config_control_proof_and_admission(self):
        with self.configuration(controlled=True) as f:
            disable = f.adapter.disable

            def checked(**kwargs):
                self.assertIs(
                    f.app.engine._read_journal(f.app.engine._journal_path(f.plan.operation_id))[
                        "admission_before"
                    ],
                    True,
                )
                return disable(**kwargs)

            f.adapter.disable = checked
            self.pending(f, "pointer-before", flavor="config")
            path = f.app.registry_root / "journal" / f.plan.operation_id / "effects.json"
            proof = json.loads(path.read_text())
            proof["control_observation"] = None
            atomic_write(path, canonical_bytes(proof), mode=0o600)
            before = snapshot(f.app, f.plan.operation_id)
            result = self.child(f, flavor="config")
            self.assertEqual(result["result"]["status"], "UNKNOWN")
            self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_engine_confirm_uses_the_same_in_progress_metadata_classification(self):
        with self.configuration() as f:
            self.pending(f, "pointer-before", flavor="config")
            self.assertTrue(
                f.app.engine.metadata_resume_candidate(
                    f.app.engine._read_journal(f.app.engine._journal_path(f.plan.operation_id))
                )
            )
            self.assertEqual(
                self.child(f, flavor="config", entry="engine-confirm")["result"]["status"],
                "COMMITTED",
            )

    def test_workflow_in_progress_writers_route_to_shared_proof(self):
        for stage in ("pointer-before", "terminal-before"):
            with self.subTest(stage=stage), self.configuration() as f:
                self.pending(f, stage, flavor="config")
                workflow = RuntimeApplicationConfigWorkflow(
                    application=f.app, catalog_path=f.root / "catalog"
                )
                op = "11111111-1111-4111-8111-111111111111"
                self.assertTrue(
                    workflow.current_config_evidence(
                        op,
                        formal_operation_id=f.plan.operation_id,
                        formal_plan_sha256=sha256(canonical_bytes(f.plan.as_dict())),
                    )
                )
                self.assertFalse(
                    workflow.current_config_evidence(
                        op, formal_operation_id=f.plan.operation_id, formal_plan_sha256="0" * 64
                    )
                )
                before = snapshot(f.app, f.plan.operation_id)
                value = self.child(f, flavor="config", entry="workflow-confirm")
                self.assertEqual(value["result"]["status"], "COMMITTED", value)
                self.assertEqual(value["result"]["formal_operation_id"], f.plan.operation_id)
                if stage == "terminal-before":
                    self.assertEqual(snapshot(f.app, f.plan.operation_id), before)

    def test_workflow_candidate_is_not_authority_and_is_strict(self):
        for drift in ("flag-false", "flag-int1", "phase", "owner"):
            with self.subTest(drift=drift), self.configuration() as f:
                self.pending(f, "pointer-before", flavor="config")
                ctx = f.app.engine._read_journal(f.app.engine._journal_path(f.plan.operation_id))
                if drift == "flag-false":
                    ctx["external_effects_confirmed"] = False
                elif drift == "flag-int1":
                    ctx["external_effects_confirmed"] = 1
                elif drift == "phase":
                    ctx["phase"] = "SERVICES_APPLIED"
                else:
                    p = f.app.registry_root / "owner/current.json"
                    data = json.loads(p.read_text())
                    data["trusted"] = False
                    atomic_write(p, canonical_bytes(data), mode=0o600)
                with f.app.engine._operation_lock():
                    f.app.engine._write_journal(ctx)
                workflow = RuntimeApplicationConfigWorkflow(
                    application=f.app, catalog_path=f.root / "catalog"
                )
                self.assertEqual(
                    workflow.current_config_evidence(
                        "11111111-1111-4111-8111-111111111111",
                        formal_operation_id=f.plan.operation_id,
                        formal_plan_sha256=sha256(canonical_bytes(f.plan.as_dict())),
                    ),
                    drift == "owner",
                )
                before = snapshot(f.app, f.plan.operation_id)
                journal = f.app.engine._journal_path(f.plan.operation_id)
                raw = journal.read_bytes()
                value = self.child(f, flavor="config", entry="workflow-confirm")
                self.assertNotIn(value["result"]["status"], {"COMMITTED", "COMPLETE"})
                self.assertEqual(snapshot(f.app, f.plan.operation_id), before)
                if drift != "owner":
                    self.assertEqual(journal.read_bytes(), raw)

    def test_workflow_refuses_a_real_unended_service_caller(self):
        with self.configuration() as f:
            children = []

            def runner(argv, *, intent_callback, **kwargs):
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        "import sys,time;sys.stdin.buffer.read(1);time.sleep(60)",
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                children.append(proc)
                intent_callback(
                    {
                        "pid": proc.pid,
                        "pid_starttime": operations._child_starttime(proc.pid),
                        "boot_id": operations._boot_id(),
                    }
                )
                proc.stdin.write(b"R")
                proc.stdin.flush()
                proc.stdin.close()
                # Deliberately contradictory external return: the original
                # caller is still alive. Real SDK intent/raw receipts record it.
                return subprocess.CompletedProcess(argv, 0, b"", b"")

            native = SubprocessActionAdapter(
                root=f.target,
                project=f.app.engine.project,
                control_script=f.target / "unused",
                service_runner=runner,
            )
            f.adapter.service_receipt_adapter = native
            f.adapter.up = lambda services, **kwargs: native.up(services, **kwargs)
            try:
                self.assertEqual(f.app.apply(f.plan_payload)["status"], "FINALIZATION_PENDING")
                self.assertFalse(f.app.engine.service_receipt_evidence(f.plan.operation_id))
                self.assertIsNone(children[0].poll())
                before = snapshot(f.app, f.plan.operation_id)
                value = self.child(f, flavor="config", entry="workflow-confirm")
                self.assertNotIn(value["result"]["status"], {"COMMITTED", "COMPLETE"})
                self.assertEqual(snapshot(f.app, f.plan.operation_id), before)
            finally:
                for proc in children:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(timeout=10)


def child(binding):
    d = json.loads(binding.read_text())
    root = Path(d["root"])
    target = Path(d["target"])
    case = None
    if d["flavor"] == "deploy":
        case = owner_fixture.DeployControlScopeTests("test_ordinary_owner_legal_new_process_resume")
        case.root, case.registry, case.target, case.old = (
            root,
            Path(d["registry"]),
            target,
            Path(d["old"]),
        )
        case.world = {**d["world"], "root": Path(d["world"]["root"])}
        case.actions = list(d["actions"])
        case.backend_overrides, case.worker_overrides = {}, None
        case.status_bad = case.gate_present = case.bad_drain = case.enable_unknown = False
        case.control_reads = 0
        app = RuntimeApplication(
            case.registry, "synthetic", target, material_verifier=case.material
        )
        case.app = app
        native = SubprocessActionAdapter(
            root=target,
            project="synthetic",
            control_script=target / "unused",
            scoped_on_observer=app._observe_rc5_on,
        )
        native._control, native.validate_deployment = case.control_io, case.deployment_io
        app._build_adapter = lambda root=None: (native, "synthetic")
        case._patch_external_io()
        app._ensure_runtime()
        case.plan = OperationPlan.from_value(
            app.engine._read_journal(app.engine._journal_path(d["op"]))["plan"]
        )
    else:
        adapter = FakeActionAdapter(**d["control"])
        app = RuntimeApplication(Path(d["registry"]), "synthetic", target, adapter=adapter)
    app.engine.high_lock_path, app.engine.control_lock_path = (
        root / "high.lock",
        root / "control.lock",
    )
    try:
        try:
            result = (
                RuntimeApplicationConfigWorkflow(
                    application=app, catalog_path=root / "catalog"
                ).confirm(operation_id=d["op"], generation=0)
                if d["entry"] == "workflow-confirm"
                else app.engine.confirm_config(d["op"]).as_dict()
                if d["entry"] == "engine-confirm"
                else app.resume(d["op"])
            )
        except ReleaseError as exc:
            result = {"status": "STOP", "code": exc.code}
        print(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "result": result,
                    "current": app.store.current().revision,
                    "actions": case.actions if case else adapter.calls,
                    "reads": case.control_reads if case else 0,
                },
                sort_keys=True,
            )
        )
    finally:
        if case:
            case.doCleanups()


@pytest.fixture
def bridge_package(tmp_path, monkeypatch):
    yield from prepared_bridge.__wrapped__(tmp_path, monkeypatch)


def test_shared_workflow_apply_three_phase_bridge(bridge_package):
    from runtime_release import c2_producer
    from test_fe013d_policy_cli_integration import _PolicyReader, _PolicyRenderer

    selected = bridge_package.store.read_active_selection() or {
        "version_root": bridge_package.revision.source.version_root,
        "source_commit": bridge_package.revision.source.source_commit,
        "config_revision_at_selection": bridge_package.revision.revision,
        "operation_id": "00000000-0000-4000-8000-000000000000",
        "previous_version_root": None,
    }
    selected.update(
        environment_ref="synthetic", project=bridge_package.revision.values["COMPOSE_PROJECT_NAME"]
    )
    bridge_package.store.write_active_selection(selected)

    def attach(package, reader):
        reader.root = package.root
        observed = _PolicyReader(reader, package.root)
        observed.source_commit = package.revision.source.source_commit

        def factory(root, project, **kwargs):
            assert Path(root) == package.root and project == "synthetic"
            return observed

        package.test_monkeypatch.setattr(c2_producer, "DockerSourceReader", factory)

    with (
        patch("test_fe013d_vertical_slice._OnboardingRenderer", _PolicyRenderer),
        patch("test_fe013d_vertical_slice._attach_source_reader", attach),
    ):
        check_workflow_bridge(bridge_package)
    origins = list((bridge_package.registry / "synthetic/config-origins").glob("onboarding-*.json"))
    assert len(origins) == 3


class TerminalIdentityTests(unittest.TestCase):
    def test_public_app_and_cli_bind_terminal_header_before_historical_return(self):
        from runtime_release.cli import main

        for kind, status in [("deploy", "COMPLETE"), ("config", "COMMITTED")]:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                registry = root / "registry"
                registry.mkdir(mode=0o700)
                scope = registry / "synthetic"
                scope.mkdir(mode=0o700)
                version = root / "old-version"
                version.mkdir(mode=0o700)
                (version / "VERSION.json").write_text("{}")
                (version / "SOURCE-COMMIT.txt").write_text("a" * 40)
                (version / ".env").write_text(
                    "COMPOSE_PROJECT_NAME=synthetic\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false\n"
                )
                requested = "11111111-1111-4111-8111-111111111111"
                foreign = "22222222-2222-4222-8222-222222222222"
                pending = "33333333-3333-4333-8333-333333333333"
                journal = scope / "journal"
                journal.mkdir(mode=0o700)
                plan = OperationPlan(
                    requested,
                    kind,
                    "synthetic",
                    "synthetic",
                    "r1",
                    version_root=str(version),
                    source_commit="a" * 40,
                )
                history = {
                    "version": 1,
                    "operation_id": requested,
                    "kind": kind,
                    "environment": "synthetic",
                    "status": status,
                    "phase": status,
                    "plan": plan.as_dict(),
                    "target_revision": "r1",
                }
                path = journal / (requested + ".json")
                path.write_bytes(canonical_bytes(history))
                path.chmod(0o600)
                # This is persisted synthetic input, not a new live deployment.
                # A later config/selection and another pending op must not make
                # matching history consult live ownership or pending guards.
                later = root / "later-version"
                later.mkdir(mode=0o700)
                later_values = config.parse_env(owner_fixture.actual_env_text(control="false"))
                later_values["COMPOSE_PROJECT_NAME"] = "synthetic"
                later_env = "".join(f"{key}={later_values[key]}\n" for key in sorted(later_values))
                (later / ".env").write_text(later_env)
                (later / ".env").chmod(0o600)
                later_revision = config.ConfigRevision.from_draft(
                    "later",
                    config.import_actual(
                        later_env,
                        environment="synthetic",
                        source=config.SourceIdentity(str(later), "b" * 40, "c" * 64),
                        role_values=owner_fixture.role_snapshots(actual=True),
                    ),
                )
                (scope / "revisions").mkdir(mode=0o700)
                (scope / "revisions/later.json").write_bytes(
                    canonical_bytes(later_revision.to_mapping())
                )
                (scope / "current-config.json").write_bytes(
                    canonical_bytes(
                        {
                            "schema_version": config.CONFIG_SCHEMA_VERSION,
                            "environment": "synthetic",
                            "revision": "later",
                            "config_digest": later_revision.config_digest,
                        }
                    )
                )
                (scope / "active-deployment.json").write_bytes(
                    canonical_bytes(
                        {
                            "environment_ref": "synthetic",
                            "project": "synthetic",
                            "version_root": str(root / "later-version"),
                            "source_commit": "b" * 40,
                            "config_revision_at_selection": "later",
                            "operation_id": foreign,
                        }
                    )
                )
                (journal / (pending + ".json")).write_bytes(
                    canonical_bytes(
                        {
                            "operation_id": pending,
                            "kind": "config",
                            "status": "UNKNOWN",
                            "phase": "UNKNOWN",
                        }
                    )
                )
                owner = scope / "owner"
                owner.mkdir(mode=0o700)
                (owner / "current.json").write_bytes(
                    canonical_bytes({"synthetic_untrusted_live_owner": True})
                )
                for p in scope.rglob("*.json"):
                    p.chmod(0o600)
                adapters = []

                def factory(**kwargs):
                    adapter = FakeActionAdapter()
                    adapters.append(adapter)
                    app = RuntimeApplication(
                        **kwargs,
                        adapter=adapter,
                        material_verifier=lambda root, **kw: SimpleNamespace(
                            layout=SimpleNamespace(root=root, source_commit="a" * 40),
                            version_record={},
                        ),
                    )
                    app.engine.high_lock_path = root / "high.lock"
                    app.engine.control_lock_path = root / "control.lock"
                    return app

                def state():
                    return {
                        str(p.relative_to(scope)): p.read_bytes()
                        for p in scope.rglob("*")
                        if p.is_file()
                    }

                argv = [
                    "--registry-root",
                    str(registry),
                    "--environment",
                    "synthetic",
                    "--version-directory",
                    str(version),
                    "deploy",
                    "resume",
                    "--operation-id",
                    requested,
                ]
                before = state()
                app = factory(registry_root=registry, environment="synthetic", version_root=version)
                actual = app.resume(requested)
                self.assertEqual((actual["operation_id"], actual["status"]), (requested, status))
                self.assertEqual(actual["actual"], {})
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(
                    main(argv, application_factory=factory, stdout=out, stderr=err),
                    0,
                    err.getvalue(),
                )
                self.assertEqual(json.loads(out.getvalue())["operation_id"], requested)
                self.assertEqual(state(), before)
                mismatched = {**history, "operation_id": foreign}
                path.write_bytes(canonical_bytes(mismatched))
                before = state()
                app = factory(registry_root=registry, environment="synthetic", version_root=version)
                with self.assertRaisesRegex(ReleaseError, "OPERATION_ID_MISMATCH"):
                    app.resume(requested)
                out, err = io.StringIO(), io.StringIO()
                code = main(argv, application_factory=factory, stdout=out, stderr=err)
                self.assertNotEqual(code, 0)
                self.assertIn("OPERATION_ID_MISMATCH", out.getvalue() + err.getvalue())
                self.assertEqual(state(), before)
                self.assertTrue(all(not a.calls for a in adapters))
                print(
                    json.dumps(
                        {
                            "terminal_kind": kind,
                            "terminal_status": status,
                            "matching_app_cli": "HISTORICAL_ORIGINAL_ID",
                            "wrong_header_app": "OPERATION_ID_MISMATCH",
                            "wrong_header_cli_exit": code,
                            "adapter_calls": 0,
                            "metadata_writes": 0,
                            "directory_fsync_shim": False,
                        }
                    )
                )


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--child":
    child(Path(sys.argv[2]))
