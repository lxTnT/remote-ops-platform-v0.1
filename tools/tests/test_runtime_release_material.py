import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tarfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.material import (
    _FIXED_SOURCE_FILES,
    GUACD_PATCH,
    GUACD_UPSTREAM,
    STOCK_GUACD_IMAGE,
    ReleaseError,
    _archive_modes_and_files,
    _resolve_source_context,
    _source_tree_digest,
    _source_consumed_paths,
    _verify_source_binding,
    prepare_release,
    verify_release,
)


SOURCE = "a" * 40
TAG = "v2-candidate-1"
IMAGES = (
    f"remote-ops/api:{TAG}",
    f"remote-ops/gateway:{TAG}",
    f"remote-ops/frontend:{TAG}",
    "mysql:8.4",
    "mysql:8.0",
    "guacamole/guacamole:1.6.0",
    "guacamole/guacd:1.6.0",
    "nginx:1.27-alpine",
)


class MaterialTests(unittest.TestCase):
    def setUp(self, *, migration_heads=None, guac_images=None, patched_guacd=False, patch_claim=None):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source_root = self.root / "source"
        (self.source_root / "deploy" / "p2-003" / "scripts").mkdir(parents=True)
        (self.source_root / "deploy" / "p2-003" / "nginx").mkdir(parents=True)
        (self.source_root / "backend" / "alembic" / "versions").mkdir(parents=True)
        (self.source_root / "gateway" / "alembic" / "versions").mkdir(parents=True)
        (self.source_root / "backend" / "alembic" / "versions" / "001_backend.py").write_bytes(
            ('revision: str = '+repr((migration_heads or ('backend-head','gateway-head'))[0])+
             '\ndown_revision: str | None = None\n').encode()
        )
        (self.source_root / "gateway" / "alembic" / "versions" / "001_gateway.py").write_bytes(
            ('revision: str = '+repr((migration_heads or ('backend-head','gateway-head'))[1])+
             '\ndown_revision: str | None = None\n').encode()
        )
        (self.source_root / "tools" / "runtime_release").mkdir(parents=True)
        (self.source_root / "tools" / "runtime_release" / "__init__.py").write_bytes(b"# frozen runtime package\n")
        (self.source_root / "tools" / "runtime_release" / "layout.py").write_bytes(b"# frozen layout\n")
        (self.source_root / "tools" / "runtime_release" / "material.py").write_bytes(b"# frozen material\n")
        (self.source_root / "SOURCE-COMMIT.txt").write_bytes((SOURCE + "\n").encode("ascii"))
        for relative, payload in {
            "deploy/p2-003/scripts/ubuntu-validate.sh": b"#!/usr/bin/env bash\nexit 0\n",
            "deploy/p2-003/scripts/validate-extension-jar.sh": b"#!/usr/bin/env bash\nexit 0\n",
            "deploy/p2-003/nginx/site.conf.template": b"server { listen 80; }\n",
            "deploy/p2-003/docker-compose.yml": b"services: {}\n",
            "deploy/p2-003/.env.example": b"EXAMPLE=value\n",
            "deploy/p2-003/Dockerfile.app": b"FROM scratch\n",
            "deploy/p2-003/Dockerfile.gateway": b"FROM scratch\n",
        }.items():
            path = self.source_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        repository = Path(__file__).parents[2]
        for relative in _FIXED_SOURCE_FILES:
            source = repository / relative
            destination = self.source_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source.read_bytes().replace(b"\r\n", b"\n"))
        if guac_images is not None:
            server, initializer = guac_images
            (self.source_root / "deploy/p2-003/docker-compose.yml").write_bytes(
                f"services:\n  guac-db:\n    image: {server}\n  guac-db-init:\n    image: {initializer}\n".encode()
            )
        source_entries = []
        source_entries.extend((Path(relative), path) for relative, path in _source_consumed_paths(self.source_root))
        source_manifest = []
        for relative, path in sorted(source_entries):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            source_manifest.append(f"{digest}  {relative.as_posix()}")
        (self.source_root / "SOURCE-MANIFEST-SHA256.txt").write_bytes(("\n".join(source_manifest) + "\n").encode("ascii"))
        self.source_archive = self.root / "source.tar"
        source_modes = {relative.as_posix(): 0o644 for relative, _path in source_entries}
        if patched_guacd:
            patch = self.source_root / GUACD_PATCH
            patch.parent.mkdir(parents=True)
            patch.write_bytes(b"synthetic frozen patch\n")
            source_entries.append((Path(GUACD_PATCH), patch))
            source_modes[GUACD_PATCH] = 0o644
        with tarfile.open(self.source_archive, "w:") as archive:
            for relative, path in source_entries:
                payload = path.read_bytes()
                info = tarfile.TarInfo(relative.as_posix())
                info.mode = 0o644
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        self.source_digest = _source_tree_digest(
            self.source_root,
            tuple(sorted(source_modes)),
            source_modes,
        )
        self.archive_digest = hashlib.sha256(self.source_archive.read_bytes()).hexdigest()
        self.native = self.root / "native"
        self.native.mkdir()
        rows = []
        for index, image in enumerate(IMAGES):
            archive = f"image-{index}.tar"
            payload = (f"archive-{index}\n").encode()
            (self.native / archive).write_bytes(payload)
            rows.append({
                "image": image,
                "image_id": "sha256:" + str(index + 1) * 64,
                "platform": "linux/amd64",
                "source_commit": SOURCE,
                "archive": archive,
                "sha256": hashlib.sha256(payload).hexdigest(),
            })
        if patched_guacd:
            guacd = next(row for row in rows if row["image"] == STOCK_GUACD_IMAGE)
            guacd.update(
                image=f"remote-ops/guacd:{TAG}", build_mode="guacd-patched", repo_digest="",
                baseline_image_id="sha256:" + "f" * 64,
                baseline_original_revision=GUACD_UPSTREAM, baseline_reference=STOCK_GUACD_IMAGE,
                patch_sha256=patch_claim or hashlib.sha256(
                    (self.source_root / GUACD_PATCH).read_bytes()
                ).hexdigest(),
            )
        (self.native / "MANIFEST.json").write_bytes((json.dumps(rows) + "\n").encode())
        manifest_hash = hashlib.sha256((self.native / "MANIFEST.json").read_bytes()).hexdigest()
        (self.native / "MANIFEST.sha256").write_bytes(f"{manifest_hash}  MANIFEST.json\n".encode("ascii"))
        (self.native / "ARCHIVES.sha256").write_bytes(
            "".join(f"{row['sha256']}  {row['archive']}\n" for row in rows).encode("ascii")
        )
        (self.native / "SOURCE-COMMIT.txt").write_bytes((SOURCE + "\n").encode("ascii"))
        jar = self.native / "jar" / "remote-ops-guacamole-extension-0.1.0.jar"
        jar.parent.mkdir()
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr("META-INF/MANIFEST.MF", f"Manifest-Version: 1.0\nRemoteOps-Source-Commit: {SOURCE}\n")
            archive.writestr("guac-manifest.json", "{}")
        jar_hash = hashlib.sha256(jar.read_bytes()).hexdigest()
        (jar.parent / "JAR.sha256").write_bytes(f"{jar_hash}  {jar.name}\n".encode("ascii"))
        (self.native / "result.json").write_bytes(json.dumps({
            "run_id": "native-run-1",
            "source_commit": SOURCE,
            "input_digest": "b" * 64,
            "output_directory": str(self.native),
            "phase_results": {
                "SOURCE": {"state": "COMPLETE", "source": {"context": str(self.source_root), "archive": str(self.source_archive), "source_digest": self.source_digest, "archive_digest": self.archive_digest}},
                **{key: {"state": "COMPLETE"}
                for key in ("JAR", "IMAGES", "EXPORT_VALIDATE", "PUBLISH")
                },
            },
            "artifacts": [
                {"kind": "image", "image": IMAGES[0], "source_commit": SOURCE},
                {"kind": "jar-export", "path": "jar/remote-ops-guacamole-extension-0.1.0.jar", "sha256": jar_hash, "source_commit": SOURCE},
            ],
        }).encode())
        from runtime_release_native_fixture import install_native_receipts
        self.record_source = SOURCE
        record = install_native_receipts(self)
        if patched_guacd:
            from native_build.transaction import canonical_json
            record["input_snapshot"].update(
                patched_guacd_image_id=guacd["image_id"],
                official_images={guacd["image"]: {
                    **guacd,
                    "inspect": {
                        "Id": guacd["image_id"], "Os": "linux", "Architecture": "amd64",
                        "RepoTags": [guacd["image"]],
                        "Config": {"Labels": {
                            "org.opencontainers.image.revision": GUACD_UPSTREAM,
                            "org.remoteops.guacd.shared-drive.patch-sha256": guacd["patch_sha256"],
                            "org.remoteops.guacd.base-image-id": guacd["baseline_image_id"],
                        }},
                    },
                }},
            )
            record["input_digest"] = hashlib.sha256(canonical_json(record["input_snapshot"])).hexdigest()
            (self.native / "result.json").write_bytes(canonical_json(record))

    def test_prepare_and_verify_returns_material_ready(self):
        output = self.root / "releases" / "v2-candidate-1"
        with patch("runtime_release.material.fsync_directory"):
            result = prepare_release(
                self.native,
                output_root=output,
                source_commit=SOURCE,
                version="v2.0.0-rc.1",
                source_root=self.source_root,
                change_notes="Initial V2 material.\n",
            )
        self.assertEqual(result.status, "MATERIAL_READY")
        self.assertEqual(result.version_record["ldap_login_lookup"], "directory_attributes")
        self.assertNotIn("guacd_image", result.version_record)
        self.assertFalse(result.get("configured", False))
        self.assertEqual(result.root, output)
        self.assertRegex(result.version_record["source_manifest_digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            result.version_record["required_db_schemas"],
            [
                {"service": "backend", "migration_path": "backend/alembic/versions", "heads": ["backend-head"],"revisions":{"backend-head":None}},
                {"service": "gateway", "migration_path": "gateway/alembic/versions", "heads": ["gateway-head"],"revisions":{"gateway-head":None}},
            ],
        )
        self.assertTrue((output / "offline-images" / "image-0.tar").is_file())
        self.assertTrue((output / "extensions" / "remote-ops-guacamole.jar").is_file())
        provenance = output / "offline-images" / "PACKAGE-PROVENANCE.txt"
        self.assertEqual(provenance.read_bytes(), f"source_commit={SOURCE}\n".encode("ascii"))
        self.assertIn("offline-images/PACKAGE-PROVENANCE.txt", result.manifest)
        self.assertTrue((output / "scripts" / "runtime_release" / "material.py").is_file())
        for relative in (
            "scripts/remoteops",
            "scripts/runtime-layout.py",
            "scripts/layout_common.sh",
            "scripts/runtime_release/cli.py",
            "scripts/runtime_release/config_continuation.py",
            "scripts/app-entrypoint.sh",
            "scripts/guacamole-entrypoint.sh",
        ):
            self.assertTrue((output / relative).is_file(), relative)
        verified = verify_release(output, expected_source=SOURCE, expected_version="v2.0.0-rc.1")
        self.assertEqual(verified.status, "MATERIAL_READY")

    def test_directory_login_mode_must_match_the_compose_template(self):
        output = self.root / "releases" / "directory-lookup"
        with patch("runtime_release.material.fsync_directory"):
            result = prepare_release(
                self.native, output_root=output, source_commit=SOURCE, version="v2.0.0-rc.1",
                source_root=self.source_root, change_notes="Directory attribute lookup.\n",
            )
        record = dict(result.version_record)
        self.assertEqual(record.pop("ldap_login_lookup"), "directory_attributes")
        version_path = output / "VERSION.json"
        version_path.write_bytes((json.dumps(record) + "\n").encode("utf-8"))
        manifest = output / "MANIFEST-SHA256.txt"
        digest = hashlib.sha256(version_path.read_bytes()).hexdigest().encode()
        manifest.write_bytes(b"".join(
            digest + b"  VERSION.json\n" if line.endswith(b"  VERSION.json\n") else line
            for line in manifest.read_bytes().splitlines(keepends=True)
        ))
        with self.assertRaisesRegex(ReleaseError, "MATERIAL_LDAP_LOGIN_MODE_INVALID"):
            verify_release(output)

    def test_guac_mysql84_is_bound_to_template_and_keeps_eight_archives(self):
        self.setUp(guac_images=("mysql:8.4", "mysql:8.4"))
        output = self.root / "releases" / "guac84"
        with patch("runtime_release.material.fsync_directory"):
            result = prepare_release(self.native, output_root=output, source_commit=SOURCE,
                                     version="v2.0.0-rc.1", source_root=self.source_root,
                                     change_notes="Synthetic upgrade.\n")
        self.assertEqual(result.version_record["guac_db_image"], "mysql:8.4")
        self.assertEqual(result.version_record["image_manifest"]["count"], 8)
        rows = json.loads((output / "offline-images/MANIFEST.json").read_bytes())
        self.assertEqual({row["image"] for row in rows}, set(IMAGES))
        self.assertEqual(verify_release(output).version_record["guac_db_image"], "mysql:8.4")
        record_path = output / "VERSION.json"
        unbound = dict(result.version_record)
        del unbound["guac_db_image"]
        record_path.write_bytes((json.dumps(unbound) + "\n").encode())
        manifest = output / "MANIFEST-SHA256.txt"
        manifest.write_bytes(b"".join(
            (hashlib.sha256(record_path.read_bytes()).hexdigest().encode() + b"  VERSION.json\n")
            if line.endswith(b"  VERSION.json\n") else line
            for line in manifest.read_bytes().splitlines(keepends=True)
        ))
        with self.assertRaisesRegex(ReleaseError, "MATERIAL_GUAC_DB_IMAGE_INVALID"):
            verify_release(output)

    def test_mixed_guac_mysql_images_cannot_be_packaged(self):
        self.setUp(guac_images=("mysql:8.4", "mysql:8.0"))
        output = self.root / "releases" / "mixed-guac"
        with patch("runtime_release.material.fsync_directory"), self.assertRaisesRegex(
            ReleaseError, "MATERIAL_GUAC_DB_IMAGE_INVALID",
        ):
            prepare_release(self.native, output_root=output, source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="Synthetic mixed declaration.\n")
        self.assertFalse(output.exists())

    def test_old_guac_mysql80_material_does_not_require_marker(self):
        self.setUp(guac_images=("mysql:8.0", "mysql:8.0"))
        output = self.root / "releases" / "guac80"
        with patch("runtime_release.material.fsync_directory"):
            prepare_release(self.native, output_root=output, source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="Synthetic old declaration.\n")
        verified = verify_release(output).version_record
        self.assertNotIn("guac_db_image", verified)
        self.assertNotIn("ldap_login_lookup", verified)

    def test_packaged_continuation_source_hash_receiver_and_cli_import(self):
        target = self.root / 'releases' / 'continuation-closure'
        with patch('runtime_release.material.fsync_directory'):
            result = prepare_release(self.native, output_root=target, source_commit=SOURCE,
                version='v2.0.0-rc.1', source_root=self.source_root, change_notes='notes\n')
        relative = 'scripts/runtime_release/config_continuation.py'
        source = self.source_root / 'tools/runtime_release/config_continuation.py'
        packaged = target / relative
        self.assertEqual(packaged.read_bytes(), source.read_bytes())
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        self.assertIn(digest + '  ' + relative, (target / 'MANIFEST-SHA256.txt').read_text())
        self.assertIn(relative, result.manifest)
        verify_release(target, expected_source=SOURCE, expected_version='v2.0.0-rc.1')
        # A fresh isolated interpreter imports exclusively from the produced
        # package, then exercises the actual parser's new command dependency.
        code = ('import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);'
            'from runtime_release.cli import _parser;'
            'from runtime_release.config_continuation import ConfigContinuation;'
            'import runtime_release.config_continuation as module;'
            'assert Path(module.__file__).resolve()==Path(sys.argv[2]).resolve();'
            'args=_parser().parse_args(["config","continue","--approval","/synthetic/approval.json"]);'
            'assert args.family=="config" and args.action=="continue";print("PACKAGE_CONTINUE_IMPORT_PASS")')
        completed = subprocess.run([sys.executable, '-I', '-B', '-c', code,
            str(target/'scripts'), str(packaged)], capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), 'PACKAGE_CONTINUE_IMPORT_PASS')
        original_manifest = (target/'MANIFEST-SHA256.txt').read_bytes()
        original_payload = packaged.read_bytes()
        packaged.write_bytes(original_payload + b'\n# changed\n')
        with self.assertRaises(ReleaseError):
            verify_release(target, expected_source=SOURCE, expected_version='v2.0.0-rc.1')

        packaged.write_bytes(original_payload)
        packaged.unlink()
        (target/'MANIFEST-SHA256.txt').write_bytes(b'\n'.join(line for line in original_manifest.splitlines()
            if not line.endswith(('  '+relative).encode())) + b'\n')
        with self.assertRaises(ReleaseError):
            verify_release(target, expected_source=SOURCE, expected_version='v2.0.0-rc.1')

        if shutil.which('pwsh'):
            archive = self.root / 'missing-continuation.zip'
            with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as stream:
                for path in sorted(target.rglob('*')):
                    if path.is_file():stream.write(path, path.relative_to(target).as_posix())
            validator = Path(__file__).parents[2] / 'tools/validate-delivery-package.ps1'
            received = subprocess.run(['pwsh','-NoLogo','-NoProfile','-File',str(validator),'-ZipPath',str(archive)],
                capture_output=True,text=True,encoding='utf-8',errors='replace',check=False)
            self.assertNotEqual(received.returncode,0)
            self.assertIn(relative, received.stdout + received.stderr)

    def test_native_unknown_and_wrong_source_are_fail_closed(self):
        unknown = json.loads((self.native / "result.json").read_text())
        unknown["status"] = "UNKNOWN"
        (self.native / "result.json").write_bytes(json.dumps(unknown).encode())
        with self.assertRaisesRegex(ReleaseError, "NATIVE_RESULT_UNKNOWN"):
            prepare_release(self.native, output_root=self.root / "unknown", source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")

    def test_native_extra_archive_is_rejected(self):
        (self.native / "unlisted.tar").write_bytes(b"extra")
        with self.assertRaisesRegex(ReleaseError, "NATIVE_EXTRA_FILE"):
            prepare_release(self.native, output_root=self.root / "extra-native", source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")

    def test_native_result_source_and_jar_receipt_mismatch_are_rejected(self):
        result = json.loads((self.native / "result.json").read_text(encoding="utf-8"))
        result["source_commit"] = "b" * 40
        (self.native / "result.json").write_bytes(json.dumps(result).encode())
        with self.assertRaisesRegex(ReleaseError, "NATIVE_RESULT_SOURCE_MISMATCH"):
            prepare_release(self.native, output_root=self.root / "source-mismatch", source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")
        result["source_commit"] = SOURCE
        result["jar"] = {"sha256": "f" * 64, "source_commit": SOURCE}
        (self.native / "result.json").write_bytes(json.dumps(result).encode())
        with self.assertRaisesRegex(ReleaseError, "NATIVE_RESULT_JAR_MISMATCH"):
            prepare_release(self.native, output_root=self.root / "jar-mismatch", source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")

    def test_fixed_runtime_closure_missing_entry_is_rejected(self):
        for relative in (
            "tools/runtime_release/cli.py",
            "tools/runtime_release/config_continuation.py",
            "tools/runtime_release/c2_config.py",
            "tools/runtime_release/c2_producer.py",
            "tools/runtime_release/schema_transition.py",
            "tools/runtime_release/schema_native.py",
            "tools/runtime_release/source_material.py",
            "backend/app/registration_source.py",
            "backend/app/catalog_inventory.py",
            "deploy/p2-003/scripts/layout_common.sh",
            "deploy/p2-003/scripts/guacamole-entrypoint.sh",
        ):
            path = self.source_root / relative
            payload = path.read_bytes()
            path.unlink()
            try:
                with self.assertRaises(ReleaseError):
                    prepare_release(
                        self.native,
                        output_root=self.root / ("missing-" + Path(relative).stem),
                        source_commit=SOURCE,
                        version="v2.0.0-rc.1",
                        source_root=self.source_root,
                        change_notes="notes\n",
                    )
            finally:
                path.write_bytes(payload)

    def test_source_marker_unchanged_but_consumed_bytes_changed_is_rejected(self):
        path = self.source_root / "deploy/p2-003/scripts/ubuntu-validate.sh"
        path.write_bytes(b"#!/bin/sh\nchanged\n")
        with self.assertRaisesRegex(ReleaseError, "SOURCE_TREE_RECEIPT_MISMATCH"):
            prepare_release(self.native, output_root=self.root / "source-bytes-mismatch", source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")

    def test_crlf_and_existing_output_never_overwrite(self):
        target = self.root / "releases" / "v2-candidate-1"
        target.mkdir(parents=True)
        marker = target / "marker"
        marker.write_bytes(b"keep")
        with self.assertRaisesRegex(ReleaseError, "TARGET_EXISTS"):
            prepare_release(self.native, output_root=target, source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")
        self.assertEqual(marker.read_bytes(), b"keep")
        changed = self.source_root / "deploy/p2-003/scripts/ubuntu-validate.sh"
        changed.write_bytes(b"#!/bin/sh\r\n")
        manifest_path = self.source_root / "SOURCE-MANIFEST-SHA256.txt"
        rows = []
        for line in manifest_path.read_text(encoding="ascii").splitlines():
            if line.endswith("  deploy/p2-003/scripts/ubuntu-validate.sh"):
                line = f"{hashlib.sha256(changed.read_bytes()).hexdigest()}  deploy/p2-003/scripts/ubuntu-validate.sh"
            rows.append(line)
        manifest_path.write_bytes(("\n".join(rows) + "\n").encode("ascii"))
        with self.assertRaisesRegex(ReleaseError, "SOURCE_TREE_RECEIPT_MISMATCH"):
            prepare_release(self.native, output_root=self.root / "crlf", source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")

    def test_fsync_unknown_preserves_published_target(self):
        target = self.root / "releases" / "unknown-fsync"
        with patch("runtime_release.material.fsync_directory", side_effect=OSError("fsync")):
            with self.assertRaisesRegex(ReleaseError, "PUBLICATION_UNKNOWN"):
                prepare_release(self.native, output_root=target, source_commit=SOURCE,
                                version="v2.0.0-rc.1", source_root=self.source_root,
                                change_notes="notes\n")
        self.assertTrue(target.is_dir())
        self.assertTrue((target / "VERSION.json").is_file())

    def test_rename_unknown_preserves_private_stage(self):
        target = self.root / "releases" / "unknown-rename"
        rename_seam = "runtime_release.material._renameat2_noreplace" if os.name == "posix" else "runtime_release.material.os.rename"
        with patch(rename_seam, side_effect=OSError("rename")):
            with self.assertRaisesRegex(ReleaseError, "PUBLICATION_UNKNOWN"):
                prepare_release(self.native, output_root=target, source_commit=SOURCE,
                                version="v2.0.0-rc.1", source_root=self.source_root,
                                change_notes="notes\n")
        self.assertFalse(target.exists())
        self.assertTrue(list(target.parent.glob(f".{target.name}.material-stage-*")))

    def test_manifest_extra_file_is_rejected_after_prepare(self):
        target = self.root / "releases" / "extra"
        with patch("runtime_release.material.fsync_directory"):
            prepare_release(self.native, output_root=target, source_commit=SOURCE,
                            version="v2.0.0-rc.1", source_root=self.source_root,
                            change_notes="notes\n")
        (target / "scripts" / "extra.sh").write_bytes(b"#!/bin/sh\n")
        with self.assertRaisesRegex(ReleaseError, "MANIFEST_EXTRA_FILE"):
            verify_release(target, expected_source=SOURCE, expected_version="v2.0.0-rc.1")

    def test_required_entry_and_manifest_removal_is_rejected(self):
        target = self.root / "releases" / "missing-required"
        with patch("runtime_release.material.fsync_directory"):
            prepare_release(
                self.native,
                output_root=target,
                source_commit=SOURCE,
                version="v2.0.0-rc.1",
                source_root=self.source_root,
                change_notes="notes\n",
            )
        missing = target / "scripts" / "runtime_release" / "cli.py"
        missing.unlink()
        manifest = target / "MANIFEST-SHA256.txt"
        manifest.write_bytes(
            b"\n".join(
                line
                for line in manifest.read_bytes().splitlines()
                if not line.endswith(b"  scripts/runtime_release/cli.py")
            )
            + b"\n"
        )
        with self.assertRaises(ReleaseError):
            verify_release(target, expected_source=SOURCE, expected_version="v2.0.0-rc.1")

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "Bash/POSIX Linux gate required")
    def test_material_generated_env_reaches_real_jar_and_fe012_consumers(self):
        from runtime_release.config import render_env

        output = self.root / "releases" / "consumer-chain"
        with patch("runtime_release.material.fsync_directory"):
            prepare_release(
                self.native,
                output_root=output,
                source_commit=SOURCE,
                version="v2.0.0-rc.1",
                source_root=self.source_root,
                change_notes="consumer chain\n",
            )
        # The material phase owns the immutable template.  FE012-21 consumes
        # the runtime configuration produced by the later config phase; this
        # test supplies a complete synthetic runtime input at that boundary.
        (output / "docker-compose.yml").write_bytes(
            (output / "templates" / "docker-compose.yml").read_bytes()
        )
        jar_hash = json.loads((self.native / "result.json").read_text())[
            "artifacts"
        ][1]["sha256"]
        env_text = render_env(
            {
                "COMPOSE_PROJECT_NAME": "quoted $ project",
                "APP_CORS_ORIGINS": '["https://dollar-$/", "https://quoted.example/"]',
                "GUACAMOLE_EXTENSION_JAR_HOST_PATH": "extensions/remote-ops-guacamole.jar",
                "GUACAMOLE_EXTENSION_JAR_SHA256": jar_hash,
                "FE012_21_IMAGE_REVISION": SOURCE,
                "FE012_21_PACKAGE_PROVENANCE_FILE": "offline-images/PACKAGE-PROVENANCE.txt",
                "FE012_21_EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
            },
            schema=None,
        )
        (output / ".env").write_bytes(env_text.encode("utf-8"))
        from runtime_release.config import parse_env

        generated_values = parse_env(env_text, schema=None)
        probe = subprocess.run(
            [
                "bash",
                "-c",
                f"source '{output / 'scripts/layout_common.sh'}'; printf '<%s>|<%s>\\n' \"$(layout_env_value COMPOSE_PROJECT_NAME)\" \"$(layout_env_value APP_CORS_ORIGINS)\"",
            ],
            cwd=output,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(
            probe.stdout,
            '<quoted $ project>|<["https://dollar-$/", "https://quoted.example/"]>\n',
        )
        jar = subprocess.run(
            ["bash", str(output / "scripts/validate-extension-jar.sh")],
            cwd=output,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(jar.returncode, 0, jar.stderr)
        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        docker = fake_bin / "docker"
        docker.write_text("#!/usr/bin/env bash\nexit 42\n", encoding="ascii")
        docker.chmod(0o755)
        environment = os.environ.copy()
        environment.update(
            {
                "PATH": f"{fake_bin}:{environment.get('PATH', '')}",
                "EVENT_CONTRACT_VERSION": generated_values["FE012_21_EVENT_CONTRACT_VERSION"],
                "FE012_21_EVENT_CONTRACT_VERSION": generated_values["FE012_21_EVENT_CONTRACT_VERSION"],
                "FE012_21_EVENT_CAPABILITIES": generated_values["FE012_21_EVENT_CAPABILITIES"],
                "FE012_21_HOST_ROLE": "backend",
                "FE012_21_HOST_DATABASE_URL": "mysql://synthetic",
            }
        )
        host = subprocess.run(
            ["bash", str(output / "scripts/fe012-21-contract-preflight.sh"), "SERVICE", "--host-preflight"],
            cwd=output,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(host.returncode, 0)
        self.assertIn("COMPOSE_RENDER_UNAVAILABLE", host.stderr)

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell package validator is required")
    def test_offline_validator_rejects_missing_entry_and_manifest_row(self):
        package = self.root / "validator-package"
        with patch("runtime_release.material.fsync_directory"):
            prepare_release(
                self.native,
                output_root=package,
                source_commit=SOURCE,
                version="v2.0.0-rc.1",
                source_root=self.source_root,
                change_notes="validator negative\n",
            )
        missing = package / "scripts" / "remoteops"
        missing.unlink()
        manifest = package / "MANIFEST-SHA256.txt"
        manifest.write_bytes(
            b"\n".join(
                line
                for line in manifest.read_bytes().splitlines()
                if not line.endswith(b"  scripts/remoteops")
            )
            + b"\n"
        )
        archive = self.root / "missing-entry.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as stream:
            for path in sorted(package.rglob("*")):
                if path.is_file():
                    stream.write(path, path.relative_to(package).as_posix())
        validator = Path(__file__).parents[2] / "tools" / "validate-delivery-package.ps1"
        result = subprocess.run(
            ["pwsh", "-NoLogo", "-NoProfile", "-File", str(validator), "-ZipPath", str(archive)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scripts/remoteops", (result.stdout or "") + (result.stderr or ""))

    def test_archive_parser_accepts_git_directories_and_tracks_only_files(self):
        archive_path = self.root / "directories.tar"
        with tarfile.open(archive_path, "w:") as archive:
            directory = tarfile.TarInfo("deploy/")
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            archive.addfile(directory)
            nested = tarfile.TarInfo("deploy/scripts/")
            nested.type = tarfile.DIRTYPE
            nested.mode = 0o755
            archive.addfile(nested)
            payload = b"#!/bin/sh\nexit 0\n"
            script = tarfile.TarInfo("deploy/scripts/check.sh")
            script.mode = 0o755
            script.size = len(payload)
            archive.addfile(script, io.BytesIO(payload))
        modes, tracked = _archive_modes_and_files(archive_path)
        self.assertEqual(modes, {"deploy/scripts/check.sh": 0o755})
        self.assertEqual(tracked, ("deploy/scripts/check.sh",))

    def test_archive_parser_rejects_duplicate_conflict_and_symlink_parent(self):
        duplicate = self.root / "duplicate.tar"
        with tarfile.open(duplicate, "w:") as archive:
            for _ in range(2):
                directory = tarfile.TarInfo("deploy/")
                directory.type = tarfile.DIRTYPE
                directory.mode = 0o755
                archive.addfile(directory)
        with self.assertRaisesRegex(ReleaseError, "SOURCE_ARCHIVE_DUPLICATE"):
            _archive_modes_and_files(duplicate)

        conflict = self.root / "conflict.tar"
        with tarfile.open(conflict, "w:") as archive:
            payload = b"file\n"
            parent = tarfile.TarInfo("deploy")
            parent.mode = 0o644
            parent.size = len(payload)
            archive.addfile(parent, io.BytesIO(payload))
            child = tarfile.TarInfo("deploy/check.sh")
            child.mode = 0o755
            child.size = len(payload)
            archive.addfile(child, io.BytesIO(payload))
        with self.assertRaisesRegex(ReleaseError, "SOURCE_ARCHIVE_UNSAFE"):
            _archive_modes_and_files(conflict)

        symlink_parent = self.root / "symlink-parent.tar"
        with tarfile.open(symlink_parent, "w:") as archive:
            link = tarfile.TarInfo("deploy")
            link.type = tarfile.SYMTYPE
            link.linkname = "outside"
            archive.addfile(link)
            payload = b"file\n"
            child = tarfile.TarInfo("deploy/check.sh")
            child.mode = 0o755
            child.size = len(payload)
            archive.addfile(child, io.BytesIO(payload))
        with self.assertRaisesRegex(ReleaseError, "SOURCE_ARCHIVE_UNSAFE"):
            _archive_modes_and_files(symlink_parent)

    @unittest.skipUnless(shutil.which("git"), "git is required for the archive binding regression")
    def test_archive_parser_consumes_real_git_archive_directories(self):
        archive_path = self.root / "real-git.tar"
        repository = Path(__file__).parents[2]
        subprocess.run(
            ["git", "-C", str(repository), "archive", "--format=tar", f"--output={archive_path}", "HEAD"],
            check=True,
            capture_output=True,
        )
        with tarfile.open(archive_path, "r:") as stream:
            self.assertTrue(any(member.isdir() for member in stream.getmembers()))
        modes, tracked = _archive_modes_and_files(archive_path)
        self.assertTrue(tracked)
        self.assertEqual(set(modes), set(tracked))
        context = self.root / "real-git-context"
        context.mkdir()
        with tarfile.open(archive_path, "r:") as stream:
            for member in stream.getmembers():
                relative = member.name.rstrip("/")
                if not relative:
                    continue
                target = context.joinpath(*relative.split("/"))
                if member.isdir():
                    target.mkdir(mode=0o755, parents=True, exist_ok=True)
                    target.chmod(0o755)
                    continue
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                source = stream.extractfile(member)
                self.assertIsNotNone(source)
                target.write_bytes(source.read())
                target.chmod(modes[relative])
        digest = _source_tree_digest(context, tracked, modes)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_source_context_accepts_frozen_source_root_and_nested_context(self):
        frozen_root = self.root / "frozen"
        context = frozen_root / "context"
        context.mkdir(parents=True)
        receipt = {"context": str(context)}
        self.assertEqual(_resolve_source_context(frozen_root, receipt), context)
        self.assertEqual(_resolve_source_context(context, receipt), context)
        outside = self.root / "outside"
        outside.mkdir()
        with self.assertRaisesRegex(ReleaseError, "SOURCE_CONTEXT_MISMATCH"):
            _resolve_source_context(frozen_root, {"context": str(outside)})

    def test_nested_source_context_drives_material_static_and_schema_inputs(self):
        frozen_root = self.root / "frozen"
        context = frozen_root / "context"
        shutil.copytree(self.source_root, context)
        record = json.loads((self.native / "result.json").read_text(encoding="utf-8"))
        record["phase_results"]["SOURCE"]["source"]["context"] = str(context)
        (self.native / "result.json").write_bytes(json.dumps(record).encode("utf-8"))
        output = self.root / "releases" / "nested-context"
        with patch("runtime_release.material.fsync_directory"):
            result = prepare_release(
                self.native,
                output_root=output,
                source_commit=SOURCE,
                version="v2.0.0-rc.1",
                source_root=frozen_root,
                change_notes="nested context\n",
            )
        self.assertEqual(result.status, "MATERIAL_READY")
        self.assertTrue((output / "scripts" / "ubuntu-validate.sh").is_file())
        self.assertTrue((output / "scripts" / "runtime_release" / "material.py").is_file())

    def _git_source_fixture(self):
        repository = self.root / "git-source"
        for relative, payload in {
            "deploy/p2-003/scripts/ubuntu-validate.sh": b"#!/bin/sh\nexit 0\n",
            "deploy/p2-003/nginx/site.conf.template": b"server {}\n",
            "deploy/p2-003/docker-compose.yml": b"services: {}\n",
            "deploy/p2-003/.env.example": b"EXAMPLE=value\n",
            "deploy/p2-003/Dockerfile.app": b"FROM scratch\n",
            "deploy/p2-003/Dockerfile.gateway": b"FROM scratch\n",
            "tools/runtime_release/material.py": b"# material\n",
            "backend/alembic/versions/001_backend.py": b'revision = "backend-head"\ndown_revision = None\n',
            "gateway/alembic/versions/001_gateway.py": b'revision = "gateway-head"\ndown_revision = None\n',
        }.items():
            path = repository / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        repository_source = Path(__file__).parents[2]
        for relative in _FIXED_SOURCE_FILES:
            source = repository_source / relative
            destination = repository / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source.read_bytes())
        subprocess.run(["git", "init", "-q"], cwd=repository, check=True, capture_output=True)
        subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=repository, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repository, check=True)
        subprocess.run(["git", "config", "user.name", "Runtime Release Test"], cwd=repository, check=True)
        subprocess.run(["git", "add", "."], cwd=repository, check=True)
        subprocess.run(["git", "commit", "-qm", "source fixture"], cwd=repository, check=True)
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repository, check=True, capture_output=True, text=True
        ).stdout.strip()
        archive_path = self.root / "git-source.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", f"--output={archive_path}", commit],
            cwd=repository,
            check=True,
            capture_output=True,
        )
        modes, tracked = _archive_modes_and_files(archive_path)
        context = self.root / "git-source-context"
        context.mkdir()
        with tarfile.open(archive_path, "r:") as stream:
            for member in stream.getmembers():
                relative = member.name.rstrip("/")
                if not relative:
                    continue
                target = context.joinpath(*relative.split("/"))
                if member.isdir():
                    target.mkdir(mode=0o755, parents=True, exist_ok=True)
                    target.chmod(0o755)
                    continue
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                source = stream.extractfile(member)
                self.assertIsNotNone(source)
                target.write_bytes(source.read())
                target.chmod(modes[relative])
        source_digest = _source_tree_digest(context, tracked, modes)
        archive_digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        return repository, commit, source_digest, archive_digest

    @unittest.skipUnless(shutil.which("git"), "git is required for the archive binding regression")
    def test_git_archive_binds_clean_worktree_consumed_bytes(self):
        repository, commit, source_digest, archive_digest = self._git_source_fixture()
        manifest_digest = _verify_source_binding(repository, commit, source_digest, archive_digest, {})
        self.assertRegex(manifest_digest, r"^[0-9a-f]{64}$")

    @unittest.skipUnless(shutil.which("git"), "git is required for the archive binding regression")
    def test_git_clean_status_cannot_hide_consumed_byte_change(self):
        repository, commit, source_digest, archive_digest = self._git_source_fixture()
        changed = repository / "deploy/p2-003/scripts/ubuntu-validate.sh"
        changed.write_bytes(b"#!/bin/sh\nsmuggled\n")
        real_run = subprocess.run

        def hide_worktree_change(command, *args, **kwargs):
            command_parts = [str(value) for value in command]
            if command_parts[:4] == ["git", "-C", str(repository), "status"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return real_run(command, *args, **kwargs)

        with patch("runtime_release.material.subprocess.run", side_effect=hide_worktree_change):
            with self.assertRaisesRegex(ReleaseError, "SOURCE_TREE_RECEIPT_MISMATCH"):
                _verify_source_binding(repository, commit, source_digest, archive_digest, {})

class PatchedGuacdMaterialTests(unittest.TestCase):
    def test_material_binds_patched_tag_and_source_patch(self):
        fixture = MaterialTests()
        fixture.setUp(patched_guacd=True)
        self.addCleanup(fixture.doCleanups)
        target = fixture.root / "releases" / "v0.18.1-rc.1"
        with patch("runtime_release.material.fsync_directory"):
            material = prepare_release(
                fixture.native, output_root=target, source_commit=SOURCE,
                version="v0.18.1-rc.1", source_root=fixture.source_root,
                change_notes="Patched Guacamole Server.\n",
            )
        self.assertEqual(material.version_record["guacd_image"], f"remote-ops/guacd:{TAG}")
        self.assertEqual(verify_release(target).version_record["guacd_image"], f"remote-ops/guacd:{TAG}")



    def test_material_rejects_candidate_patch_claim_different_from_frozen_source(self):
        fixture = MaterialTests()
        fixture.setUp(patched_guacd=True, patch_claim="c" * 64)
        self.addCleanup(fixture.doCleanups)
        target = fixture.root / "releases" / "v0.18.1-rc.1"
        with self.assertRaisesRegex(ReleaseError, "GUACD_PATCH_SOURCE_MISMATCH"):
            prepare_release(
                fixture.native, output_root=target, source_commit=SOURCE,
                version="v0.18.1-rc.1", source_root=fixture.source_root,
                change_notes="Patched Guacamole Server.\n",
            )
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
