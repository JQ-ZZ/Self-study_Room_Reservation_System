"""以本人账号启动官方 DSH 插件演示；凭据只通过子进程环境传递。"""
import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess

import httpx

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8001')
    parser.add_argument('--check', action='store_true', help='只验证官方 CLI 能解析插件配置，不登录或启动服务')
    args = parser.parse_args()
    cli = ROOT / '.runtime/dsh-cli/node_modules/@deepseek-ai/dsh/lib/bin.js'
    node = shutil.which('node')
    if not node or not cli.exists():
        raise SystemExit('请先安装 Node.js，并执行 npm install --prefix .runtime/dsh-cli @deepseek-ai/dsh@0.0.1-rc.5')
    patch = ROOT / '.runtime/qixue-dsh.patch.yml'
    # 官方 Loader 以 profile 目录解析相对模块名，因此使用可移植生成的绝对 file URL。
    patch.write_text('- insert:\n    - id: qixue-business\n      name: ' +
                     json.dumps((ROOT / 'agent/plugin.mjs').as_uri()) + '\n' +
                     '- id: system-prompt\n  config:\n    personaPrefix: >-\n' +
                     '      你是栖学校园空间助手，使用简体中文。优先使用 qixue-business 业务工具。\n' +
                     '      缺少时间或目标时先询问。工具返回 confirmation 仅表示待确认，不能声称执行成功。\n' +
                     '      写操作必须由用户打开 confirmation_url 手动确认，不得通过其他工具代为点击或调用确认接口。\n', encoding='utf-8')
    env = {**os.environ, 'DSH_HOME': str(ROOT / '.runtime/dsh-home'), 'DSH_TELEMETRY_DISABLED': '1', 'DSH_TOOLS_MODE': 'native'}
    command = [node, str(cli), '--profile', 'web', '--patch', str(patch)]
    if args.check:
        result = subprocess.run([*command, '--dump-config'], env=env, cwd=ROOT, capture_output=True, check=True)
        text = result.stdout.decode('utf-8')
        if 'qixue-business' not in text or (ROOT / 'agent/plugin.mjs').as_uri() not in text:
            raise SystemExit('官方 DSH 配置中未找到业务插件')
        print('官方 DSH CLI 配置验证通过：业务插件使用绝对模块地址，无相对路径歧义。')
        return
    with httpx.Client(base_url=args.url, timeout=20, trust_env=False, follow_redirects=False) as client:
        response = client.post('/api/auth/login', json={'username': input('业务账号：').strip(), 'password': getpass('业务密码（不回显）：')})
        if not response.is_success:
            raise SystemExit('登录失败，请检查账号、密码和业务服务地址')
        token = response.json()['access_token']
        env.update(QIXUE_API_URL=args.url, QIXUE_SESSION_TOKEN=token)
        private = ROOT / '.runtime/assistant.env'
        if private.exists():
            for line in private.read_text(encoding='utf-8-sig').splitlines():
                key, sep, value = line.partition('=')
                if sep and key in ('DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL'):
                    env[key] = value.strip()
        try:
            print('即将启动本地官方 DSH。写操作须在业务网页以同一账号确认；退出后本次插件会话失效。')
            subprocess.run(command, env=env, cwd=ROOT, check=True)
        finally:
            try:
                client.post('/api/auth/logout', headers={'Authorization': 'Bearer ' + token})
            except httpx.HTTPError:
                pass  # 不输出令牌；离线时由服务端会话过期机制回收。


if __name__ == '__main__':
    main()
