"""Operational change log: metadata only, never request bodies or URL queries."""
import json
import os
import time
from . import config

last_error = ''

def record(actor, method, path, status):
    global last_error
    folder = config.settings.meetings_dir / '.audit'
    pathlog = folder / 'events.jsonl'
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if pathlog.exists() and pathlog.stat().st_size > 10 * 1024 ** 2:
            pathlog.replace(folder / 'previous.jsonl')
        data = json.dumps({'at': time.time(), 'actor': actor or 'anonymous', 'method': method,
                           'path': path.split('?')[0][:250], 'status': status}, ensure_ascii=False).encode() + b'\n'
        fd = os.open(pathlog, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try: os.write(fd, data); os.fsync(fd)
        finally: os.close(fd)
        last_error = ''
    except OSError:
        last_error = 'Не удалось записать журнал изменений'


def recent(limit=200):
    file = config.settings.meetings_dir / '.audit/events.jsonl'
    if not file.is_file(): return []
    # Bounded read: one malformed or half-written line must not break diagnostics.
    with file.open('rb') as src:
        src.seek(max(0, file.stat().st_size - 256 * 1024)); raw = src.read()
    result = []
    for line in raw.splitlines()[-limit:]:
        try: result.append(json.loads(line))
        except (ValueError, UnicodeError): pass
    return result[::-1]
