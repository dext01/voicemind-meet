"""HTTP-сервер VoiceMind Meet: API, живые события по WebSocket и веб-интерфейс."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .asr import Transcriber
from .bot import Browsers, normalize_url, check_host
from .config import settings
from .export import to_docx, to_markdown
from .meeting import Meeting, new_id
from .notes import NotesWriter

log = logging.getLogger("meetbot.server")
STATIC = Path(__file__).parent / "static"


class State:
    asr: Transcriber
    notes: NotesWriter
    browsers: Browsers
    meetings: dict[str, Meeting] = {}


S = State()


def _load_meetings() -> None:
    settings.meetings_dir.mkdir(parents=True, exist_ok=True)
    for f in sorted(settings.meetings_dir.glob("*/meeting.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            m = Meeting(d["id"], d["url"], d.get("user_title") or "", d.get("glossary", ""),
                        asr=S.asr, notes=S.notes, browsers=S.browsers, data=d)
            S.meetings[m.id] = m
        except Exception:
            log.exception("не прочитать %s", f)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    S.asr = Transcriber(settings.whisper_url, settings.language, settings.beam_size)
    S.asr.start()
    S.notes = NotesWriter(settings.llm_url, settings.llm_ctx_tokens)
    S.browsers = Browsers(headless=settings.headless)
    _load_meetings()
    yield
    for m in S.meetings.values():
        if m.status in ("live", "joining"):
            await m.stop(reason="shutdown")
    for m in S.meetings.values():
        await m.finish_tasks()
        m.save()
    await S.browsers.close()
    await S.asr.close()
    await S.notes.close()


app = FastAPI(title="VoiceMind Meet", lifespan=lifespan)


def _token() -> str:
    return hmac.new(settings.password.encode(), b"voicemind-meet", "sha256").hexdigest()


def _authorized(header: str | None, cookie: str | None = None) -> bool:
    if not settings.password:
        return True
    if cookie and hmac.compare_digest(cookie, _token()):
        return True
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        _user, _, pwd = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except Exception:
        return False
    return hmac.compare_digest(pwd.encode(), settings.password.encode())


@app.middleware("http")
async def basic_auth(request, call_next):
    if not _authorized(request.headers.get("authorization"), request.cookies.get("vm_auth")):
        return Response("Нужен пароль", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="VoiceMind Meet", charset="UTF-8"'})
    resp = await call_next(request)
    if settings.password and request.cookies.get("vm_auth") != _token():
        # Браузеры не всегда отправляют пароль при открытии WebSocket, а cookie — всегда.
        resp.set_cookie("vm_auth", _token(), httponly=True, samesite="strict", max_age=30 * 86400)
    return resp


@app.middleware("http")
async def revalidate_static(request, call_next):
    # Браузер переспрашивает файлы интерфейса (ETag), поэтому после обновления
    # сервера у всех сразу новая версия, без «очистите кэш».
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith(("/static/", "/m/")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def _get(mid: str) -> Meeting:
    m = S.meetings.get(mid)
    if not m:
        raise HTTPException(404, "Встреча не найдена")
    return m


class NewMeeting(BaseModel):
    url: str = Field(min_length=3, max_length=500)
    title: str = Field(default="", max_length=120)
    glossary: str = Field(default="", max_length=400)


class Rename(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@app.get("/api/health")
async def health():
    w, l = await asyncio.gather(S.asr.health(), S.notes.health())
    return {"whisper": w, "llm": l, "queue": S.asr.pending(),
            "live": sum(1 for m in S.meetings.values() if m.status == "live")}


@app.get("/api/meetings")
async def list_meetings():
    ms = sorted(S.meetings.values(), key=lambda m: m.created_at, reverse=True)
    return [m.summary() for m in ms]


@app.post("/api/meetings")
async def create_meeting(body: NewMeeting):
    try:
        url = normalize_url(body.url)
        check_host(url, settings.allowed_hosts)
    except ValueError as e:
        raise HTTPException(400, str(e))
    for m in S.meetings.values():
        if m.url == url and m.status in ("joining", "live"):
            return m.summary()          # бот уже в этой комнате
    if sum(m.status in ("joining", "live", "processing") for m in S.meetings.values()) >= settings.max_meetings:
        raise HTTPException(429, "Достигнут лимит одновременных встреч. Дождитесь завершения обработки.")
    m = Meeting(new_id(), url, body.title.strip(), body.glossary.strip(),
                asr=S.asr, notes=S.notes, browsers=S.browsers)
    S.meetings[m.id] = m
    m._spawn(m.start())
    return m.summary()


@app.get("/api/meetings/{mid}")
async def get_meeting(mid: str):
    return _get(mid).full()


@app.post("/api/meetings/{mid}/stop")
async def stop_meeting(mid: str):
    m = _get(mid)
    m._spawn(m.stop(reason="user"))
    return {"ok": True}


@app.post("/api/meetings/{mid}/notes")
async def regenerate_notes(mid: str):
    m = _get(mid)
    if not m.segments:
        raise HTTPException(400, "Пока нечего записывать в протокол: никто не говорил.")
    if m.notes_status == "working":
        return {"ok": True}
    m._spawn(m.make_notes())
    return {"ok": True}


@app.post("/api/meetings/{mid}/participants/{pid}")
async def rename_participant(mid: str, pid: str, body: Rename):
    m = _get(mid)
    if pid not in m.participants:
        raise HTTPException(404, "Нет такого участника")
    m.rename(pid, body.name)
    return {"ok": True}


@app.delete("/api/meetings/{mid}")
async def delete_meeting(mid: str):
    m = _get(mid)
    if m.status in ("live", "joining", "processing"):
        raise HTTPException(409, "Сначала завершите встречу")
    await m.dispose()
    S.meetings.pop(mid, None)
    shutil.rmtree(m.dir, ignore_errors=True)
    return {"ok": True}


def _filename(m: Meeting, ext: str) -> str:
    base = re.sub(r"[^\w\- ]+", "", m.display_title()).strip()[:60] or "Протокол"
    return f"{base}.{ext}"


def _disposition(name: str) -> str:
    return f"attachment; filename=\"protocol\"; filename*=UTF-8''{quote(name)}"


@app.get("/api/meetings/{mid}/export.md")
async def export_md(mid: str):
    m = _get(mid)
    return PlainTextResponse(to_markdown(m.full()), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": _disposition(_filename(m, "md"))})


@app.get("/api/meetings/{mid}/export.docx")
async def export_docx(mid: str):
    m = _get(mid)
    data = await asyncio.to_thread(to_docx, m.full())
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": _disposition(_filename(m, "docx"))})


@app.websocket("/api/meetings/{mid}/ws")
async def meeting_ws(ws: WebSocket, mid: str):
    if not _authorized(ws.headers.get("authorization"), ws.cookies.get("vm_auth")):
        await ws.close(code=4401)
        return
    m = S.meetings.get(mid)
    if not m:
        await ws.close(code=4404)
        return
    await ws.accept()
    q = m.subscribe()
    try:
        await ws.send_json({"type": "snapshot", "meeting": m.full()})
        while True:
            ev = await q.get()
            await ws.send_json(ev)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        m.unsubscribe(q)


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/m/{mid}")
async def meeting_page(mid: str):
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


def main() -> None:
    import uvicorn
    uvicorn.run("meetbot.server:app", host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
