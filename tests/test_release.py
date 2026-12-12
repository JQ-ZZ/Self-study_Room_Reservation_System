"""发布器故障路径测试；不启动 Docker，不代表远程部署验收。"""
import hashlib
import io
import json
import sqlite3
import tarfile

import pytest

from deploy import release


A, B = 'a' * 40, 'b' * 40
SCHEMA = {'m1': 2, 'm2': '0002', 'm3': '0001'}


def archive(path, sha=A, extra=None, corrupt=False):
    files = {'images.tar': b'images', 'compose.release.yml': b'services: {}'}
    manifest = {'sha': sha, 'schemas': SCHEMA, 'files': {
        name: hashlib.sha256(value).hexdigest() for name, value in files.items()}}
    files['manifest.json'] = json.dumps(manifest).encode()
    if corrupt:
        files['images.tar'] = b'changed'
    if extra:
        files[extra] = b'bad'
    with tarfile.open(path, 'w') as output:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            output.addfile(member, io.BytesIO(content))
    return path


@pytest.mark.parametrize('value', [None, '', '../escape', 'a' * 39])
def test_invalid_sha(value):
    with pytest.raises(ValueError):
        release.validate_sha(value)


@pytest.mark.parametrize('extra,corrupt', [('../escape', False), (None, True)])
def test_reject_archive_without_publishing(tmp_path, extra, corrupt):
    target = tmp_path / 'releases' / A
    with pytest.raises(ValueError):
        release.unpack(archive(tmp_path / 'bad.tar', extra=extra, corrupt=corrupt), target, A)
    assert not target.exists()
    assert not (tmp_path / 'escape').exists()


def test_snapshot_preserves_actual_records(tmp_path):
    data = tmp_path / 'data' / 'm1'
    data.mkdir(parents=True)
    with sqlite3.connect(data / 'm1.sqlite3') as db:
        db.execute('CREATE TABLE reservations (id INTEGER PRIMARY KEY, owner TEXT)')
        db.execute("INSERT INTO reservations VALUES (1, 'student')")
    assert release.snapshot(data.parent, tmp_path / 'backup') == {'m1': {'reservations': 1}}
    with sqlite3.connect(tmp_path / 'backup' / 'm1.sqlite3') as db:
        assert db.execute('SELECT * FROM reservations').fetchall() == [(1, 'student')]


def configured(tmp_path, monkeypatch):
    deployer = release.Deployer(tmp_path, 'staging', 18001)
    release.atomic_json(deployer.state, {'current': B, 'previous': A, 'schemas': SCHEMA})
    target = deployer.root / 'releases' / A
    target.mkdir(parents=True)
    release.atomic_json(target / 'manifest.json', {'sha': A, 'schemas': SCHEMA})
    release.atomic_json(target / 'verified.json', {'current': A})
    calls = []
    monkeypatch.setattr(deployer, 'compose', lambda sha, *args: calls.append((sha, *args)))
    monkeypatch.setattr(deployer, 'verify', lambda sha: calls.append((sha, 'verify')))
    return deployer, calls


def test_rollback_schema_mismatch_never_stops_service(tmp_path, monkeypatch):
    deployer, calls = configured(tmp_path, monkeypatch)
    release.atomic_json(deployer.root / 'releases' / A / 'manifest.json', {'schemas': {}})
    with pytest.raises(ValueError):
        deployer.rollback(A)
    assert calls == []


def test_rollback_backup_failure_restarts_current(tmp_path, monkeypatch):
    deployer, calls = configured(tmp_path, monkeypatch)
    def fail(*args):
        raise OSError('disk full')
    monkeypatch.setattr(release, 'snapshot', fail)
    with pytest.raises(OSError):
        deployer.rollback(A)
    assert (B, 'up', '-d', '--no-build') in calls
    assert json.loads(deployer.state.read_text(encoding='utf-8'))['current'] == B


def test_rollback_data_loss_fails_and_restores_current_code(tmp_path, monkeypatch):
    deployer, calls = configured(tmp_path, monkeypatch)
    counts = iter([{'m1': {'reservations': 2}}, {'m1': {'reservations': 1}}])
    monkeypatch.setattr(release, 'snapshot', lambda *args: next(counts))
    with pytest.raises(RuntimeError, match='数据保留'):
        deployer.rollback(A)
    assert (B, 'up', '-d', '--no-build') in calls
    assert json.loads(deployer.state.read_text(encoding='utf-8'))['current'] == B


def test_rollback_success_records_version_and_counts(tmp_path, monkeypatch):
    deployer, calls = configured(tmp_path, monkeypatch)
    monkeypatch.setattr(release, 'snapshot', lambda *args: {'m1': {'reservations': 2}})
    deployer.rollback(A)
    result = json.loads((deployer.root / 'last-result.json').read_text(encoding='utf-8'))
    assert result['current'] == A and result['previous'] == B
    assert result['data_counts_before'] == result['data_counts_after']
    assert (A, 'verify') in calls
