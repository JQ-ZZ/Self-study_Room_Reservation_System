"""公共认证和持久化事件同步；仅显式配置公共地址时启用统一模式。"""
from contextvars import ContextVar
import json
import os
import secrets
import time

import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse

principal = ContextVar('m1_principal', default=None)


def unified():
    return bool(os.getenv('COMMON_BASE_URL'))


async def authenticate(request, call_next):
    if not unified() or not request.url.path.startswith('/api/'):
        return await call_next(request)
    auth = request.headers.get('authorization', '')
    bearer = auth.partition(' ')[2] if auth.lower().startswith('bearer ') else ''
    actor = None
    for source in ('M2', 'M3'):
        expected = os.getenv('M1_SERVICE_TOKEN_' + source, '')
        if expected and secrets.compare_digest(bearer.encode(), expected.encode()):
            actor = {'id': source, 'role': 'service', 'source': source, 'permissions': []}
            break
    if actor:
        allowed = request.url.path in ('/api/meta', '/api/seats', '/api/admin/overview') and request.method == 'GET'
        allowed |= request.url.path.startswith('/api/integrations/restrictions')
        if not allowed:
            return JSONResponse({'detail': '服务凭据无权操作此接口'}, status_code=403)
    else:
        if not bearer:
            return JSONResponse({'detail': '请从统一入口登录'}, status_code=401)
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                response = await client.get(os.environ['COMMON_BASE_URL'] + '/api/auth/me', headers={'Authorization': auth})
        except httpx.TransportError:
            return JSONResponse({'detail': '公共认证服务暂不可用'}, status_code=503)
        if response.status_code != 200:
            return JSONResponse({'detail': '会话已失效' if response.status_code == 401 else '公共认证服务暂不可用'},
                                status_code=401 if response.status_code == 401 else 503)
        actor = response.json()
        if request.method != 'GET' and '/reservations' in request.url.path and 'm1:book' not in actor['permissions']:
            return JSONResponse({'detail': '当前角色不能预约座位'}, status_code=403)
    marker = principal.set(actor)
    try:
        return await call_next(request)
    finally:
        principal.reset(marker)


def service_scope(source):
    actor = principal.get()
    if unified() and (not actor or actor.get('source') != source):
        raise HTTPException(403, '仅对应业务服务可更改自己的限制')


def drain_events(database):
    if not unified():
        return
    with database() as connection:
        rows = connection.execute('SELECT * FROM common_outbox WHERE delivered=0 AND next_run<=? ORDER BY id LIMIT 50',
                                  (time.time(),)).fetchall()
    with httpx.Client(base_url=os.environ['COMMON_BASE_URL'], timeout=5, trust_env=False,
                      headers={'X-Service-Token': os.environ['M1_COMMON_SERVICE_TOKEN']}) as client:
        for row in rows:
            try:
                response = client.post('/api/integrations/' + row['kind'], json=json.loads(row['payload']))
                response.raise_for_status()
            except (httpx.HTTPError, ValueError):
                with database(True) as connection:
                    connection.execute('UPDATE common_outbox SET attempts=attempts+1,next_run=?,last_error=? WHERE id=?',
                                       (time.time() + min(60, 2 ** min(row['attempts'] + 1, 6)), '公共事件投递失败，等待重试', row['id']))
            else:
                with database(True) as connection:
                    connection.execute('UPDATE common_outbox SET delivered=1,last_error=? WHERE id=?', ('', row['id']))
