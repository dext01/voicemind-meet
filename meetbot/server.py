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

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .asr import Transcriber
from .bot import Browsers, normalize_url, check_host
from .config import settings
from .export import to_docx, to_markdown
from .meeting import Meeting, new_id
from .notes import NotesWriter
from . import ops, security

log = logging.getLogger("meetbot.server")
STATIC = Path(__file__).parent / "static"


class State:
    asr: Transcriber
    notes: NotesWriter
    browsers: Browsers
    meetings: dict[str, Meeting] = {}
    maintenance = False


S = State()


def _load_meetings() -> None:
    settings.meetings_dir.mkdir(parents=True, exist_ok=True)
    for f in sorted(settings.meetings_dir.glob("*/meeting.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d["id"] != f.parent.name or not re.fullmatch(r"[\w-]{1,80}", d["id"]):
                raise ValueError("Неверный идентификатор встречи")
            m = Meeting(d["id"], d["url"], d.get("user_title") or "", d.get("glossary", ""),
                        asr=S.asr, notes=S.notes, browsers=S.browsers, data=d)
            S.meetings[m.id] = m
        except Exception:
            log.exception("не прочитать %s", f)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ops.setup_logging()
    ops.secure_data_dir()
    import fcntl
    instance = (settings.data_dir / ".instance.lock").open("a+")
    try:
        fcntl.flock(instance.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        instance.close()
        raise RuntimeError("Другой процесс уже использует этот каталог данных")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    S.asr = Transcriber(settings.whisper_url, settings.language, settings.beam_size)
    S.asr.start()
    S.notes = NotesWriter(settings.llm_url, settings.llm_ctx_tokens)
    S.browsers = Browsers(headless=settings.headless)
    S.meetings.clear()
    try:
        await S.browsers.browser()  # fail startup if Chromium/runtime is missing
        _load_meetings()
        ops.on_startup(S)
        yield
    finally:
        try:
            await ops.on_shutdown(S)
        finally:
            await S.browsers.close()
            await S.asr.close()
            await S.notes.close()
            instance.close()


app = FastAPI(title="VoiceMind Meet", lifespan=lifespan)


@app.middleware("http")
async def revalidate_static(request, call_next):
    # Браузер переспрашивает файлы интерфейса (ETag), поэтому после обновления
    # сервера у всех сразу новая версия, без «очистите кэш».
    if S.maintenance and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        return JSONResponse({"detail": "Выполняется резервное копирование, повторите через несколько секунд"}, status_code=503)
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith(("/static/", "/m/")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def _get(mid: str) -> Meeting:
    m = S.meetings.get(mid)
    if not m or m.deleted:
        raise HTTPException(404, "Встреча не найдена")
    return m


class NewMeeting(BaseModel):
    url: str = Field(min_length=3, max_length=500)
    title: str = Field(default="", max_length=120)
    glossary: str = Field(default="", max_length=400)
    password: str = Field(default="", max_length=200)


class Rename(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class TitleEdit(BaseModel):
    title: str = Field(default="", max_length=120)


class SegmentEdit(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class TaskIn(BaseModel):
    task: str = Field(default="", max_length=600)
    owner: str = Field(default="", max_length=80)
    due: str = Field(default="", max_length=80)
    done: bool = False
    quote: str = Field(default="", max_length=2000)
    source_segment_ids: list[int] = Field(default_factory=list, max_length=20)


class TopicIn(BaseModel):
    title: str = Field(default="", max_length=200)
    points: list[str] = Field(default_factory=list, max_length=50)


class NotesEdit(BaseModel):
    summary: str = Field(default="", max_length=6000)
    decisions: list[str] = Field(default_factory=list, max_length=100)
    action_items: list[TaskIn] = Field(default_factory=list, max_length=100)
    topics: list[TopicIn] = Field(default_factory=list, max_length=50)
    open_questions: list[str] = Field(default_factory=list, max_length=100)
    # Отпечаток протокола, который человек открыл на правку (notes_version); пусто — без проверки.
    base_version: str = Field(default="", max_length=40)


class TaskDone(BaseModel):
    done: bool
    task: str | None = Field(default=None, max_length=600)   # для сверки, что индекс тот же



@app.get("/api/health")
async def health():
    d = await ops.health(S)
    d["features"] = ["audio", "segment_edit", "notes_edit", "task_done", "retry_asr", "search"]
    return d


@app.get("/healthz")
async def live():
    return {"ok": True}


@app.get("/readyz")
async def ready():
    d = await ops.health(S)
    return Response(json.dumps(d), status_code=200 if d["status"] == "ok" else 503, media_type="application/json")


@app.get("/metrics")
async def metrics():
    return PlainTextResponse(await ops.metrics(S), media_type="text/plain; version=0.0.4")


@app.post("/api/admin/backup")
async def backup_now():
    from .backup import create
    if S.maintenance or any(m.status not in ("done", "error", "interrupted") or m.notes_status == "working" for m in S.meetings.values()):
        raise HTTPException(409, "Резервная копия создаётся после завершения встреч и обработки")
    if not settings.backup_key_file.is_file(): raise HTTPException(503, "Не настроен ключ резервных копий")
    S.maintenance = True
    try:
        for m in S.meetings.values():
            await m.finish_tasks()
            if m._save_handle:
                m._save_handle.cancel(); m._save_handle = None
            m.save()
        result = await asyncio.to_thread(create, settings.data_dir, settings.backup_dir, settings.backup_key_file)
        # Bound local backup storage; retain the seven newest successful snapshots.
        snapshots = sorted(settings.backup_dir.glob("*.vmbak"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in snapshots[7:]: old.unlink()
        return result
    finally:
        S.maintenance = False


@app.get("/api/meetings")
async def list_meetings(q: str = "", status: str = ""):
    out = []
    for m in sorted(S.meetings.values(), key=lambda m: m.created_at, reverse=True):
        if status and m.status not in status.split(","): continue
        found = m.search(q[:200]) if q.strip() else {}
        if found is None: continue
        out.append({**m.summary(), **({"match": found} if found else {})})
    return out


@app.post("/api/meetings")
async def create_meeting(body: NewMeeting, request: Request):
    try:
        url = normalize_url(body.url)
        check_host(url, settings.allowed_hosts)
    except ValueError as e:
        raise HTTPException(400, str(e))
    for m in S.meetings.values():
        if m.url == url and m.status in ("joining", "live", "reconnecting"):
            return m.summary()          # бот уже в этой комнате
    active = sum(m.status in ("joining", "live", "processing", "reconnecting") for m in S.meetings.values())
    security.check_create(request, active)
    if shutil.disk_usage(settings.data_dir).free < settings.min_disk_bytes:
        raise HTTPException(507, "Недостаточно места для записи встречи")
    m = Meeting(new_id(), url, body.title.strip(), body.glossary.strip(),
                asr=S.asr, notes=S.notes, browsers=S.browsers)
    m.room_password = body.password
    S.meetings[m.id] = m
    m._spawn(m.start())
    return m.summary()


@app.patch("/api/meetings/{mid}")
async def edit_meeting(mid: str, body: TitleEdit):
    m = _get(mid)
    m.set_title(body.title)
    return {"ok": True, "title": m.display_title(), "user_title": m.title}


@app.put("/api/meetings/{mid}/segments/{sid}")
async def edit_segment(mid: str, sid: int, body: SegmentEdit):
    m = _get(mid)
    if not body.text.strip():
        raise HTTPException(400, "Пустую реплику сохранить нельзя")
    seg = m.edit_segment(sid, body.text)
    if seg is None:
        raise HTTPException(404, "Нет такой реплики")
    return seg


def _clean_lines(items: list[str]) -> list[str]:
    return [x for x in (" ".join(i.split()) for i in items) if x]


@app.put("/api/meetings/{mid}/notes")
async def edit_notes(mid: str, body: NotesEdit):
    m = _get(mid)
    if m.notes_status == "working":
        raise HTTPException(409, "Протокол сейчас составляется заново — сохраните правки чуть позже.")
    if m.notes and body.base_version != m.notes_version():
        raise HTTPException(409, "Протокол успел измениться, пока вы его правили. Обновите страницу.")
    notes = {
        "summary": body.summary.strip(),
        "decisions": _clean_lines(body.decisions),
        "action_items": [{"task": " ".join(a.task.split()), "owner": a.owner.strip(),
                          "due": a.due.strip(), "done": a.done,
                          **({"quote": a.quote.strip(), "source_segment_ids": a.source_segment_ids}
                             if a.quote else {})}
                         for a in body.action_items if a.task.strip()],
        "topics": [{"title": t.title.strip(), "points": _clean_lines(t.points)}
                   for t in body.topics if t.title.strip() or _clean_lines(t.points)],
        "open_questions": _clean_lines(body.open_questions),
    }
    m.set_notes(notes)
    return {"notes": m.notes, "notes_version": m.notes_version()}


@app.patch("/api/meetings/{mid}/notes/tasks/{index}")
async def task_done(mid: str, index: int, body: TaskDone):
    m = _get(mid)
    if m.notes_status == "working":
        raise HTTPException(409, "Протокол сейчас составляется заново")
    items = (m.notes or {}).get("action_items") or []
    if not 0 <= index < len(items):
        raise HTTPException(404, "Нет такой задачи")
    if body.task is not None and items[index].get("task") != body.task:
        raise HTTPException(409, "Список задач изменился. Обновите страницу.")
    m.set_task_done(index, body.done)
    return {"ok": True, "notes_version": m.notes_version()}


@app.get("/api/meetings/{mid}")
async def get_meeting(mid: str):
    return _get(mid).full()


@app.post("/api/meetings/{mid}/retry-asr")
async def retry_asr(mid: str):
    m = _get(mid)
    if m.status in ("live", "joining", "processing", "reconnecting"):
        raise HTTPException(409, "Дождитесь завершения текущей обработки")
    m._set_status("processing")
    m._spawn(m.retry_failed())
    return {"ok": True}


class Approval(BaseModel):
    acknowledge_incomplete: bool = False
    base_version: str = Field(min_length=1, max_length=40)


@app.post("/api/meetings/{mid}/approve")
async def approve(mid: str, body: Approval):
    m = _get(mid)
    if m.status not in ("done", "error", "interrupted"):
        raise HTTPException(409, "Сначала завершите встречу и обработку")
    if (m.failures or m.incidents) and not body.acknowledge_incomplete:
        raise HTTPException(409, "Подтвердите проверку неполной расшифровки")
    if not m.notes or m.notes_status == "working" or body.base_version != m.notes_version():
        raise HTTPException(409, "Протокол изменился — обновите страницу")
    if m.notes.get("based_on_revision", m.revision) != m.revision:
        raise HTTPException(409, "После протокола изменена расшифровка — обновите протокол")
    m.notes["review_status"] = "approved"
    m.notes["approved_at"] = __import__('time').time()
    m.emit({"type": "notes", "notes": m.notes, "title": m.display_title(), "notes_version": m.notes_version()})
    m.save()
    return {"ok": True, "notes_version": m.notes_version()}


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
    if m.status in ("live", "joining", "processing", "reconnecting"):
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


_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _wav_header(path: Path, size: int) -> tuple[bytes, int]:
    """Заголовок WAV с верными размерами. Пока встреча идёт, файл дописывается,
    а в заголовке ещё нули — без исправления браузер не узнает длину и не перемотает."""
    with path.open("rb") as f:
        head = f.read(44)
    if len(head) < 44 or head[:4] != b"RIFF" or head[8:12] != b"WAVE" or head[36:40] != b"data":
        return b"", size
    size = 44 + (size - 44) // 2 * 2           # целое число 16-битных отсчётов
    return head[:4] + (size - 8).to_bytes(4, "little") + head[8:40] + (size - 44).to_bytes(4, "little"), size


@app.get("/api/meetings/{mid}/audio/{pid}")
async def participant_audio(mid: str, pid: str, request: Request):
    """Звук одного участника (WAV, 16 кГц) с поддержкой Range: время 0 — вход бота во встречу."""
    m = _get(mid)
    if not re.fullmatch(r"[\w-]{1,64}", pid) or pid not in m.participants:
        raise HTTPException(404, "Нет такого участника")
    path = m.dir / "audio" / f"{pid}.wav"
    if not path.is_file():
        raise HTTPException(404, "Записи этого участника нет")
    header, size = await asyncio.to_thread(_wav_header, path, path.stat().st_size)
    start, end, status = 0, size - 1, 200
    rng = request.headers.get("range", "").replace(" ", "")
    if rng:
        mt = _RANGE.match(rng.split(",")[0])
        if mt and (mt[1] or mt[2]):
            if mt[1]:
                start = int(mt[1])
                end = min(int(mt[2]), size - 1) if mt[2] else size - 1
            else:                                   # bytes=-N — последние N байт
                start = max(0, size - int(mt[2]))
            if start >= size or start > end:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            status = 206

    def body():
        pos = start
        if header and pos < len(header):
            yield header[pos:min(end + 1, len(header))]
            pos = len(header)
        with path.open("rb") as f:
            f.seek(pos)
            left = end + 1 - pos
            while left > 0:
                chunk = f.read(min(256 * 1024, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1), "Cache-Control": "no-cache"}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(body(), status_code=status, media_type="audio/wav", headers=headers)


@app.websocket("/api/meetings/{mid}/ws")
async def meeting_ws(ws: WebSocket, mid: str):
    if not security.is_authorized(ws):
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
        async def sender():
            while True: await ws.send_json(await q.get())
        async def receiver():
            while True: await ws.receive_text()
        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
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
security.install(app)


def main() -> None:
    import uvicorn
    uvicorn.run("meetbot.server:app", host=settings.host, port=settings.port, log_level="info", proxy_headers=False, timeout_graceful_shutdown=settings.shutdown_timeout + 10)


if __name__ == "__main__":
    main()
