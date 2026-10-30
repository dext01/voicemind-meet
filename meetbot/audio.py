"""Crash-tolerant PCM WAV storage. No file-sized buffers; RIFF size is repairable."""
from __future__ import annotations
import os
import struct
from pathlib import Path
import numpy as np
from .vad import SR


def header(samples: int) -> bytes:
    size = samples * 2
    return struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', size + 36, b'WAVE', b'fmt ', 16,
                       1, 1, SR, SR * 2, 2, 16, b'data', size)


class Recorder:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open('r+b' if path.exists() else 'w+b')
        self.samples = max(0, (self.file.seek(0, 2) - 44) // 2)
        if self.file.tell() < 44: self.file.write(header(0))
        self.closed = False

    def write(self, t: float, pcm: np.ndarray):
        target = max(0, round(t * SR))
        skip = max(0, self.samples - target)
        if skip >= len(pcm): return
        self.file.seek(44 + self.samples * 2)
        gap = max(0, target - self.samples)
        while gap:
            n = min(gap, SR)
            self.file.write(b'\0' * (n * 2)); self.samples += n; gap -= n
        data = (np.clip(pcm[skip:], -1, 1) * 32767).astype('<i2').tobytes()
        self.file.write(data); self.samples += len(data) // 2

    def checkpoint(self):
        if self.closed: return
        self.file.seek(0); self.file.write(header(self.samples)); self.file.flush()
        os.fsync(self.file.fileno())

    def close(self):
        if not self.closed:
            self.checkpoint(); self.file.close(); self.closed = True


def read_slice(path: Path, start: float, end: float) -> np.ndarray:
    if not (0 <= start < end and end - start <= 60): raise ValueError('Некорректный интервал аудио')
    first, last = round(start * SR), round(end * SR)
    with path.open('rb') as f:
        h = f.read(44)
        if len(h) != 44 or h[:4] != b'RIFF' or h[8:12] != b'WAVE': raise ValueError('Повреждён WAV')
        f.seek(44 + first * 2); data = f.read((last - first) * 2)
    if len(data) < (last - first) * 2 - 4: raise ValueError('Аудио реплики сохранилось не полностью')
    return np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768
