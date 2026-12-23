"""覆盖发布入口的时间预算及错误阶段，不连接 SSH 或真实 Docker。"""
import subprocess
import sys

import pytest

from deploy import release, remote


SHA = 'a' * 40


@pytest.mark.parametrize('operation, expected', [
    ('deploy', [('ssh', 60), ('scp', 600), ('scp', 600), ('ssh', 900), ('scp', 60)]),
    ('rollback', [('ssh', 60), ('scp', 600), ('ssh', 900), ('scp', 60)]),
    ('verify', [('ssh', 60), ('scp', 600), ('ssh', 900), ('scp', 60)]),
])
def test_remote_cli_has_phase_budgets(monkeypatch, operation, expected):
    monkeypatch.setitem(sys.modules, 'release', release)
    monkeypatch.setattr(sys, 'argv', ['remote.py', operation, '--environment', 'staging', '--sha', SHA])
    for name, value in {
        'DEPLOY_HOST': 'deploy.example', 'DEPLOY_USER': 'deploy', 'DEPLOY_ROOT': '/srv/rooms',
        'DEPLOY_SSH_KEY': 'not-a-real-key', 'DEPLOY_KNOWN_HOSTS': 'not-a-real-host-key', 'APP_PORT': '18001',
    }.items():
        monkeypatch.setenv(name, value)

    calls = []

    def fake_run(command, *, check, timeout):
        assert check is True
        assert 'StrictHostKeyChecking=yes' in command
        assert 'ConnectTimeout=20' in command
        assert 'ServerAliveInterval=15' in command
        assert 'ServerAliveCountMax=3' in command
        calls.append((command[0], timeout))

    monkeypatch.setattr(remote.subprocess, 'run', fake_run)
    remote.main()
    assert calls == expected


def test_unresponsive_client_is_terminated():
    with pytest.raises(RuntimeError, match=r'取回发布结果超时（0.1s）') as caught:
        remote.run([sys.executable, '-c', 'import time; time.sleep(10)'],
                   phase='取回发布结果', timeout=0.1)
    assert '无法确认远端最终状态' in str(caught.value)


def test_ssh_failure_identifies_phase(monkeypatch):
    def fake_run(command, **kwargs):
        raise subprocess.CalledProcessError(255, command)

    monkeypatch.setattr(remote.subprocess, 'run', fake_run)
    with pytest.raises(RuntimeError, match='上传发布包：SSH/SCP 会话失败'):
        remote.run(['scp'], phase='上传发布包', timeout=600)


@pytest.mark.parametrize('action, timeout', [('config', 60), ('stop', 120), ('up', 300), ('exec', 60)])
def test_remote_docker_timeout_is_distinct(tmp_path, monkeypatch, action, timeout):
    def fake_run(command, *, check, timeout, env):
        assert check is True
        assert env['RELEASE_SHA'] == SHA
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(release.subprocess, 'run', fake_run)
    deployer = release.Deployer(tmp_path, 'staging', 18001)
    with pytest.raises(release.ReleaseCommandTimeout,
                       match=rf'服务器端 docker compose {action} 超时（{timeout}s）'):
        deployer.compose(SHA, action)


def test_docker_load_has_budget_before_stopping_service(tmp_path, monkeypatch):
    monkeypatch.setattr(release, 'unpack', lambda *args: {})
    deployer = release.Deployer(tmp_path, 'staging', 18001)

    def fake_run(command, *, check, timeout):
        assert command[:2] == ['docker', 'load']
        assert check and timeout == 600
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(release.subprocess, 'run', fake_run)
    with pytest.raises(release.ReleaseCommandTimeout, match='服务器端 docker load 超时'):
        deployer.deploy('archive.tar', SHA)
    assert not deployer.state.exists()
