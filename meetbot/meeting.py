"""Встреча: участники, реплики, протокол, хранение на диске и рассылка событий в интерфейс."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import secrets
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .asr import Transcriber, AsrResult
from .bot import Browsers, JitsiBot, JoinError
from .config import settings
from .notes import NotesWriter, transcript_lines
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
        self._wav: wave.Wave_write | None = None
        self._written = 0.0                      # сколько секунд уже в файле

    def feed(self, t: float, pcm: np.ndarray) -> None:
        self._record(t, pcm)
        self.seg.feed(t, pcm)

    def _record(self, t: float, pcm: np.ndarray) -> None:
        if self._wav is None:
            path = self.m.dir / "audio" / f"{self.pid}.wav"
            path.parent.mkdir(parents=True, exist_ok=True)
            self._wav = wave.open(str(path), "wb")
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(SR)
        gap = t - self._written
        if gap > 0.05:                          # участник молчал с выключенным микрофоном
            self._wav.writeframesraw(np.zeros(int(gap * SR), dtype="<i2").tobytes())
            self._written += int(gap * SR) / SR
        elif gap < -0.05:
            return
        self._wav.writeframesraw((np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes())
        self._written += len(pcm) / SR

    def close(self) -> None:
        self.seg.flush()
        if self._wav:
            self._wav.close()
            self._wav = None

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
            m.pending += 1
            m._drained.clear()
        else:
            self.open_start = u.start
        start, end, final = u.start, u.end, u.final

        async def done(result: AsrResult) -> None:
            if m.deleted:
                return
            if final:
                m.pending -= 1
                if result.error:
                    m.failed_utterance(self.pid, start, end, result.error)
                else:
                    m.add_segment(self.pid, start, end, result.text)
                    if result.text:
                        self.last_text = result.text
                if m.pending == 0:
                    m._drained.set()
            elif self.open_start == start and result.text:
                m.emit({"type": "partial", "id": self.pid, "start": start, "text": result.text})

        if final or settings.live_partials:
            accepted = m.asr.submit(f"{m.id}:{self.pid}", u.pcm, m.prompt(self), final, done)
            if final and not accepted:
                m.pending -= 1
                m.failed_utterance(self.pid, start, end, "Очередь переполнена. Аудио сохранено.")
                if m.pending == 0:
                    m._drained.set()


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
        if not self.started_at:
            return 0.0
        return (self.ended_at or time.time()) - self.started_at

    def summary(self) -> dict:
        return {
            "id": self.id, "url": self.url, "title": self.display_title(), "status": self.status,
            "created_at": self.created_at, "started_at": self.started_at, "ended_at": self.ended_at,
            "duration": round(self.duration(), 1), "participants": [p.name for p in self.participants.values()],
            "segments": len(self.segments), "has_notes": self.notes is not None,
        }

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
            "failures": self.failures, "incomplete": bool(self.failures),
        }

    def names(self) -> dict[str, str]:
        return {p.id: p.name for p in self.participants.values()}

    # --- события ------------------------------------------------------------

    def emit(self, ev: dict) -> None:
        ev.setdefault("t", round(self.now(), 2))
        for q in list(self.subscribers):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass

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
        p.name = name.strip()[:60]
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
        lag = self.now() - end
        self.latencies.append(lag)
        log.info("реплика %s %.1f–%.1f с, текст через %.2f с после конца фразы", p.name, start, end, lag)
        self.emit({"type": "segment", "segment": seg, "participant": p.public(), "pending": self.pending})
        self.save_soon()

    # --- бот ----------------------------------------------------------------

    def _on_audio(self, pid: str, t: float, pcm: np.ndarray) -> None:
        tr = self._tracks.get(pid)
        if tr is None:
            self.participant(pid)
            tr = self._tracks[pid] = _Track(self, pid)
        tr.feed(t, pcm)

    def _on_event(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind in ("joined", "name", "track") and ev.get("id"):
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
            msg = {"t": round(self.now(), 1), "id": ev.get("id"), "name": ev.get("name") or "", "text": ev["text"]}
            self.chat.append(msg)
            self.emit({"type": "chat", "message": msg})
            self.save_soon()
        elif kind == "ended":
            self._spawn(self.stop(reason=ev.get("reason", "")))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def start(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.save()
        self._bot = JitsiBot(self.browsers, self.url, settings.bot_name, settings.join_message,
                             self._on_audio, self._on_event)
        try:
            roster = await self._bot.join()
        except (JoinError, ValueError) as e:
            await self._bot.leave()
            self._set_status("error", str(e))
            return
        except Exception as e:
            log.exception("бот не вошёл")
            await self._bot.leave()
            self._set_status("error", f"Не удалось подключиться: {e}")
            return
        if self.status != "joining" or self.deleted:
            await self._bot.leave()
            return
        self.started_at = time.time()
        for r in roster:
            self.participant(r["id"], r.get("name", ""))
        self._set_status("live")
        self._spawn(self._watch_room())

    async def _watch_room(self) -> None:
        while self.status == "live":
            await asyncio.sleep(2)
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
        if self.status not in ("live", "joining"):
            return
        log.info("встреча %s завершается: %s", self.id, reason)
        # Если все разошлись, встреча кончилась тогда, а не когда бот дождался таймаута.
        self.ended_at = self._empty_since if reason == "empty" and self._empty_since else time.time()
        self._set_status("processing")
        if self._bot:
            await self._bot.leave()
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

    # --- протокол -----------------------------------------------------------

    async def make_notes(self) -> None:
        async with self._notes_lock:
            self.notes_status = "working"
            self.notes_error = ""
            self.emit({"type": "notes_status", "status": "working"})
            names = self.names()
            speakers = [names[i] for i in dict.fromkeys(s["speaker_id"] for s in self.segments) if i in names]
            others = [p.name for p in self.participants.values() if p.name not in speakers]
            t0 = time.time()
            try:
                notes = await self.notes_writer.write(
                    title=self.title, date=dt.datetime.fromtimestamp(self.started_at or self.created_at),
                    participants=speakers + others,
                    lines=transcript_lines(self.segments, names),
                    chat=[f"{c['name']}: {c['text']}" for c in self.chat])
            except Exception as e:
                log.exception("протокол не получился")
                self.notes_status = "error"
                self.notes_error = "Не удалось составить протокол: модель недоступна или ответила с ошибкой."
                self.emit({"type": "notes_status", "status": "error", "error": self.notes_error})
                self.save_soon(0.1)
                return
            notes["generated_in"] = round(time.time() - t0, 1)
            notes["based_on_segments"] = len(self.segments)
            notes["incomplete"] = bool(self.failures)
            self.notes = notes
            self.notes_status = "ready"
            self.notes_at = time.time()
            self.emit({"type": "notes", "notes": notes, "title": self.display_title()})
            self.save_soon(0.1)

    # --- хранение -----------------------------------------------------------

    def to_json(self) -> dict:
        d = self.full()
        d.update(glossary=self.glossary, user_title=self.title, title=self.title,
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
        tmp.write_text(json.dumps(self.to_json(), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.dir / "meeting.json")

    def save_soon(self, delay: float = 2.0) -> None:
        if not self.deleted and self._save_handle is None:
            self._save_handle = asyncio.get_running_loop().call_later(delay, self.save)

    def _load(self, d: dict) -> None:
        self.created_at = d.get("created_at", self.created_at)
        self.started_at = d.get("started_at")
        self.ended_at = d.get("ended_at")
        self.status = d.get("status", "done")
        self.error = d.get("error", "")
        if self.status in ("joining", "live", "processing"):
            # Сервер перезапускали во время встречи — запись обрывается на этом месте.
            self.status = "done"
            self.ended_at = self.ended_at or (self.started_at or self.created_at) + max(
                [s["end"] for s in d.get("transcript", [])] or [0])
        for p in d.get("participants", []):
            self.participants[p["id"]] = Participant(
                p["id"], p["name"], p.get("color", 0), p.get("joined_at", 0), p.get("left_at"),
                False, p.get("talk_time", 0.0), p.get("utterances", 0))
        self.segments = d.get("transcript", [])
        self.chat = d.get("chat", [])
        self.failures = d.get("failures", [])
        self.notes = d.get("notes")
        self.notes_status = "ready" if self.notes else "none"
        self.notes_at = d.get("notes_at")
        self._seq = d.get("seq", len(self.segments))


def new_id() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
