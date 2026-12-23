"""服务器发布器：不可变镜像、停止写入后备份、健康/版本验证、兼容性回滚。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
import urllib.request


def validate_sha(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{40}', value):
        raise ValueError('版本必须为完整的40位提交 SHA')
    return value


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def unpack(archive, target, sha):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        prepared = Path(temporary) / 'release'
        manifest = _unpack(archive, prepared, sha)
        if target.exists():
            if json.loads((target / 'manifest.json').read_text(encoding='utf-8')) != manifest:
                raise ValueError('同一 SHA 不允许覆盖为不同发布包')
        else:
            prepared.rename(target)
        return manifest


def _unpack(archive, target, sha):
    """只接受固定文件名，不执行归档中的脚本或符号链接。"""
    allowed = {'manifest.json', 'images.tar', 'compose.release.yml'}
    with tarfile.open(archive) as source:
        members = source.getmembers()
        if {m.name for m in members} != allowed or len(members) != len(allowed):
            raise ValueError('发布归档文件清单不正确')
        if any(not m.isfile() for m in members):
            raise ValueError('发布归档不允许目录或链接')
        manifest = json.load(source.extractfile('manifest.json'))
        if manifest['sha'] != validate_sha(sha):
            raise ValueError('归档版本与 CI 提交不一致')
        target.mkdir(parents=True, exist_ok=True)
        for member in members:
            with source.extractfile(member) as reader, (target / member.name).open('wb') as writer:
                while chunk := reader.read(1024 * 1024):
                    writer.write(chunk)
    for name in ('images.tar', 'compose.release.yml'):
        hasher = hashlib.sha256()
        with (target / name).open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        if manifest['files'][name] != digest:
            raise ValueError(f'发布文件校验失败：{name}')
    return manifest


def snapshot(data, destination):
    destination.mkdir(parents=True, exist_ok=True)
    result = {}
    for module in ('m1', 'm2', 'm3'):
        original = data / module / f'{module}.sqlite3'
        if not original.exists():
            continue
        with sqlite3.connect(f'file:{original.as_posix()}?mode=ro', uri=True) as source:
            with sqlite3.connect(destination / original.name) as backup:
                source.backup(backup)
                if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('备份完整性校验失败')
            result[module] = {name: source.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                              for (name,) in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
                              if re.fullmatch(r'[a-zA-Z0-9_]+', name)}
    atomic_json(destination / 'counts.json', result)
    return result


class ReleaseCommandTimeout(RuntimeError):
    """服务器侧的 Docker 子进程超过时间预算。"""


def run_docker(command, *, phase, timeout, **kwargs):
    try:
        return subprocess.run(command, check=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        raise ReleaseCommandTimeout(f'服务器端 {phase} 超时（{timeout}s）') from None


class Deployer:
    keep_releases = 3
    keep_backups = 5

    def __init__(self, root, environment, port):
        if not Path(root).is_absolute():
            raise ValueError('部署目录必须是绝对路径')
        root = Path(root).resolve()
        if not root.is_absolute() or root == Path(root.anchor) or root in (Path('/etc'), Path('/usr'), Path('/home')):
            raise ValueError('请使用专用部署目录')
        if environment not in ('staging', 'production') or not 1024 <= port <= 65535:
            raise ValueError('环境或端口无效')
        self.root = root / environment
        self.root.mkdir(parents=True, exist_ok=True)
        self.environment, self.port = environment, port
        self.state = self.root / 'state.json'
        self.data = self.root / 'data'
        self.secrets = self.root / 'service.env'
        if not self.secrets.exists():
            with self.secrets.open('x', encoding='utf-8') as stream:
                for key in ('M1_SERVICE_TOKEN_M2', 'M1_SERVICE_TOKEN_M3', 'M1_COMMON_SERVICE_TOKEN',
                            'M2_COMMON_SERVICE_TOKEN', 'M1_CODE_KEY'):
                    stream.write(f'{key}={secrets.token_urlsafe(40)}\n')
            self.secrets.chmod(0o600)
        for module in ('m1', 'm2', 'm3'):
            (self.data / module).mkdir(parents=True, exist_ok=True)

    def compose(self, sha, *args):
        action = args[0]
        timeout = {'stop': 120, 'up': 300}.get(action, 60)
        return run_docker(['docker', 'compose', '--project-name', f'selfstudy-{self.environment}',
            '--env-file', str(self.secrets), '-f', str(self.root / 'releases' / sha / 'compose.release.yml'), *args],
            phase=f'docker compose {action}', timeout=timeout,
            env={**os.environ, 'RELEASE_SHA': sha, 'DATA_ROOT': str(self.data), 'APP_PORT': str(self.port)})

    def verify(self, sha):
        # 从统一网关容器检查三服务，不把内部端口公开暴露。
        manifest = json.loads((self.root / 'releases' / sha / 'manifest.json').read_text(encoding='utf-8'))
        urls = ['http://m1:8000/version', 'http://m2:8080/version', 'http://127.0.0.1:8001/version']
        if 'assistant' in manifest.get('services', []):
            urls.append('http://assistant:8090/health')
        script = "import json,urllib.request; expected=" + repr(sha) + "; " + (
            "rows=[json.load(urllib.request.urlopen(u,timeout=3)) for u in "
            + repr(urls) + "]; "
            "assert all(r['git_sha']==expected for r in rows),rows; print(json.dumps(rows))")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/health', timeout=3) as response:
                    if json.load(response)['status'] != 'ok':
                        raise RuntimeError('健康检查失败')
                self.compose(sha, 'exec', '-T', 'm3', 'python', '-c', script)
                return
            except ReleaseCommandTimeout:
                raise
            except (OSError, subprocess.CalledProcessError, ValueError, RuntimeError):
                time.sleep(2)
        raise RuntimeError('发布后健康检查或三模块版本验证超时')

    def prune(self, sha):
        """只清理本环境内的历史发布与备份：当前、上一个与本次发布永不删除。"""
        state = json.loads(self.state.read_text()) if self.state.exists() else {}
        protected = {name for name in (state.get('current'), state.get('previous'), sha) if name}
        self._trim(self.root / 'releases', self.keep_releases, protected)
        self._trim(self.root / 'backups', self.keep_backups, set())

    def _trim(self, directory, keep, protected):
        if not directory.is_dir():
            return
        folders = sorted((p for p in directory.iterdir() if p.is_dir() and not p.is_symlink()),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        removed = 0
        for index, folder in enumerate(folders):
            if folder.name in protected or index < keep:
                continue
            shutil.rmtree(folder)
            removed += 1
        if removed:
            print(f'已清理 {directory.name}/：{removed} 项，保留 {len(folders) - removed} 项', flush=True)

    def deploy(self, archive, sha):
        old = json.loads(self.state.read_text(encoding='utf-8')) if self.state.exists() else {}
        previous = old.get('current')
        destination = self.root / 'releases' / sha
        manifest = unpack(archive, destination, sha)
        run_docker(['docker', 'load', '-i', str(destination / 'images.tar')],
                   phase='docker load', timeout=600)
        self.compose(sha, 'config', '--quiet')
        if previous:
            self.compose(previous, 'stop')
        backup = self.root / 'backups' / f'{time.time_ns()}-{previous or "initial"}'
        started = False
        try:
            snapshot(self.data, backup)
            started = True
            self.compose(sha, 'up', '-d', '--no-build')
            self.verify(sha)
        except Exception:
            self.compose(sha, 'stop')
            # 只在相同 schema 下自动退回代码；绝不静默恢复旧库覆盖新数据。
            if previous and (not started or old['schemas'] == manifest['schemas']):
                self.compose(previous, 'up', '-d', '--no-build')
                self.verify(previous)
            raise
        value = {'current': sha, 'previous': previous if previous != sha else old.get('previous'),
                 'schemas': manifest['schemas'], 'backup': str(backup), 'verified_at': time.time()}
        atomic_json(self.state, value)
        atomic_json(destination / 'verified.json', value)
        atomic_json(self.root / 'last-result.json', {'operation': 'deploy', 'success': True, **value})
        # 状态落盘之后再清理，保证不会出现「状态指向已删除目录」。
        try:
            self.prune(sha)
        except OSError as error:
            print(f'历史发布清理失败（不影响本次部署）：{error}', flush=True)

    def rollback(self, target=None):
        old = json.loads(self.state.read_text(encoding='utf-8'))
        target = validate_sha(target or old.get('previous'))
        if target == old['current']:
            raise ValueError('回滚目标必须不同于当前版本')
        manifest = json.loads((self.root / 'releases' / target / 'manifest.json').read_text(encoding='utf-8'))
        if not (self.root / 'releases' / target / 'verified.json').is_file():
            raise ValueError('目标版本未在此环境成功部署并验证')
        if manifest['schemas'] != old['schemas']:
            raise ValueError('目标数据库版本不兼容；需人工迁移方案，禁止自动覆盖现有数据')
        self.compose(old['current'], 'stop')
        backup = self.root / 'backups' / f'{time.time_ns()}-rollback'
        try:
            before = snapshot(self.data, backup)
            self.compose(target, 'up', '-d', '--no-build')
            self.verify(target)
            after = snapshot(self.data, backup / 'after')
            for module, tables in before.items():
                for table, count in tables.items():
                    if table in ('c_sessions', 'c_login_attempts'):
                        continue
                    if after.get(module, {}).get(table, 0) < count:
                        raise RuntimeError(f'回滚数据保留校验失败：{module}.{table}')
        except Exception:
            self.compose(target, 'stop')
            self.compose(old['current'], 'up', '-d', '--no-build')
            self.verify(old['current'])
            raise
        value = {'current': target, 'previous': old['current'], 'schemas': old['schemas'],
                 'backup': str(backup), 'verified_at': time.time()}
        atomic_json(self.state, value)
        atomic_json(self.root / 'last-result.json', {'operation': 'rollback', 'success': True,
                    'data_counts_before': before, 'data_counts_after': after, **value})


def main():
    parser = argparse.ArgumentParser(description='完整系统发布与可验证回滚')
    parser.add_argument('operation', choices=('deploy', 'rollback', 'verify'))
    parser.add_argument('--root', required=True)
    parser.add_argument('--environment', required=True, choices=('staging', 'production'))
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--sha', type=validate_sha)
    parser.add_argument('--archive')
    args = parser.parse_args()
    deployer = Deployer(args.root, args.environment, args.port)
    # 服务器侧也串行化，防止网页手动操作和 CI 同时发布。
    import fcntl
    with (deployer.root / '.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.operation == 'deploy':
            if not args.sha or not args.archive:
                parser.error('deploy 需要 --sha 和 --archive')
            deployer.deploy(args.archive, args.sha)
        elif args.operation == 'rollback':
            deployer.rollback(args.sha)
        else:
            deployer.verify(args.sha or json.loads(deployer.state.read_text(encoding='utf-8'))['current'])


if __name__ == '__main__':
    main()
