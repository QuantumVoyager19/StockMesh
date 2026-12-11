import hashlib

from fastapi.testclient import TestClient
import pytest

from stockmesh.api import auth
from stockmesh.api.app import create_app
from test_inventory_service import make_database


LOGIN_HEADERS = {'X-StockMesh-Login': '1'}
USERNAME = 'shop1'
PASSWORD = 'test-only password with entropy 79jP'


@pytest.fixture
def shop_client(tmp_path, monkeypatch):
    db = make_database(tmp_path)
    monkeypatch.setenv('STOCKMESH_ADMIN_TOKEN', 'admin-test-token')
    monkeypatch.setenv('STOCKMESH_SCHEDULER_ENABLED', 'false')
    monkeypatch.delenv('STOCKMESH_PUBLIC_ORIGIN', raising=False)
    monkeypatch.delenv('STOCKMESH_SECURE_COOKIES', raising=False)
    with db.transaction() as connection:
        db.execute(connection, 'INSERT INTO shop_accounts VALUES (?, ?, ?)',
                   (1, USERNAME, auth.PASSWORDS.hash(PASSWORD)))
    return db, TestClient(create_app(db))


def sign_in(client, password=PASSWORD, headers=LOGIN_HEADERS):
    return client.post('/auth/login', headers=headers, json={'username': USERNAME, 'password': password})


def test_session_navigation_scope_and_logout(shop_client):
    database, client = shop_client
    assert client.get('/', follow_redirects=False).headers['location'] == '/login'
    assert client.get('/login').status_code == 200
    assert sign_in(client, 'wrong').status_code == 401
    result = sign_in(client)
    assert result.json() == {'shop_id': 1}
    cookie = result.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'samesite=lax' in cookie and 'max-age=28800' in cookie
    assert '; secure' not in cookie
    issued_token = client.cookies.get(auth.COOKIE_NAME)
    with database.connection() as connection:
        stored = database.execute(connection, 'SELECT token_hash FROM shop_sessions').fetchone()['token_hash']
        password_hash = database.execute(connection, 'SELECT password_hash FROM shop_accounts').fetchone()['password_hash']
    assert stored == hashlib.sha256(issued_token.encode()).hexdigest()
    assert password_hash.startswith('$argon2id$') and PASSWORD not in password_hash
    for path in ('/dashboard', '/dashboard', '/dashboard/map', '/dashboard/analytics', '/dashboard/simulation'):
        assert client.get(path).status_code == 200
    for endpoint in ('', '/products', '/geo/businesses', '/analytics', '/execution/transactions'):
        assert client.get('/shops/1' + endpoint).status_code == 200
        assert client.get('/shops/2' + endpoint).status_code == 403
    assert client.get('/admin/geo/status').status_code == 401
    assert client.get('/admin/geo/status', headers={'X-Admin-Token': 'admin-test-token'}).status_code == 200
    csrf = client.get('/auth/session').json()['csrf_token']
    assert client.post('/auth/logout').status_code == 403
    assert client.post('/auth/logout', headers={'X-CSRF-Token': csrf}).status_code == 204
    # Supplying the old value again must not restore an invalidated session.
    client.cookies.set(auth.COOKIE_NAME, issued_token)
    assert client.get('/shops/1').status_code == 401


def test_browser_media_csrf_and_legacy_bearer(shop_client):
    _, client = shop_client
    assert sign_in(client).status_code == 200
    csrf = client.get('/auth/session').json()['csrf_token']
    headers = {'X-CSRF-Token': csrf}
    payload = {'transcript': 'I have received two milk packets'}
    assert client.post('/shops/1/voice/parse', json=payload).status_code == 403
    assert client.post('/shops/1/voice/parse', json=payload,
                       headers={**headers, 'Origin': 'https://unrelated.example'}).status_code == 403
    assert client.post('/shops/2/voice/parse', json=payload, headers=headers).status_code == 403
    assert client.post('/shops/1/voice/parse', json=payload, headers=headers).status_code == 200
    created = client.post('/admin/shops/1/api-keys', headers={'X-Admin-Token': 'admin-test-token'})
    api_key = created.json()['api_key']
    assert client.post('/shops/1/voice/parse', json=payload,
                       headers={'Authorization': f'Bearer {api_key}'}).status_code == 200
    assert client.get('/shops/1', headers={'Authorization': 'Bearer invalid'}).status_code == 401


def test_expiry_rotation_secure_cookie_and_login_csrf(shop_client, monkeypatch):
    database, client = shop_client
    assert sign_in(client, headers={}).status_code == 403
    assert sign_in(client, headers={**LOGIN_HEADERS, 'Origin': 'https://unrelated.example'}).status_code == 403
    assert sign_in(client).status_code == 200
    original = client.cookies.get(auth.COOKIE_NAME)
    assert sign_in(client).status_code == 200
    assert client.cookies.get(auth.COOKIE_NAME) != original
    assert client.get('/shops/1', headers={'Cookie': f'{auth.COOKIE_NAME}={original}'}).status_code == 401
    with database.transaction() as connection:
        database.execute(connection, 'UPDATE shop_sessions SET expires_at = 0')
    assert client.get('/auth/session').status_code == 401
    assert client.get('/dashboard', follow_redirects=False).headers['location'] == '/login'
    https = TestClient(client.app, base_url='https://stockmesh.test')
    assert '; secure' in sign_in(https).headers['set-cookie'].lower()
    assert https.get('/shops/1').status_code == 200
    monkeypatch.setenv('STOCKMESH_SECURE_COOKIES', 'true')
    assert '; secure' in sign_in(client).headers['set-cookie'].lower()


def test_login_rate_limit_and_recovery(shop_client, monkeypatch):
    _, client = shop_client
    monkeypatch.setattr(auth, 'time', lambda: 600)
    for _ in range(8):
        assert sign_in(client, 'wrong').status_code == 401
    limited = sign_in(client)
    assert limited.status_code == 429
    assert limited.headers['retry-after'] == '300'
    monkeypatch.setattr(auth, 'time', lambda: 900)
    assert sign_in(client).status_code == 200
