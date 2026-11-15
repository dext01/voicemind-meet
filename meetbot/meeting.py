"""Встреча: участники, реплики, протокол, хранение на диске и рассылка событий в интерфейс."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import hashlib
import logging
import secrets
import os
import shutil
import re
import time
import wave
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .asr import Transcriber, AsrResult
from .bot import Browsers, JitsiBot, JoinError
from .config import settings
from .notes import NotesWriter, transcript_lines
from .audio import Recorder, read_slice
from .vad import SR, Segmenter, SegmenterConfig, SileroVad, Utterance

log = logging.getLogger("meetbot.meeting")

# Через сколько секунд без людей в комнате бот сам завершает встречу.
EMPTY_ROOM_TIMEOUT = 45.0


@dataclass
class Participant:
    id: str
    name: str
    color: int
    joined_at: float
    left_at: float | None = None
    speaking: bool = False
    talk_time: float = 0.0
    utterances: int = 0

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "color": self.color, "joined_at": self.joined_at,
                "left_at": self.left_at, "speaking": self.speaking,
                "talk_time": round(self.talk_time, 1), "utterances": self.utterances}


class _Track:
    """Звук одного участника: VAD, нарезка, запись на диск."""

    def __init__(self, meeting: "Meeting", pid: str):
        self.m = meeting
        self.pid = pid
        self.seg = Segmenter(SileroVad(settings.vad_model), SegmenterConfig(),
                             on_utterance=self._utterance, on_speech=self._speech)
        self.open_start: float | None = None
        self.last_text = ""
        self.recorder: Recorder | None = None

    def feed(self, t: float, pcm: np.ndarray) -> None:
        if self.recorder is None:
            self.recorder = Recorder(self.m.dir / "audio" / f"{self.pid}.wav")
        self.recorder.write(t, pcm)
        self.seg.feed(t, pcm)

    def close(self) -> None:
        self.seg.flush()
        if self.recorder: self.recorder.close()

    def _speech(self, on: bool) -> None:
        p = self.m.participant(self.pid)
        p.speaking = on
        self.m.emit({"type": "speaking", "id": self.pid, "on": on})

    def _utterance(self, u: Utterance) -> None:
        m = self.m
        if u.final:
            self.open_start = None
            if not len(u.pcm):
                m.emit({"type": "partial", "id": self.pid, "start": u.start, "text": ""})
                return
            if self.recorder: self.recorder.checkpoint()
            m.enqueue_audio(self.pid, u.start, u.end, u.pcm, m.prompt(self))
        elif settings.live_partials:
            self.open_start = u.start
            async def done(result):
                if not m.deleted and self.open_start == u.start and result.text:
                    m.emit({"type": "partial", "id": self.pid, "start": u.start, "text": result.text})
            m.asr.submit(f"{m.id}:{self.pid}", u.pcm, m.prompt(self), False, done)


class Meeting:
    def __init__(self, mid: str, url: str, title: str, glossary: str, *, asr: Transcriber,
                 notes: NotesWriter, browsers: Browsers, data: dict | None = None):
        self.id = mid
        self.url = url
        self.title = title
        self.glossary = glossary
        self.asr = asr
        self.notes_writer = notes
        self.browsers = browsers
        self.dir = settings.meetings_dir / mid
        self.created_at = time.time()
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.status = "joining"          # joining → live → processing → done | error
        self.error = ""
        self.participants: dict[str, Participant] = {}
        self.segments: list[dict] = []
        self.chat: list[dict] = []
        self.notes: dict | None = None
        self.notes_status = "none"       # none | working | ready | error
        self.notes_error = ""
        self.notes_at: float | None = None
        self.pending = 0                 # реплик в очереди распознавания
        self.latencies: list[float] = []
        self.failures: list[dict] = []
        self.deleted = False
        self.jobs: list[dict] = []
        self.source: dict = {"kind": "jitsi"}
        self.incidents: list[dict] = []
        self.revision = 0
        self.join_phase = ""
        self.room_password = ""
        self._reconnect_task: asyncio.Task | None = None
        self._accepting_tail = False
        self._retry_lock = asyncio.Lock()
        self._drained = asyncio.Event()
        self._drained.set()
        self.subscribers: set[asyncio.Queue] = set()
        self._tracks: dict[str, _Track] = {}
        self._bot: JitsiBot | None = None
        self._seq = 0
        self._save_handle: asyncio.TimerHandle | None = None
        self._empty_since: float | None = None
        self._tasks: set[asyncio.Task] = set()
        self._notes_lock = asyncio.Lock()
        if data:
            self._load(data)

    # --- представление ------------------------------------------------------

    def now(self) -> float:
        return time.time() - self.started_at if self.started_at else 0.0

    def duration(self) -> float:
        if self.source.get("kind") == "upload": return float(self.source.get("duration", 0))
        if not self.started_at:
            return 0.0
        return (self.ended_at or time.time()) - self.started_at

    def summary(self) -> dict:
        return {
            "id": self.id, "url": self.public_url(), "title": self.display_title(), "status": self.status,
            "created_at": self.created_at, "started_at": self.started_at, "ended_at": self.ended_at,
            "duration": round(self.duration(), 1), "participants": [p.name for p in self.participants.values()],
            "segments": len(self.segments), "has_notes": self.notes is not None,
            "excerpt": ((self.notes or {}).get("summary") or "")[:220], "error": self.error,
            "source": self.source, "review_status": (self.notes or {}).get("review_status", "none"),
        }

    def public_url(self):
        parts = urlsplit(self.url)
        private = {"jwt", "token", "access_token", "password", "secret", "key"}
        query = urlencode([(k,v) for k,v in parse_qsl(parts.query, keep_blank_values=True) if k.casefold() not in private])
        return urlunsplit((parts.scheme,parts.netloc,parts.path,query,""))

    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.notes and self.notes.get("title"):
            return self.notes["title"]
        return "Встреча " + dt.datetime.fromtimestamp(self.created_at).strftime("%d.%m %H:%M")

    def full(self) -> dict:
        return {
            **self.summary(), "glossary": self.glossary, "error": self.error, "user_title": self.title,
            "participants": [p.public() for p in self.participants.values()],
            "transcript": sorted(self.segments, key=lambda s: s["start"]), "chat": self.chat,
            "notes": self.notes, "notes_status": self.notes_status, "notes_error": self.notes_error,
            "notes_at": self.notes_at, "pending": self.pending, "now": round(self.now(), 2),
            "failures": self.failures, "incomplete": bool(self.failures or self.incidents),
            "incidents": self.incidents, "jobs": self.jobs, "revision": self.revision,
            "join_phase": self.join_phase,
            "notes_version": self.notes_version(),
        }

    def names(self) -> dict[str, str]:
        return {p.id: p.name for p in self.participants.values()}

    # --- правки из интерфейса -------------------------------------------------

    def notes_version(self) -> str:
        """Отпечаток протокола: интерфейс присылает его обратно, чтобы не затереть чужую правку."""
        if not self.notes:
            return ""
        raw = json.dumps(self.notes, ensure_ascii=False, sort_keys=True)
        return hashlib.sha1(raw.encode()).hexdigest()[:12]

    def set_title(self, title: str) -> None:
        """Пустое название — снова автоматическое (из протокола или по дате)."""
        self.title = " ".join(title.split())[:120]
        self.emit({"type": "title", "title": self.display_title(), "user_title": self.title})
        self.save_soon(0.1)

    def edit_segment(self, sid: int, text: str) -> dict | None:
        text = " ".join(text.split())
        for s in self.segments:
            if s.get("id") == sid:
                if text and s["text"] != text:
                    s.setdefault("asr_text", s["text"])     # исходный вариант распознавания
                    s["text"] = text
                    s["edited"] = True
                    self.revision += 1
                    if self.notes:
                        self.notes["review_status"] = "draft"
                        self.verify_sources(self.notes)
                    self.emit({"type": "segment_update", "segment": s})
                    self.save_soon(0.1)
                return s
        return None

    def verify_sources(self, notes, segments=None, strict=False):
        segments = self.segments if segments is None else segments
        names = self.names()
        ordered = sorted(segments, key=lambda segment: segment["start"])
        by_id = {segment["id"]: segment for segment in ordered}
        positions = {segment["id"]: index for index, segment in enumerate(ordered)}
        for task in notes.get("action_items", []):
            if strict and task.get("owner") not in names.values():
                task["owner"] = ""
            if not any(key in task for key in ("quote", "source_segment_ids", "source_checked")):
                continue
            task["source_checked"] = False
            raw_ids = task.get("source_segment_ids") or []
            if not isinstance(raw_ids, list):
                raw_ids = []
            ids = [sid for sid in raw_ids if type(sid) is int and sid in by_id]
            task["source_segment_ids"] = ids if len(ids) == len(raw_ids) else []
            quote_text = str(task.get("quote") or "").strip('«»" ')
            for sid in ids:
                label = names.get(by_id[sid]["speaker_id"], "") + ":"
                if quote_text.casefold().startswith(label.casefold()):
                    quote_text = quote_text[len(label):].strip()
                    break
            if "quote" in task:
                task["quote"] = quote_text
            # A quote must come from a continuous turn, in transcript order.
            # Never manufacture evidence by joining distant or reordered utterances.
            if not ids or len(ids) != len(raw_ids):
                continue
            indices = [positions[sid] for sid in ids]
            contiguous = indices == list(range(indices[0], indices[0] + len(indices)))
            same_speaker = len({by_id[sid]["speaker_id"] for sid in ids}) == 1
            if not contiguous or not same_speaker:
                continue
            quote = " ".join(quote_text.casefold().split())
            source = " ".join(by_id[sid]["text"] for sid in ids).casefold()
            task["source_checked"] = bool(quote and quote in " ".join(source.split()))

    def set_notes(self, notes: dict) -> dict:
        """Протокол, исправленный человеком. Служебные поля генерации сохраняются."""
        keep = {k: v for k, v in (self.notes or {}).items()
                if k not in ("summary", "decisions", "action_items", "topics", "open_questions")}
        self.notes = {**keep, **notes, "edited": True, "edited_at": round(time.time(), 1),
                      "review_status": "draft", "based_on_revision": self.revision}
        self.verify_sources(self.notes)
        self.notes_status = "ready"
        self.emit({"type": "notes", "notes": self.notes, "title": self.display_title(),
                   "notes_version": self.notes_version()})
        self.save_soon(0.1)
        return self.notes

    def set_task_done(self, index: int, done: bool) -> bool:
        items = (self.notes or {}).get("action_items") or []
        if not 0 <= index < len(items):
            return False
        items[index]["done"] = bool(done)
        self.emit({"type": "task_done", "index": index, "done": bool(done),
                   "notes_version": self.notes_version()})
        self.save_soon(0.1)
        return True

    def search(self, q: str) -> dict | None:
        """Где в встрече встречается запрос: для поиска по списку встреч."""
        q = q.casefold().strip()
        if not q:
            return {}
        if q in self.display_title().casefold():
            return {"where": "title"}
        for p in self.participants.values():
            if q in p.name.casefold():
                return {"where": "participant", "text": p.name}
        for s in sorted(self.segments, key=lambda s: s["start"]):
            i = s["text"].casefold().find(q)
            if i >= 0:
                a = max(0, i - 60)
                cut = s["text"][a:i + len(q) + 80]
                return {"where": "text", "speaker": s.get("speaker", ""), "start": s["start"],
                        "text": ("…" if a else "") + cut + ("…" if i + len(q) + 80 < len(s["text"]) else "")}
        summary = (self.notes or {}).get("summary") or ""
        if q in summary.casefold():
            return {"where": "notes", "text": summary[:200]}
        return None

    # --- события ------------------------------------------------------------

    def emit(self, ev: dict) -> None:
        ev.setdefault("t", round(self.now(), 2))
        for q in list(self.subscribers):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                # A slow client must get a coherent snapshot, not silently lose decisions.
                while not q.empty(): q.get_nowait()
                q.put_nowait({"type": "snapshot", "meeting": self.full()})

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def _set_status(self, status: str, error: str = "") -> None:
        self.status = status
        self.error = error
        self.emit({"type": "status", "status": status, "error": error, "pending": self.pending})
        self.save_soon(0.1)

    # --- участники и реплики -------------------------------------------------

    def participant(self, pid: str, name: str = "") -> Participant:
        p = self.participants.get(pid)
        if p is None:
            idx = len(self.participants)
            p = Participant(pid, name or f"Участник {idx + 1}", idx, round(self.now(), 1))
            self.participants[pid] = p
            self.emit({"type": "participant", "participant": p.public()})
            self.save_soon()
        elif name and name != p.name and p.name.startswith("Участник "):
            self.rename(pid, name)
        return p

    def rename(self, pid: str, name: str) -> None:
        p = self.participants.get(pid)
        if not p or not name.strip():
            return
        old_name = p.name
        p.name = name.strip()[:60]
        if old_name == p.name: return
        self.revision += 1
        if self.notes:
            for task in self.notes.get("action_items", []):
                if task.get("owner") == old_name: task["owner"] = p.name
            self.notes["review_status"] = "draft"
            self.emit({"type": "notes", "notes": self.notes, "title": self.display_title(), "notes_version": self.notes_version()})
        for s in self.segments:
            if s["speaker_id"] == pid:
                s["speaker"] = p.name
        self.emit({"type": "participant", "participant": p.public()})
        self.save_soon()

    def prompt(self, track: _Track) -> str:
        names = ", ".join(p.name for p in self.participants.values() if not p.name.startswith("Участник "))
        parts = [x for x in (self.title, self.glossary) if x]
        if names:
            parts.append("Участники: " + names)
        head = ". ".join(parts)
        if head and not head.endswith("."):
            head += "."
        prev = track.last_text[-160:]
        return (head + " " + prev).strip()[:600]

    def failed_utterance(self, pid: str, start: float, end: float, error: str) -> None:
        self.emit({"type": "partial", "id": pid, "start": start, "text": ""})
        self.failures.append({"speaker_id": pid, "start": start, "end": end, "error": error})
        self.emit({"type": "failure", "failure": self.failures[-1], "pending": self.pending})
        self.save_soon()

    def add_segment(self, pid: str, start: float, end: float, text: str) -> None:
        if not text:
            self.emit({"type": "partial", "id": pid, "start": start, "text": ""})
            return
        p = self.participant(pid)
        p.talk_time += end - start
        p.utterances += 1
        self._seq += 1
        seg = {"id": self._seq, "speaker_id": pid, "speaker": p.name, "start": round(start, 2),
               "end": round(end, 2), "text": text}
        self.segments.append(seg)
        self.revision += 1
        lag = self.now() - end
        if self.source.get("kind") != "upload": self.latencies.append(lag)
        log.info("реплика %s %.1f–%.1f с, текст через %.2f с после конца фразы", p.name, start, end, lag)
        self.emit({"type": "segment", "segment": seg, "participant": p.public(), "pending": self.pending})
        self.save_soon()

    # --- бот ----------------------------------------------------------------

    def _on_audio(self, pid: str, t: float, pcm: np.ndarray) -> None:
        if self.deleted or (self.status not in ("joining", "live", "reconnecting") and not self._accepting_tail): return
        if not np.isfinite(t) or t < 0 or t > min(self.now() + 30, settings.max_meeting_seconds + 30):
            if not getattr(self, "_clock_warned", False):
                log.error("capture clock rejected: t=%s wall=%s started=%s", t, self.now(), self.started_at)
                self._clock_warned = True
                self.incidents.append({"reason": "Ошибка временной шкалы аудио", "start": self.now(), "end": self.now()})
            return
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pid): return
        if pid not in self.participants and len(self.participants) >= settings.max_participants:
            self._spawn(self.stop(reason="participant_limit")); return
        tr = self._tracks.get(pid)
        if tr is None:
            self.participant(pid)
            tr = self._tracks[pid] = _Track(self, pid)
        tr.feed(t, pcm)

    def _on_event(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind in ("joined", "name", "track") and ev.get("id"):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(ev["id"])): return
            if ev["id"] not in self.participants and len(self.participants) >= settings.max_participants:
                if self.status in ("joining", "live", "reconnecting"):
                    self.incidents.append({"reason": "Превышен лимит участников", "start": self.now(), "end": self.now()})
                    self._spawn(self.stop(reason="participant_limit"))
                return
            p = self.participant(ev["id"], ev.get("name", ""))
            if kind == "name" and ev.get("name"):
                self.rename(ev["id"], ev["name"])
            if kind == "joined" and p.left_at is not None:
                p.left_at = None
                self.emit({"type": "participant", "participant": p.public()})
        elif kind == "left" and ev.get("id") in self.participants:
            p = self.participants[ev["id"]]
            p.left_at = round(self.now(), 1)
            p.speaking = False
            tr = self._tracks.pop(ev["id"], None)
            if tr:
                tr.close()
            self.emit({"type": "participant", "participant": p.public()})
            self.save_soon()
        elif kind == "chat" and ev.get("text"):
            msg = {"t": round(self.now(), 1), "id": ev.get("id"), "name": ev.get("name") or "", "text": str(ev["text"])[:4000]}
            if len(self.chat) >= 1000: return
            self.chat.append(msg)
            self.emit({"type": "chat", "message": msg})
            self.save_soon()
        elif kind == "joining_phase":
            self.join_phase = ev.get("phase", "")
            self.emit(ev)
        elif kind == "ended" and self.status in ("joining", "live", "reconnecting"):
            if (ev.get("reason") in ("connection", "failed", "crash", "capture_stalled") or str(ev.get("reason", "")).startswith("failed:")) and self.started_at:
                if self._reconnect_task is None or self._reconnect_task.done():
                    self._reconnect_task = asyncio.create_task(self._reconnect())
                    self._tasks.add(self._reconnect_task)
                    self._reconnect_task.add_done_callback(self._tasks.discard)
            else:
                self._spawn(self.stop(reason=ev.get("reason", "")))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        def finished(t):
            self._tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("фоновая задача встречи завершилась с ошибкой", exc_info=t.exception())
        task.add_done_callback(finished)

    async def start(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.save()
        self._bot = JitsiBot(self.browsers, self.url, settings.bot_name, settings.join_message,
                             self._on_audio, self._on_event)
        self._bot.room_password = self.room_password
        try:
            roster = await self._bot.join()
        except asyncio.CancelledError:
            await self._bot.leave()
            raise
        except (JoinError, ValueError) as e:
            await self._bot.leave()
            self._set_status("error", str(e))
            return
        except Exception as e:
            log.exception("бот не вошёл")
            await self._bot.leave()
            self._set_status("error", "Не удалось подключиться. Проверьте сервер и ссылку.")
            return
        if self.status not in ("joining", "reconnecting") or self.deleted:
            await self._bot.leave()
            return
        self.started_at = self.started_at or time.time()
        for r in roster:
            self.participant(r["id"], r.get("name", ""))
        self._set_status("live")
        self._spawn(self._watch_room())

    async def _watch_room(self) -> None:
        while self.status == "live":
            await asyncio.sleep(2)
            if self.status != "live": return
            if self.now() > settings.max_meeting_seconds:
                await self.stop(reason="duration_limit"); return
            if shutil.disk_usage(self.dir).free < settings.min_disk_bytes:
                self.incidents.append({"reason": "Недостаточно места на диске", "start": self.now(), "end": self.now()})
                await self.stop(reason="disk_full"); return
            present = [p for p in self.participants.values() if p.left_at is None]
            if present:
                self._empty_since = None
            elif self._empty_since is None:
                self._empty_since = time.time()
            elif time.time() - self._empty_since > EMPTY_ROOM_TIMEOUT:
                await self.stop(reason="empty")
                return
            self.emit({"type": "tick", "pending": self.pending})

    async def stop(self, reason: str = "user") -> None:
        if self.status not in ("live", "joining", "waiting", "reconnecting"):
            return
        log.info("встреча %s завершается: %s", self.id, reason)
        # Если все разошлись, встреча кончилась тогда, а не когда бот дождался таймаута.
        self.ended_at = self._empty_since if reason == "empty" and self._empty_since else time.time()
        self._accepting_tail = True
        self._set_status("processing")
        if self._reconnect_task and self._reconnect_task is not asyncio.current_task():
            self._reconnect_task.cancel()
            await asyncio.gather(self._reconnect_task, return_exceptions=True)
        if self._bot:
            try: await self._bot.leave()
            finally: self._accepting_tail = False
        else: self._accepting_tail = False
        for tr in list(self._tracks.values()):
            tr.close()
        self._tracks.clear()
        for p in self.participants.values():
            p.speaking = False
        # Ждём хвост распознавания: последние реплики ещё в очереди.
        await self._drained.wait()
        if self.segments:
            await self.make_notes()
        self._set_status("done")

    async def _reconnect(self):
        self._set_status("reconnecting")
        gap = {"reason": "Потеря соединения", "start": self.now(), "end": self.now()}
        self.incidents.append(gap)
        if self._bot: await self._bot.leave()
        for tr in list(self._tracks.values()): tr.close()
        self._tracks.clear()
        for attempt in range(3):
            if self.status != "reconnecting": return
            await asyncio.sleep(min(10, 2 ** attempt))
            base = self.now()
            def audio(pid, t, pcm): self._on_audio(pid, base + t, pcm)
            bot = JitsiBot(self.browsers, self.url, settings.bot_name, "", audio, self._on_event)
            bot.room_password = self.room_password
            self._bot = bot
            try:
                roster = await bot.join(timeout=min(settings.join_timeout, 45))
                if self.status != "reconnecting": await bot.leave(); return
                for p in self.participants.values(): p.left_at = round(self.now(), 1)
                for p in roster:
                    person = self.participant(p["id"], p.get("name", "")); person.left_at = None
                gap["end"] = self.now()
                self._set_status("live")
                self._spawn(self._watch_room())
                return
            except asyncio.CancelledError:
                await bot.leave(); raise
            except Exception:
                await bot.leave()
        gap["end"] = self.now()
        await self.stop(reason="connection")

    def enqueue_audio(self, pid, start, end, pcm, prompt="", job=None):
        if self.deleted: return
        if job is None:
            job = {"id": secrets.token_hex(8), "speaker_id": pid, "start": start, "end": end, "status": "queued"}
            self.jobs.append(job)
        else:
            job["status"] = "queued"
        self.pending += 1; self._drained.clear()
        # Durable intent BEFORE scheduling ASR: restart can recover the exact range from WAV.
        try: self.save()
        except Exception:
            self.pending -= 1; job["status"] = "error"
            if self.pending == 0: self._drained.set()
            raise
        async def done(result):
            if self.deleted: return
            self.pending -= 1
            try:
                job["status"] = "error" if result.error else "done"
                self.failures = [x for x in self.failures if x.get("id") != job["id"]]
                if result.error:
                    self.failed_utterance(pid, start, end, result.error)
                    self.failures[-1]["id"] = job["id"]
                elif not any(s.get("job_id") == job["id"] for s in self.segments):
                    self.add_segment(pid, start, end, result.text)
                    if result.text: self.segments[-1]["job_id"] = job["id"]
                self.save()
            except Exception:
                job["status"] = "error"
                self.failures = [f for f in self.failures if f.get("id") != job["id"]]
                self.failed_utterance(pid, start, end, "Ошибка записи результата на диск. Проверьте свободное место.")
                self.failures[-1]["id"] = job["id"]
                log.exception("Не удалось сохранить результат распознавания")
                raise
            finally:
                if self.pending == 0: self._drained.set()
        accepted = self.asr.submit(f"{self.id}:{pid}", pcm, prompt, True, done)
        if not accepted:
            self.pending -= 1; job["status"] = "error"
            self.failed_utterance(pid, start, end, "Очередь переполнена. Аудио сохранено.")
            self.failures[-1]["id"] = job["id"]
            if self.pending == 0: self._drained.set()
            self.save()

    async def retry_failed(self):
        async with self._retry_lock:
            if self.status in ("live", "joining", "reconnecting") or self.deleted: return
            self._set_status("processing")
            if not self.jobs and self.failures:
                self.jobs = [{**f, "id": secrets.token_hex(8), "status": "error"} for f in self.failures if f.get("speaker_id")]
                self.failures = []
            for job in list(self.jobs):
                if job.get("status") not in ("error", "queued"): continue
                pid = job["speaker_id"]
                try:
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pid): raise ValueError("Неверный участник")
                    pcm = await asyncio.to_thread(read_slice, self.dir / "audio" / f"{pid}.wav", job["start"], job["end"])
                except (OSError, ValueError) as e:
                    self.failures = [f for f in self.failures if f.get("id") != job["id"]]
                    self.failed_utterance(pid, job["start"], job["end"], "Сохранённое аудио отсутствует или повреждено. Проверьте срок хранения и резервную копию.")
                    self.failures[-1]["id"] = job["id"]
                    job["status"] = "error"
                    continue
                self.enqueue_audio(pid, job["start"], job["end"], pcm, job=job)
                await self._drained.wait()
            if self.segments: await self.make_notes()
            self._set_status("done")
            self.save()

    def mark_interrupted(self, reason):
        self.status = "interrupted"; self.error = reason
        self.ended_at = self.ended_at or time.time()
        for tr in list(self._tracks.values()):
            if tr.recorder: tr.recorder.close()
        self._tracks.clear()
        self.save()

    # --- протокол -----------------------------------------------------------

    async def make_notes(self) -> None:
        async with self._notes_lock:
            self.notes_status = "working"
            self.notes_error = ""
            self.emit({"type": "notes_status", "status": "working"})
            names = self.names()
            segments = [dict(s) for s in self.segments]
            revision = self.revision
            speakers = [names[i] for i in dict.fromkeys(s["speaker_id"] for s in self.segments) if i in names]
            others = [p.name for p in self.participants.values() if p.name not in speakers]
            t0 = time.time()
            try:
                notes = await self.notes_writer.write(
                    title=self.title, date=dt.datetime.fromtimestamp(self.started_at or self.created_at),
                    participants=speakers + others,
                    lines=[f"[#{s['id']}] [{int(s['start']) // 60:02d}:{int(s['start']) % 60:02d}] {names.get(s['speaker_id'], '?')}: {s['text']}" for s in segments],
                    chat=[f"{c['name']}: {c['text']}" for c in self.chat])
            except Exception as e:
                log.exception("протокол не получился")
                self.notes_status = "error"
                self.notes_error = "Не удалось составить протокол: модель недоступна или ответила с ошибкой."
                self.emit({"type": "notes_status", "status": "error", "error": self.notes_error})
                self.save_soon(0.1)
                return
            notes["review_status"] = "draft"
            self.verify_sources(notes, segments, strict=True)
            notes["generated_in"] = round(time.time() - t0, 1)
            notes["based_on_segments"] = len(segments)
            notes["based_on_revision"] = revision
            notes["incomplete"] = bool(self.failures or self.incidents)
            self.notes = notes
            self.notes_status = "ready"
            self.notes_at = time.time()
            self.emit({"type": "notes", "notes": notes, "title": self.display_title(), "notes_version": self.notes_version()})
            self.save_soon(0.1)

    # --- хранение -----------------------------------------------------------

    def to_json(self) -> dict:
        d = self.full()
        d.update(url=self.url, glossary=self.glossary, user_title=self.title, title=self.title,
                 created_at=self.created_at, seq=self._seq)
        d.pop("now", None)
        d.pop("pending", None)
        return d

    async def finish_tasks(self) -> None:
        tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def dispose(self) -> None:
        self.deleted = True
        if self._save_handle:
            self._save_handle.cancel()
            self._save_handle = None
        tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def save(self) -> None:
        self._save_handle = None
        if self.deleted:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "meeting.json.tmp"
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self.to_json(), f, ensure_ascii=False, indent=1)
            f.flush(); os.fsync(f.fileno())
        tmp.replace(self.dir / "meeting.json")

    def save_soon(self, delay: float = 2.0) -> None:
        if not self.deleted and self._save_handle is None:
            self._save_handle = asyncio.get_running_loop().call_later(delay, self.save)

    def _load(self, d: dict) -> None:
        self.source = d.get("source", {"kind": "jitsi"})
        self.created_at = d.get("created_at", self.created_at)
        self.started_at = d.get("started_at")
        self.ended_at = d.get("ended_at")
        self.status = d.get("status", "done")
        self.error = d.get("error", "")
        if self.status in ("joining", "live", "processing", "waiting", "reconnecting"):
            # Сервер перезапускали во время встречи — запись обрывается на этом месте.
            self.status = "interrupted"
            self.error = "Сервис перезапущен во время встречи. Можно восстановить сохранённые реплики."
            self.ended_at = self.ended_at or (self.started_at or self.created_at) + max(
                [s["end"] for s in d.get("transcript", [])] or [0])
        for p in d.get("participants", []):
            self.participants[p["id"]] = Participant(
                p["id"], p["name"], p.get("color", 0), p.get("joined_at", 0), p.get("left_at"),
                False, p.get("talk_time", 0.0), p.get("utterances", 0))
        self.segments = d.get("transcript", [])
        self.chat = d.get("chat", [])
        self.failures = d.get("failures", [])
        self.jobs = d.get("jobs", [])
        self.incidents = d.get("incidents", [])
        self.revision = d.get("revision", len(self.segments))
        for job in self.jobs:
            if job.get("status") == "queued":
                job["status"] = "error"
                self.failures = [f for f in self.failures if f.get("id") != job["id"]]
                self.failures.append({**job, "error": "Распознавание прервано перезапуском"})
        if self.status == "interrupted" and d.get("status") != "interrupted":
            self.incidents.append({"reason": "Перезапуск сервиса", "start": self.duration(), "end": self.duration()})
        if self.status == "interrupted":
            for path in (self.dir / "audio").glob("*.wav"):
                pid = path.stem
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pid): continue
                end = max(0, (path.stat().st_size - 44) // 2) / SR
                start = max([j.get("end", 0) for j in self.jobs if j.get("speaker_id") == pid] +
                            [v.get("end", 0) for v in self.segments if v.get("speaker_id") == pid] + [0])
                while end - start >= .3:
                    stop = min(end, start + 24)
                    job = {"id": secrets.token_hex(8), "speaker_id": pid, "start": start,
                           "end": stop, "status": "error", "error": "Хвост аудио после перезапуска"}
                    self.jobs.append(job); self.failures.append(dict(job)); start = stop
        self.notes = d.get("notes")
        if self.notes:
            self.verify_sources(self.notes)
        self.notes_status = "ready" if self.notes else "none"
        self.notes_at = d.get("notes_at")
        self._seq = d.get("seq", len(self.segments))


def new_id() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(8)
