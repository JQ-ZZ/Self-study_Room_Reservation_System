"""CI 将经过构建验证的三个镜像打成一个绑定提交 SHA 的发布包。"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

from release import validate_sha

ROOT = Path(__file__).resolve().parents[1]


def migration_head(folder):
    revisions, parents = set(), set()
    for file in folder.glob('*.py'):
        for node in ast.parse(file.read_text(encoding='utf-8')).body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
            for target in targets:
                if isinstance(target, ast.Name) and target.id in ('revision', 'down_revision'):
                    value = ast.literal_eval(node.value)
                    if value:
                        (revisions if target.id == 'revision' else parents).add(value)
    heads = revisions - parents
    if len(heads) != 1:
        raise ValueError('迁移必须只有一个明确的 head')
    return heads.pop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--sha', required=True, type=validate_sha)
    parser.add_argument('--output', default='.release')
    args = parser.parse_args()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    for module in ('m1', 'm2', 'm3', 'assistant'):
        subprocess.run(['docker', 'build', '--target', module, '-t', f'selfstudy-{module}:{args.sha}', '.'],
                       cwd=ROOT, check=True)
    subprocess.run(['docker', 'save', '-o', str(output / 'images.tar'),
                    *[f'selfstudy-{module}:{args.sha}' for module in ('m1', 'm2', 'm3', 'assistant')]], check=True)
    shutil.copyfile(ROOT / 'deploy/compose.release.yml', output / 'compose.release.yml')
    manifest = {'sha': args.sha, 'schemas': {
        'm1': max(int(p.name.split('_')[0]) for p in (ROOT / 'm1_demo/migrations').glob('*.sql')),
        'm2': migration_head(ROOT / 'm2_demo/backend/services/m2/alembic/versions'),
        'm3': migration_head(ROOT / 'm3/migrations/versions')}, 'services': ['m1', 'm2', 'm3', 'assistant'], 'files': {}}
    for name in ('images.tar', 'compose.release.yml'):
        with (output / name).open('rb') as stream:
            manifest['files'][name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    with tarfile.open(output / 'release.tar', 'w') as archive:
        for name in ('images.tar', 'compose.release.yml', 'manifest.json'):
            archive.add(output / name, arcname=name)


if __name__ == '__main__':
    main()
