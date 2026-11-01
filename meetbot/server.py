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

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Request, Query
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .asr import Transcriber
from .bot import Browsers, normalize_url, check_host
from .config import settings
from .export import to_docx, to_markdown
from .meeting import Meeting, new_id
from .notes import NotesWriter
from . import ops, security, audit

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
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and resp.status_code < 400 and request.url.path not in ("/api/session", "/api/local-session"):
        audit.record(security.auth_user(request), request.method, request.url.path, resp.status_code)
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
    base_text: str | None = Field(default=None, max_length=4000)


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



class Login(BaseModel):
    password: str = Field(min_length=1, max_length=500)


class LaunchToken(BaseModel):
    token: str = Field(min_length=20, max_length=100)


@app.post('/api/admin/launch-ticket')
async def launch_ticket(request: Request):
    from . import launch
    launch.require_local(request)
    if not settings.password: raise HTTPException(409, 'Быстрый вход требует пароль редактора')
    return {'token': launch.issue()}


@app.post('/api/local-session')
async def local_session(body: LaunchToken, request: Request):
    from . import launch
    launch.require_local(request)
    if not settings.password or not security._same_origin(request): raise HTTPException(403, 'Вход отклонён')
    launch.consume(body.token)
    audit.record('editor', 'POST', '/api/local-session', 200)
    response = JSONResponse({'ok': True, 'role': 'editor'})
    response.raw_headers.append(security._cookie_header(request, '', 0, viewer=True))
    response.raw_headers.append(security._cookie_header(request, security.make_cookie(), security.COOKIE_DAYS * 86400))
    return response


@app.get("/login")
async def login_page():
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-store"})


@app.post("/api/session")
async def login(body: Login, request: Request):
    if not security._same_origin(request): raise HTTPException(403, "Запрос с другого сайта отклонён")
    ip = security.client_ip(request)
    if security._auth_failures.blocked(ip): raise HTTPException(429, "Слишком много попыток. Повторите через 10 минут")
    viewer = False
    if settings.password and hmac.compare_digest(body.password.encode(), settings.password.encode()): pass
    elif settings.viewer_password and hmac.compare_digest(body.password.encode(), settings.viewer_password.encode()): viewer = True
    else:
        security._auth_failures.hit(ip)
        raise HTTPException(401, "Неверный пароль")
    audit.record("viewer" if viewer else "editor", "POST", "/api/session", 200)
    response = JSONResponse({"ok": True, "role": "viewer" if viewer else "editor"})
    response.raw_headers.append(security._cookie_header(request, "", 0, viewer=not viewer))
    response.raw_headers.append(security._cookie_header(request, security.make_cookie(password=body.password), security.COOKIE_DAYS * 86400, viewer=viewer))
    return response


@app.post("/api/logout")
async def logout(request: Request):
    response = JSONResponse({"ok": True})
    for viewer in (False, True): response.raw_headers.append(security._cookie_header(request, "", 0, viewer=viewer))
    return response


@app.get("/api/session")
async def session(request: Request):
    return {"role": "viewer" if security.auth_user(request) == "viewer" else "editor",
            "workspace": settings.deployment_name, "public_url": settings.public_url,
            "local_inference": settings.inference_is_local,
            "allowed_hosts": settings.allowed_hosts,
            "limits": {"upload_bytes": settings.max_upload_bytes, "minutes": settings.max_meeting_seconds // 60,
                       "meetings": settings.max_meetings, "audio_days": settings.audio_retention_days,
                       "meeting_days": settings.retention_days}}


def _active_meetings():
    return [m for m in S.meetings.values() if m.status not in ('done', 'error', 'interrupted') or m.notes_status == 'working']


@app.get('/api/availability')
async def availability():
    active = _active_meetings()
    return {'busy': len(active) >= settings.max_meetings,
            'active': [{'id': m.id, 'title': m.title, 'status': m.status} for m in active]}


@app.get("/api/health")
async def health():
    d = await ops.health(S)
    d["features"] = ["audio", "segment_edit", "notes_edit", "task_done", "retry_asr", "search", "media_import", "viewer_role", "readiness", "audit"]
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


@app.get("/api/admin/readiness")
async def readiness():
    from .imports import decoder
    import os
    d = await ops.health(S)
    try: media = os.access(decoder(), os.X_OK)
    except (RuntimeError, ImportError): media = False
    return {"health": d, "workspace": settings.deployment_name,
            "checks": [
                {"name": "Распознавание речи", "ok": d["whisper"]},
                {"name": "Модель протокола", "ok": d["llm"]},
                {"name": "Браузер для Jitsi", "ok": d["browser"]},
                {"name": "Детектор речи", "ok": d["vad_model"]},
                {"name": "Импорт аудио и видео", "ok": media},
                {"name": "Защита входа", "ok": bool(settings.password or settings.auth_header)},
                {"name": "Ключ резервных копий", "ok": d["backup_key_ready"]},
                {"name": "Копия не старше 25 часов", "ok": d["backup_age_hours"] is not None and d["backup_age_hours"] <= 25},
                {"name": "Журнал изменений", "ok": not audit.last_error},
            ], "allowed_hosts": settings.allowed_hosts,
            "limits": {"meetings": settings.max_meetings, "minutes": settings.max_meeting_seconds // 60,
                       "upload_mb": settings.max_upload_bytes // 1024 ** 2, "audio_days": settings.audio_retention_days,
                       "meeting_days": settings.retention_days},
            "viewer_enabled": bool(settings.viewer_password),
            "notice": "Готовность компонентов не подтверждает совместимость с вашим Jitsi. Проведите тестовый созвон."}


@app.get("/api/admin/diagnostics")
async def diagnostics():
    import platform
    from importlib.metadata import version
    report = await readiness()
    report.update(product="VoiceMind Meet", version="0.2.0", platform=platform.system(), architecture=platform.machine(),
                  packages={p: version(p) for p in ("fastapi", "playwright", "onnxruntime", "imageio-ffmpeg")})
    # Do not export deployment host names or arbitrary workspace labels to support.
    report.pop("allowed_hosts", None); report.pop("workspace", None)
    return JSONResponse(report, headers={"Content-Disposition": 'attachment; filename="voicemind-diagnostics.json"'})


@app.get("/api/admin/audit")
async def audit_events():
    return await asyncio.to_thread(audit.recent)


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


async def _upload_stream(request, timeout=600):
    try:
        async with asyncio.timeout(timeout):
            async for chunk in request.stream(): yield chunk
    except TimeoutError:
        raise HTTPException(408, "Загрузка заняла слишком много времени. Повторите на более стабильном соединении")


@app.post("/api/import", status_code=202)
async def import_recording(request: Request, filename: str = Query(default="Запись", max_length=250), title: str = Query(default="", max_length=120)):
    import os
    from .imports import process_recording
    active = len(_active_meetings())
    security.check_create(request, active)
    if shutil.disk_usage(settings.data_dir).free < settings.min_disk_bytes + settings.max_upload_bytes + settings.max_meeting_seconds * 16000 * 2 * 2:
        raise HTTPException(507, "Для загрузки и обработки недостаточно свободного места")
    m = Meeting(new_id(), "", title.strip() or Path(filename.replace("\\", "/")).name[:120], "", asr=S.asr, notes=S.notes, browsers=S.browsers)
    m.status = "processing"
    m.source = {"kind": "upload", "name": Path(filename.replace("\\", "/")).name, "stage": "uploading", "progress": 0}
    S.meetings[m.id] = m; m.save()
    complete = False
    try:
        size = 0
        with (m.dir / "source.input").open("xb") as out:
            async for chunk in _upload_stream(request):
                size += len(chunk)
                if size > settings.max_upload_bytes: raise HTTPException(413, "Файл слишком большой")
                if shutil.disk_usage(m.dir).free < settings.min_disk_bytes: raise HTTPException(507, "Недостаточно места на диске")
                out.write(chunk)
            if not size: raise HTTPException(400, "Выберите непустой файл записи")
            out.flush(); os.fsync(out.fileno())
        m.source.update(stage="queued", bytes=size); m.save()
        complete = True
        m._spawn(process_recording(m))
        return m.summary()
    finally:
        if not complete:
            await m.dispose(); S.meetings.pop(m.id, None); shutil.rmtree(m.dir, ignore_errors=True)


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
    active = len(_active_meetings())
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
    previous = next((s for s in m.segments if s["id"] == sid), None)
    if previous and body.base_text is not None and previous["text"] != body.base_text:
        raise HTTPException(409, "Реплика изменена другим редактором. Обновите страницу")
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
    if m.source.get("kind") == "upload" and (m.dir / "source.input").exists():
        from .imports import process_recording
        m._spawn(process_recording(m))
    else: m._spawn(m.retry_failed())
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
    if m.source.get("kind") == "upload" and m.status == "processing":
        raise HTTPException(409, "Дождитесь конца обработки записи")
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


@app.get('/api/meetings/{mid}/export.html')
async def export_html(mid: str, transcript: bool = False):
    from .handout import to_html
    m = _get(mid)
    return Response(to_html(m.full(), transcript=transcript), media_type='text/html',
                    headers={'Content-Disposition': _disposition(_filename(m, 'html'))})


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


@app.get('/help')
@app.get('/access')
@app.get("/settings")
async def settings_page():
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
