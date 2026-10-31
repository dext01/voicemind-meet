"""Защита веб-интерфейса: вход, заголовки, ограничения запросов, список разрешённых Jitsi.

Всё собрано в одну ASGI-прослойку (install), чтобы её было видно целиком:

- адрес клиента и схема (http/https) берутся из X-Forwarded-* только от доверенных прокси;
- вход: пароль (Basic + подписанная cookie для WebSocket), либо SSO через обратный прокси
  (заголовок VM_AUTH_HEADER), либо без входа, если не задано ни то ни другое;
- запросы с чужих сайтов (CSRF, перехват WebSocket) отбиваются по заголовку Origin;
- тело запроса не больше VM_MAX_BODY, создание встреч ограничено по частоте и числу;
- заголовки безопасности и CSP для интерфейса.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse, RedirectResponse, JSONResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import config, ops

log = logging.getLogger("meetbot.security")

COOKIE = "vm_auth"
VIEW_COOKIE = "vm_viewer"
COOKIE_DAYS = 30
# Пути без входа: проверка живости для Docker/systemd и балансировщика.
PUBLIC_PATHS = ("/healthz", "/login", "/api/session", "/api/local-session", "/static/auth.js", "/static/app.css", "/static/icon.svg")
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _s():
    # Через модуль, а не «from .config import settings»: тесты подменяют настройки.
    return config.settings


# --- частота и число встреч --------------------------------------------------------

class RateLimiter:
    """Скользящее окно в памяти процесса: не больше limit событий за window секунд."""

    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _trim(self, key: str, now: float) -> deque[float]:
        q = self._hits.get(key, deque())
        while q and now - q[0] > self.window:
            q.popleft()
        if not q: self._hits.pop(key, None)
        return q

    def blocked(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return self.limit > 0 and len(self._trim(key, now)) >= self.limit

    def hit(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.blocked(key, now): return False
        if key not in self._hits and len(self._hits) >= 4096:
            for k in list(self._hits): self._trim(k, now)
            if len(self._hits) >= 4096: return False
        self._hits[key].append(now)
        return True


_create_limit = RateLimiter(0, 60.0)
_auth_failures = RateLimiter(20, 600.0)     # 20 неверных паролей за 10 минут с одного адреса


def client_ip(conn: HTTPConnection) -> str:
    return conn.client.host if conn.client else "-"


def check_create(conn: HTTPConnection, active: int) -> None:
    """Вызывается при создании встречи. active — сколько встреч сейчас идёт."""
    s = _s()
    if s.max_meetings and active >= s.max_meetings:
        raise HTTPException(429, f"Сервер уже ведёт {active} встреч(и) — это предел "
                                 f"(VM_MAX_MEETINGS={s.max_meetings}). Завершите одну из них.")
    _create_limit.limit = s.create_per_minute
    if not _create_limit.hit(client_ip(conn)):
        raise HTTPException(429, "Слишком много новых встреч за минуту. Подождите немного.")


# --- вход ---------------------------------------------------------------------------

def _cookie_key(password: str | None = None) -> bytes:
    return hashlib.sha256(b"voicemind-meet-cookie|" + (_s().password if password is None else password).encode()).digest()


def make_cookie(now: float | None = None, *, password: str | None = None) -> str:
    exp = str(int((now or time.time()) + COOKIE_DAYS * 86400))
    sig = hmac.new(_cookie_key(password), exp.encode(), "sha256").hexdigest()
    return f"{exp}.{sig}"


def cookie_valid(value: str | None, now: float | None = None, *, password: str | None = None) -> float:
    """Сколько секунд cookie ещё действует (0 — недействительна)."""
    if not value or "." not in value:
        return 0.0
    exp, _, sig = value.partition(".")
    good = hmac.new(_cookie_key(password), exp.encode(), "sha256").hexdigest()
    if not exp.isdigit() or not hmac.compare_digest(sig.encode(), good.encode()):
        return 0.0
    return max(0.0, int(exp) - (now or time.time()))


def _basic_password(header: str | None) -> str | None:
    if not header or not header[:6].lower() == "basic ":
        return None
    try:
        _user, _, pwd = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8").partition(":")
    except Exception:
        return ""
    return pwd


def _trusted(conn: HTTPConnection) -> bool:
    return bool(conn.scope.get("vm_proxy_trusted"))


def auth_user(conn: HTTPConnection) -> str | None:
    """Кто вошёл: имя пользователя SSO, «password», «anonymous» или None (не вошёл)."""
    s = _s()
    if s.auth_header and _trusted(conn):
        user = conn.headers.get(s.auth_header, "").strip()
        if user:
            return user[:200]
    if s.password:
        if cookie_valid(conn.cookies.get(COOKIE)):
            return "password"
        pwd = _basic_password(conn.headers.get("authorization"))
        if pwd is not None and hmac.compare_digest(pwd.encode(), s.password.encode()):
            return "password"
        viewer = s.viewer_password
        if viewer and (cookie_valid(conn.cookies.get(VIEW_COOKIE), password=viewer) or
                       (pwd is not None and hmac.compare_digest(pwd.encode(), viewer.encode()))):
            return "viewer"
        return None
    if s.auth_header:
        return None
    return "anonymous"


def is_authorized(conn: HTTPConnection) -> bool:
    return auth_user(conn) is not None


def _metrics_token_ok(conn: HTTPConnection) -> bool:
    tok = _s().metrics_token
    got = conn.headers.get("authorization", "")
    return bool(tok) and got[:7].lower() == "bearer " and hmac.compare_digest(got[7:].strip().encode(),
                                                                             tok.encode())


def _same_origin(conn: HTTPConnection) -> bool:
    """Запрос пришёл со страницы этого же сервера (или не из браузера вовсе)."""
    origin = conn.headers.get("origin")
    if origin is None:
        # Старые браузеры не шлют Origin на POST с того же сайта — тогда смотрим Sec-Fetch-Site.
        return conn.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
    if origin == "null":
        return False
    parsed = urlsplit(origin)
    expected_scheme = "https" if conn.url.scheme in ("https", "wss") else "http"
    return parsed.scheme == expected_scheme and parsed.netloc.lower() == conn.headers.get("host", "").lower()


# --- заголовки -----------------------------------------------------------------------

def security_headers(conn: HTTPConnection) -> list[tuple[bytes, bytes]]:
    host = re.sub(r"[^A-Za-z0-9.:\[\]-]", "", conn.headers.get("host", ""))
    # Интерфейс — только свои файлы (/static/app.js), без встроенных скриптов.
    # style 'unsafe-inline' нужен для атрибутов style="--c:…" в разметке, которую строит app.js.
    csp = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' data: blob:; font-src 'self' data:; "
           f"connect-src 'self' ws://{host} wss://{host}; media-src 'self' blob:; "
           "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    h = [
        (b"content-security-policy", csp.encode("latin-1", "replace")),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        # Ссылки на встречи в интерфейсе не должны утекать через Referer.
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
        (b"cross-origin-opener-policy", b"same-origin"),
        (b"cross-origin-resource-policy", b"same-origin"),
    ]
    if conn.url.path.startswith("/api/") or conn.url.path == "/metrics":
        h.append((b"cache-control", b"no-store"))
    return h


def _cookie_header(conn: HTTPConnection, value: str, max_age: int, *, viewer: bool = False) -> tuple[bytes, bytes]:
    mode = _s().cookie_secure
    secure = mode in ("1", "true", "yes") or (mode == "auto" and conn.url.scheme in ("https", "wss"))
    parts = [f"{VIEW_COOKIE if viewer else COOKIE}={value}", "Path=/", f"Max-Age={max_age}", "HttpOnly", "SameSite=Strict"]
    if secure:
        parts.append("Secure")
    return b"set-cookie", "; ".join(parts).encode("latin-1")


# --- ASGI-прослойка --------------------------------------------------------------------

class _Peer:
    """Самая внешняя: запоминает, пришёл ли запрос напрямую от доверенного прокси,
    до того как ProxyHeadersMiddleware подменит адрес клиента."""

    def __init__(self, app, trusted: tuple[str, ...]):
        self.app = ProxyHeadersMiddleware(app, trusted_hosts=list(trusted) or [])
        self.trusted = self.app.trusted_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            peer = scope.get("client")
            scope["vm_proxy_trusted"] = bool(peer) and peer[0] in self.trusted
        await self.app(scope, receive, send)


class _BodyTooLarge(Exception):
    pass


class _Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        conn = HTTPConnection(scope)
        path = scope.get("path", "")
        s = _s()
        ops.bind_meeting_from_path(path)

        if scope["type"] == "websocket":
            if not _same_origin(conn) or not is_authorized(conn):
                log.warning("WebSocket отклонён: %s %s", client_ip(conn), path)
                await send({"type": "websocket.close", "code": 4401})
                return
            return await self.app(scope, receive, send)

        method = scope.get("method", "GET")
        if (path in PUBLIC_PATHS and (path not in ("/api/session", "/api/local-session") or method == "POST")) or (path == "/metrics" and _metrics_token_ok(conn)):
            return await self._serve(conn, scope, receive, send, cookie=False)

        ip = client_ip(conn)
        user = auth_user(conn)
        if user is None:
            if _basic_password(conn.headers.get("authorization")) is not None:
                if not _auth_failures.hit(ip):
                    log.warning("слишком много неверных паролей с %s", ip)
                    return await self._reply(conn, scope, receive, send, 429,
                                             "Слишком много попыток входа. Подождите 10 минут.")
                log.warning("неверный пароль с %s", ip)
            if method == "GET" and "text/html" in conn.headers.get("accept", ""):
                from urllib.parse import quote
                target = path if re.fullmatch(r'/m/[\w-]{1,80}|/help|/access|/settings', path) else ''
                return await RedirectResponse("/login" + ('?next=' + quote(target, safe='') if target else ''), status_code=303)(scope, receive, send)
            if s.password:
                return await self._reply(conn, scope, receive, send, 401, "Нужен пароль", {
                    "www-authenticate": 'Basic realm="VoiceMind Meet", charset="UTF-8"'})
            return await self._reply(conn, scope, receive, send, 401,
                                     "Нужен вход через единый вход компании (SSO).")
        if _auth_failures.blocked(ip) and user in ("password", "viewer") and not (cookie_valid(conn.cookies.get(COOKIE)) or (s.viewer_password and cookie_valid(conn.cookies.get(VIEW_COOKIE), password=s.viewer_password))):
            return await self._reply(conn, scope, receive, send, 429,
                                     "Слишком много попыток входа. Подождите 10 минут.")

        if method in _UNSAFE and not _same_origin(conn):
            log.warning("запрос с чужого сайта отклонён: %s %s Origin=%s", method, path,
                        conn.headers.get("origin"))
            return await self._reply(conn, scope, receive, send, 403, "Запрос с чужого сайта отклонён.")

        if user == "viewer" and ((method in _UNSAFE and path != "/api/logout") or path.startswith("/api/admin/")):
            return await self._reply(conn, scope, receive, send, 403, "Доступ только для просмотра")

        if path == "/logout":
            # 401 заставляет браузер забыть введённый пароль, а cookie стираем.
            return await self._reply(conn, scope, receive, send, 401,
                                     "Вы вышли. Обновите страницу, чтобы войти снова.", {
                                         "www-authenticate": 'Basic realm="VoiceMind Meet", charset="UTF-8"'
                                     } if s.password else {}, clear_cookie=True)

        viewer = user == "viewer"
        secret = s.viewer_password if viewer else s.password
        refresh = bool(secret) and user in ("password", "viewer") and cookie_valid(
            conn.cookies.get(VIEW_COOKIE if viewer else COOKIE), password=secret) < 7 * 86400
        return await self._serve(conn, scope, receive, send, cookie=refresh, viewer=viewer)

    async def _serve(self, conn, scope, receive, send, *, cookie: bool, viewer: bool = False):
        s = _s()
        limit = s.max_upload_bytes if scope.get("path") == "/api/import" else s.max_body
        length = Headers(scope=scope).get("content-length")
        if length is not None and (not length.isdigit() or int(length) > limit):
            return await self._reply(conn, scope, receive, send, 413, "Слишком большой запрос.")

        started = False
        # Small API bodies are validated before invoking FastAPI/HTTP middleware.
        # Raising from receive() after response start can become a broken 200/500.
        buffered = []
        if scope.get("path") != "/api/import":
            received = 0
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect": return
                received += len(msg.get("body", b""))
                if received > limit:
                    return await self._reply(conn, scope, receive, send, 413, "Слишком большой запрос.")
                buffered.append(msg)
                if not msg.get("more_body", False): break

        async def limited_receive():
            if buffered: return buffered.pop(0)
            return await receive()

        extra = security_headers(conn)
        if cookie:
            # Браузеры не всегда отправляют пароль при открытии WebSocket, а cookie — всегда.
            extra.append(_cookie_header(conn, make_cookie(password=s.viewer_password if viewer else s.password), COOKIE_DAYS * 86400, viewer=viewer))

        async def send_with_headers(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
                have = {k.lower() for k, _ in msg.get("headers", [])}
                msg = dict(msg)
                msg["headers"] = list(msg.get("headers", [])) + [(k, v) for k, v in extra
                                                                 if k not in have or k == b"set-cookie"]
            await send(msg)

        try:
            await self.app(scope, limited_receive, send_with_headers)
        except _BodyTooLarge:
            if not started:
                await self._reply(conn, scope, receive, send, 413, "Слишком большой запрос.")

    async def _reply(self, conn, scope, receive, send, status: int, text: str,
                     headers: dict | None = None, clear_cookie: bool = False):
        resp = JSONResponse({"detail": text}, status_code=status, headers=headers or {}) if scope.get("path", "").startswith("/api/") else PlainTextResponse(text, status_code=status, headers=headers or {})
        for k, v in security_headers(conn):
            if k.decode() not in resp.headers:
                resp.raw_headers.append((k, v))
        if clear_cookie:
            resp.raw_headers.append(_cookie_header(conn, "", 0))
            resp.raw_headers.append(_cookie_header(conn, "", 0, viewer=True))
        await resp(scope, receive, send)


def install(app) -> None:
    """Подключить защиту к приложению FastAPI. Вызывать после всех @app.middleware."""
    s = _s()
    app.add_middleware(_Guard)
    app.add_middleware(_Peer, trusted=s.trusted_proxies)

    @app.get("/logout", include_in_schema=False)
    async def _logout():  # отвечает _Guard; маршрут нужен, чтобы путь существовал
        return PlainTextResponse("", status_code=401)


def startup_warnings() -> list[str]:
    s = _s()
    out = []
    exposed = s.host not in ("127.0.0.1", "::1", "localhost")
    if exposed and not s.password and not s.auth_header:
        out.append("интерфейс открыт без пароля на %s — задайте VM_PASSWORD или VM_AUTH_HEADER" % s.host)
    if exposed and not s.allowed_hosts:
        out.append("VM_ALLOWED_HOSTS не задан — бота можно отправить по любому адресу; "
                   "укажите свой Jitsi, например VM_ALLOWED_HOSTS=meet.company.ru")
    if s.auth_header and "*" in s.trusted_proxies:
        out.append("VM_TRUSTED_PROXIES=* вместе с VM_AUTH_HEADER: заголовок входа можно подделать, "
                   "если приложение доступно в обход прокси")
    if s.cookie_secure not in ("auto", "1", "0", "true", "false", "yes", "no"):
        out.append("VM_COOKIE_SECURE должен быть auto, 1 или 0")
    return out
