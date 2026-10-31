"""Single-use, short-lived owner login. Created using existing editor credentials."""
import hashlib
import secrets
import time
from fastapi import HTTPException

_tickets: dict[str, float] = {}


def require_local(request):
    # Reverse proxies must not make a remote browser eligible for local-owner login.
    if (not request.client or request.client.host not in ('127.0.0.1', '::1') or
        request.url.hostname not in ('127.0.0.1', '::1', 'localhost') or
        any(k in request.headers for k in ('forwarded', 'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto', 'tailscale-user-login'))):
        raise HTTPException(403, 'Быстрый вход доступен только на компьютере с VoiceMind')


def issue():
    now = time.monotonic()
    for key, deadline in list(_tickets.items()):
        if deadline <= now: _tickets.pop(key)
    if len(_tickets) >= 32: raise HTTPException(429, 'Слишком много запросов быстрого входа')
    token = secrets.token_urlsafe(32)
    _tickets[hashlib.sha256(token.encode()).hexdigest()] = now + 60
    return token


def consume(token):
    deadline = _tickets.pop(hashlib.sha256(token.encode()).hexdigest(), 0)
    if deadline <= time.monotonic():
        raise HTTPException(401, 'Быстрый вход истёк. Откройте Start-VoiceMind ещё раз или введите пароль')
