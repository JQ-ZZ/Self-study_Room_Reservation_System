"""助手 BFF：会话隔离、白名单 HTTP 调用、持久化且不可重放的确认。"""
from datetime import datetime, timedelta, timezone
import json
import os
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pathlib import Path
from pydantic import Field
from sqlalchemy import or_, select, update

from shared.assistant_catalog import ACTIONS, allowed, resolve
from shared.assistant_models import Conversation, Intent, Message
from shared.events import audit
from shared.models import Session
from shared.routes import Input
from shared.security import current_user, digest_token

router = APIRouter()
PREFIX = '/api/assistant'


class ToolInput(Input):
    action: str = Field(max_length=80)
    arguments: dict = Field(default_factory=dict)
    conversation_id: str | None = Field(default=None, max_length=36)


class ChatInput(Input):
    message: str = Field(min_length=1, max_length=4000)
    context: str = Field(default='', max_length=300)


def token(request):
    return request.headers.get('authorization', '').partition(' ')[2] or request.cookies.get('space_session', '')


def owned(db, cid, uid):
    row = db.get(Conversation, cid)
    if not row or row.user_id != uid:
        raise HTTPException(404, '会话不存在')
    return row


def intent_view(row, clock=None):
    action = ACTIONS[row.action]
    return {'id': row.id, 'title': action.title, 'arguments': json.loads(row.arguments),
            'preview': json.loads(row.preview),
            'state': 'expired' if clock and row.state == 'pending' and row.expires <= clock else row.state,
            'expires': row.expires.isoformat(), 'link': action.link,
            'result': json.loads(row.result) if row.result else None}


async def invoke(request, action, values):
    """只调用固定模块的公开接口；不导入 M1/M2 业务代码或数据库。"""
    args = values.copy()
    path = action.path
    if '{id}' in path:
        path = path.replace('{id}', str(args.pop('id')))
    # M1 的公开契约为北京时间无时区；M2 接受带时区的 ISO 日期。
    for name in ('start', 'end', 'start_time', 'end_time'):
        if name in args:
            try:
                dt = datetime.fromisoformat(args[name])
                if dt.tzinfo is None:
                    raise ValueError('missing timezone')
                if action.module == 'm1':
                    args[name] = dt.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None).isoformat()
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, '请明确日期、时间和时区') from exc
    settings = request.app.state.settings
    bases = {'m1': settings.m1_base_url, 'm2': settings.m2_base_url, 'm3': 'http://assistant-local'}
    if not bases[action.module]:
        raise HTTPException(503, '业务模块地址尚未配置')
    if action.module == 'm2':
        path = '/api/v1' + path
    transport = httpx.ASGITransport(app=request.app) if action.module == 'm3' else None
    # 测试可注入真实 ASGI 上游；生产使用网络 HTTP，不回退到演示身份。
    transport = getattr(request.app.state, 'assistant_transports', {}).get(action.module, transport)
    async with httpx.AsyncClient(base_url=bases[action.module], transport=transport,
                                timeout=20, trust_env=False, follow_redirects=False) as client:
        try:
            response = await client.request(action.method, path,
                headers={'Authorization': 'Bearer ' + token(request)},
                **({'params': args} if action.method == 'GET' else {'json': args}))
        except httpx.TransportError as exc:
            raise HTTPException(503, '业务接口连接失败；写操作结果可能未知，请查询记录，勿重复提交') from exc
    try:
        result = response.json()
    except ValueError as exc:
        raise HTTPException(502, '业务接口返回格式异常，请查询实际记录') from exc
    if not response.is_success:
        detail = result.get('detail') if isinstance(result, dict) else None
        raise HTTPException(response.status_code, detail if isinstance(detail, str) else '业务接口拒绝操作，请检查参数或权限')
    return result


async def preview(request, action, args):
    """通过公开查询接口补全确认卡中的名称，不改变已确认操作的参数。"""
    summary = {}
    if 'room_id' in args:
        rooms = await invoke(request, ACTIONS['rooms'], {})
        room = next((r for r in rooms if str(r['id']) == str(args['room_id'])), None)
        if not room:
            raise HTTPException(404, '教室不存在，请重新查询')
        summary['room_name'] = room['name']
    if action.name == 'book_seat':
        seats = await invoke(request, ACTIONS['seats'], {'start': args['start'], 'end': args['end']})
        seat = next((s for s in seats if s['id'] == args['seat_id']), None)
        if not seat:
            raise HTTPException(404, '座位不存在，请重新查询')
        summary.update(room_name=seat['room'], label=seat['label'])
    if 'id' in args:
        query = ('ticket' if action.path.startswith('/api/m3/tickets/') else
                 'application' if action.module == 'm2' else None)
        if query:
            record = await invoke(request, ACTIONS[query], {'id': args['id']})
            summary = {key: record[key] for key in ('room_name', 'description', 'purpose', 'start_time', 'end_time') if key in record}
        elif action.path.startswith('/api/reservations/'):
            records = await invoke(request, ACTIONS['reservations'], {})
            record = next((r for r in records if r['id'] == args['id']), None)
            if not record:
                raise HTTPException(404, '预约不存在')
            summary = {key: record[key] for key in ('room', 'label', 'start', 'end')}
    if action.name == 'assign_ticket':
        users = await invoke(request, ACTIONS['users'], {})
        worker = next((u for u in users if u['id'] == args['assignee_id']), None)
        if worker:
            summary['assignee_name'] = worker['display_name']
    return summary


@router.get('/assistant', include_in_schema=False)
def page():
    return FileResponse(Path(__file__).resolve().parents[1] / 'm3/static/assistant.html')


@router.get(PREFIX + '/tools')
def tools(user=Depends(current_user)):
    return [{'name': a.name, 'description': a.title, 'write': a.method != 'GET',
             'parameters': a.model.model_json_schema()} for a in ACTIONS.values() if allowed(a, user)]


@router.post(PREFIX + '/tools/call')
async def call(p: ToolInput, request: Request, user=Depends(current_user)):
    action, args = resolve(p.action, p.arguments, user)
    if action.method == 'GET':
        return {'kind': 'result', 'title': action.title, 'data': await invoke(request, action, args), 'link': action.link}
    summary = await preview(request, action, args)
    t = request.app.state.clock()
    with request.app.state.sessions.begin() as db:
        if p.conversation_id:
            owned(db, p.conversation_id, user.id)
        # 同一会话中旧提案失效，防止改参数后误点旧卡片。
        db.execute(update(Intent).where(Intent.user_id == user.id, Intent.conversation_id == p.conversation_id,
            Intent.state == 'pending').values(state='superseded'))
        row = Intent(id=str(uuid4()), user_id=user.id, session_hash=digest_token(token(request)),
            conversation_id=p.conversation_id, action=action.name, arguments=json.dumps(args, ensure_ascii=False),
            preview=json.dumps(summary, ensure_ascii=False), state='pending', result='', created=t, expires=t + timedelta(minutes=10))
        db.add(row)
        db.flush()
        return {'kind': 'confirmation', 'intent': intent_view(row), 'message': '尚未执行，必须由用户在网页确认',
                'confirmation_url': '/assistant?intent=' + row.id}


@router.get(PREFIX + '/intents')
def intents(request: Request, user=Depends(current_user)):
    with request.app.state.sessions() as db:
        rows = db.scalars(select(Intent).where(Intent.user_id == user.id).order_by(Intent.created.desc()).limit(30))
        return [intent_view(row, request.app.state.clock()) for row in rows]


@router.post(PREFIX + '/intents/{iid}/cancel')
def cancel_intent(iid: str, request: Request, user=Depends(current_user)):
    with request.app.state.sessions.begin() as db:
        row = db.get(Intent, iid)
        if not row or row.user_id != user.id:
            raise HTTPException(404, '操作不存在')
        db.execute(update(Intent).where(Intent.id == iid, Intent.state == 'pending').values(state='cancelled'))
    return {'message': '已取消待确认操作，未提交业务变更'}


@router.post(PREFIX + '/intents/{iid}/confirm')
async def confirm(iid: str, request: Request, user=Depends(current_user)):
    # 确认端点不注册成模型工具。浏览器点击后以当前登录身份重新鉴权。
    t = request.app.state.clock()
    with request.app.state.sessions.begin() as db:
        row = db.get(Intent, iid)
        if not row or row.user_id != user.id:
            raise HTTPException(404, '操作不存在')
        source_session = db.get(Session, row.session_hash)
        if not source_session or source_session.user_id != user.id or source_session.expires <= t:
            raise HTTPException(409, '生成操作的会话已失效，请重新生成操作确认')
        action, args = resolve(row.action, json.loads(row.arguments), user)
        changed = db.execute(update(Intent).where(Intent.id == iid, Intent.state == 'pending',
                            Intent.expires > t).values(state='executing'))
        if changed.rowcount != 1:
            raise HTTPException(409, '操作已处理或已过期，不能再次提交；请查询业务记录')
        audit(db, user.id, 'assistant_confirm', iid, t)
    # 在调用之前提交 executing：即使进程崩溃，也禁止同一确认被重放。
    try:
        result = await invoke(request, action, args)
        state = 'succeeded'
    except HTTPException as exc:
        result = {'detail': exc.detail}
        state = 'unknown' if exc.status_code >= 500 else 'failed'
    except Exception:
        result, state = {'detail': '执行结果未知，请先查询业务记录'}, 'unknown'
    with request.app.state.sessions.begin() as db:
        row = db.get(Intent, iid)
        row.state, row.result = state, json.dumps(result, ensure_ascii=False)
        if row.conversation_id:
            db.add(Message(conversation_id=row.conversation_id, role='assistant',
                content=json.dumps({'text': action.title + '：' + {'succeeded': '已执行', 'failed': '未成功', 'unknown': '结果待核实'}[state],
                                    'cards': [{'kind': 'result', 'title': action.title, 'data': result, 'link': action.link}]} , ensure_ascii=False), created=t))
        audit(db, user.id, 'assistant_' + state, iid, t)
        db.flush()
        return intent_view(row)


@router.get(PREFIX + '/conversations')
def conversations(request: Request, user=Depends(current_user)):
    with request.app.state.sessions() as db:
        rows = db.scalars(select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.created.desc()).limit(30))
        return [{'id': c.id, 'title': c.title} for c in rows]


@router.post(PREFIX + '/conversations', status_code=201)
def create_conversation(request: Request, user=Depends(current_user)):
    with request.app.state.sessions.begin() as db:
        row = Conversation(id=str(uuid4()), user_id=user.id, title='新的对话', created=request.app.state.clock())
        db.add(row)
        return {'id': row.id, 'title': row.title}


@router.get(PREFIX + '/conversations/{cid}')
def conversation(cid: str, request: Request, user=Depends(current_user)):
    with request.app.state.sessions() as db:
        owned(db, cid, user.id)
        rows = list(db.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.id.desc()).limit(100)))
        return [{'role': m.role, **json.loads(m.content)} for m in reversed(rows)]


@router.post(PREFIX + '/conversations/{cid}/messages')
async def chat(cid: str, p: ChatInput, request: Request, user=Depends(current_user)):
    url = os.getenv('ASSISTANT_RUNTIME_URL', '').rstrip('/')
    if not url:
        raise HTTPException(503, '智能助手尚未配置，请使用原有业务页面')
    t, lease = request.app.state.clock(), str(uuid4())
    with request.app.state.sessions.begin() as db:
        row = owned(db, cid, user.id)
        changed = db.execute(update(Conversation).where(Conversation.id == cid,
            or_(Conversation.lease_until.is_(None), Conversation.lease_until < t)).values(
                lease_until=t + timedelta(minutes=3), lease_token=lease))
        if changed.rowcount != 1:
            raise HTTPException(409, '本会话正在处理上一条消息，请稍候')
        if row.title == '新的对话':
            row.title = p.message[:60]
        rows = list(db.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.id.desc()).limit(20)))
        # 限制历史上下文大小；完整卡片仍可在会话页面查看。
        history, remaining = [], 80000
        for m in rows:
            content = m.content[:min(12000, remaining)]
            history.insert(0, {'role': m.role, 'content': content})
            remaining -= len(content)
            if remaining <= 0:
                break
        db.add(Message(conversation_id=cid, role='user', content=json.dumps({'text': p.message}, ensure_ascii=False), created=t))
    try:
        async with httpx.AsyncClient(timeout=150, trust_env=False,
                transport=getattr(request.app.state, 'assistant_runtime_transport', None)) as client:
            response = await client.post(url + '/chat', headers={'Authorization': 'Bearer ' + token(request)},
                json={'message': p.message, 'history': history, 'conversation_id': cid,
                      'context': p.context, 'now': t.isoformat() + '+08:00'})
        if not response.is_success:
            raise HTTPException(503, '助手暂不可用或模型密钥尚未配置；请稍后重试或使用业务页面')
        data = response.json()
        if not isinstance(data.get('text'), str) or not isinstance(data.get('cards'), list):
            raise ValueError('invalid runtime response')
    except (httpx.HTTPError, ValueError):
        data = {'text': '助手连接超时或返回异常。本轮未自动提交任何写操作，请查看待确认操作或使用业务页面。', 'cards': []}
    except HTTPException as exc:
        data = {'text': exc.detail, 'cards': []}
    with request.app.state.sessions.begin() as db:
        db.add(Message(conversation_id=cid, role='assistant', content=json.dumps(data, ensure_ascii=False), created=request.app.state.clock()))
        db.execute(update(Conversation).where(Conversation.id == cid, Conversation.lease_token == lease).values(
            lease_until=None, lease_token=None))
    return data
