"""Second-review producer/consumer counterexamples; only external facts injected."""

import importlib._bootstrap_external as bytecode
import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release import config, material, core, operations  # noqa: E402
from test_runtime_release_config import actual_env_text, SOURCE, Resolver  # noqa: E402
from test_runtime_release_integration import FakeRenderer, _integration_roles  # noqa: E402
import test_runtime_release_material as fixtures  # noqa: E402


class ResidualTests(unittest.TestCase):
    def test_network_and_default_user_are_complete_facts(self):
        draft = config.import_actual(
            actual_env_text(),
            environment="synthetic",
            source=SOURCE,
            role_values=_integration_roles(),
        )

        class Renderer(FakeRenderer):
            def __init__(self, fault):
                self.fault = fault

            def render_json(self, *args, **kwargs):
                data = super().render_json(*args, **kwargs)
                api = data["services"]["api"]
                if self.fault == "extra":
                    api["networks"]["extra-ingress"] = {}
                if self.fault == "missing":
                    api["networks"].pop(next(iter(api["networks"])))
                if self.fault == "replace":
                    api["networks"].pop(next(iter(api["networks"])))
                    api["networks"]["replacement"] = {}
                if self.fault == "attribute":
                    next(iter(api["networks"].values()))["priority"] = 7
                if self.fault == "user":
                    api["user"] = "1000:1000"
                if self.fault == "explicit_missing":
                    data["services"]["guacamole"].pop("user")
                return data

        config.build_compose_render(
            "", draft, renderer=Renderer(None), capability_resolver=Resolver()
        )
        for fault in (
            "extra",
            "missing",
            "replace",
            "attribute",
            "user",
            "explicit_missing",
        ):
            with self.subTest(fault=fault), self.assertRaises(core.ReleaseError):
                config.build_compose_render(
                    "", draft, renderer=Renderer(fault), capability_resolver=Resolver()
                )

    def test_browser_executes_verified_source_without_reading_or_writing_cache(self):
        fixture = fixtures.MaterialTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        target = fixture.root / "release"
        with patch("runtime_release.material.fsync_directory"):
            material.prepare_release(
                fixture.native,
                output_root=target,
                source_commit=fixtures.SOURCE,
                version="v2.0.0-rc.1",
                source_root=fixture.source_root,
                change_notes="Synthetic cache test.\n",
            )
        envfile = fixture.root / "input.env"
        envfile.write_text("A='literal$quote'\n")
        browser = target / "scripts/validate-browser-origin.py"
        command = [
            sys.executable,
            "-I",
            "-c",
            "import runpy,sys,pathlib;x=runpy.run_path(sys.argv[1]);assert x['load_env'](pathlib.Path(sys.argv[2]))['A']=='literal$quote'",
            str(browser),
            str(envfile),
        ]
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("PYTHON")
        }
        normal = subprocess.run(
            command, env=environment, capture_output=True, timeout=20
        )
        self.assertEqual(normal.returncode, 0, normal.stderr)
        self.assertEqual(list(target.rglob("*.pyc")), [])
        self.assertEqual(material.verify_release(target).status, "MATERIAL_READY")
        source = target / "scripts/runtime_release/core.py"
        stat = source.stat()
        marker = fixture.root / "untrusted-code-executed"
        forged = compile(
            "from pathlib import Path\nPath("
            + repr(str(marker))
            + ').write_text("executed")\n',
            str(source),
            "exec",
        )
        pyc = Path(importlib.util.cache_from_source(str(source)))
        pyc.parent.mkdir()
        pyc.write_bytes(
            bytecode._code_to_timestamp_pyc(forged, int(stat.st_mtime), stat.st_size)
        )
        poisoned = subprocess.run(
            command, env=environment, capture_output=True, timeout=20
        )
        self.assertEqual(poisoned.returncode, 0, poisoned.stderr)
        self.assertFalse(marker.exists())
        if os.name == 'posix':
            help_result = subprocess.run(['/bin/bash', str(target/'scripts/remoteops'), '--help'],
                                         env=environment, capture_output=True, timeout=20)
            self.assertEqual(help_result.returncode, 0, help_result.stderr)
            self.assertFalse(marker.exists())
        with self.assertRaisesRegex(core.ReleaseError, "MANIFEST_EXTRA_FILE"):
            material.verify_release(target)

    def test_h_minimal_env_contains_contract_and_no_operator_values(self):
        adapter = operations.SubprocessActionAdapter(
            root=Path.cwd(), project="synthetic", control_script=Path.cwd() / "missing"
        )
        with patch.dict(
            os.environ,
            {"EVENT_CONTRACT_VERSION": "wrong", "OPERATOR_SECRET": "untrusted"},
        ):
            for role in ("backend", "gateway"):
                env = adapter._h_env(role)
                self.assertEqual(env["FE012_21_EVENT_CONTRACT_VERSION"], "v1")
                self.assertEqual(env["FE012_21_HOST_ROLE"], role)
                self.assertNotIn("OPERATOR_SECRET", env)
                self.assertNotIn("EVENT_CONTRACT_VERSION", env)


if __name__ == "__main__":
    unittest.main()
