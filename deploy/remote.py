"""Actions SSH 传输：固定主机密钥验证，凭据仅从环境读取，不进入日志。"""
import argparse
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


def run(args, *, phase, timeout):
    try:
        subprocess.run(args, check=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f'{phase}超时（{timeout}s）；无法确认远端最终状态，请先核对再重试'
        ) from None
    except subprocess.CalledProcessError as error:
        if error.returncode == 255:
            raise RuntimeError(
                f'{phase}：SSH/SCP 会话失败（退出码 255），请检查连接、传输或身份验证'
            ) from None
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=('deploy', 'rollback', 'verify'))
    parser.add_argument('--environment', required=True, choices=('staging', 'production'))
    parser.add_argument('--sha', required=True)
    parser.add_argument('--archive', default='.release/release.tar')
    args = parser.parse_args()
    from release import validate_sha
    validate_sha(args.sha)
    required = ('DEPLOY_HOST', 'DEPLOY_USER', 'DEPLOY_ROOT', 'DEPLOY_SSH_KEY', 'DEPLOY_KNOWN_HOSTS', 'APP_PORT')
    if any(not os.getenv(key) for key in required):
        raise RuntimeError('环境尚未配置完整的部署变量、SSH 密钥与已核验主机密钥')
    host, user, root = (os.environ[key] for key in ('DEPLOY_HOST', 'DEPLOY_USER', 'DEPLOY_ROOT'))
    if not re.fullmatch(r'[A-Za-z0-9.-]+', host) or not re.fullmatch(r'[A-Za-z0-9_-]+', user):
        raise ValueError('SSH 主机或用户名格式不合法')
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', root) or '..' in root.split('/') or root == '/':
        raise ValueError('部署根目录必须是专用的绝对路径')
    ssh_port = str(int(os.getenv('DEPLOY_SSH_PORT', '22')))
    app_port = str(int(os.environ['APP_PORT']))
    destination = f'{user}@{host}'
    with tempfile.TemporaryDirectory() as temp:
        key, hosts = Path(temp) / 'key', Path(temp) / 'known_hosts'
        key.write_text(os.environ['DEPLOY_SSH_KEY'].strip() + '\n', encoding='utf-8')
        key.chmod(0o600)
        hosts.write_text(os.environ['DEPLOY_KNOWN_HOSTS'].strip() + '\n', encoding='utf-8')
        options = ['-i', str(key), '-o', f'UserKnownHostsFile={hosts}', '-o', 'StrictHostKeyChecking=yes',
                   '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                   '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=15',
                   '-o', 'ServerAliveCountMax=3']
        ssh = ['ssh', *options, '-p', ssh_port, destination]
        scp = ['scp', *options, '-P', ssh_port]
        inbox = f'{root}/incoming/{args.environment}/{args.sha}'
        run([*ssh, shlex.join(['mkdir', '-p', inbox])], phase='创建远端收件目录', timeout=60)
        run([*scp, str(Path(__file__).with_name('release.py')), f'{destination}:{inbox}/release.py'],
            phase='上传发布脚本', timeout=600)
        if args.operation == 'deploy':
            run([*scp, args.archive, f'{destination}:{inbox}/release.tar'], phase='上传发布包', timeout=600)
        command = ['python3', f'{inbox}/release.py', args.operation, '--root', root,
                   '--environment', args.environment, '--port', app_port, '--sha', args.sha]
        if args.operation == 'deploy':
            command += ['--archive', f'{inbox}/release.tar']
        run([*ssh, shlex.join(command)], phase='等待远端执行', timeout=900)
        run([*scp, f'{destination}:{root}/{args.environment}/last-result.json', 'deployment-result.json'],
            phase='取回发布结果', timeout=60)


if __name__ == '__main__':
    main()
