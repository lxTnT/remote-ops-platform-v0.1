"""Public commands with real material, configuration, files and journals.

Only daemon/DB effects are synthetic. Compose rendering is the approved real
binary; no current pointer or runtime file is seeded by this fixture.
"""
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.cli import main  # noqa: E402
from runtime_release.config import (  # noqa: E402
    CONTROLLED_CAPABILITY_KEY, SubprocessComposeRenderer, parse_env,
    synthetic_role_snapshots_from_compose,
)
from runtime_release.core import ReleaseError  # noqa: E402
from runtime_release.material import prepare_release  # noqa: E402
from runtime_release.operations import FakeActionAdapter  # noqa: E402
from test_runtime_release_config import actual_env_text  # noqa: E402
import test_runtime_release_material as material_fixture  # noqa: E402
SOURCE = material_fixture.SOURCE


@unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE'),
                     'requires authorized isolated Linux and real Compose')
class PublicProductionChainTests(unittest.TestCase):
    def setUp(self):
        fixture = material_fixture.MaterialTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.target = self.root / 'target'
        # The original H consumer requires the native exporter fields and
        # line-oriented canonical JSON; no provenance guard is substituted.
        import hashlib
        manifest_path = fixture.native / 'MANIFEST.json'
        entries = json.loads(manifest_path.read_bytes())
        for entry in entries:
            entry.update(build_mode='online' if entry['image'].startswith('remote-ops/') else 'official',
                         repo_digest=entry['image']+'@sha256:'+'3'*64,
                         baseline_image_id='', baseline_original_revision='', baseline_reference='')
        encoded = (json.dumps(entries, indent=2)+'\n').encode()
        manifest_path.write_bytes(encoded)
        (fixture.native/'MANIFEST.sha256').write_text(hashlib.sha256(encoded).hexdigest()+'  MANIFEST.json\n')
        from runtime_release_native_fixture import install_native_receipts
        install_native_receipts(fixture)
        result = prepare_release(fixture.native, output_root=self.target,
            source_commit=SOURCE, version='v2.0.0-rc.1', source_root=fixture.source_root,
            change_notes='Synthetic private material.\n')
        self.assertEqual(result.status, 'MATERIAL_READY')
        self.registry = self.root / 'registry'
        self.registry.mkdir(mode=0o700)
        self.renderer = SubprocessComposeRenderer(os.environ['REMOTEOPS_TEST_COMPOSE'])
        self.adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
        self.app = RuntimeApplication(self.registry, 'synthetic', self.target,
                                     adapter=self.adapter)
        values = parse_env(actual_env_text())
        values.update(self.app._material_config_fields(result.version_record, self.target))
        values[CONTROLLED_CAPABILITY_KEY] = 'false'
        template = (self.target / 'templates/docker-compose.yml').read_text()
        actual = self.renderer.render_json(template, values, project_directory=str(self.target))
        roles = synthetic_role_snapshots_from_compose(actual, values)
        snapshot = {'environment': 'synthetic', 'source': {'version_root': str(self.target),
                    'source_commit': SOURCE}, 'values': values,
                    'role_values': {name: role.to_mapping() for name, role in roles.items()}}
        self.snapshot = self.root / 'synthetic-snapshot.json'
        self.snapshot.write_text(json.dumps(snapshot))
        self.snapshot.chmod(0o600)

    def command(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        # Host-runtime is an explicit trusted input. Runtime env, Compose,
        # revision and current pointer are produced only by the public facade.
        descriptor = self.app.registry_root / 'host-runtime.json'
        if self.app.registry_root.exists() and not descriptor.exists():
            descriptor.write_text(json.dumps({'python': str(Path(sys.executable).resolve()),
                'path': [str(Path(os.environ['REMOTEOPS_TEST_COMPOSE']).parent), '/usr/local/bin', '/usr/bin']}))
            descriptor.chmod(0o600)
        def fresh_application(**kwargs):
            fail_owner = self.app.owner_controller.fail_publication
            self.app = RuntimeApplication(**kwargs, adapter=self.adapter)
            self.app.owner_controller.fail_publication = fail_owner
            if hasattr(self, 'runtime_binding'):
                self.runtime_binding(self.app)
            return self.app
        code = main(['--registry-root', str(self.registry), '--environment', 'synthetic',
                     *([] if getattr(self, 'resume_without_version', False) and args[:2] == ('deploy', 'resume')
                       else ['--version-directory', str(self.target)]), *args],
                    application_factory=fresh_application, stdout=out, stderr=err)
        self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        return json.loads((out.getvalue() or err.getvalue()).strip())

    def prepare(self):
        self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', 'r1')
        result = self.command('config', 'prepare', '--target-revision', 'r1')
        self.assertEqual(result['status'], 'CONFIGURED')
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())
        self.assertEqual(parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], 'false')
        return result

    def test_new_material_public_configuration_and_deployment_commit(self):
        self.assertFalse((self.target / '.env').exists())
        self.assertFalse((self.target / 'docker-compose.yml').exists())
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        result = self.command('deploy', 'apply', '--plan', str(plan))
        self.assertEqual(result['status'], 'COMPLETE')
        self.assertEqual(self.app.store.current().revision, 'r1')
        self.assertEqual(self.app.store.read_active_selection()['source_commit'], SOURCE)

    def test_configuration_partial_publish_reuses_original_stage(self):
        self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', 'r1')
        operation = '11111111-1111-1111-1111-111111111111'
        from runtime_release import application
        atomic = application.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path) == self.target / 'docker-compose.yml':
                raise ReleaseError('PUBLICATION_UNKNOWN')
            return atomic(path, *args, **kwargs)
        with patch('runtime_release.application.atomic_write', side_effect=interrupted):
            self.command('config', 'prepare', '--target-revision', 'r1', '--operation-id', operation, expect=1)
        staged = (self.app.registry_root / 'preparations' / operation / '.env').read_bytes()
        self.assertIsNone(self.app.store.current())
        result = self.command('config', 'prepare', '--target-revision', 'r1', '--operation-id', operation)
        self.assertEqual(result['status'], 'CONFIGURED')
        self.assertEqual((self.target / '.env').read_bytes(), staged)

    def test_configuration_and_deployment_reject_external_drift(self):
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        with (self.target / '.env').open('ab') as stream:
            stream.write(b'OTHER=external\n')
        self.command('deploy', 'apply', '--plan', str(plan), expect=1)
        self.assertNotIn('up', self.adapter.calls)
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())

    def deploy(self):
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        self.assertEqual(self.command('deploy', 'apply', '--plan', str(plan))['status'], 'COMPLETE')

    def enable_with_original_env_producer(self):
        import importlib.util
        from runtime_release.core import atomic_write
        path = self.target / 'scripts/proxmox-refresh-env.py'
        spec = importlib.util.spec_from_file_location('synthetic_original_env', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original = self.adapter.enable
        def effect(*, reason):
            result = original(reason=reason)
            raw = (self.target / '.env').read_bytes()
            atomic_write(self.target / '.env', module.enabled_bytes(raw), expected=raw)
            return result
        return patch.object(self.adapter, 'enable', side_effect=effect)

    def test_public_control_source_and_owner_resume_do_not_replay_effects(self):
        self.deploy()
        with self.enable_with_original_env_producer():
            self.command('pve', 'enable')
        observation = self.app.resolver.resolve(environment='synthetic', version_root=str(self.target),
                                                source_commit=SOURCE, config_revision='r2')
        self.assertTrue(observation.value)
        self.command('pve', 'disable')
        self.assertEqual(parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], 'true')
        owned_capability = parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY]
        self.assertFalse(self.adapter.db_enabled)
        self.app.owner_controller.fail_publication = True
        pending = self.command('pve', 'restore-off')
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        counts = (self.adapter.calls.count('disable'), self.adapter.calls.count('enable'))
        self.app.owner_controller.fail_publication = False
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'COMMITTED')
        self.assertEqual((self.adapter.calls.count('disable'), self.adapter.calls.count('enable')), counts)
        # R1 restore-off keeps the verified owned capability (true here),
        # while DB admission and the worker remain OFF.
        self.assertEqual(parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], owned_capability)
        self.assertFalse(self.adapter.db_enabled)
        self.assertEqual(self.adapter.worker_state, 'STOPPED')

    def test_public_control_metadata_resume_rejects_external_bytes(self):
        self.deploy()
        owner_path = self.app.registry_root / 'owner/current.json'
        before_owner = owner_path.read_bytes()
        from runtime_release import application
        atomic = application.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path) == owner_path:
                raise ReleaseError('PUBLICATION_UNKNOWN')
            return atomic(path, *args, **kwargs)
        with self.enable_with_original_env_producer(), patch('runtime_release.application.atomic_write', side_effect=interrupted):
            pending = self.command('pve', 'enable')
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        counts = self.adapter.calls.count('enable')
        with (self.target / '.env').open('ab') as stream:
            stream.write(b'OTHER=external\n')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'UNKNOWN')
        self.assertEqual(self.adapter.calls.count('enable'), counts)
        self.assertEqual(owner_path.read_bytes(), before_owner)

    def test_public_control_metadata_failure_resumes_without_control(self):
        self.deploy()
        owner_path = self.app.registry_root / 'owner/current.json'
        from runtime_release import application
        atomic = application.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path) == owner_path:
                raise ReleaseError('PUBLICATION_UNKNOWN')
            return atomic(path, *args, **kwargs)
        with self.enable_with_original_env_producer(), patch('runtime_release.application.atomic_write', side_effect=interrupted):
            pending = self.command('pve', 'enable')
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        counts = self.adapter.calls.count('enable')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['phase'], 'COMPLETE')
        self.assertEqual(self.adapter.calls.count('enable'), counts)
        self.assertTrue(self.app.resolver.resolve(environment='synthetic', version_root=str(self.target),
                                                source_commit=SOURCE, config_revision='r2').value)

    def test_accepted_active_source_prepares_new_target_and_preserves_pointer(self):
        self.deploy()
        with self.enable_with_original_env_producer():
            self.command('pve', 'enable')
        old_root = self.target
        values = parse_env((old_root / '.env').read_text())
        actual = self.renderer.render_json((old_root / 'templates/docker-compose.yml').read_text(),
                                          values, project_directory=str(old_root))
        roles = synthetic_role_snapshots_from_compose(actual, values)
        snapshot = {'environment': 'synthetic', 'source': {'version_root': str(old_root),
                    'source_commit': SOURCE}, 'values': values,
                    'role_values': {name: role.to_mapping() for name, role in roles.items()}}
        self.snapshot.write_text(json.dumps(snapshot))
        fixture = material_fixture.MaterialTests()
        with patch.object(material_fixture, 'SOURCE', 'b' * 40):
            fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        new_root = fixture.root / 'next-target'
        prepare_release(fixture.native, output_root=new_root, source_commit='b' * 40,
                        version='v2.0.0-rc.2', source_root=fixture.source_root, change_notes='Next synthetic.\n')
        self.target = new_root
        self.app = RuntimeApplication(self.registry, 'synthetic', new_root,
                                     adapter=self.adapter)
        self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', 'r2')
        self.command('config', 'prepare', '--target-revision', 'r2')
        self.assertEqual(parse_env((new_root / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], 'true')
        self.assertEqual(self.app.store.current().revision, 'r1')
        self.assertEqual(self.app.store.read_active_selection()['version_root'], str(old_root))
        plan = self.root / 'next-deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r2', '--services', 'api', '--output', str(plan))
        self.assertEqual(self.app.store.current().revision, 'r1')

    def pending_deployment(self):
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        with patch('runtime_release.config.CurrentConfigStore.write_active_selection', side_effect=ReleaseError('PUBLICATION_UNKNOWN')):
            pending = self.command('deploy', 'apply', '--plan', str(plan))
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())
        return pending

    def test_public_activation_metadata_resume_reuses_confirmed_effects(self):
        pending = self.pending_deployment()
        calls = self.adapter.calls.count('up')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'COMPLETE')
        self.assertEqual(self.adapter.calls.count('up'), calls)
        self.assertEqual(self.app.store.current().revision, 'r1')

    def test_public_activation_metadata_resume_rejects_compose_drift(self):
        pending = self.pending_deployment()
        calls = self.adapter.calls.count('up')
        with (self.target / 'docker-compose.yml').open('ab') as stream:
            stream.write(b'# external bytes\n')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'UNKNOWN')
        self.assertEqual(self.adapter.calls.count('up'), calls)
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())

    def test_approved_ordinary_projection_survives_next_public_config_plan(self):
        self.deploy()
        snapshot = json.loads(self.snapshot.read_text())
        for base, target, level in (('r1', 'r2', 'DEBUG'), ('r2', 'r3', 'WARNING')):
            snapshot['values'] = parse_env((self.target / '.env').read_text())
            snapshot['values']['APP_LOG_LEVEL'] = level
            self.snapshot.write_text(json.dumps(snapshot))
            self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', target)
            plan = self.root / f'{target}-config-plan.json'
            self.command('config', 'plan', '--base-revision', base, '--target-revision', target,
                         '--fields', 'APP_LOG_LEVEL', '--output', str(plan))
            result = self.command('config', 'apply', '--plan', str(plan))
            self.assertEqual(result['status'], 'COMMITTED')
            self.assertEqual(self.app.store.current().revision, target)
            self.assertEqual(parse_env((self.target / '.env').read_text())['APP_LOG_LEVEL'], level)


    def test_distinct_target_on_off_and_fresh_metadata_resume(self):
        for initial_on in (False, True):
            with self.subTest(initial_on=initial_on):
                if initial_on:
                    self.tearDown()
                    self.setUp()
                self.deploy()
                if initial_on:
                    with self.enable_with_original_env_producer():
                        self.command("pve", "enable")
                old_root = self.target
                values = parse_env((old_root / ".env").read_text())
                actual = self.renderer.render_json(
                    (old_root / "templates/docker-compose.yml").read_text(),
                    values,
                    project_directory=str(old_root),
                )
                roles = synthetic_role_snapshots_from_compose(actual, values)
                self.snapshot.write_text(
                    json.dumps(
                        {
                            "environment": "synthetic",
                            "source": {
                                "version_root": str(old_root),
                                "source_commit": SOURCE,
                            },
                            "values": values,
                            "role_values": {
                                name: role.to_mapping() for name, role in roles.items()
                            },
                        }
                    )
                )
                fixture = material_fixture.MaterialTests()
                with patch.object(material_fixture, "SOURCE", "b" * 40):
                    fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                target = fixture.root / "next"
                prepare_release(
                    fixture.native,
                    output_root=target,
                    source_commit="b" * 40,
                    version="v2.0.0-rc.2",
                    source_root=fixture.source_root,
                    change_notes="Synthetic distinct target.\n",
                )
                world = {"root": old_root, "source": SOURCE, "on": initial_on}
                trace = []
                from runtime_release.operations import ControlObservation, ActionOutcome
                from runtime_release.core import atomic_write

                class BoundAdapter(FakeActionAdapter):
                    def __init__(self, root, source):
                        super().__init__(db_enabled=initial_on, env_enabled=initial_on)
                        self.root, self.source = root, source

                    def observe(self):
                        trace.append(("observe", str(self.root), self.source))
                        if world["root"] != self.root or world["source"] != self.source:
                            return ControlObservation(None, None, None, None, True)
                        cap = (
                            parse_env((self.root / ".env").read_text())[
                                CONTROLLED_CAPABILITY_KEY
                            ]
                            == "true"
                        )
                        return ControlObservation(
                            cap,
                            world["on"],
                            "RUNNING" if world["on"] else "STOPPED",
                            world["on"],
                            False,
                        )

                    def read_admission(self):
                        return self.observe().admission

                    def disable(self, **kwargs):
                        self.calls.append("disable")
                        world["on"] = False
                        return ActionOutcome("PASS", "DISABLE_DRAIN_CONFIRMED")

                    def up(self, services, *, root, project):
                        self.calls.append("up")
                        world.update(root=root, source="b" * 40)
                        trace.append(("switch", str(root), "b" * 40))
                        return ActionOutcome("PASS", "SERVICES_APPLIED")

                    def enable(self, **kwargs):
                        self.calls.append("enable")
                        world["on"] = True
                        import importlib.util

                        spec = importlib.util.spec_from_file_location(
                            "trusted_env_effect",
                            self.root / "scripts/proxmox-refresh-env.py",
                        )
                        helper = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(helper)
                        raw = (self.root / ".env").read_bytes()
                        atomic_write(
                            self.root / ".env", helper.enabled_bytes(raw), expected=raw
                        )
                        return ActionOutcome("PASS", "ENABLE_CONFIRMED")

                old, new = (
                    BoundAdapter(old_root, SOURCE),
                    BoundAdapter(target, "b" * 40),
                )
                self.adapter = old
                self.target = target

                def bind(app):
                    app._injected_adapter = None
                    app._build_adapter = lambda root: (
                        (new, values["COMPOSE_PROJECT_NAME"])
                        if root == target
                        else (old, values["COMPOSE_PROJECT_NAME"])
                    )

                self.runtime_binding = bind
                self.command(
                    "config",
                    "import",
                    "--snapshot",
                    str(self.snapshot),
                    "--revision",
                    "r2",
                )
                self.command("config", "prepare", "--target-revision", "r2")
                plan = self.root / "distinct-plan.json"
                self.command(
                    "deploy",
                    "plan",
                    "--target-revision",
                    "r2",
                    "--services",
                    "api",
                    "--output",
                    str(plan),
                )
                from runtime_release import application

                write = application.atomic_write

                def fail_metadata(path, *args, **kwargs):
                    if Path(path) == self.app.registry_root / "owner/current.json":
                        raise ReleaseError("PUBLICATION_UNKNOWN")
                    return write(path, *args, **kwargs)

                with patch(
                    "runtime_release.application.atomic_write",
                    side_effect=fail_metadata,
                ):
                    pending = self.command("deploy", "apply", "--plan", str(plan))
                self.assertEqual(pending["status"], "FINALIZATION_PENDING")
                counts = (
                    old.calls.count("up"),
                    old.calls.count("disable"),
                    new.calls.count("enable"),
                )
                self.assertEqual(new.calls.count("enable"), int(initial_on))
                self.assertIs(self.app.adapter, new)
                self.resume_without_version = True
                resumed = self.command(
                    "deploy", "resume", "--operation-id", pending["operation_id"]
                )
                self.assertEqual(resumed["status"], "COMPLETE")
                self.assertIs(self.app.engine.adapter, new)
                self.assertIs(self.app.adapter, new)
                self.assertEqual(
                    counts,
                    (
                        old.calls.count("up"),
                        old.calls.count("disable"),
                        new.calls.count("enable"),
                    ),
                )
                switched = next(
                    index for index, row in enumerate(trace) if row[0] == "switch"
                )
                self.assertTrue(
                    all(
                        row[1] == str(target)
                        for row in trace[switched + 1 :]
                        if row[0] == "observe"
                    )
                )
                self.assertEqual(self.app.store.current().revision, "r2")
                print(json.dumps({'chain': 'distinct-target-stages', 'initial_on': initial_on,
                    'old_source': SOURCE, 'target_source': 'b'*40, 'events': trace,
                    'control_counts_before_resume': counts, 'resume_status': resumed['status']}))
                del self.runtime_binding

    def test_generated_configuration_reaches_original_h_and_root_effect_boundaries(
        self,
    ):
        snapshot = json.loads(self.snapshot.read_text())
        for role in ("BACKEND", "GATEWAY"):
            snapshot["values"][f"FE012_21_HOST_{role}_DATABASE_URL"] = (
                f"mysql://synthetic.invalid/{role.lower()}"
            )
        self.snapshot.write_text(json.dumps(snapshot))
        self.prepare()
        from runtime_release.operations import SubprocessActionAdapter

        bins = self.root / "effect-bin"
        bins.mkdir(mode=0o700)
        trace = self.root / "boundary.jsonl"
        python = str(Path(sys.executable).resolve())
        docker = bins / "docker"
        docker.write_text(
            f"#!{python}\n"
            + "import json,subprocess,sys\nfrom pathlib import Path\n"
            + f"trace=Path({str(trace)!r})\nargs=sys.argv[1:]\n"
            + 'if "--file" in args:\n args[args.index("--file")]="-f"\n'
            + f'if args and args[0]=="compose" and ("config" in args or "version" in args):\n raise SystemExit(subprocess.run([{os.environ["REMOTEOPS_TEST_COMPOSE"]!r},*args]).returncode)\n'
            + 'if args[:2]==["image","inspect"]:\n with trace.open("a") as f:f.write(json.dumps({"boundary":"image-inspect"})+"\\n")\n raise SystemExit(42)\nraise SystemExit(64)\n'
        )
        sql = bins / "python3"
        sql.write_text(
            f"#!{python}\n"
            + "import json,os,subprocess,sys\nfrom pathlib import Path\ncode=sys.stdin.read()\n"
            + f'if "from sqlalchemy import" in code:\n with Path({str(trace)!r}).open("a") as f:f.write(json.dumps({{"boundary":"database","role":os.environ.get("FE012_21_HOST_ROLE"),"url":os.environ.get("FE012_21_HOST_DATABASE_URL"),"v1":os.environ.get("FE012_21_EVENT_CONTRACT_VERSION")}})+"\\n")\n print("FE012_21_PREFLIGHT=FAIL REASON=TEST_DB_BOUNDARY",file=sys.stderr)\n raise SystemExit(42)\n'
            + f'raise SystemExit(subprocess.run([{python!r},"-"],input=code,text=True).returncode)\n'
        )
        docker.chmod(0o755)
        sql.chmod(0o755)
        paths = [str(bins), "/usr/local/bin", "/usr/bin"]
        adapter = SubprocessActionAdapter(
            root=self.target,
            project=snapshot["values"]["COMPOSE_PROJECT_NAME"],
            control_script=self.target / "scripts/proxmox-refresh-control.sh",
            host_path=paths,
        )
        for role in ("backend", "gateway"):
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(self.target / "scripts/fe012-21-contract-preflight.sh"),
                    "SERVICE",
                    "--host-preflight",
                ],
                cwd=self.target,
                env=adapter._h_env(role),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("TEST_DB_BOUNDARY", result.stderr)
        # Original root fixes its subprocess PATH. Execute its exact embedded
        # bytes with only the external Docker Popen boundary redirected.
        # Input parsing, locks, source/relative guard and phase code are intact.
        driver = self.root/'root-effect-boundary.py'
        original = self.target/'scripts/proxmox-refresh-control.sh'
        driver.write_text('import os,re,subprocess,sys,fcntl\nfrom pathlib import Path\n'+
            f'original=Path({str(original)!r})\nroot=Path({str(self.target)!r})\n'+
            f'docker={str(docker)!r}\nreal=subprocess.Popen\n'+
            'def effect(argv,*args,**kwargs):\n if argv[0]=="docker":argv=[docker,*argv[1:]]\n return real(argv,*args,**kwargs)\n'+
            'subprocess.Popen=effect\ncode=re.findall(r"<<\'PY\'\\n(.*?)\\nPY",original.read_text(),re.S)[-1]\n'+
            'lock=Path("/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock")\nlock.parent.mkdir(parents=True,exist_ok=True)\nfd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)\nos.dup2(fd,9)\nfcntl.flock(9,fcntl.LOCK_EX|fcntl.LOCK_NB)\n'+
            'sys.argv=[str(original),str(root),str(os.getpid()),str(original),"observation"]\n'+
            'exec(compile(code,str(original),"exec"),{"__name__":"__main__"})\n')
        root_result = subprocess.run([python,'-I','-B',str(driver)], cwd=self.target,
                                     env=adapter._env(), capture_output=True, text=True)
        self.assertNotEqual(root_result.returncode, 0)
        rows = [json.loads(row) for row in trace.read_text().splitlines()]
        self.assertEqual(
            [row["role"] for row in rows if row["boundary"] == "database"],
            ["backend", "gateway"],
        )
        self.assertTrue(
            all(
                row["v1"] == "v1"
                and row["url"] == f"mysql://synthetic.invalid/{row['role']}"
                for row in rows
                if row["boundary"] == "database"
            )
        )
        self.assertTrue(any(row["boundary"] == "image-inspect" for row in rows), root_result.stdout+root_result.stderr)
        self.assertEqual(
            parse_env((self.target / ".env").read_text())["OFFLINE_IMAGE_DIR"],
            "offline-images",
        )
        print(json.dumps({'chain': 'generated-original-consumers', 'source': SOURCE,
                          'root': str(self.target), 'boundaries': rows}))


if __name__ == "__main__":
    unittest.main()
