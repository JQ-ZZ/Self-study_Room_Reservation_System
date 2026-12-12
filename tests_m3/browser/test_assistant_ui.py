"""真实浏览器经进程内 HTTP 验证助手确认卡、会话和移动布局。"""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.skipif(os.getenv('M3_BROWSER_TEST') != '1', reason='显式开启浏览器验收')


def test_assistant_browser_confirmation_and_mobile(env):
    from playwright.sync_api import sync_playwright, expect
    from conftest import PASSWORD
    from sqlalchemy import select, func
    from m3.models import Ticket

    evidence = Path('.runtime/assistant-evidence')
    evidence.mkdir(parents=True, exist_ok=True)
    errors = []
    with sync_playwright() as p:
        executable = os.getenv('M3_BROWSER_EXECUTABLE')
        browser = p.chromium.launch(headless=True, **({'executable_path': executable} if executable else {}))
        context = browser.new_context(viewport={'width': 1440, 'height': 1000})
        def route_request(route):
            req, url = route.request, urlsplit(route.request.url)
            if url.netloc != 'm3.test':
                route.abort()
                return
            env.client.cookies.clear()
            response = env.client.request(req.method, url.path + ('?' + url.query if url.query else ''),
                content=req.post_data_buffer, headers={**req.headers, 'host': url.netloc})
            headers = {'content-type': response.headers.get('content-type', 'text/plain')}
            if 'set-cookie' in response.headers:
                headers['set-cookie'] = response.headers['set-cookie']
            route.fulfill(status=response.status_code, body=response.content, headers=headers)
        context.route('**/*', route_request)
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.goto('http://m3.test/assistant')
            page.wait_for_load_state('networkidle')
            page.get_by_label('账号', exact=True).fill('alice')
            page.get_by_label('密码', exact=True).fill(PASSWORD)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.get_by_role('heading', name='从一句话，开始办理。')).to_be_visible()
            page.get_by_role('button', name='新对话', exact=True).click()
            expect(page.get_by_role('combobox', name='历史会话')).to_contain_text('新的对话')
            cid = page.get_by_role('combobox', name='历史会话').input_value()
            result = env.client.post('/api/assistant/tools/call', headers=env.headers['alice'], json={
                'action': 'report_fault', 'arguments': {'room_id': 1, 'description': '浏览器报修 <img src=x onerror=alert(1)>'},
                'conversation_id': cid})
            assert result.status_code == 200
            with env.app.state.sessions() as db:
                assert db.scalar(select(func.count()).select_from(Ticket)) == 0
            page.get_by_role('button', name='刷新会话').click()
            expect(page.get_by_role('button', name='确认提交', exact=True)).to_be_visible()
            expect(page.locator('qixue-assistant').locator('img')).to_have_count(0)
            page.screenshot(path=str(evidence / 'assistant-confirmation.png'), full_page=True)
            page.get_by_role('button', name='确认提交', exact=True).click()
            expect(page.get_by_text('提交报修：已执行', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='确认提交', exact=True)).to_have_count(0)
            with env.app.state.sessions() as db:
                assert db.scalar(select(func.count()).select_from(Ticket)) == 1
            page.get_by_label('你想办理什么？').fill('查询我的工单')
            page.get_by_role('button', name='发送 ↗').click()
            expect(page.locator('qixue-assistant').locator('.status')).to_contain_text('尚未配置')
            expect(page.get_by_label('你想办理什么？')).to_have_value('查询我的工单')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.screenshot(path=str(evidence / 'assistant-mobile.png'), full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            page.goto('http://m3.test/')
            page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='打开智能助手').click()
            expect(page.get_by_role('heading', name='把事情，交代清楚。')).to_be_visible()
            expect(page.get_by_text('提交报修：已执行', exact=True)).to_be_visible()
            page.get_by_role('button', name='关闭助手').click()
            assert not errors, errors
        finally:
            context.close()
            browser.close()
