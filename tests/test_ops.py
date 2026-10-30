"""Эксплуатация и защита: вход, заголовки, список Jitsi, лимиты, журнал, метрики, срок хранения."""

import asyncio
import base64
import dataclasses
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from meetbot import config, ops, security


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    """Подменить настройки: cfg(password="x", ...)."""
    def apply(**kw):
        kw.setdefault("data_dir", tmp_path)
        s = dataclasses.replace(config.settings, **kw)
        monkeypatch.setattr(config, "settings", s)
        from meetbot import server
        monkeypatch.setattr(server, "settings", s)
        return s
    security._auth_failures._hits.clear()
    security._create_limit._hits.clear()
    return apply


def make_app() -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def index():
        return {"ok": True}

    @app.post("/api/echo")
    async def echo(request: Request):
        return {"n": len(await request.body()), "scheme": request.url.scheme,
                "ip": request.client.host, "user": security.auth_user(request)}

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/metrics")
    async def metrics():
        return {"m": 1}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        await sock.send_text("hi")
        await sock.close()

    security.install(app)
    return app


def basic(pwd: str, user: str = "x") -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pwd}".encode()).decode()}


# --- вход ---------------------------------------------------------------------------------

def test_no_auth_by_default(cfg):
    cfg(password="", auth_header="")
    c = TestClient(make_app())
    assert c.get("/").status_code == 200


def test_password_and_cookie(cfg):
    cfg(password="секрет", cookie_secure="auto")
    c = TestClient(make_app())
    r = c.get("/")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    assert c.get("/", headers=basic("wrong")).status_code == 401
    r = c.get("/", headers=basic("секрет"))
    assert r.status_code == 200
    sc = r.headers["set-cookie"]
    assert "HttpOnly" in sc and "SameSite=Strict" in sc and "Secure" not in sc   # http — без Secure
    assert c.get("/").status_code == 200                                          # дальше по cookie
    c.cookies.set(security.COOKIE, "123.abc")
    assert c.get("/").status_code == 401                                          # поддельная cookie


def test_cookie_secure_behind_https_proxy(cfg):
    cfg(password="p", trusted_proxies=("testclient",))
    c = TestClient(make_app())
    r = c.get("/", headers={**basic("p"), "X-Forwarded-Proto": "https"})
    assert "Secure" in r.headers["set-cookie"]
    cfg(password="p", trusted_proxies=())                   # прокси не доверенный — заголовку не верим
    c = TestClient(make_app())
    r = c.get("/", headers={**basic("p"), "X-Forwarded-Proto": "https"})
    assert "Secure" not in r.headers["set-cookie"]
    cfg(password="p", trusted_proxies=(), cookie_secure="1")
    r = TestClient(make_app()).get("/", headers=basic("p"))
    assert "Secure" in r.headers["set-cookie"]


def test_cookie_expiry():
    now = time.time()
    v = security.make_cookie(now - 31 * 86400)
    assert security.cookie_valid(v, now) == 0
    assert security.cookie_valid(security.make_cookie(now), now) > 29 * 86400
    exp, _, sig = security.make_cookie(now).partition(".")
    assert security.cookie_valid(f"{int(exp) + 10**6}.{sig}", now) == 0         # срок не подделать


def test_bruteforce_lockout(cfg):
    cfg(password="p")
    c = TestClient(make_app())
    codes = [c.get("/", headers=basic(f"w{i}")).status_code for i in range(22)]
    assert codes[:20] == [401] * 20 and codes[-1] == 429
    assert c.get("/", headers=basic("p")).status_code == 429       # и верный пароль, пока не остынет


def test_logout(cfg):
    cfg(password="p")
    c = TestClient(make_app())
    r = c.get("/logout", headers=basic("p"))
    assert r.status_code == 401 and "Max-Age=0" in r.headers["set-cookie"]


def test_sso_header_only_from_trusted_proxy(cfg):
    cfg(password="", auth_header="X-Forwarded-User", trusted_proxies=("testclient",))
    c = TestClient(make_app())
    assert c.get("/").status_code == 401
    r = c.post("/api/echo", headers={"X-Forwarded-User": "ivanov", "Origin": "http://testserver"})
    assert r.status_code == 200 and r.json()["user"] == "ivanov"
    cfg(password="", auth_header="X-Forwarded-User", trusted_proxies=("10.0.0.1",))
    c = TestClient(make_app())
    assert c.get("/", headers={"X-Forwarded-User": "ivanov"}).status_code == 401


def test_forwarded_for_only_from_trusted(cfg):
    cfg(password="", trusted_proxies=())
    r = TestClient(make_app()).post("/api/echo", headers={"X-Forwarded-For": "1.2.3.4"})
    assert r.json()["ip"] == "testclient"


def test_metrics_token(cfg):
    cfg(password="p", metrics_token="tok")
    c = TestClient(make_app())
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", headers={"Authorization": "Bearer tok"}).status_code == 200
    assert c.get("/", headers={"Authorization": "Bearer tok"}).status_code == 401  # только /metrics
    assert c.get("/healthz").status_code == 200                                    # без входа


# --- CSRF, тело запроса, заголовки ------------------------------------------------------------

def test_cross_origin_post_rejected(cfg):
    cfg(password="")
    c = TestClient(make_app())
    assert c.post("/api/echo", headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/echo", headers={"Origin": "http://testserver"}).status_code == 200
    assert c.post("/api/echo", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/api/echo").status_code == 200              # не браузер (curl) — без Origin


def test_websocket_origin_and_auth(cfg):
    cfg(password="p")
    c = TestClient(make_app())
    with pytest.raises(Exception):
        with c.websocket_connect("/ws", headers={"Origin": "http://testserver"}):
            pass
    with c.websocket_connect("/ws", headers={**basic("p"), "Origin": "http://testserver"}) as ws:
        assert ws.receive_text() == "hi"
    with pytest.raises(Exception):
        with c.websocket_connect("/ws", headers={**basic("p"), "Origin": "https://evil.example"}):
            pass


def test_body_limit(cfg):
    cfg(password="", max_body=4096)
    c = TestClient(make_app())
    assert c.post("/api/echo", content=b"x" * 50).status_code == 200
    assert c.post("/api/echo", content=b"x" * 5000).status_code == 413

    def chunks():
        for _ in range(100):
            yield b"x" * 50
    assert c.post("/api/echo", content=chunks()).status_code == 413     # без Content-Length


def test_security_headers(cfg):
    cfg(password="")
    r = TestClient(make_app()).get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-eval" not in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "access-control-allow-origin" not in r.headers                # CORS закрыт


def test_ui_has_no_inline_scripts():
    """CSP запрещает встроенные скрипты: интерфейс должен грузить только /static/*.js."""
    import re
    html = (Path(__file__).parent.parent / "meetbot" / "static" / "index.html").read_text(encoding="utf-8")
    for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S):
        assert "src=" in attrs and not body.strip()
    assert not re.search(r"\son[a-z]+=", html)


# --- создание встречи: список Jitsi и лимиты ------------------------------------------------

def test_create_meeting_checks(cfg, monkeypatch):
    from meetbot import server
    cfg(password="", allowed_hosts=("meet.company.ru",), max_meetings=1)
    monkeypatch.setattr(server.S, "meetings", {})
    c = TestClient(server.app)
    r = c.post("/api/meetings", json={"url": "https://evil.ru/room"})
    assert r.status_code == 400 and "VM_ALLOWED_HOSTS" in r.json()["detail"]
    server.S.meetings["x"] = SimpleNamespace(url="https://meet.company.ru/other", status="live")
    r = c.post("/api/meetings", json={"url": "meet.company.ru/planerka"})
    assert r.status_code == 429


def test_rate_limiter():
    rl = security.RateLimiter(2, 60)
    assert rl.hit("a", 0) and rl.hit("a", 1) and not rl.hit("a", 2)
    assert rl.hit("b", 2)
    assert rl.hit("a", 61.5)


# --- журнал -----------------------------------------------------------------------------------

def test_redact():
    s = ops.redact("join https://meet.ru/room?jwt=eyJhbGciOi.abc&x=1 password=hunter2 Authorization: Basic dXNlcjpw")
    assert "eyJ" not in s and "hunter2" not in s and "dXNlcjpw" not in s
    assert "x=1" in s


def test_json_log_with_meeting_id():
    rec = logging.LogRecord("meetbot.meeting", logging.INFO, __file__, 1, "реплика %s token=%s", ("Фёдор", "abc"), None)
    ops.meeting_id.set("20261020-120000-abcd")
    ops._Context().filter(rec)
    d = json.loads(ops.JsonFormatter().format(rec))
    assert d["meeting"] == "20261020-120000-abcd" and d["msg"] == "реплика Фёдор token=***"
    ops.meeting_id.set("")


def test_meeting_id_from_path():
    ops.meeting_id.set("")
    ops.bind_meeting_from_path("/api/meetings/20261020-120000-abcd/ws")
    assert ops.meeting_id.get() == "20261020-120000-abcd"
    ops.meeting_id.set("")


# --- данные: права, срок хранения, звук ----------------------------------------------------------

def _fake_meeting(tmp_path: Path, mid: str, age_days: float, status="done"):
    d = tmp_path / "meetings" / mid
    (d / "audio").mkdir(parents=True)
    (d / "meeting.json").write_text("{}")
    (d / "audio" / "p1.wav").write_bytes(b"RIFF")
    now = time.time()
    async def dispose(): pass
    return SimpleNamespace(dispose=dispose, id=mid, dir=d, status=status, notes_status="ready",
                           created_at=now - age_days * 86400 - 3600, ended_at=now - age_days * 86400)


def test_retention(cfg, tmp_path):
    cfg(retention_days=30, audio_retention_days=7)
    ms = {m.id: m for m in [_fake_meeting(tmp_path, "old", 40), _fake_meeting(tmp_path, "mid", 10),
                            _fake_meeting(tmp_path, "new", 1), _fake_meeting(tmp_path, "live", 40, "live")]}
    assert asyncio.run(ops.apply_retention(ms)) == (1, 1)
    assert set(ms) == {"mid", "new", "live"}
    assert not (tmp_path / "meetings" / "old").exists()
    assert not (tmp_path / "meetings" / "mid" / "audio").exists()
    assert (tmp_path / "meetings" / "mid" / "meeting.json").exists()
    assert (tmp_path / "meetings" / "new" / "audio").exists()
    assert (tmp_path / "meetings" / "live" / "audio").exists()


def test_retention_off(cfg, tmp_path):
    cfg(retention_days=0, audio_retention_days=0)
    ms = {"old": _fake_meeting(tmp_path, "old", 4000)}
    assert asyncio.run(ops.apply_retention(ms)) == (0, 0) and "old" in ms


def test_data_dir_private(cfg, tmp_path):
    import os
    import stat
    old = os.umask(0o022)
    try:
        cfg(data_dir=tmp_path / "d")
        ops.secure_data_dir()
        assert stat.S_IMODE((tmp_path / "d").stat().st_mode) == 0o700
        f = tmp_path / "d" / "meetings" / "x.json"
        f.write_text("{}")
        assert stat.S_IMODE(f.stat().st_mode) & 0o077 == 0
    finally:
        os.umask(old)


# --- здоровье и метрики --------------------------------------------------------------------------

class _FakeASR:
    busy_seconds = 12.5
    audio_seconds = 100.0

    async def health(self):
        return True

    def pending(self):
        return 2


class _FakeNotes:
    async def health(self):
        return False


def test_health_and_metrics(cfg, tmp_path):
    cfg(models_dir=tmp_path)
    now = time.time()
    live = SimpleNamespace(id="a", status="live", segments=[{}] * 3, created_at=now, notes=None, notes_at=None,
                           latencies=[1.0, 2.0, 3.0],
                           participants={"p": SimpleNamespace(left_at=None)})
    done = SimpleNamespace(id="b", status="done", segments=[{}] * 5, created_at=now - 10 ** 6,
                           notes={"generated_in": 14.2}, notes_at=now + 1, latencies=[], participants={})
    state = SimpleNamespace(asr=_FakeASR(), notes=_FakeNotes(), meetings={"a": live, "b": done})
    h = asyncio.run(ops.health(state))
    assert h["whisper"] is True and h["llm"] is False and h["status"] == "degraded"
    assert h["queue"] == 2 and h["live"] == 1 and h["disk_free_gb"] is not None
    text = asyncio.run(ops.metrics(state))
    assert 'vm_up{model="llm"} 0' in text
    assert "vm_meetings_live 1" in text
    assert "vm_utterances_total 3" in text           # реплики встречи с диска не считаются новыми
    assert "vm_whisper_busy_seconds_total 12.5" in text
    assert "vm_notes_last_seconds 14.2" in text
    assert 'vm_asr_lag_seconds{quantile="0.9"} 3' in text
    live.segments.append({})
    assert "vm_utterances_total 4" in asyncio.run(ops.metrics(state))
