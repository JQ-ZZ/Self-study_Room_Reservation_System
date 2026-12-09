from conftest import PASSWORD


def test_cookie_session_logout_and_cross_site_write(env):
    response = env.client.post('/api/auth/login', json={'username': 'alice', 'password': PASSWORD})
    assert response.status_code == 200
    assert 'HttpOnly' in response.headers['set-cookie']
    assert env.client.get('/api/auth/me').json()['id'] == env.users['alice']
    assert env.client.post('/api/auth/logout', headers={'Origin': 'https://foreign.example'}).status_code == 403
    assert env.client.get('/api/auth/me').status_code == 200
    assert env.client.post('/api/auth/logout').status_code == 200
    assert env.client.get('/api/auth/me').status_code == 401


def test_separate_approval_roles_can_be_provisioned(env):
    for role in ('approver_l1', 'approver_l2'):
        response = env.client.post('/api/users', headers=env.headers['admin'], json={
            'username': role, 'password': PASSWORD, 'display_name': role, 'role': role})
        assert response.status_code == 201
        assert 'm2:approve' in response.json()['permissions']
        assert 'users:manage' not in response.json()['permissions']
    assert env.client.get('/api/platform', headers=env.headers['tech']).json()['modules'] == []
    assert len(env.client.get('/api/platform', headers=env.headers['alice']).json()['modules']) == 2
