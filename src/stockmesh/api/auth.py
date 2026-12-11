import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from time import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher


ShopBearer = Annotated[
    HTTPAuthorizationCredentials | None,
    Depends(HTTPBearer(auto_error=False, scheme_name="ShopKey", description="Enter the raw shop API key.")),
]

PASSWORDS = PasswordHash((Argon2Hasher(),))
DUMMY_HASH = PASSWORDS.hash(secrets.token_urlsafe(32))
SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW = 300
COOKIE_NAME = 'stockmesh_session'
PRIVATE = {'Cache-Control': 'no-store'}
STATIC_DIRECTORY = Path(__file__).resolve().parents[1] / 'static'
router = APIRouter()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _cookie(request: Request) -> str:
    token = request.cookies.get(COOKIE_NAME, '')
    return token if re.fullmatch(r'[A-Za-z0-9_-]{43}', token) else ''


def _csrf(token: str) -> str:
    return _digest('stockmesh-csrf:' + token)


def _verify_origin(request: Request):
    expected = os.getenv('STOCKMESH_PUBLIC_ORIGIN') or str(request.base_url).rstrip('/')
    origin = request.headers.get('origin')
    if (origin is not None and origin != expected) or request.headers.get('sec-fetch-site') == 'cross-site':
        raise HTTPException(403, 'Cross-origin authentication request rejected')


def verify_csrf(request: Request):
    _verify_origin(request)
    supplied = request.headers.get('x-csrf-token', '')
    if not secrets.compare_digest(supplied.encode(), _csrf(_cookie(request)).encode()):
        raise HTTPException(403, 'Invalid CSRF token')


def find_shop_session(request: Request):
    token = _cookie(request)
    if not token:
        return None
    database = request.app.state.database
    with database.connection() as connection:
        row = database.execute(
            connection, 'SELECT sessions.shop_id, accounts.username, shops.name, sessions.expires_at '
            'FROM shop_sessions sessions JOIN shop_accounts accounts USING (shop_id) JOIN shops USING (shop_id) '
            'WHERE sessions.token_hash = ? AND sessions.expires_at > ?', (_digest(token), int(time())),
        ).fetchone()
    return None if row is None else dict(row, csrf_token=_csrf(token))


def _secure_cookie(request: Request) -> bool:
    return request.url.scheme == 'https' or os.getenv('STOCKMESH_SECURE_COOKIES', '').casefold() == 'true'


async def _login_input(request: Request) -> tuple[str, str]:
    _verify_origin(request)
    if request.headers.get('x-stockmesh-login') != '1':
        raise HTTPException(403, 'Login request verification failed')
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'Send the login as JSON')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, 'Login request is too large')
        body.extend(chunk)
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(400, 'Invalid login request') from None
    if not isinstance(document, dict):
        raise HTTPException(400, 'Enter a username and password')
    username, password = document.get('username'), document.get('password')
    if not isinstance(username, str) or not isinstance(password, str):
        raise HTTPException(400, 'Enter a username and password')
    username = username.strip().lower()
    if not re.fullmatch(r'[a-z0-9_.-]{1,64}', username) or not 1 <= len(password) <= 256:
        raise HTTPException(400, 'Enter a valid username and password')
    try:
        password.encode()
    except UnicodeError:
        raise HTTPException(400, 'Enter a valid username and password') from None
    return username, password


def _reserve_login_attempt(request: Request, username: str, now: int):
    window = now - now % LOGIN_WINDOW
    client = request.client.host if request.client else 'unknown'
    database = request.app.state.database
    with database.transaction() as connection:
        database.execute(connection, 'DELETE FROM shop_login_attempts WHERE window_start < ?', (window,))
        for scope, limit in ((f'ip:{client}', 60), (f'user:{username}', 8)):
            row = database.execute(
                connection, 'INSERT INTO shop_login_attempts (scope, window_start, attempts) VALUES (?, ?, 1) '
                'ON CONFLICT (scope, window_start) DO UPDATE SET attempts = shop_login_attempts.attempts + 1 '
                'WHERE shop_login_attempts.attempts < ? RETURNING attempts', (scope, window, limit),
            ).fetchone()
            if row is None:
                return window + LOGIN_WINDOW - now
    return None


@router.get('/login', include_in_schema=False)
def login_page(request: Request):
    if find_shop_session(request):
        return RedirectResponse('/dashboard', headers=PRIVATE)
    return FileResponse(STATIC_DIRECTORY / 'login.html', headers=PRIVATE)


@router.post('/auth/login', include_in_schema=False)
def login(request: Request, credentials: Annotated[tuple[str, str], Depends(_login_input)]):
    username, password = credentials
    now = int(time())
    if delay := _reserve_login_attempt(request, username, now):
        raise HTTPException(429, 'Too many sign-in attempts. Try again shortly.',
                            headers={**PRIVATE, 'Retry-After': str(delay)})
    database = request.app.state.database
    with database.connection() as connection:
        account = database.execute(
            connection, 'SELECT accounts.shop_id, accounts.password_hash, shops.name '
            'FROM shop_accounts accounts JOIN shops USING (shop_id) WHERE username = ?', (username,),
        ).fetchone()
    if not PASSWORDS.verify(password, account['password_hash'] if account else DUMMY_HASH) or account is None:
        raise HTTPException(401, 'Incorrect username or password', headers=PRIVATE)
    token = secrets.token_urlsafe(32)
    expires_at = now + SESSION_SECONDS
    with database.transaction() as connection:
        database.execute(connection, 'DELETE FROM shop_sessions WHERE expires_at <= ?', (now,))
        if old_token := _cookie(request):
            database.execute(connection, 'DELETE FROM shop_sessions WHERE token_hash = ?', (_digest(old_token),))
        database.execute(connection, 'INSERT INTO shop_sessions VALUES (?, ?, ?)',
                         (_digest(token), account['shop_id'], expires_at))
    response = JSONResponse({'shop_id': account['shop_id']}, headers=PRIVATE)
    response.set_cookie(COOKIE_NAME, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=_secure_cookie(request), samesite='lax', path='/')
    return response


@router.get('/auth/session', include_in_schema=False)
def session_status(request: Request):
    session = find_shop_session(request)
    if session is None:
        raise HTTPException(401, 'Sign in to continue', headers=PRIVATE)
    return JSONResponse(session, headers=PRIVATE)


@router.post('/auth/logout', include_in_schema=False)
def logout(request: Request):
    if _cookie(request):
        verify_csrf(request)
        database = request.app.state.database
        with database.transaction() as connection:
            database.execute(connection, 'DELETE FROM shop_sessions WHERE token_hash = ?', (_digest(_cookie(request)),))
    response = Response(status_code=204, headers=PRIVATE)
    response.delete_cookie(COOKIE_NAME, path='/', httponly=True, secure=_secure_cookie(request), samesite='lax')
    return response
