"""Streaming authenticated backups. Restore only into a new/empty directory."""
from __future__ import annotations
import hashlib
import io
import json
import os
import secrets
import shutil
import struct
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b'VMBACKUP1\n'
BLOCK = 1024 * 1024
MAX_RESTORE = 64 * 1024 ** 3


def key_bytes(path: Path) -> bytes:
    key = path.read_bytes()
    if len(key) != 32: raise ValueError('Нужен 32-байтный ключ резервных копий')
    return key


class EncryptWriter:
    def __init__(self, f, key):
        self.f, self.aes, self.index, self.buf = f, AESGCM(key), 0, bytearray()
        self.nonce = secrets.token_bytes(8)
        self.head = MAGIC + self.nonce + struct.pack('>I', BLOCK)
        f.write(self.head)
    def frame(self, data):
        i = struct.pack('>I', self.index)
        ct = self.aes.encrypt(self.nonce + i, data, self.head + i)
        self.f.write(struct.pack('>I', len(ct))); self.f.write(ct); self.index += 1
    def write(self, data):
        self.buf.extend(data)
        while len(self.buf) >= BLOCK:
            self.frame(bytes(self.buf[:BLOCK])); del self.buf[:BLOCK]
        return len(data)
    def finish(self):
        if self.buf: self.frame(bytes(self.buf)); self.buf.clear()
        self.frame(b'')  # authenticated EOF: a truncated archive is never accepted
        self.f.flush(); os.fsync(self.f.fileno())


class DecryptReader:
    def __init__(self, f, key):
        self.f, self.aes, self.index, self.buf, self.ended = f, AESGCM(key), 0, bytearray(), False
        self.head = f.read(len(MAGIC) + 12)
        if len(self.head) != len(MAGIC) + 12 or not self.head.startswith(MAGIC): raise ValueError('Неизвестный формат копии')
        self.nonce = self.head[len(MAGIC):len(MAGIC)+8]
        if struct.unpack('>I', self.head[-4:])[0] != BLOCK: raise ValueError('Неверный размер блока')
    def read(self, n):
        while len(self.buf) < n and not self.ended:
            raw = self.f.read(4)
            if len(raw) != 4: raise ValueError('Копия оборвана: нет завершающего блока')
            size = struct.unpack('>I', raw)[0]
            if not 16 <= size <= BLOCK + 16: raise ValueError('Повреждён блок копии')
            ct = self.f.read(size)
            if len(ct) != size: raise ValueError('Копия оборвана')
            i = struct.pack('>I', self.index)
            data = self.aes.decrypt(self.nonce + i, ct, self.head + i); self.index += 1
            if not data:
                self.ended = True
                if self.f.read(1): raise ValueError('Лишние данные после копии')
            else: self.buf.extend(data)
        out = bytes(self.buf[:n]); del self.buf[:n]
        return out


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(BLOCK), b''): h.update(chunk)
    return h.hexdigest()


def create(data_dir: Path, backup_dir: Path, key_file: Path) -> dict:
    key = key_bytes(key_file)
    backup_dir.mkdir(parents=True, exist_ok=True); backup_dir.chmod(0o700)
    name = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + secrets.token_hex(3) + '.vmbak'
    final = backup_dir / name; part = backup_dir / (name + '.partial')
    manifest = {'format': 1, 'files': {}}
    try:
        with part.open('xb') as f:
            os.chmod(part, 0o600)
            encrypted = EncryptWriter(f, key)
            with tarfile.open(mode='w|', fileobj=encrypted, format=tarfile.PAX_FORMAT) as tar:
                for path in sorted((data_dir / 'meetings').rglob('*')):
                    if path.is_symlink(): raise ValueError('Ссылки в каталоге данных запрещены')
                    if not path.is_file() or path.name.endswith('.tmp'): continue
                    rel = path.relative_to(data_dir).as_posix()
                    manifest['files'][rel] = {'size': path.stat().st_size, 'sha256': digest(path)}
                    info = tar.gettarinfo(str(path), arcname=rel)
                    info.mode = 0o600; info.uid = info.gid = 0; info.uname = info.gname = ''
                    with path.open('rb') as src: tar.addfile(info, src)
                payload = json.dumps(manifest, sort_keys=True).encode()
                info = tarfile.TarInfo('manifest.json'); info.size = len(payload); info.mode = 0o600
                tar.addfile(info, io.BytesIO(payload))
            encrypted.finish()
        part.replace(final)
        return {'file': final.name, 'size': final.stat().st_size, 'sha256': digest(final), 'files': len(manifest['files'])}
    finally:
        part.unlink(missing_ok=True)


def restore(archive: Path, destination: Path, key_file: Path) -> dict:
    if destination.exists() and any(destination.iterdir()): raise ValueError('Восстановление разрешено только в новый/пустой каталог')
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.vm-restore-', dir=destination.parent)); stage.chmod(0o700)
    manifest = None; seen = set(); total = 0
    try:
        with archive.open('rb') as f:
            reader = DecryptReader(f, key_bytes(key_file))
            with tarfile.open(mode='r|', fileobj=reader) as tar:
                for item in tar:
                    name = PurePosixPath(item.name)
                    if item.name in seen or name.is_absolute() or '..' in name.parts or not item.isfile():
                        raise ValueError('Небезопасный путь в копии')
                    seen.add(item.name); total += item.size
                    if total > MAX_RESTORE: raise ValueError('Копия превышает предел восстановления')
                    src = tar.extractfile(item)
                    if item.name == 'manifest.json':
                        if item.size > 4 * BLOCK: raise ValueError('Слишком большой манифест')
                        manifest = json.load(src); continue
                    if not name.parts or name.parts[0] != 'meetings': raise ValueError('Лишний файл в копии')
                    target = stage.joinpath(*name.parts); target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with target.open('xb') as out: shutil.copyfileobj(src, out, BLOCK)
                    target.chmod(0o600)
            while reader.read(BLOCK): pass  # verify final authentication tag, even after tar EOF
        if not manifest or manifest.get('format') != 1: raise ValueError('Нет манифеста копии')
        expected = manifest['files']
        if set(expected) != seen - {'manifest.json'}: raise ValueError('Набор файлов не совпадает с манифестом')
        for rel, meta in expected.items():
            path = stage / rel
            if path.stat().st_size != meta['size'] or digest(path) != meta['sha256']: raise ValueError('Контрольная сумма не совпала')
        (stage / 'meetings').mkdir(exist_ok=True, mode=0o700)
        if destination.exists(): destination.rmdir()
        stage.replace(destination)
        return {'files': len(expected), 'bytes': total}
    finally:
        if stage.exists(): shutil.rmtree(stage)
