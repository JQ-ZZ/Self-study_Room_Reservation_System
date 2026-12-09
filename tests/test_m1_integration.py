import json
import sqlite3

import httpx

from m1_demo import app as m1
from m1_demo.integration import drain_events
from m1_demo.migrations import migrate


def test_upgrade_preserves_original_database_and_retries_events(tmp_path, monkeypatch):
    path = tmp_path / 'original.sqlite3'
    monkeypatch.setattr(m1, 'DB', str(path))
    original = (m1.ROOT / 'migrations/001_initial.sql').read_text(encoding='utf-8')
    with sqlite3.connect(path) as connection:
        connection.executescript(original + '\nPRAGMA user_version=1;')
        connection.execute("INSERT INTO rooms VALUES(9,'原教室','原区域',8,23,1)")
    migrate(path)
    migrate(path)
    with m1.db(True) as connection:
        assert connection.execute('SELECT name FROM rooms WHERE id=9').fetchone()[0] == '原教室'
        connection.execute("INSERT INTO seats VALUES(1,9,'01',1,1)")
        connection.execute("INSERT INTO reservations VALUES(1,'owner',1,'2030-01-01T10:00:00','2030-01-01T11:00:00','reserved','2030-01-01T08:00:00')")
    monkeypatch.setenv('COMMON_BASE_URL', 'http://common.test')
    monkeypatch.setenv('M1_COMMON_SERVICE_TOKEN', 'secret' * 8)
    failed = [True]
    payloads = []

    def handle(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(503 if failed[0] else 200, json={'id': 1})

    original_client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original_client(**kwargs, transport=httpx.MockTransport(handle)))
    drain_events(m1.db)
    with m1.db(True) as connection:
        rows = connection.execute('SELECT * FROM common_outbox').fetchall()
        assert len(rows) == 2
        assert all(r['delivered'] == 0 and r['attempts'] == 1 and r['last_error'] for r in rows)
        connection.execute('UPDATE common_outbox SET next_run=0')
    failed[0] = False
    drain_events(m1.db)
    assert payloads[:2] == payloads[2:]
    with m1.db() as connection:
        assert connection.execute('SELECT COUNT(*) FROM common_outbox WHERE delivered=1').fetchone()[0] == 2
