from concurrent.futures import ThreadPoolExecutor

import httpx
from sqlalchemy import select
from test_m2_flow import approve, submit

from app.common_events import deliver
from app.db import utcnow
from app.models import CommonEvent


def test_public_events_retry_with_same_event_ids(client, auth, settings, monkeypatch):
    submit(client, auth)
    settings.common_base_url = "http://common.test"
    settings.common_service_token = "2" * 40
    original = httpx.Client
    failed = [True]
    requests = []

    def handle(request):
        requests.append(request.content)
        return httpx.Response(503 if failed[0] else 200, json={"id": 1})

    monkeypatch.setattr(httpx, "Client", lambda **kw: original(**kw, transport=httpx.MockTransport(handle)))
    factory = client.app.state.session_factory
    deliver(factory, settings)
    with factory.begin() as db:
        rows = db.scalars(select(CommonEvent)).all()
        assert len(rows) == 2
        assert all(not r.delivered and r.attempts == 1 and r.last_error for r in rows)
        for row in rows:
            row.next_run = utcnow()
    failed[0] = False
    deliver(factory, settings)
    assert requests[:2] == requests[2:]
    with factory() as db:
        assert all(r.delivered for r in db.scalars(select(CommonEvent)))


def test_concurrent_approvals_only_one_wins(client, auth):
    first = submit(client, auth)
    second = submit(client, auth, username="student2")
    for item in (first, second):
        assert approve(client, auth, item["id"], "approver1").status_code == 200
    auth("approver2")
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda item: approve(client, auth, item["id"], "approver2").status_code,
                              (first, second)))
    assert sorted(codes) == [200, 409]
