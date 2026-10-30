"""Bounded local media ingestion. No remote inputs or playlist demuxers."""
from __future__ import annotations
import asyncio
import os
import time
import wave
from pathlib import Path
import numpy as np
from .audio import header
from .config import settings
from .meeting import _Track
from .vad import SR


def decoder() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


async def normalize(source: Path, target: Path, max_seconds: int) -> float:
    temporary = target.with_suffix('.decode.wav')
    canonical = target.with_suffix('.part')
    target.parent.mkdir(parents=True, exist_ok=True)
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            decoder(), '-nostdin', '-v', 'error', '-threads', '2', '-y',
            '-protocol_whitelist', 'file,pipe', '-format_whitelist', 'wav,mp3,mov,flac,ogg,matroska,aac',
            '-i', str(source), '-map', '0:a:0', '-vn', '-sn', '-dn',
            '-t', str(max_seconds + 1), '-ac', '1', '-ar', str(SR), '-c:a', 'pcm_s16le',
            '-f', 'wav', str(temporary), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(process.wait(), 180)
        if process.returncode: raise ValueError('Не удалось прочитать аудиодорожку. Поддерживаются WAV, MP3, M4A, MP4, FLAC, OGG и WebM.')
        def canonicalize():
            with wave.open(str(temporary)) as src:
                count = src.getnframes()
                if not 0 < count <= max_seconds * SR:
                    raise ValueError(f'Запись пуста или длиннее {max_seconds // 60} минут')
                with canonical.open('wb') as out:
                    out.write(header(count))
                    while chunk := src.readframes(SR * 4): out.write(chunk)
                    out.flush(); os.fsync(out.fileno())
            canonical.replace(target)
            return count / SR
        return await asyncio.to_thread(canonicalize)
    finally:
        if process and process.returncode is None:
            process.terminate()
            try: await asyncio.wait_for(process.wait(), 3)
            except asyncio.TimeoutError: process.kill(); await process.wait()
        temporary.unlink(missing_ok=True); canonical.unlink(missing_ok=True)


async def process_recording(m):
    """Source stays durable until a complete canonical WAV has been fsynced."""
    raw = m.dir / 'source.input'
    target = m.dir / 'audio' / 'recording.wav'
    try:
        m.source['stage'] = 'decoding'; m.save()
        duration = await normalize(raw, target, settings.max_meeting_seconds)
        m.started_at = m.started_at or m.created_at
        m.ended_at = time.time()
        m.source.update(stage='transcribing', duration=duration, progress=0)
        m.participant('recording', 'Запись')
        m.save()
        raw.unlink(missing_ok=True)
        tr = _Track(m, 'recording')
        tr.seg.cfg.partial_every = float('inf')
        with wave.open(str(target)) as wav:
            frames = wav.getnframes(); at = 0; checkpoint = time.monotonic()
            while data := wav.readframes(SR):
                if m.deleted: return
                tr.seg.feed(at / SR, np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768)
                at += len(data) // 2
                if m.pending >= 4: await m._drained.wait()
                if time.monotonic() - checkpoint > 1:
                    m.source['progress'] = round(at / frames, 3)
                    m.emit({'type': 'import_progress', 'source': dict(m.source), 'pending': m.pending})
                    m.save(); checkpoint = time.monotonic()
                await asyncio.sleep(0)
        tr.seg.flush()
        await m._drained.wait()
        m.source.update(stage='notes', progress=1); m.save()
        if m.segments: await m.make_notes()
        m.source['stage'] = 'done'; m.ended_at = time.time(); m._set_status('done'); m.save()
    except asyncio.CancelledError:
        m.mark_interrupted('Обработка записи прервана. Сохранённое аудио можно обработать повторно.')
        raise
    except Exception as e:
        m.source['stage'] = 'error'
        m._set_status('error', str(e) if isinstance(e, ValueError) else 'Не удалось обработать запись. Проверьте модели и свободное место.')
        m.save()
