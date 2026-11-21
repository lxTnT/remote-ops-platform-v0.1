"""Real TAR/snapshot/publication behavior with Docker replaced; no daemon access."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / 'existing-host-native-load.py'
SPEC = importlib.util.spec_from_file_location('native_load', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
import tarfile

COMMIT = 'a' * 40
TAG = 'fe012-v0.9.0-r6'
INDEX = 'application/vnd.oci.image.index.v1+json'
MANIFEST = 'application/vnd.oci.image.manifest.v1+json'


def make_archive(path, image, defect=None, *, guacd_patch=None, stock_id=None):
    files = {}

    def blob(data, media):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        digest = hashlib.sha256(raw).hexdigest()
        files['blobs/sha256/' + digest] = raw
        return dict(digest='sha256:' + digest, size=len(raw), mediaType=media)

    labels = {'org.opencontainers.image.revision': COMMIT, 'com.remoteops.build.mode': ''}
    if guacd_patch is not None:
        labels = {
            'org.opencontainers.image.revision': MODULE.GUACD_UPSTREAM,
            'org.remoteops.guacd.shared-drive.patch-sha256': guacd_patch,
            'org.remoteops.guacd.base-image-id': stock_id,
        }
    config = blob(dict(os='linux', architecture='amd64', config={'Labels': labels}),
                  'application/vnd.oci.image.config.v1+json')
    layer = blob(b'layer bytes', 'application/vnd.oci.image.layer.v1.tar')
    oci_config = config
    if defect == 'config_descriptor':
        oci_config = blob(dict(os='linux', architecture='amd64', config={'Labels': {}}),
                          'application/vnd.oci.image.config.v1+json')
    image_manifest = blob(dict(schemaVersion=2, mediaType=MANIFEST, config=oci_config, layers=[layer]), MANIFEST)
    repository, tag = image.rsplit(':', 1)
    canonical = 'docker.io/' + (repository if '/' in repository else 'library/' + repository) + ':' + tag
    image_manifest['annotations'] = {'io.containerd.image.name': canonical, 'org.opencontainers.image.ref.name': tag}
    root = dict(schemaVersion=2, mediaType=INDEX, manifests=[image_manifest])
    legacy = [dict(Config='blobs/sha256/' + config['digest'][7:], RepoTags=[image],
                   Layers=['blobs/sha256/' + layer['digest'][7:]])]
    if defect == 'extra_tag':
        legacy[0]['RepoTags'].append('remote-ops/api:fe012-v0.9.0-r5')
    elif defect == 'wrong_tag':
        legacy[0]['RepoTags'] = ['unrelated:cache']
    elif defect == 'extra_image':
        legacy.append(legacy[0])
    elif defect == 'oci_ref':
        image_manifest['annotations']['io.containerd.image.name'] = 'docker.io/library/unrelated:cache'
    elif defect == 'oci_extra':
        root['manifests'].append(image_manifest.copy())
    elif defect == 'oci_hash':
        image_manifest['digest'] = 'sha256:' + 'f' * 64
    elif defect == 'config_bytes':
        files[legacy[0]['Config']] = b'{}'
    files['manifest.json'] = json.dumps(legacy).encode()
    files['index.json'] = json.dumps(root).encode()
    with tarfile.open(path, 'w') as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return dict(image=image, image_id=image_manifest['digest'], archive=path.name,
                platform='linux/amd64', source_commit=COMMIT, sha256=MODULE.digest(path))


class NativeLoadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.images = self.root / 'images'
        self.images.mkdir()
        self.output = self.root / 'run'
        self.sidecar = self.root / 'official-native-load.json'
        self.rows = [make_archive(self.images / f'{n}.tar', image) for n, image in enumerate(
            ['remote-ops/' + name + ':' + TAG for name in ('api', 'gateway', 'frontend')]
            + ['mysql:8.4', 'mysql:8.0', 'guacamole/guacamole:1.6.0',
               'guacamole/guacd:1.6.0', 'nginx:1.27-alpine'])]
        self.save_manifest()
        (self.images / 'SOURCE-COMMIT.txt').write_text(COMMIT)
        self.calls = []
        self.conflict = False
        self.fail_load = False
        self.fail_health = False
        self.race = None
        self.mutate_source = False
        self.args = ('/opt/remote-ops-builder/freeze/native-load-upgrade-test',
                     '/opt/remote-ops-builder/freeze/outputs/offline-images',
                     '/var/lib/remote-ops-release-inputs/fe012-r6/official-native-load.json', TAG)

    def save_manifest(self):
        (self.images / 'MANIFEST.json').write_text(json.dumps(self.rows))

    def docker(self, *args):
        self.calls.append(args)
        if args[0] == 'version':
            if self.mutate_source:
                (self.images / '0.tar').write_bytes(b'replaced after snapshot')
            return '29.1.3'
        if args[:2] == ('image', 'ls'):
            return ('sha256:' + 'f' * 64 if self.conflict else
                    next(row['image_id'] for row in self.rows if row['image'] == args[-1]))
        if args[0] == 'load':
            if self.fail_load:
                raise subprocess.CalledProcessError(1, 'mock docker')
            path = Path(args[2])
            self.assertEqual(path.parent, self.output / 'snapshot')
            self.assertEqual(MODULE.digest(path), next(row['sha256'] for row in self.rows if row['archive'] == path.name))
            return 'Loaded'
        if args[:2] == ('image', 'inspect'):
            row = next(row for row in self.rows if row['image'] == args[-1])
            if args[3] == '{{json .}}':
                return json.dumps({
                    'Os': 'linux',
                    'Architecture': 'amd64',
                    'RepoTags': [row['image']],
                    'Config': {'Labels': {
                        'org.opencontainers.image.revision': MODULE.GUACD_UPSTREAM,
                        'org.remoteops.guacd.shared-drive.patch-sha256': row['patch_sha256'],
                        'org.remoteops.guacd.base-image-id': row['baseline_image_id'],
                    }},
                })
            return row['image_id']
        if args == ('info',):
            if self.fail_health:
                raise subprocess.CalledProcessError(1, 'mock docker')
            if self.race == 'file':
                self.sidecar.write_text('winner')
            if self.race == 'directory':
                self.sidecar.mkdir()
            return 'healthy'
        raise AssertionError(args)

    def invoke(self):
        mapping = dict(zip(self.args[:3], (self.output, self.images, self.sidecar)))
        original_path = Path
        # Only host-specific uid/path primitives are mocked. Real files, TAR
        # parsing, hashing, copying and exclusive hard-link publication run.
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(MODULE, 'Path', side_effect=lambda value: mapping.get(str(value), original_path(value))))
            stack.enter_context(patch.object(MODULE, 'protected'))
            stack.enter_context(patch.object(MODULE.os, 'geteuid', return_value=0, create=True))
            stack.enter_context(patch.object(MODULE.os, 'O_NOFOLLOW', getattr(os, 'O_NOFOLLOW', 0), create=True))
            stack.enter_context(patch.object(MODULE.os, 'O_NONBLOCK', getattr(os, 'O_NONBLOCK', 0), create=True))
            stack.enter_context(patch.object(MODULE.os, 'fstat', return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o400, st_uid=0)))
            stack.enter_context(patch.object(MODULE, 'docker', side_effect=self.docker))
            stream = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            previous = os.umask(0o077)
            try:
                MODULE.run(*self.args)
            finally:
                os.umask(previous)
            return stream.getvalue()

    def setup_patched_guacd(self, *, archive_patch=None):
        tag = 'v0.18.1-rc.1'
        patch = 'a' * 64
        self.args = (*self.args[:3], tag)
        for idx, row in enumerate(self.rows):
            if row['image'].startswith('remote-ops/'):
                image = row['image'].split(':', 1)[0] + ':' + tag
                self.rows[idx] = make_archive(self.images / row['archive'], image)
            elif row['image'] == MODULE.STOCK_GUACD:
                image = 'remote-ops/guacd:' + tag
                candidate = make_archive(
                    self.images / row['archive'], image, guacd_patch=archive_patch or patch,
                    stock_id=row['image_id'],
                )
                candidate.update(
                    build_mode='guacd-patched', repo_digest='', patch_sha256=patch,
                    baseline_reference=row['image'],
                    baseline_original_revision=MODULE.GUACD_UPSTREAM,
                    baseline_image_id=row['image_id'],
                )
                self.rows[idx] = candidate
        self.save_manifest()

    def test_patched_guacd_exact_archive_and_loaded_provenance(self):
        self.setup_patched_guacd()
        self.assertIn('RESULT=PASS', self.invoke())
        evidence = json.loads(self.sidecar.read_text())
        self.assertIn('remote-ops/guacd:v0.18.1-rc.1', {
            row['image'] for row in evidence['images']
        })
        self.assertEqual(sum(call[0] == 'load' for call in self.calls), 8)

    def test_patched_guacd_label_mismatch_rejected_before_daemon(self):
        self.setup_patched_guacd(archive_patch='b' * 64)
        with self.assertRaisesRegex(MODULE.Blocked, 'ARCHIVE_PROVENANCE_INVALID'):
            self.invoke()
        self.assertFalse(self.calls)

    def test_oci_single_manifest_root_id_differs_from_config_and_loads_despite_cache(self):
        with tarfile.open(self.images / '0.tar') as archive:
            legacy = json.load(archive.extractfile('manifest.json'))
            config_hash = hashlib.sha256(archive.extractfile(legacy[0]['Config']).read()).hexdigest()
            index = json.load(archive.extractfile('index.json'))
            self.assertEqual(len(index['manifests']), 1)
            root = index['manifests'][0]
            self.assertEqual(root['mediaType'], MANIFEST)
            self.assertEqual(root['digest'], self.rows[0]['image_id'])
        self.assertNotEqual(self.rows[0]['image_id'], 'sha256:' + config_hash)
        self.assertIn('RESULT=PASS', self.invoke())
        self.assertEqual(sum(call[0] == 'load' for call in self.calls), 8)
        evidence = json.loads(self.sidecar.read_text())
        self.assertEqual(evidence['native_load_archive_count'], 8)
        self.assertEqual(evidence['manifest_sha256'], MODULE.digest(self.images / 'MANIFEST.json'))

    def test_original_replaced_after_validation_does_not_change_loaded_bytes(self):
        self.mutate_source = True
        self.invoke()
        self.assertEqual((self.images / '0.tar').read_bytes(), b'replaced after snapshot')

    def test_bad_archives_rejected_before_any_docker_call_despite_cache(self):
        for defect in ('extra_tag', 'wrong_tag', 'extra_image', 'oci_ref', 'oci_extra', 'oci_hash', 'config_bytes', 'config_descriptor'):
            with self.subTest(defect=defect):
                self.rows[0] = make_archive(self.images / '0.tar', self.rows[0]['image'], defect)
                self.save_manifest()
                with self.assertRaises((MODULE.Blocked, KeyError)):
                    self.invoke()
                self.assertEqual(self.calls, [])
                self.assertFalse(self.sidecar.exists())
                shutil.rmtree(self.output, onerror=self.remove_readonly)

    @staticmethod
    def remove_readonly(function, path, exc):
        os.chmod(path, 0o700)
        function(path)

    def test_wrong_declared_oci_id_rejected_before_docker(self):
        self.rows[0]['image_id'] = 'sha256:' + 'f' * 64
        self.save_manifest()
        with self.assertRaisesRegex(MODULE.Blocked, 'ARCHIVE_PROVENANCE_INVALID'):
            self.invoke()
        self.assertEqual(self.calls, [])

    def test_bad_sha_rejected_before_docker(self):
        self.rows[-1]['sha256'] = 'f' * 64
        self.save_manifest()
        with self.assertRaisesRegex(MODULE.Blocked, 'ARCHIVE_HASH_MISMATCH'):
            self.invoke()
        self.assertEqual(self.calls, [])

    def test_replaced_official_tag_rejected_before_any_docker_call(self):
        for index in range(3, 8):
            with self.subTest(replaced=self.rows[index]['image']):
                original = self.rows[index]
                path = self.images / original['archive']
                # Internally valid archive and matching hash: only the exact
                # required image-set contract should reject this replacement.
                self.rows[index] = make_archive(path, 'unapproved/image:1')
                self.save_manifest()
                with self.assertRaisesRegex(MODULE.Blocked, 'NATIVE_LOAD_MANIFEST_INVALID'):
                    self.invoke()
                self.assertEqual(self.calls, [])
                self.assertFalse(self.sidecar.exists())
                self.rows[index] = make_archive(path, original['image'])
                shutil.rmtree(self.output, onerror=self.remove_readonly)

    def test_existing_tag_conflict_prevents_all_loads(self):
        self.conflict = True
        with self.assertRaisesRegex(MODULE.Blocked, 'EXISTING_TAG_ID_CONFLICT'):
            self.invoke()
        self.assertFalse(any(call[0] == 'load' for call in self.calls))
        self.assertFalse(self.sidecar.exists())

    def test_load_failure_never_publishes(self):
        self.fail_load = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke()
        self.assertFalse(self.sidecar.exists())
        self.assertEqual(sum(call[0] == 'load' for call in self.calls), 1)

    def test_health_failure_never_publishes(self):
        self.fail_health = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke()
        self.assertFalse(self.sidecar.exists())

    def test_competing_file_is_not_overwritten(self):
        self.race = 'file'
        with self.assertRaises(FileExistsError):
            self.invoke()
        self.assertEqual(self.sidecar.read_text(), 'winner')
        self.assertEqual(list(self.root.glob('*.tmp.*')), [])

    def test_competing_directory_is_not_treated_as_publish_success(self):
        self.race = 'directory'
        with self.assertRaises(OSError):
            self.invoke()
        self.assertEqual(list(self.sidecar.iterdir()), [])
        self.assertEqual(list(self.root.glob('*.tmp.*')), [])


class ProtectionTests(unittest.TestCase):
    def test_rejects_writable_nonroot_and_symlink_ancestors(self):
        for mode, uid in ((stat.S_IFDIR | 0o777, 0), (stat.S_IFDIR | 0o755, 1000), (stat.S_IFLNK | 0o777, 0)):
            with self.subTest(mode=mode, uid=uid), patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=mode, st_uid=uid)):
                with self.assertRaisesRegex(MODULE.Blocked, 'NATIVE_LOAD_PATH_PERMISSIONS'):
                    MODULE.protected(Path('/protected/input'), directory=True)

    def test_accepts_root_owned_protected_chain(self):
        with patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)):
            MODULE.protected(Path('/protected/input'), directory=True)

    def test_docker_uses_only_explicit_primary_socket(self):
        with patch.dict(os.environ, {'DOCKER_HOST': 'forbidden', 'DOCKER_CONTEXT': 'forbidden'}), patch.object(
                subprocess, 'check_output', return_value='ok') as call:
            MODULE.docker('info')
        self.assertEqual(call.call_args.args[0], ['docker', '--host=unix:///var/run/docker.sock', 'info'])
        self.assertNotIn('DOCKER_HOST', call.call_args.kwargs['env'])
        self.assertNotIn('DOCKER_CONTEXT', call.call_args.kwargs['env'])


if __name__ == '__main__':
    unittest.main()
