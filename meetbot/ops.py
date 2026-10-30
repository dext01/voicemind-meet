"""Эксплуатация: журнал, проверка здоровья, метрики Prometheus, срок хранения, остановка.

Здесь нет логики встреч — только то, что нужно администратору сервера.
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Iterable

from . import config

log = logging.getLogger("meetbot.ops")

STARTED = time.time()
# id встречи, к которой относится текущая запись журнала (наследуется задачами asyncio).
meeting_id: contextvars.ContextVar[str] = contextvars.ContextVar("meeting_id", default="")
_MEETING_PATH = re.compile(r"^/(?:api/meetings|m)/([\w-]{6,64})")


def _s():
    return config.settings


# --- журнал ---------------------------------------------------------------------------

# Секреты, которые не должны попасть в журнал: токены Jitsi в ссылках, пароли, заголовки.
_SECRETS = [
    (re.compile(r"(?i)\b(jwt|token|access_token|password|passwd|pwd|secret|key)=([^&\s#\"']+)"), r"\1=***"),
    (re.compile(r"(?i)\b(authorization:\s*(?:basic|bearer))\s+[^\s\"']+"), r"\1 ***"),
    (re.compile(r"(?i)(#[^ ]*?\b(?:jwt|token)=)[^&\s\"']+"), r"\1***"),
]


def redact(text: str) -> str:
    for rx, repl in _SECRETS:
        text = rx.sub(repl, text)
    return text


class _Context(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "meeting"):
            record.meeting = meeting_id.get()
        try:
            msg = record.getMessage()
        except Exception:
            return True
        clean = redact(msg)
        if clean != msg or record.args:
            record.msg, record.args = clean, None
        return True


class _Quiet(logging.Filter):
    """Не засорять журнал опросами здоровья (Docker дёргает /healthz каждые 15 с)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.name == "uvicorn.access" and ("/healthz" in str(record.args or record.msg)
                                                         or "/metrics" in str(record.args or record.msg)))


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        d = {
            "ts": dt.datetime.fromtimestamp(record.created, dt.timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if getattr(record, "meeting", ""):
            d["meeting"] = record.meeting
        if record.exc_info:
            d["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(d, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = redact(super().format(record))
        m = getattr(record, "meeting", "")
        return f"{base} [{m}]" if m else base


_configured = False


def setup_logging() -> None:
    """Один обработчик на корневой логгер; uvicorn пишет через него же."""
    global _configured
    if _configured:
        return
    _configured = True
    s = _s()
    h = logging.StreamHandler(sys.stderr)
    h.addFilter(_Context())
    h.addFilter(_Quiet())
    if s.log_format == "json":
        h.setFormatter(JsonFormatter())
    else:
        h.setFormatter(TextFormatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(h)
    root.setLevel(getattr(logging, s.log_level, logging.INFO))
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("httpx").setLevel(logging.WARNING)


def bind_meeting_from_path(path: str) -> None:
    m = _MEETING_PATH.match(path)
    if m:
        meeting_id.set(m.group(1))


# --- данные на диске ---------------------------------------------------------------------

def secure_data_dir() -> None:
    """Встречи — персональные данные: файлы доступны только пользователю сервиса."""
    os.umask(0o077)
    d = _s().data_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / "meetings").mkdir(parents=True, exist_ok=True)
    for p in (d, *d.rglob("*")):
        if p.is_symlink():
            continue
        try:
            os.chmod(p, 0o700 if p.is_dir() else 0o600)
        except OSError as e:
            log.warning("не удалось закрыть доступ к %s: %s", p, e)


def disk_free(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return -1


def _rss_bytes() -> int:
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss      # macOS: байты, пик
        return rss if sys.platform == "darwin" else rss * 1024


# --- здоровье -----------------------------------------------------------------------------

DISK_LOW = 2 * 1024 ** 3          # меньше 2 ГБ — предупреждение: звук пишется ~1,9 МБ/мин на человека


async def health(state) -> dict:
    """/api/health: модели, очередь, встречи, диск. Ключи whisper/llm/queue/live читает интерфейс."""
    s = _s()
    w, l = await asyncio.gather(state.asr.health(), state.notes.health())
    free = disk_free(s.data_dir)
    live = sum(1 for m in state.meetings.values() if m.status == "live")
    vad = s.vad_model.exists()
    backups = list(s.backup_dir.glob("*.vmbak")) if s.backup_dir.is_dir() else []
    latest_backup = max((p.stat().st_mtime for p in backups), default=0)
    browser = getattr(getattr(state, "browsers", None), "_browser", None)
    browser_ok = bool(browser and browser.is_connected())
    ok = w and l and vad and browser_ok and free >= s.min_disk_bytes
    return {
        "status": "ok" if ok else "degraded",
        "whisper": w, "llm": l, "vad_model": vad, "browser": browser_ok,
        "queue": state.asr.pending(),
        "live": live,
        "joining": sum(1 for m in state.meetings.values() if m.status == "joining"),
        "processing": sum(1 for m in state.meetings.values() if m.status == "processing"),
        "max_meetings": s.max_meetings,
        "meetings": len(state.meetings),
        "disk_free_gb": round(free / 1024 ** 3, 1) if free >= 0 else None,
        "uptime": round(time.time() - STARTED),
        "backup_key_ready": s.backup_key_file.is_file(),
        "backup_age_hours": round((time.time() - latest_backup) / 3600, 1) if latest_backup else None,
    }


# --- метрики -----------------------------------------------------------------------------

_seen_segments: dict[str, int] = {}
_seen_notes: dict[str, float] = {}
_counters = {"utterances": 0, "notes": 0, "notes_seconds": 0.0}


def _quantile(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def _update_counters(meetings: Iterable) -> None:
    """Счётчики считаем по самим встречам, без вмешательства в их код:
    прирост реплик с прошлого опроса и новые протоколы с момента запуска."""
    for m in meetings:
        n = len(m.segments)
        prev = _seen_segments.get(m.id)
        if prev is None:
            # Встречи, загруженные с диска при запуске, — не новые реплики.
            prev = n if (m.created_at or 0) < STARTED else 0
        if n > prev:
            _counters["utterances"] += n - prev
        _seen_segments[m.id] = max(n, prev)
        at = m.notes_at or 0
        if m.notes and at >= STARTED and _seen_notes.get(m.id) != at:
            _seen_notes[m.id] = at
            _counters["notes"] += 1
            _counters["notes_seconds"] += float(m.notes.get("generated_in") or 0)


async def metrics(state) -> str:
    s = _s()
    ms = list(state.meetings.values())
    _update_counters(ms)
    w, l = await asyncio.gather(state.asr.health(), state.notes.health())
    by_status: dict[str, int] = {}
    for m in ms:
        by_status[m.status] = by_status.get(m.status, 0) + 1
    lags = [x for m in ms if m.status == "live" for x in m.latencies[-200:]]
    last_notes = max((m for m in ms if m.notes_at), key=lambda m: m.notes_at, default=None)
    out: list[str] = []

    def metric(name: str, kind: str, help_: str, samples: list[tuple[str, float]]):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {kind}")
        for labels, v in samples:
            out.append(f"{name}{labels} {v:.6g}" if isinstance(v, float) else f"{name}{labels} {v}")

    metric("vm_up", "gauge", "Model servers reachable (1/0).",
           [('{model="whisper"}', int(w)), ('{model="llm"}', int(l))])
    metric("vm_meetings", "gauge", "Meetings by status.",
           [(f'{{status="{k}"}}', v) for k, v in sorted(by_status.items())] or [('{status="live"}', 0)])
    metric("vm_meetings_live", "gauge", "Meetings the bot is in right now.", [("", by_status.get("live", 0))])
    metric("vm_participants_live", "gauge", "People present in live meetings.",
           [("", sum(1 for m in ms if m.status == "live" for p in m.participants.values() if p.left_at is None))])
    metric("vm_utterances_total", "counter", "Recognised utterances since start.", [("", _counters["utterances"])])
    metric("vm_asr_queue", "gauge", "Final utterances waiting for whisper.", [("", state.asr.pending())])
    metric("vm_asr_lag_seconds", "gauge",
           "Delay from end of phrase to text, last 200 per live meeting.",
           [('{quantile="0.5"}', float(_quantile(lags, 0.5))), ('{quantile="0.9"}', float(_quantile(lags, 0.9))),
            ('{quantile="1"}', float(max(lags, default=0.0)))])
    metric("vm_whisper_busy_seconds_total", "counter", "Time whisper-server spent recognising.",
           [("", float(getattr(state.asr, "busy_seconds", 0.0)))])
    metric("vm_whisper_audio_seconds_total", "counter", "Audio sent to whisper-server.",
           [("", float(getattr(state.asr, "audio_seconds", 0.0)))])
    metric("vm_notes_total", "counter", "Notes generated since start.", [("", _counters["notes"])])
    metric("vm_notes_seconds_total", "counter", "Time spent generating notes.",
           [("", float(_counters["notes_seconds"]))])
    metric("vm_notes_last_seconds", "gauge", "Duration of the latest notes generation.",
           [("", float((last_notes.notes or {}).get("generated_in") or 0) if last_notes else 0.0)])
    metric("vm_disk_free_bytes", "gauge", "Free space where meetings are stored.",
           [("", disk_free(s.data_dir))])
    metric("vm_process_resident_bytes", "gauge", "RSS of the Python process (Chromium not included).",
           [("", _rss_bytes())])
    metric("vm_start_time_seconds", "gauge", "Process start time.", [("", float(int(STARTED)))])
    return "\n".join(out) + "\n"


# --- срок хранения ---------------------------------------------------------------------------

def _age_days(m, now: float) -> float:
    return (now - (m.ended_at or m.created_at or now)) / 86400


async def apply_retention(meetings: dict, now: float | None = None) -> tuple[int, int]:
    """Удаляет встречи старше VM_RETENTION_DAYS и звук старше VM_AUDIO_RETENTION_DAYS.
    Идущие и обрабатываемые встречи не трогает. Возвращает (встреч, папок со звуком)."""
    s = _s()
    now = time.time() if now is None else now
    gone = audio = 0
    for mid, m in list(meetings.items()):
        if m.status not in ("done", "error", "interrupted") or m.notes_status == "working":
            continue
        age = _age_days(m, now)
        if s.retention_days > 0 and age > s.retention_days:
            await m.dispose()
            meetings.pop(mid, None)
            shutil.rmtree(m.dir, ignore_errors=True)
            gone += 1
            continue
        if s.audio_retention_days > 0 and age > s.audio_retention_days:
            present = (m.dir / "audio").exists() or (m.dir / "source.input").exists()
            shutil.rmtree(m.dir / "audio", ignore_errors=True)
            (m.dir / "source.input").unlink(missing_ok=True)
            if present: audio += 1
    if gone or audio:
        log.info("срок хранения: удалено встреч %d, папок со звуком %d", gone, audio)
    return gone, audio


async def retention_loop(state, every: float = 3600.0) -> None:
    s = _s()
    if s.retention_days <= 0 and s.audio_retention_days <= 0:
        return
    while True:
        try:
            if not state.maintenance: await apply_retention(state.meetings)
        except Exception:
            log.exception("срок хранения: ошибка очистки")
        await asyncio.sleep(every)


# --- запуск и остановка ---------------------------------------------------------------------

_bg: list[asyncio.Task] = []


def on_startup(state) -> None:
    from .security import startup_warnings
    for w in startup_warnings():
        log.warning(w)
    if not _s().keep_audio:
        log.info("VM_KEEP_AUDIO=0: звук участников на диск не пишется")
    _bg.append(asyncio.create_task(retention_loop(state), name="retention"))


async def shutdown_meetings(meetings: Iterable, timeout: float) -> None:
    ms = list(meetings)
    tasks = [asyncio.create_task(m.stop(reason="shutdown")) for m in ms if m.status in ("live", "joining", "waiting", "reconnecting")]
    tasks += [t for m in ms for t in list(m._tasks) if not t.done()]
    if tasks:
        _, pending = await asyncio.wait(set(tasks), timeout=timeout)
        for t in pending: t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    for m in ms:
        if m.status not in ("done", "error", "interrupted"):
            m.mark_interrupted("Сервис остановлен. Сохранённый звук можно дораспознать.")
        m.save()


async def on_shutdown(state) -> None:
    for t in _bg: t.cancel()
    if _bg: await asyncio.gather(*_bg, return_exceptions=True)
    _bg.clear()
    await shutdown_meetings(state.meetings.values(), _s().shutdown_timeout)
