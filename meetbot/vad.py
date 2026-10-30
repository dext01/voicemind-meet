"""Поиск речи (Silero VAD v5) и нарезка потока одного участника на реплики.

У каждого участника созвона свой звуковой поток, поэтому разделять голоса не нужно:
достаточно найти, где человек говорит, и отдать реплику распознаванию.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import onnxruntime as ort

ort.disable_telemetry_events()

SR = 16000
FRAME = 512                      # 32 мс — размер окна Silero для 16 кГц
FRAME_SEC = FRAME / SR
_CONTEXT = 64                    # Silero v5 ждёт 64 отсчёта предыдущего окна перед каждым


class SileroVad:
    """Одна сессия ONNX на процесс; состояние — у каждого потока своё."""

    _session: ort.InferenceSession | None = None

    def __init__(self, model: Path):
        if SileroVad._session is None:
            opts = ort.SessionOptions()
            opts.inter_op_num_threads = 1
            opts.intra_op_num_threads = 1
            SileroVad._session = ort.InferenceSession(str(model), sess_options=opts,
                                                      providers=["CPUExecutionProvider"])
        self._s = SileroVad._session
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ctx = np.zeros(_CONTEXT, dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        x = np.concatenate([self._ctx, frame]).reshape(1, -1)
        out, self._state = self._s.run(None, {"input": x, "state": self._state,
                                               "sr": np.array(SR, dtype=np.int64)})
        self._ctx = frame[-_CONTEXT:]
        return float(out[0, 0])


@dataclass
class SegmenterConfig:
    threshold: float = 0.5        # начало речи
    neg_threshold: float = 0.35   # речь продолжается, пока вероятность выше
    min_silence: float = 0.55     # пауза, после которой реплика закончена
    pre_pad: float = 0.30         # сколько звука до начала речи оставить
    min_speech: float = 0.30      # короче — шум, не распознаём
    max_utterance: float = 24.0   # длиннее — режем в самой тихой точке
    partial_every: float = 1.6    # как часто отдавать промежуточный текст


@dataclass
class Utterance:
    start: float                  # секунды от начала встречи
    end: float
    pcm: np.ndarray               # float32, 16 кГц
    final: bool


class Segmenter:
    """Принимает звук кусками любой длины, вызывает колбэки на реплики.

    on_speech(bool) — человек начал/перестал говорить (для индикатора в интерфейсе);
    on_utterance(Utterance) — законченная реплика (final=True) или растущий
    кусок текущей (final=False), чтобы текст появлялся, пока человек говорит.
    """

    def __init__(self, vad: SileroVad, cfg: SegmenterConfig,
                 on_utterance: Callable[[Utterance], None],
                 on_speech: Callable[[bool], None] | None = None):
        self.vad = vad
        self.cfg = cfg
        self.on_utterance = on_utterance
        self.on_speech = on_speech or (lambda _s: None)
        self._pending = np.zeros(0, dtype=np.float32)
        self._t = 0.0                                   # время начала _pending
        pre = max(1, int(round(cfg.pre_pad / FRAME_SEC)))
        self._ring: deque[np.ndarray] = deque(maxlen=pre)
        self._frames: list[np.ndarray] = []
        self._probs: list[float] = []
        self._start = 0.0
        self._speaking = False
        self._silence = 0
        self._voiced = 0
        self._last_partial = 0.0

    # --- вход ---------------------------------------------------------------

    def feed(self, t: float, pcm: np.ndarray) -> None:
        """t — время первого отсчёта pcm от начала встречи."""
        expected = self._t + len(self._pending) / SR
        gap = t - expected
        if gap > 0.25:
            # Поток прерывался (участник выключал микрофон, переподключался):
            # закрываем реплику и продолжаем с нового места.
            self.flush()
            self.vad.reset()
            self._ring.clear()
            self._pending = np.zeros(0, dtype=np.float32)
            self._t = t
        elif gap < -0.25:
            return                                       # повтор или сильно опоздавший кусок
        self._pending = np.concatenate([self._pending, pcm]) if len(self._pending) else pcm
        n = len(self._pending) // FRAME
        for i in range(n):
            self._frame(self._pending[i * FRAME:(i + 1) * FRAME],
                        self._t + i * FRAME_SEC)
        self._pending = self._pending[n * FRAME:].copy()
        self._t += n * FRAME_SEC

    def flush(self) -> None:
        if self._speaking:
            self._finish(self._t + len(self._pending) / SR)

    # --- внутреннее ---------------------------------------------------------

    def _frame(self, frame: np.ndarray, t: float) -> None:
        p = self.vad(frame)
        c = self.cfg
        if not self._speaking:
            self._ring.append(frame)
            if p >= c.threshold:
                self._speaking = True
                self._frames = list(self._ring)
                self._probs = [0.0] * (len(self._frames) - 1) + [p]
                self._start = t + FRAME_SEC - len(self._frames) * FRAME_SEC
                self._silence = 0
                self._voiced = 1
                self._last_partial = t
                self._ring.clear()
                self.on_speech(True)
            return

        self._frames.append(frame)
        self._probs.append(p)
        if p >= c.neg_threshold:
            self._silence = 0
            if p >= c.threshold:
                self._voiced += 1
        else:
            self._silence += 1

        now = t + FRAME_SEC
        if self._silence * FRAME_SEC >= c.min_silence:
            # Хвост тишины оставляем коротким: Whisper на длинной тишине выдумывает текст.
            keep = len(self._frames) - self._silence + int(0.2 / FRAME_SEC)
            self._frames = self._frames[:keep]
            self._probs = self._probs[:keep]
            self._finish(self._start + keep * FRAME_SEC)
            return

        dur = len(self._frames) * FRAME_SEC
        if dur >= c.max_utterance:
            self._split()
            return

        if dur >= 1.2 and now - self._last_partial >= c.partial_every:
            self._last_partial = now
            self.on_utterance(Utterance(self._start, now, np.concatenate(self._frames), False))

    def _split(self) -> None:
        """Реплика слишком длинная: режем в самом тихом месте последних 5 секунд."""
        look = min(len(self._probs) - 1, int(5.0 / FRAME_SEC))
        tail = self._probs[-look:]
        cut = len(self._probs) - look + int(np.argmin(tail)) + 1
        head_frames, tail_frames = self._frames[:cut], self._frames[cut:]
        head_probs, tail_probs = self._probs[:cut], self._probs[cut:]
        start = self._start
        self._emit(start, start + cut * FRAME_SEC, head_frames, head_probs)
        self._frames, self._probs = tail_frames, tail_probs
        self._start = start + cut * FRAME_SEC
        self._voiced = sum(1 for x in tail_probs if x >= self.cfg.threshold)
        self._silence = 0
        self._last_partial = self._start

    def _finish(self, end: float) -> None:
        self._emit(self._start, end, self._frames, self._probs)
        self._frames, self._probs = [], []
        self._speaking = False
        self._silence = 0
        self._voiced = 0
        self.on_speech(False)

    def _emit(self, start: float, end: float, frames: list[np.ndarray], probs: list[float]) -> None:
        voiced = sum(1 for x in probs if x >= self.cfg.threshold) * FRAME_SEC
        if not frames or voiced < self.cfg.min_speech:
            # Даже если реплику выбросили, промежуточный текст уже мог появиться —
            # пустая финальная реплика уберёт его из интерфейса.
            self.on_utterance(Utterance(start, end, np.zeros(0, dtype=np.float32), True))
            return
        self.on_utterance(Utterance(start, end, np.concatenate(frames), True))
