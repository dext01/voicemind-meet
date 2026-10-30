"""Распознавание реплик через whisper-server (whisper.cpp).

Одна очередь на весь сервер: законченные реплики идут по порядку, промежуточные
(«человек ещё говорит») — только когда законченных нет, и от каждого говорящего
берётся лишь самый свежий кусок. Так при нагрузке страдает «живой» текст, а не итог.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import wave
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import httpx
import numpy as np

from .vad import SR
from .config import settings


@dataclass(frozen=True)
class AsrResult:
    text: str = ""
    error: str = ""


log = logging.getLogger("meetbot.asr")

# Фразы, которые Whisper выдумывает на шуме и тишине (наследие субтитров в обучающих данных).
_HALLUCINATIONS = re.compile(
    r"субтитр|продолжение следует|спасибо за (просмотр|внимание)\W*$|подписывайтесь|"
    r"ставьте лайк|dimatorzok|редактор субтитров|корректор [А-ЯЁ]\.|amara\.org|"
    r"^\W*(м+|э+)\W*$",
    re.IGNORECASE,
)


@dataclass(order=True)
class _Job:
    priority: int
    seq: int
    key: str = field(compare=False)
    pcm: np.ndarray = field(compare=False)
    prompt: str = field(compare=False)
    final: bool = field(compare=False)
    done: Callable[[AsrResult], Awaitable[None]] = field(compare=False)


def _wav(pcm: np.ndarray) -> bytes:
    pcm16 = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm16.tobytes())
    return buf.getvalue()


def clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\[[^\]]*\]|\([^)]*музык[^)]*\)", "", text, flags=re.IGNORECASE).strip()
    return re.sub(r"\s+([,.!?;:…])", r"\1", text)


class Transcriber:
    def __init__(self, base_url: str, language: str, beam_size: int):
        self.base_url = base_url.rstrip("/")
        self.language = language
        self.beam_size = beam_size
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0))
        self._finals: asyncio.PriorityQueue[_Job] = asyncio.PriorityQueue(maxsize=settings.max_pending)
        self._partials: dict[str, _Job] = {}
        self._wake = asyncio.Event()
        self._seq = 0
        self._task: asyncio.Task | None = None
        self.busy_seconds = 0.0           # сколько секунд сервер распознавал (для замеров)
        self.audio_seconds = 0.0

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="asr")

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self._client.aclose()

    async def health(self) -> bool:
        try:
            r = await self._client.get(self.base_url + "/", timeout=3.0)
            return r.status_code < 500
        except httpx.HTTPError:
            return False

    def submit(self, key: str, pcm: np.ndarray, prompt: str, final: bool,
               done: Callable[[AsrResult], Awaitable[None]]) -> bool:
        """key — «встреча:участник»; done(text) вызывается с результатом."""
        self._seq += 1
        job = _Job(0 if final else 1, self._seq, key, pcm, prompt, final, done)
        if final:
            # Законченная реплика делает промежуточную того же человека ненужной.
            self._partials.pop(key, None)
            if self._finals.full():
                return False
            self._finals.put_nowait(job)
        else:
            self._partials[key] = job
        self._wake.set()
        return True

    def pending(self) -> int:
        return self._finals.qsize()

    async def _next(self) -> _Job:
        while True:
            if not self._finals.empty():
                return self._finals.get_nowait()
            if self._partials:
                key = min(self._partials, key=lambda k: self._partials[k].seq)
                return self._partials.pop(key)
            self._wake.clear()
            await self._wake.wait()

    async def _run(self) -> None:
        while True:
            job = await self._next()
            try:
                result = AsrResult(text=await self.transcribe(job.pcm, job.prompt, job.final))
            except Exception:
                log.exception("распознавание не удалось")
                result = AsrResult(error="Не удалось распознать реплику. Аудио сохранено.")
            try:
                await job.done(result)
            except Exception:
                log.exception("обработчик результата упал")

    async def transcribe(self, pcm: np.ndarray, prompt: str = "", final: bool = True) -> str:
        if len(pcm) < SR * 0.2:
            return ""
        data = {
            "language": self.language,
            "response_format": "verbose_json",
            "temperature": "0.0",
            "temperature_inc": "0.2" if final else "0.0",
            "beam_size": str(self.beam_size if final else 1),
            "suppress_non_speech": "true",
        }
        if prompt:
            data["prompt"] = prompt
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        for attempt in range(3):
            try:
                r = await self._client.post(self.base_url + "/inference",
                                            files={"file": ("u.wav", _wav(pcm), "audio/wav")},
                                            data=data)
                r.raise_for_status()
                break
            except httpx.HTTPError:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.5 * (attempt + 1))
        self.busy_seconds += loop.time() - t0
        self.audio_seconds += len(pcm) / SR
        return self._accept(r.json(), len(pcm) / SR)

    @staticmethod
    def _accept(resp: dict, duration: float) -> str:
        parts = []
        for seg in resp.get("segments") or []:
            raw = seg.get("text", "")
            text = clean_text(raw)
            if not text:
                continue
            nsp = float(seg.get("no_speech_prob", 0.0))
            lp = float(seg.get("avg_logprob", 0.0))
            if nsp > 0.6 and lp < -0.6:
                continue
            if lp < -1.2:
                continue
            if _HALLUCINATIONS.search(text) and (duration < 4.0 or lp < -0.4):
                continue
            # Whisper режет сегменты и посреди слова: новое слово начинается с пробела,
            # продолжение — без. Поэтому склеиваем сырой текст, а не через пробел.
            parts.append(raw)
        if not parts and not resp.get("segments"):
            parts = [resp.get("text", "")]
        return _dedupe_loops(clean_text("".join(parts)))


def _dedupe_loops(text: str) -> str:
    """Whisper иногда зацикливается: «да, да, да, да…». Оставляем не больше трёх повторов."""
    words = text.split()
    out: list[str] = []
    for w in words:
        if len(out) >= 3 and all(x.lower().strip(",.") == w.lower().strip(",.") for x in out[-3:]):
            continue
        out.append(w)
    return " ".join(out)
