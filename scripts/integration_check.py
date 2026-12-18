"""显式运行的三模块真实 HTTP 联调；独立临时共享库，只清理本脚本创建的进程。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
M2_ROOT = ROOT / 'm2_demo/backend/services/m2'
M2_PYTHON = ROOT / '.venv-m2' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def main():
    run_dir = ROOT / '.integration' / datetime.now().strftime('%Y%m%d-%H%M%S')
    run_dir.mkdir(parents=True)
    processes, logs, results = {}, [], []
    succeeded = False
    from scripts.system import environment
    h2, h3 = {}, {}
    # 不继承用户数据库配置；所有写入仅发生于此次联调目录。
    ports = []
    for _ in range(3):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            ports.append(sock.getsockname()[1])
    urls = [f'http://127.0.0.1:{port}' for port in ports]
    env = environment(run_dir, ports)
    shared_url = 'sqlite:///' + Path(env['M1_DB']).as_posix()
    assert env['M2_DATABASE_URL'] == env['M3_DATABASE_URL'] == shared_url
    env.update(M2_APPROVAL_TIMEOUT_SECONDS='15', M2_SYNC_INTERVAL_SECONDS='0.5',
               M3_SLA_HOURS='0.003', M3_POLL_SECONDS='0.5')
    client = httpx.Client(timeout=8, trust_env=False)

    def check(name, condition):
        assert condition, name
        results.append(name)
        print('通过：' + name, flush=True)

    def request(index, method, path, expected=200, **kwargs):
        if index == 0 and 'headers' not in kwargs:
            kwargs['headers'] = h3.get('student', {})
        response = client.request(method, urls[index] + path, **kwargs)
        assert response.status_code == expected, (method, path, response.status_code, response.text)
        return response.json()

    def wait_for(getter, predicate, timeout=25):
        deadline = time.monotonic() + timeout
        value = None
        while time.monotonic() < deadline:
            value = getter()
            if predicate(value):
                return value
            time.sleep(0.3)
        raise AssertionError(f'等待状态超时：{value}')

    def launch(index):
        python = str(M2_PYTHON) if index == 1 else sys.executable
        entry = ['m1_demo.app:app', 'app.main:app', 'm3.app:create_app'][index]
        args = [python, '-m', 'uvicorn', entry, '--host', '127.0.0.1', '--port', str(ports[index])]
        if index == 2:
            args.append('--factory')
        log = (run_dir / f'm{index + 1}.log').open('a', encoding='utf-8')
        logs.append(log)
        processes[index] = subprocess.Popen(args, cwd=M2_ROOT if index == 1 else ROOT,
            env=env, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if processes[index].poll() is not None:
                raise RuntimeError(f'M{index + 1} 启动失败，见 {log.name}')
            try:
                if client.get(urls[index] + '/openapi.json').status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.3)
        raise RuntimeError(f'M{index + 1} 启动超时')

    def stop(index):
        process = processes.pop(index)
        process.terminate()
        process.wait(timeout=15)

    try:
        subprocess.run([str(M2_PYTHON), '-m', 'alembic', 'upgrade', 'head'], cwd=M2_ROOT, env=env, check=True)
        subprocess.run([str(M2_PYTHON), '-m', 'alembic', 'check'], cwd=M2_ROOT, env=env, check=True)
        subprocess.run([sys.executable, '-m', 'm3.manage', 'migrate'], cwd=ROOT, env=env, check=True)
        from shared.db import database
        from shared.security import new_user
        password = secrets.token_urlsafe(24)
        engine, sessions = database(env['M3_DATABASE_URL'])
        with sessions.begin() as db:
            for username, role in [('admin', 'admin'), ('student1', 'student'), ('tech', 'technician'), ('approver1', 'approver_l1'), ('approver2', 'approver_l2')]:
                db.add(new_user(username, password, username, role))
        engine.dispose()
        check('M2 空库迁移及无漂移检查、M3 空库迁移', True)
        for index in range(3):
            launch(index)
        for index, path in enumerate(['/', '/demo/', '/']):
            check(f'M{index + 1} 页面及 API 启动', client.get(urls[index] + path).status_code == (200 if index == 2 else 307))

        h2, h3, tech_id = {}, {}, None
        for name in ('student1', 'approver1', 'approver2', 'admin'):
            data = request(1, 'POST', '/api/v1/auth/login', json={'username': name, 'password': password})
            h2[name] = {'Authorization': 'Bearer ' + data['access_token']}
        for name in ('student', 'admin', 'tech'):
            data = request(2, 'POST', '/api/auth/login', json={'username': 'student1' if name == 'student' else name, 'password': password})
            h3[name] = {'Authorization': 'Bearer ' + data['access_token']}
            if name == 'tech':
                tech_id = data['user']['id']

        # 浏览器可选：已有 Playwright 时验证真实页面的 JS 初始化。
        if os.getenv('INTEGRATION_BROWSER') == '1':
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                executable = os.getenv('M3_BROWSER_EXECUTABLE')
                browser = playwright.chromium.launch(headless=True,
                    **({'executable_path': executable} if executable else {}))
                try:
                    context = browser.new_context(viewport={'width':1440,'height':1000})
                    login_page = context.new_page()
                    login_page.goto(urls[2])
                    login_page.get_by_label('账号', exact=True).fill('student1')
                    login_page.get_by_label('密码', exact=True).fill(password)
                    login_page.get_by_role('button', name='登录', exact=True).click()
                    login_page.get_by_role('heading', name='工单工作台', exact=True).wait_for()
                    login_page.close()
                    for index, path in enumerate(['/m1/', '/m2/demo/', '/']):
                        page = context.new_page()
                        errors = []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.goto(urls[2] + path)
                        page.wait_for_load_state('networkidle')
                        page.screenshot(path=str(run_dir / f'm{index + 1}-page.png'), full_page=True)
                        check(f'M{index + 1} 统一登录后页面初始化无 JS 异常', not errors)
                        if index == 0:
                            # 助手组件的 Shadow DOM 也有 #identity，只检查 M1 的演示身份下拉框。
                            assert page.locator('select#identity').is_hidden()
                            assert page.locator('.seat').count() == 24
                            page.locator('[data-seat="1"]').click()
                            page.locator('#confirm-book').click()
                            page.locator('#booking-dialog').wait_for(state='hidden')
                            page.locator('[data-page="bookings"]').click()
                            page.locator('[data-cancel]').click()
                            page.get_by_text('已取消', exact=True).wait_for()
                            check('统一入口浏览器完成 M1 预约及取消', True)
                        if index == 1:
                            assert '统一工作台' in page.locator('#login-users').inner_text()
                            assert 'student1' not in page.locator('#login-users').inner_text()
                            page.locator('#f-purpose').fill('浏览器统一会话教室申请')
                            page.locator('#btn-submit').click()
                            page.locator('[data-action="cancel"]').wait_for()
                            page.once('dialog', lambda dialog: dialog.accept('取消浏览器联调申请'))
                            page.locator('[data-action="cancel"]').click()
                            page.get_by_text('已撤销', exact=True).wait_for()
                            check('统一入口浏览器完成 M2 申请及撤销', True)
                        page.close()
                finally:
                    browser.close()

        tomorrow = (datetime.fromisoformat(request(0, 'GET', '/api/meta')['now']) + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        end = tomorrow + timedelta(hours=2)
        if os.getenv('INTEGRATION_LIVE_MODEL') == '1':
            private = dict(line.split('=', 1) for line in
                (ROOT / '.runtime/assistant.env').read_text(encoding='utf-8-sig').splitlines()
                if '=' in line and not line.lstrip().startswith('#'))
            model_env = {key: private[key].strip() for key in ('DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL') if key in private}
            subprocess.run(['node', 'agent/live-integration.mjs'], cwd=ROOT,
                env={**env, **model_env, 'QIXUE_API_URL': urls[2],
                     'QIXUE_SESSION_TOKEN': h3['student']['Authorization'][7:]},
                timeout=420, check=True)
            check('真实 DeepSeek 模型查询、追问、写前确认及重复确认保护', True)
        # 官方 DSH 插件真实加载及 M1/M2/M3 HTTP 契约；没有模型密钥也可验证工具边界。
        plugin = subprocess.run(['node', 'agent/integration.mjs'], cwd=ROOT,
            env={**env, 'QIXUE_API_URL': urls[2], 'QIXUE_SESSION_TOKEN': h3['student']['Authorization'][7:]},
            capture_output=True, text=True, encoding='utf-8', timeout=45, check=True)
        proposed = json.loads(plugin.stdout)
        def agent_call(action, arguments=None, actor='student'):
            return request(2, 'POST', '/api/assistant/tools/call', headers=h3.get(actor, h2.get(actor)),
                           json={'action': action, 'arguments': arguments or {}})
        def agent_write(action, arguments=None, actor='student'):
            proposal = agent_call(action, arguments, actor)
            assert proposal['kind'] == 'confirmation'
            result = request(2, 'POST', '/api/assistant/intents/' + proposal['intent']['id'] + '/confirm', headers=h3.get(actor, h2.get(actor)))
            assert result['state'] == 'succeeded', result
            return result['result']
        result = request(2, 'POST', '/api/assistant/intents/' + proposed['intent'] + '/confirm', headers=h3['student'])
        assert result['state'] == 'succeeded'
        agent_write('cancel_ticket', {'id': result['result']['id']})
        check('官方 DSH 插件真实查询、写提案、人工确认报修及取消', True)
        tz = timezone(timedelta(hours=8))
        agent_range = {'start': tomorrow.replace(tzinfo=tz).isoformat(), 'end': end.replace(tzinfo=tz).isoformat()}
        assert agent_call('seats', {'room_id': 1, **agent_range})['data']
        booked = agent_write('book_seat', {'seat_id': 1, **agent_range})
        agent_write('cancel_seat', {'id': booked['id']})
        aid_agent = agent_write('apply_room', {'room_id': '1', 'purpose': '助手接口集成测试',
            'start_time': agent_range['start'], 'end_time': agent_range['end']})['id']
        assert agent_call('application', {'id': aid_agent})['data']['id'] == aid_agent
        for actor in ('approver1', 'approver2'):
            assert aid_agent in [item['id'] for item in agent_call('pending_applications', actor=actor)['data']]
            agent_write('approve_application', {'id': aid_agent, 'comment': '同意助手接口联调'}, actor)
        wait_for(lambda: agent_call('application', {'id': aid_agent})['data'], lambda row: row['sync_status'] == 'SUCCEEDED')
        agent_write('cancel_application', {'id': aid_agent, 'reason': '联调完成'})
        # 撤销通过后台队列释放 M1 占用；必须等待实际释放，避免污染下一项审批测试。
        wait_for(lambda: agent_call('seats', {'room_id': 1, **agent_range})['data'],
                 lambda rows: bool(rows) and all('M2:' + aid_agent not in row['sources'] for row in rows))
        check('助手通过 M1/M2 真实 API 完成预约取消、教室两级审批撤销和时区转换', True)
        params = {'room_id': 1, 'start': tomorrow.isoformat(), 'end': end.isoformat()}
        def seats():
            return request(0, 'GET', '/api/seats', params=params)
        def submit(room=1):
            return request(1, 'POST', '/api/v1/applications', 201, headers=h2['student1'], json={
                'room_id': str(room), 'purpose': '三模块真实网络联调',
                'start_time': tomorrow.replace(tzinfo=timezone(timedelta(hours=8))).isoformat(),
                'end_time': end.replace(tzinfo=timezone(timedelta(hours=8))).isoformat()})['id']
        def approve(aid):
            for who in ('approver1', 'approver2'):
                request(1, 'POST', f'/api/v1/applications/{aid}/approve', headers=h2[who], json={'comment': '同意联调'})
        def app_detail(aid):
            return request(1, 'GET', f'/api/v1/applications/{aid}', headers=h2['student1'])
        def cancel(aid):
            request(1, 'POST', f'/api/v1/applications/{aid}/cancel', headers=h2['student1'], json={'reason': '联调结束'})
        def ticket(room=1):
            return request(2, 'POST', '/api/m3/tickets', 201, headers=h3['student'], json={'room_id': room, 'description': '真实网络联调：教室灯具损坏'})['id']
        def detail(tid):
            return request(2, 'GET', f'/api/m3/tickets/{tid}', headers=h3['admin'])
        def assign(tid):
            request(2, 'POST', f'/api/m3/tickets/{tid}/assign', 202, headers=h3['admin'], json={'assignee_id': tech_id})
        def finish(tid):
            request(2, 'POST', f'/api/m3/tickets/{tid}/complete', headers=h3['tech'], json={'note': '维修完成'})
            request(2, 'POST', f'/api/m3/tickets/{tid}/accept', headers=h3['admin'], json={'approved': True, 'note': '验收通过'})
            wait_for(lambda: detail(tid), lambda d: d['state'] == 'closed')

        check('统一会话身份在 M1/M2/M3 中一致', request(0, 'GET', '/api/meta')['user']['id'] == request(1, 'GET', '/api/v1/auth/me', headers=h2['student1'])['id'])
        denied = client.get(urls[0] + '/api/admin/overview', headers={'X-Demo-User':'admin'})
        check('不能通过模拟身份绕过统一认证', denied.status_code == 401)
        request(1, 'POST', '/api/v1/auth/login', 401, json={'username':'admin'})
        check('M2 禁止免密码登录', True)
        aid = submit()
        request(1, 'POST', f'/api/v1/applications/{aid}/approve', 403, headers=h2['student1'], json={'comment': '越权测试'})
        approve(aid)
        wait_for(lambda: app_detail(aid), lambda d: d['sync_status'] == 'SUCCEEDED')
        check('M2 两级审批真实写回 M1 全部 24 个座位，学生审批被拒绝', len(seats()) == 24 and all('M2:' + aid in s['sources'] and not s['available'] for s in seats()))
        tid = ticket()
        assign(tid)
        wait_for(lambda: detail(tid), lambda d: d['state'] == 'repairing')
        check('M2 占用与 M3 维修来源同时存在', all({'M2:' + aid, 'M3:repair-' + tid} <= set(s['sources']) for s in seats()))
        finish(tid)
        request(2, 'POST', f'/api/m3/tickets/{tid}/review', headers=h3['student'], json={'rating': 5, 'comment': '联调通过'})
        check('M3 完工验收评价后仅解除维修，M2 占用仍生效', all('M2:' + aid in s['sources'] and 'M3:repair-' + tid not in s['sources'] and not s['available'] for s in seats()))
        cancel(aid)
        wait_for(seats, lambda rows: all(s['available'] for s in rows))
        check('M2 撤销释放后座位恢复', True)

        aid = submit()
        approve(aid)
        wait_for(lambda: app_detail(aid), lambda d: d['sync_status'] == 'SUCCEEDED')
        tid = ticket()
        assign(tid)
        wait_for(lambda: detail(tid), lambda d: d['state'] == 'repairing')
        cancel(aid)
        wait_for(seats, lambda rows: all('M2:' + aid not in s['sources'] for s in rows))
        check('反向解除 M2 占用后 M3 维修仍生效', all('M3:repair-' + tid in s['sources'] and not s['available'] for s in seats()))
        finish(tid)
        check('两种来源都解除后恢复全部座位', all(s['available'] for s in seats()))

        booking = request(0, 'POST', '/api/reservations', 201, json={'seat_id': 1, 'start': tomorrow.isoformat(), 'end': end.isoformat()})
        aid = submit()
        request(1, 'POST', f'/api/v1/applications/{aid}/approve', headers=h2['approver1'], json={'comment': '一级通过'})
        request(1, 'POST', f'/api/v1/applications/{aid}/approve', 409, headers=h2['approver2'], json={'comment': '冲突测试'})
        check('真实 M1 个人预约阻止 M2 二级审批且状态不变', app_detail(aid)['status'] == 'PENDING_L2')
        cancel(aid)
        request(0, 'POST', f"/api/reservations/{booking['id']}/cancel")

        aid = submit()
        request(1, 'POST', f'/api/v1/applications/{aid}/reject', headers=h2['approver1'], json={'comment': '驳回联调'})
        check('M2 驳回不留下占用', all(s['available'] for s in seats()))
        pending = submit(2)
        overdue = ticket(2)
        wait_for(lambda: app_detail(pending), lambda d: d['status'] == 'EXPIRED')
        check('M2 后台自动超时撤销', True)
        check('M3 后台自动超时升级', detail(overdue)['escalated'])

        aid = submit()
        tid = ticket()
        stop(0)  # 故障注入：仅停止本脚本创建的独立 M1。
        approve(aid)
        assign(tid)
        failed2 = wait_for(lambda: app_detail(aid), lambda d: d['sync_status'] in ('FAILED', 'DEAD'))
        failed3 = wait_for(lambda: detail(tid), lambda d: any(j['status'] == 'retry' for j in d['sync_jobs']))
        check('M1 断网时 M2/M3 明确记录失败且不误报成功', bool(failed2['sync_last_error']) and failed3['state'] == 'starting')
        launch(0)
        wait_for(lambda: app_detail(aid), lambda d: d['sync_status'] == 'SUCCEEDED')
        wait_for(lambda: detail(tid), lambda d: d['state'] == 'repairing')
        check('M1 恢复后 M2/M3 后台重试真实写回', all({'M2:' + aid, 'M3:repair-' + tid} <= set(s['sources']) for s in seats()))
        finish(tid)
        cancel(aid)
        wait_for(seats, lambda rows: all(s['available'] for s in rows))
        check('故障恢复后的完整释放闭环', True)
        notices = wait_for(lambda: request(2, 'GET', '/api/notifications', headers=h3['student']),
                           lambda rows: {'M1', 'M2', 'M3'} <= {r['source'] for r in rows})
        check('三模块通知统一可见', bool(notices))
        audits = wait_for(lambda: request(2, 'GET', '/api/audit?limit=100', headers=h3['admin']),
                          lambda rows: {'M1', 'M2', 'M3'} <= {r['source'] for r in rows})
        check('三模块关键操作进入统一审计', bool(audits))
        request(0, 'DELETE', '/api/integrations/restrictions/M3/not-owned', 403,
                headers={'Authorization':'Bearer ' + env['M1_SERVICE_TOKEN_M2']})
        check('服务凭据不能解除其他来源限制', True)
        request(2, 'POST', '/api/auth/logout', headers=h3['student'])
        request(0, 'GET', '/api/meta', 401, headers=h3['student'])
        request(1, 'GET', '/api/v1/auth/me', 401, headers=h3['student'])
        request(2, 'GET', '/api/auth/me', 401, headers=h3['student'])
        check('退出后同一会话在三个模块全部失效', True)
        stop(2)
        request(0, 'GET', '/api/meta', 503, headers=h3['admin'])
        request(1, 'GET', '/api/v1/auth/me', 503, headers=h3['admin'])
        check('认证服务不可用时 M1/M2 拒绝放行', True)
        succeeded = True
    finally:
        for index in list(processes):
            stop(index)
        for log in logs:
            log.close()
        client.close()
        (run_dir / 'results.json').write_text(json.dumps({'success': succeeded, 'passed': results}, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'联调证据：{run_dir}', flush=True)


if __name__ == '__main__':
    main()
