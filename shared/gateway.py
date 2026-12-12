"""同源业务入口；会话只在服务端转发，不把服务凭据暴露给浏览器。"""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from shared.security import current_user

router = APIRouter()


@router.get('/m1')
def m1_entry():
    return RedirectResponse('/m1/')


@router.get('/m2')
@router.get('/m2/')
def m2_entry():
    return RedirectResponse('/m2/demo/')


@router.api_route('/{module}/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH'])
async def proxy(module: str, path: str, request: Request, user=Depends(current_user)):
    if module not in ('m1', 'm2'):
        raise HTTPException(404, '入口不存在')
    settings = request.app.state.settings
    base = settings.m1_base_url if module == 'm1' else settings.m2_base_url
    if not base:
        raise HTTPException(503, '模块地址尚未配置')
    # 白名单上游，不转发客户端注入的内部身份或服务凭据。
    token = request.headers.get('authorization') or 'Bearer ' + request.cookies.get('space_session', '')
    headers = {'Authorization': token, 'Content-Type': request.headers.get('content-type', 'application/json')}
    target = httpx.URL(base).copy_with(path='/' + path, query=request.url.query.encode())
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            upstream = await client.request(request.method, target, headers=headers, content=await request.body())
    except httpx.TransportError as exc:
        raise HTTPException(503, '业务模块暂不可用，请稍后重试') from exc
    content = upstream.content
    content_type = upstream.headers.get('content-type', '')
    if 'text/html' in content_type:
        content = content.replace(b'"/static/', b'"/' + module.encode() + b'/static/')
        content = content.replace(b'</body>', b'<script src="/static/assistant.js" defer></script></body>')
    return Response(content, status_code=upstream.status_code,
                    headers={'Content-Type': content_type, 'Cache-Control': 'no-store'})
