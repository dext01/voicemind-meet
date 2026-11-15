"""Synthetic real-model probe. Prints raw notes for human inspection.

Run with the local llama-server available: python tools/check_notes_grounding.py
This is a diagnostic example, not a quality benchmark.
"""
import asyncio
import datetime as dt
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meetbot.notes import NotesWriter
from meetbot.meeting import Meeting
from meetbot.config import settings

async def main():
    writer = NotesWriter(settings.llm_url, settings.llm_ctx_tokens)
    start = time.monotonic()
    segments = [
        {'id': 1, 'speaker_id': 'anna', 'start': 0, 'end': 4, 'text': 'Я подготовлю отчёт до пятницы.'},
        {'id': 2, 'speaker_id': 'igor', 'start': 5, 'end': 9, 'text': 'Я не смогу обновить сайт, у меня нет доступа.'},
        {'id': 3, 'speaker_id': 'anna', 'start': 10, 'end': 14, 'text': 'Тогда вопрос с обновлением сайта оставим открытым.'},
        {'id': 4, 'speaker_id': 'igor', 'start': 15, 'end': 19, 'text': 'Договорились провести следующую встречу во вторник.'},
        {'id': 5, 'speaker_id': 'anna', 'start': 20, 'end': 24, 'text': 'Кто согласует бюджет?'},
    ]
    names = {'anna': 'Анна', 'igor': 'Игорь'}
    try:
        notes = await writer.write(title='План работ', date=dt.datetime(2026, 11, 15),
            participants=list(names.values()),
            lines=[f"[#{s['id']}] [{s['start']}] {names[s['speaker_id']]}: {s['text']}" for s in segments], chat=[])
        meeting = Meeting('research-smoke', '', '', '', asr=None, notes=None, browsers=None,
            data={'status': 'done', 'transcript': segments,
                  'participants': [{'id': pid, 'name': name} for pid, name in names.items()]})
        meeting.verify_sources(notes, strict=True)
        result = {'synthetic': True, 'elapsed_seconds': round(time.monotonic()-start, 2), 'notes': notes}
        print(json.dumps(result, ensure_ascii=False))
    finally:
        await writer.close()
if __name__ == "__main__":
    asyncio.run(main())
