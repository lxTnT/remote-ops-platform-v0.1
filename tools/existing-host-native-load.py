"""D-104 existing-host gate. No daemon lifecycle or deployment operations."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile


STOCK_GUACD = "guacamole/guacd:1.6.0"
GUACD_UPSTREAM = "1f664e08feae6e7d15d8146b78acab2e6fb470ae"


class Blocked(Exception):
    pass


def require(condition, code):
    if not condition:
        raise Blocked(code)


def protected(path, directory=False):
    """Every ancestor must be root-owned and non-writable by other users."""
    for item in (path, *path.parents):
        metadata = item.lstat()
        require(not stat.S_ISLNK(metadata.st_mode) and metadata.st_uid == 0
                and not metadata.st_mode & 0o022, 'NATIVE_LOAD_PATH_PERMISSIONS')
        if item != path or directory:
            require(stat.S_ISDIR(metadata.st_mode), 'NATIVE_LOAD_PATH_TYPE')
    if not directory:
        require(stat.S_ISREG(path.lstat().st_mode), 'NATIVE_LOAD_PATH_TYPE')


def digest(path):
    with path.open('rb') as stream:
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
        return value.hexdigest()


def copy_input(source, destination):
    protected(source)
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as incoming:
        metadata = os.fstat(incoming.fileno())
        require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == 0
                and not metadata.st_mode & 0o022, 'NATIVE_LOAD_PATH_PERMISSIONS')
        with destination.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
    destination.chmod(0o400)


def validate_archive(path, row):
    # Reuse the existing validator's Python-only archive gate; never execute
    # its loaded-mode shell, which would contact Docker.
    validator = Path(__file__).resolve().parents[1] / 'deploy/p2-003/scripts/validate-image-provenance.sh'
    script = validator.read_text(encoding='utf-8')
    marker = " <<'PY'\n"
    require(script.count(marker) == 1, 'ARCHIVE_VALIDATOR_LAYOUT')
    archive_code, separator, _ = script.split(marker, 1)[1].partition('\nPY\n')
    require(bool(separator), 'ARCHIVE_VALIDATOR_LAYOUT')
    with tarfile.open(path, 'r:') as archive:
        members = archive.getmembers()
        require(len({item.name for item in members}) == len(members), 'ARCHIVE_DUPLICATE_MEMBER')
        require(all(not item.name.startswith('/') and '..' not in Path(item.name).parts
                    and (item.isfile() or item.isdir()) for item in members), 'ARCHIVE_UNSAFE_MEMBER')

        def payload(name):
            member = archive.getmember(name)
            require(member.isfile(), 'ARCHIVE_MEMBER_TYPE')
            with archive.extractfile(member) as stream:
                return stream.read()

        legacy = json.loads(payload('manifest.json'))
        require(isinstance(legacy, list) and len(legacy) == 1, 'ARCHIVE_IMAGE_COUNT')
        require(legacy[0]['RepoTags'] == [row['image']], 'ARCHIVE_TAG_MISMATCH')
        # Docker 29 containerd image IDs identify the OCI root, not config.
        # The existing validator binds that root to the external Manifest ID,
        # then checks config bytes against their own descriptor and legacy path.
    result = subprocess.run(
        [sys.executable, '-', str(path), row['image'], row['image_id'],
         row.get('build_mode', ''), row['source_commit'], row.get('patch_sha256', ''),
         row.get('baseline_image_id', '')],
        input=archive_code, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    require(result.returncode == 0, 'ARCHIVE_PROVENANCE_INVALID')


def docker(*args):
    environment = {key: value for key, value in os.environ.items()
                   if key not in {'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'}}
    return subprocess.check_output(['docker', '--host=unix:///var/run/docker.sock', *args],
                                   env=environment, stderr=subprocess.STDOUT, text=True).strip()


def run(test_root, image_root, sidecar, tag):
    require(os.geteuid() == 0, 'NATIVE_LOAD_ARGUMENTS')
    patterns = (r'/opt/remote-ops-builder/[A-Za-z0-9_-]+/native-load-upgrade-[A-Za-z0-9_-]+',
                r'/opt/remote-ops-builder/[A-Za-z0-9_-]+/outputs/offline-images',
                r'/var/lib/remote-ops-release-inputs/[A-Za-z0-9_-]+/official-native-load\.json', r'(?:fe012-v0\.9\.0-r[0-9]+|(?:fe[0-9]+-)?v[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?)')
    require(all(re.fullmatch(pattern, value) for pattern, value in zip(patterns, (test_root, image_root, sidecar, tag))), 'NATIVE_LOAD_PATH_INVALID')
    test_root, image_root, sidecar = map(Path, (test_root, image_root, sidecar))
    protected(test_root.parent, directory=True)
    protected(image_root, directory=True)
    protected(sidecar.parent, directory=True)
    require(not os.path.lexists(test_root) and not os.path.lexists(sidecar), 'NATIVE_LOAD_PATH_STATE')
    os.umask(0o077)
    test_root.mkdir(mode=0o700)
    snapshot = test_root / 'snapshot'
    snapshot.mkdir(mode=0o700)
    copy_input(image_root / 'MANIFEST.json', snapshot / 'MANIFEST.json')
    copy_input(image_root / 'SOURCE-COMMIT.txt', snapshot / 'SOURCE-COMMIT.txt')
    source = (snapshot / 'SOURCE-COMMIT.txt').read_text().strip()
    require(re.fullmatch(r'[a-f0-9]{40}', source), 'NATIVE_LOAD_SOURCE_INVALID')
    rows = json.loads((snapshot / 'MANIFEST.json').read_text())
    require(isinstance(rows, list) and len(rows) == 8
            and all(isinstance(row, dict) for row in rows), 'NATIVE_LOAD_MANIFEST_INVALID')
    expected = {'remote-ops/' + name + ':' + tag for name in ('api', 'gateway', 'frontend')}
    expected.update({'mysql:8.4', 'mysql:8.0', 'guacamole/guacamole:1.6.0',
                     STOCK_GUACD, 'nginx:1.27-alpine'})
    patched_name = 'remote-ops/guacd:' + tag
    actual = {row['image'] for row in rows}
    if actual == (expected - {STOCK_GUACD}) | {patched_name}:
        patched_guacd = next(row for row in rows if row['image'] == patched_name)
        require(patched_guacd.get('build_mode') == 'guacd-patched'
                and patched_guacd.get('repo_digest') == ''
                and patched_guacd.get('baseline_reference') == STOCK_GUACD
                and patched_guacd.get('baseline_original_revision') == GUACD_UPSTREAM
                and re.fullmatch(r'sha256:[a-f0-9]{64}', patched_guacd.get('baseline_image_id', ''))
                and patched_guacd['image_id'] != patched_guacd['baseline_image_id']
                and re.fullmatch(r'[a-f0-9]{64}', patched_guacd.get('patch_sha256', '')),
                'NATIVE_LOAD_MANIFEST_INVALID')
    else:
        require(actual == expected, 'NATIVE_LOAD_MANIFEST_INVALID')
        patched_guacd = None
    require(all('patch_sha256' not in row or row is patched_guacd for row in rows),
            'NATIVE_LOAD_MANIFEST_INVALID')
    names = [row['archive'] for row in rows]
    require(len(set(names)) == 8 and all(re.fullmatch(r'[A-Za-z0-9_.-]+\.tar', name) for name in names)
            and set(names) == {path.name for path in image_root.glob('*.tar')}, 'ARCHIVE_COUNT_MISMATCH')
    for row in rows:
        require(row['platform'] == 'linux/amd64' and row['source_commit'] == source
                and re.fullmatch(r'[a-f0-9]{64}', row['sha256']) and re.fullmatch(r'sha256:[a-f0-9]{64}', row['image_id']), 'NATIVE_LOAD_MANIFEST_INVALID')
        copy_input(image_root / row['archive'], snapshot / row['archive'])
    for row in rows:
        path = snapshot / row['archive']
        require(digest(path) == row['sha256'], 'ARCHIVE_HASH_MISMATCH')
        validate_archive(path, row)
    version = docker('version', '--format', '{{.Server.Version}}')
    require(version == '29.1.3', 'DOCKER_VERSION_MISMATCH')
    for row in rows:
        existing = docker('image', 'ls', '--no-trunc', '--quiet', row['image'])
        require(not existing or existing == row['image_id'], 'EXISTING_TAG_ID_CONFLICT')
    with (test_root / 'docker-load.log').open('x') as log:
        for row in rows:
            log.write(docker('load', '--input', str(snapshot / row['archive'])) + '\n')
    images = []
    for row in rows:
        require(docker('image', 'inspect', '--format', '{{.Id}}', row['image']) == row['image_id'], 'NATIVE_LOAD_IMAGE_ID_MISMATCH')
        images.append(dict(image=row['image'], image_id=row['image_id'], native_load='PASS'))
    if patched_guacd is not None:
        inspect = json.loads(docker('image', 'inspect', '--format', '{{json .}}', patched_name))
        labels = inspect['Config']['Labels']
        require(inspect['Os'] == 'linux' and inspect['Architecture'] == 'amd64'
                and patched_name in inspect['RepoTags']
                and labels.get('org.opencontainers.image.revision') == GUACD_UPSTREAM
                and labels.get('org.remoteops.guacd.shared-drive.patch-sha256') == patched_guacd['patch_sha256']
                and labels.get('org.remoteops.guacd.base-image-id') == patched_guacd['baseline_image_id'],
                'NATIVE_LOAD_GUACD_PROVENANCE_MISMATCH')
    docker('info')
    evidence = dict(schema='fe012-official-native-load-v1', result='PASS', evidence_origin='COMPANY_OFFICIAL_NATIVE_LOAD',
                    load_method='docker-load', source_commit=source, image_tag=tag,
                    manifest_sha256=digest(snapshot / 'MANIFEST.json'), daemon_version=version, images=images,
                    native_load_runtime_gate='PASS', native_load_archive_count=8, validation_scope='EXISTING_HOST_UPGRADE',
                    clean_install='DEFERRED_NOT_REQUIRED_FOR_CURRENT_UPGRADE', primary_docker_health='PASS')
    fd, temporary = tempfile.mkstemp(prefix=sidecar.name + '.tmp.', dir=sidecar.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(evidence, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, sidecar)
    finally:
        os.unlink(temporary)
    print('RESULT=PASS\nVALIDATION_SCOPE=EXISTING_HOST_UPGRADE\nNATIVE_LOAD_RUNTIME_GATE=PASS\n'
          'NATIVE_LOAD_ARCHIVE_COUNT=8\nPRIMARY_DOCKER_HEALTH=PASS\nNATIVE_LOAD_SIDECAR=GENERATED')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 5, 'NATIVE_LOAD_ARGUMENTS')
        run(*sys.argv[1:])
    except Blocked as error:
        print('BLOCKED_CODE=' + str(error), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print('BLOCKED_CODE=NATIVE_LOAD_FAILED', file=sys.stderr)
        sys.exit(1)
