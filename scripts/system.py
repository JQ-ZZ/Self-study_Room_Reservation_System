"""统一环境配置、迁移与进程管理。执行 start 才启动服务。"""
from __future__ import annotations

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SERVICE = ROOT / 'm2_demo/backend/services/m2'


def python_path(name):
    return ROOT / name / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def environment(directory, ports=(8000, 8080, 8001)):
    """配置仅存本地忽略目录；每个服务独立凭据，不进入启动命令行。"""
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    config = directory / 'config.json'
    if config.exists():
        values = json.loads(config.read_text(encoding='utf-8'))
    else:
        values = {name: secrets.token_urlsafe(40) for name in (
            'M1_SERVICE_TOKEN_M2', 'M1_SERVICE_TOKEN_M3', 'M1_COMMON_SERVICE_TOKEN',
            'M2_COMMON_SERVICE_TOKEN', 'M1_CODE_KEY')}
        config.write_text(json.dumps(values, indent=2), encoding='utf-8')
    env = os.environ.copy()
    env.update(values)
    env.update(PYTHONIOENCODING='utf-8', PYTHONPATH=str(ROOT),
        COMMON_BASE_URL=f'http://127.0.0.1:{ports[2]}',
        M1_DB=str(directory / 'm1.sqlite3'),
        M2_DATABASE_URL='sqlite:///' + (directory / 'm2.sqlite3').as_posix(),
        M2_M1_BASE_URL=f'http://127.0.0.1:{ports[0]}',
        M2_AUTO_CREATE_TABLES='false', M2_DEMO_MODE='false', M2_WORKER_ENABLED='true',
        M2_APPROVAL_TIMEOUT_SECONDS='86400',
        M3_DATABASE_URL='sqlite:///' + (directory / 'm3.sqlite3').as_posix(),
        M3_M1_BASE_URL=f'http://127.0.0.1:{ports[0]}',
        M3_M2_BASE_URL=f'http://127.0.0.1:{ports[1]}',
        M3_M1_MODE='service', M3_M1_SERVICE_TOKEN=values['M1_SERVICE_TOKEN_M3'],
        M3_SERVICE_TOKEN_M1=values['M1_COMMON_SERVICE_TOKEN'],
        M3_SERVICE_TOKEN_M2=values['M2_COMMON_SERVICE_TOKEN'])
    return env


def migrate(env):
    from m1_demo.migrations import migrate as migrate_m1
    migrate_m1(env['M1_DB'])
    subprocess.run([str(python_path('.venv-m2')), '-m', 'alembic', 'upgrade', 'head'],
                   cwd=SERVICE, env=env, check=True)
    subprocess.run([sys.executable, '-m', 'm3.manage', 'migrate'], cwd=ROOT, env=env, check=True)


def initialize(env):
    from sqlalchemy import select
    from shared.db import database
    from shared.models import User
    from shared.security import new_user
    migrate(env)
    engine, sessions = database(env['M3_DATABASE_URL'])
    try:
        with sessions() as db:
            exists = db.scalar(select(User.id).where(User.role == 'admin', User.active.is_(True)))
        if not exists:
            password = getpass('设置 admin 管理员密码（至少12位，不回显）：')
            if len(password) < 12 or password != getpass('再次输入密码：'):
                raise ValueError('密码长度不足或两次不一致，未创建账号')
            with sessions.begin() as db:
                db.add(new_user('admin', password, '管理员', 'admin'))
        print('初始化完成。使用 admin 登录，在“用户与权限”创建学生、两级审批人、维修人员。')
    finally:
        engine.dispose()


def start(env, directory, ports=(8000, 8080, 8001), check=False, assistant=False):
    import httpx
    import socket
    if assistant:
        node = shutil.which('node')
        if not node or not (ROOT / 'agent/node_modules/@deepseek-ai/dsh-tools').exists():
            raise RuntimeError('请先安装 Node.js 24 并执行 npm ci --prefix agent')
        env = env.copy()
        private = ROOT / '.runtime/assistant.env'
        if private.exists():
            for line in private.read_text(encoding='utf-8-sig').splitlines():
                key, sep, value = line.partition('=')
                if sep and key in ('DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL'):
                    env[key] = value.strip()
        env.update(ASSISTANT_RUNTIME_URL='http://127.0.0.1:8090',
                   QIXUE_API_URL=f'http://127.0.0.1:{ports[2]}', HOST='127.0.0.1', PORT='8090')
    for port in (*ports, *([8090] if assistant else [])):
        with socket.socket() as sock:
            try:
                sock.bind(('127.0.0.1', port))
            except OSError as exc:
                raise RuntimeError(f'端口 {port} 已被占用，请先确认已有服务；未停止任何已有进程') from exc
    processes, streams = [], []
    try:
        if assistant:
            stream = (Path(directory) / 'assistant.log').open('a', encoding='utf-8')
            streams.append(stream)
            processes.append(subprocess.Popen([node, 'agent/server.mjs'], cwd=ROOT, env=env,
                stdout=stream, stderr=stream, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
        for index, entry in enumerate(('m1_demo.app:app', 'app.main:app', 'm3.app:create_app')):
            interpreter = str(python_path('.venv-m2')) if index == 1 else sys.executable
            command = [interpreter, '-m', 'uvicorn', entry, '--host', '127.0.0.1', '--port', str(ports[index])]
            if index == 1:
                command += ['--app-dir', str(SERVICE)]
            if index == 2:
                command += ['--factory']
            stream = (Path(directory) / f'm{index + 1}.log').open('a', encoding='utf-8')
            streams.append(stream)
            processes.append(subprocess.Popen(command, cwd=ROOT, env=env, stdout=stream, stderr=stream,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
        with httpx.Client(timeout=2, trust_env=False) as client:
            for port, path in zip(ports, ('/openapi.json', '/health', '/health')):
                for _ in range(60):
                    if any(p.poll() is not None for p in processes):
                        raise RuntimeError(f'服务启动失败，请检查 {directory} 中日志')
                    try:
                        if client.get(f'http://127.0.0.1:{port}{path}').is_success:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(.5)
                else:
                    raise RuntimeError('服务启动超时，请检查日志')
        print(f'业务服务已就绪。统一入口：http://127.0.0.1:{ports[2]}' + ('；助手入口：/assistant' if assistant else ''), flush=True)
        if check:
            return
        print('保持本窗口运行。按 Ctrl+C 仅停止本次启动的进程。', flush=True)
        while all(p.poll() is None for p in processes):
            time.sleep(1)
        raise RuntimeError('一个服务意外退出，正在清理本次启动的其余服务，请查看日志')
    except KeyboardInterrupt:
        print('正在停止本次启动的服务。')
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for stream in streams:
            stream.close()


def main():
    parser = argparse.ArgumentParser(description='统一系统管理')
    parser.add_argument('command', choices=('init', 'migrate', 'start', 'docker-env'))
    parser.add_argument('--data-dir', type=Path, default=ROOT / '.runtime')
    parser.add_argument('--assistant', action='store_true', help='同时启动官方 DSH 业务助手')
    args = parser.parse_args()
    directory = args.data_dir.resolve()
    env = environment(directory)
    if args.command == 'docker-env':
        values = json.loads((directory / 'config.json').read_text(encoding='utf-8'))
        (directory / 'compose.env').write_text(''.join(f'{key}={value}\n' for key, value in values.items()), encoding='utf-8')
        print('容器配置已生成于 .runtime/compose.env（包含服务密钥，不要提交）')
    elif args.command == 'init':
        initialize(env)
    elif args.command == 'migrate':
        migrate(env)
    else:
        start(env, directory, assistant=args.assistant)


if __name__ == '__main__':
    main()
