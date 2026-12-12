from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import func, select

from conftest import assign_ticket, create_ticket, details, PASSWORD
from m3.models import Ticket, SyncJob, History
from m3.worker import escalate_once
from shared.assistant_models import Intent
from shared.models import Audit, Notification


def call(env, action, arguments=None, actor='alice', **extra):
    return env.client.post('/api/assistant/tools/call', headers=env.headers[actor],
        json={'action': action, 'arguments': arguments or {}, **extra})


def confirm(env, iid, actor='alice'):
    return env.client.post(f'/api/assistant/intents/{iid}/confirm', headers=env.headers[actor])


def proposal(env):
    response = call(env, 'report_fault', {'room_id': 1, 'description': '灯具故障，需要检查维修'})
    assert response.status_code == 200, response.text
    return response.json()['intent']['id']


def test_query_roles_and_tool_allowlist(env):
    for actor in env.users:
        response = env.client.get('/api/assistant/tools', headers=env.headers[actor])
        assert response.status_code == 200
        names = {row['name'] for row in response.json()}
        assert 'rooms' in names and 'confirm' not in names
        assert ('assign_ticket' in names) == (actor == 'admin')
    assert call(env, 'rooms').json()['data'][0]['id'] == 1
    assert call(env, 'assign_ticket', {'id': 'x', 'assignee_id': 'x'}).status_code == 403
    assert call(env, '../auth/login').status_code == 403
    assert call(env, 'ticket', {'id': '../../users'}).status_code == 422
    assert call(env, 'rooms', {'role': 'admin'}).status_code == 422
    assert call(env, 'report_fault', {'room_id': 1, 'description': '短'}).status_code == 422
    assert call(env, 'book_seat', {'seat_id': 1, 'start': '2030-01-02T09:00:00', 'end': '2030-01-02T10:00:00'}).status_code == 422


def test_prepare_does_not_write_confirm_once_and_no_cross_user(env):
    iid = proposal(env)
    with env.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Ticket)) == 0
    assert confirm(env, iid, 'bob').status_code == 404
    result = confirm(env, iid)
    assert result.status_code == 200 and result.json()['state'] == 'succeeded'
    tid = result.json()['result']['id']
    assert details(env, tid)['reporter_id'] == env.users['alice']
    assert confirm(env, iid).status_code == 409
    with env.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Ticket)) == 1
        assert db.scalar(select(func.count()).select_from(Audit).where(Audit.action == 'assistant_succeeded')) == 1


def test_concurrent_confirmation_only_one_submission(env):
    iid = proposal(env)
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: confirm(env, iid), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    with env.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Ticket)) == 1


def test_expiry_supersession_cancel_and_session_binding(env):
    first = proposal(env)
    second = proposal(env)
    assert confirm(env, first).status_code == 409
    env.clock[0] += timedelta(minutes=11)
    assert confirm(env, second).status_code == 409
    third = proposal(env)
    assert env.client.post(f'/api/assistant/intents/{third}/cancel', headers=env.headers['alice']).status_code == 200
    assert confirm(env, third).status_code == 409
    fourth = proposal(env)
    env.client.post('/api/auth/logout', headers=env.headers['alice'])
    login = env.client.post('/api/auth/login', json={'username': 'alice', 'password': PASSWORD}).json()
    env.headers['alice'] = {'Authorization': 'Bearer ' + login['access_token']}
    assert confirm(env, fourth).status_code == 409


def test_confirmation_rechecks_actual_business_state(env):
    tid = create_ticket(env)
    iid = call(env, 'cancel_ticket', {'id': tid}).json()['intent']['id']
    assert assign_ticket(env, tid).status_code == 202
    result = confirm(env, iid).json()
    assert result['state'] == 'failed'
    assert details(env, tid)['state'] == 'starting'


def test_ticket_cancel_owner_pending_only_transactional_and_no_escalation(env):
    tid = create_ticket(env)
    assert env.client.post(f'/api/m3/tickets/{tid}/cancel', headers=env.headers['bob']).status_code == 404
    assert env.client.post(f'/api/m3/tickets/{tid}/cancel', headers=env.headers['admin']).status_code == 403
    response = env.client.post(f'/api/m3/tickets/{tid}/cancel', headers=env.headers['alice'])
    assert response.json()['state'] == 'cancelled'
    assert assign_ticket(env, tid).status_code == 409
    env.clock[0] += timedelta(days=2)
    escalate_once(env.app)
    with env.app.state.sessions() as db:
        assert not db.get(Ticket, tid).escalated
        assert db.scalar(select(func.count()).select_from(SyncJob)) == 0
        assert db.scalar(select(History).where(History.ticket_id == tid, History.action == 'cancelled'))
        assert db.scalar(select(Audit).where(Audit.target == tid, Audit.action == 'cancelled'))
        assert db.scalar(select(Notification).where(Notification.text.like('%取消%')))


def test_conversations_and_missing_provider(env, monkeypatch):
    cid = env.client.post('/api/assistant/conversations', headers=env.headers['alice']).json()['id']
    assert env.client.get(f'/api/assistant/conversations/{cid}', headers=env.headers['bob']).status_code == 404
    assert call(env, 'report_fault', {'room_id': 1, 'description': '测试故障描述'}, actor='bob', conversation_id=cid).status_code == 404
    monkeypatch.delenv('ASSISTANT_RUNTIME_URL', raising=False)
    assert env.client.post(f'/api/assistant/conversations/{cid}/messages', headers=env.headers['alice'], json={'message': '查询工单'}).status_code == 503


def test_upstream_unknown_result_never_retries(env, monkeypatch):
    from fastapi import HTTPException
    async def unavailable(*args):
        raise HTTPException(503, '结果未知')
    iid = proposal(env)
    monkeypatch.setattr('shared.assistant.invoke', unavailable)
    assert confirm(env, iid).json()['state'] == 'unknown'
    assert confirm(env, iid).status_code == 409
    with env.app.state.sessions() as db:
        assert db.get(Intent, iid).state == 'unknown'


def test_chat_forwards_authenticated_identity_and_persists_result(env, monkeypatch):
    import httpx
    import json
    from shared.assistant_models import Conversation
    seen = []
    def runtime(request):
        seen.append((request.headers['authorization'], json.loads(request.content)))
        return httpx.Response(200, json={'text': '请补充要预约的日期和起止时间。', 'cards': []})
    monkeypatch.setenv('ASSISTANT_RUNTIME_URL', 'http://runtime')
    env.app.state.assistant_runtime_transport = httpx.MockTransport(runtime)
    cid = env.client.post('/api/assistant/conversations', headers=env.headers['alice']).json()['id']
    path = f'/api/assistant/conversations/{cid}/messages'
    assert env.client.post(path, headers=env.headers['bob'], json={'message': '越权'}).status_code == 404
    assert env.client.post(path, headers=env.headers['alice'], json={'message': '预约', 'role': 'admin'}).status_code == 422
    response = env.client.post(path, headers=env.headers['alice'], json={'message': '帮我预约一个座位'})
    assert response.json()['text'].startswith('请补充')
    assert seen[0][0] == env.headers['alice']['Authorization']
    assert seen[0][1]['history'] == []
    history = env.client.get(f'/api/assistant/conversations/{cid}', headers=env.headers['alice']).json()
    assert [m['role'] for m in history] == ['user', 'assistant']
    with env.app.state.sessions.begin() as db:
        c = db.get(Conversation, cid)
        assert c.lease_until is None
        c.lease_until = env.clock[0] + timedelta(minutes=2)
    assert env.client.post(path, headers=env.headers['alice'], json={'message': '重复请求'}).status_code == 409


def test_assistant_repair_roles_complete_real_workflow(env):
    from m3.worker import tick
    def execute(action, args, actor):
        response = call(env, action, args, actor)
        assert response.status_code == 200, response.text
        result = confirm(env, response.json()['intent']['id'], actor).json()
        assert result['state'] == 'succeeded', result
        return result['result']
    tid = execute('report_fault', {'room_id': 1, 'description': '灯具损坏需要检查维修'}, 'alice')['id']
    execute('assign_ticket', {'id': tid, 'assignee_id': env.users['tech']}, 'admin')
    tick(env.app)
    assert call(env, 'complete_ticket', {'id': tid, 'note': '冒充维修人员'}, 'alice').status_code == 403
    execute('complete_ticket', {'id': tid, 'note': '灯具已更换并通电测试'}, 'tech')
    execute('accept_ticket', {'id': tid, 'approved': True, 'note': '现场检查已恢复'}, 'admin')
    tick(env.app)
    execute('review_ticket', {'id': tid, 'rating': 5, 'comment': '已恢复照明'}, 'alice')
    result = details(env, tid)
    assert result['state'] == 'closed' and result['rating'] == 5
    assert all(job['status'] == 'done' for job in result['sync_jobs'])
