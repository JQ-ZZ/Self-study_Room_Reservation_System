"""SQLite 版本化迁移；兼容原 user_version=1 数据，不删除原有记录。"""
import sqlite3
from pathlib import Path


def migrate(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=15)
    try:
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        for script in sorted(Path(__file__).with_name('migrations').glob('*.sql')):
            revision = int(script.name.split('_')[0])
            if revision > version:
                connection.executescript('BEGIN IMMEDIATE;\n' + script.read_text(encoding='utf-8')
                                         + f'\nPRAGMA user_version={revision};\nCOMMIT;')
    finally:
        connection.close()
