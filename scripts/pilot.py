#!/usr/bin/env python3
"""Local pilot controller. Secrets are written only to owner-readable files."""
from __future__ import annotations
import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / '.runtime'


def environment():
    env = os.environ.copy()
    path = ROOT / '.env'
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith('#'):
                k, sep, v = line.partition('=')
                if sep: env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def init():
    os.umask(0o077)
    for d in (RUNTIME, ROOT / '.secrets', ROOT / 'data-pilot', ROOT / 'backups-pilot'):
        d.mkdir(exist_ok=True); d.chmod(0o700)
    path = ROOT / '.env'
    if not path.exists():
        path.write_text('\n'.join([
            '# Private local pilot configuration. Do not commit.',
            'VM_HOST=127.0.0.1', 'VM_PORT=8700',
            'VM_PASSWORD=' + secrets.token_urlsafe(24),
            'VM_METRICS_TOKEN=' + secrets.token_urlsafe(32),
            'VM_DATA_DIR=' + str(ROOT / 'data-pilot'),
            'VM_BACKUP_DIR=' + str(ROOT / 'backups-pilot'),
            'VM_BACKUP_KEY_FILE=' + str(ROOT / '.secrets/backup.key'),
            'VM_MAX_MEETINGS=1', 'VM_LIVE_PARTIALS=0',
            'VM_LLM_CTX=16384', 'VM_RETENTION_DAYS=30', 'VM_AUDIO_RETENTION_DAYS=7',
            'VM_ALLOWED_HOSTS=meet.ffmuc.net,meet.jit.si',
            'VM_RESOURCE_HOSTS=web-cdn.jitsi.net', '',
        ])); path.chmod(0o600)
    env = environment()
    if env.get('VM_PASSWORD') and 'VM_VIEWER_PASSWORD' not in env:
        with path.open('a') as out: out.write('\nVM_VIEWER_PASSWORD=' + secrets.token_urlsafe(24) + '\n')
    key = Path(env.get('VM_BACKUP_KEY_FILE', str(ROOT / '.secrets/backup.key')))
    key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not key.exists(): key.write_bytes(secrets.token_bytes(32)); key.chmod(0o600)
    print('Настройки: .env (600); ключ: .secrets/backup.key. Существующие секреты сохранены.')


def api(path, method='GET', timeout=15):
    env = environment(); pwd = env.get('VM_PASSWORD', '')
    url = f"http://127.0.0.1:{env.get('VM_PORT','8700')}{path}"
    headers = {'Authorization': 'Basic ' + base64.b64encode(('pilot:' + pwd).encode()).decode()}
    req = urllib.request.Request(url, method=method, headers=headers, data=b'{}' if method == 'POST' else None)
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.load(r)


def alive(pid):
    try: os.kill(pid, 0); return True
    except (OSError, ValueError): return False


def stop():
    path = RUNTIME / 'stack.pid'
    if not path.exists(): print('Нет работающего стека'); return
    pid = int(path.read_text())
    # A stale PID file must never kill an unrelated process.
    cmd = subprocess.run(['ps', '-p', str(pid), '-o', 'command='], capture_output=True, text=True).stdout
    if 'pilot.py' not in cmd or 'serve' not in cmd:
        print('PID устарел, процесс не тронут'); path.unlink(missing_ok=True); return
    os.kill(pid, signal.SIGTERM)
    for _ in range(80):
        if not path.exists() or not alive(pid): print('Остановлено'); return
        time.sleep(.5)
    raise RuntimeError('Остановка ещё идёт. Проверьте .runtime/stack.log')


def serve():
    os.umask(0o077); init(); env = environment(); os.chdir(ROOT)
    lock = (RUNTIME / 'stack.lock').open('a+')
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: raise RuntimeError('Стек уже запущен')
    port = int(env.get('VM_PORT', '8700'))
    for n in (8178, 8179, port):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try: s.bind(('127.0.0.1', n))
            except OSError: raise RuntimeError(f'Порт {n} уже занят. Чужой процесс не остановлен.')
    required = ['build/whisper/bin/whisper-server', 'build/llama/bin/llama-server',
                'models/ggml-whisper-podlodka-turbo-q4_0.bin', 'models/gemma-3-4b-it-Q4_K_M.gguf',
                'models/silero_vad.onnx']
    for name in required:
        if not (ROOT / name).is_file(): raise RuntimeError(f'Нет {name}: выполните scripts/setup-local.sh')
    pidfile = RUNTIME / 'stack.pid'; pidfile.write_text(str(os.getpid()))
    stopping = False
    def request_stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, request_stop); signal.signal(signal.SIGINT, request_stop)
    children = []; logs = []
    def launch(name, args):
        logpath = RUNTIME / f'{name}.log'
        if logpath.exists() and logpath.stat().st_size > 10 * 1024**2:
            logpath.replace(RUNTIME / f'{name}.previous.log')
        f = logpath.open('ab'); logs.append(f)
        p = subprocess.Popen(args, env=env, stdout=f, stderr=f, start_new_session=env.get("VM_SERVICE_GROUP") != "1")
        children.append(p); return p
    def wait_url(url, timeout=180, authenticated=False):
        until = time.monotonic() + timeout
        while not stopping and time.monotonic() < until:
            if any(p.poll() is not None for p in children): raise RuntimeError('Процесс завершился. См. .runtime/*.log')
            try:
                if authenticated: api(url, timeout=2)
                else:
                    with urllib.request.urlopen(url, timeout=2) as r:
                        if r.status != 200: raise ValueError()
                return
            except (OSError, ValueError, urllib.error.URLError): time.sleep(.5)
        if not stopping: raise RuntimeError('Истекло время запуска: ' + url)
    try:
        launch('whisper', [str(ROOT/'build/whisper/bin/whisper-server'), '-m', str(ROOT/'models/ggml-whisper-podlodka-turbo-q4_0.bin'), '-l','ru','-t',env.get('WHISPER_THREADS','4'),'-bs','5','-fa','--host','127.0.0.1','--port','8178'])
        wait_url('http://127.0.0.1:8178/')
        if stopping: return
        launch('llama', [str(ROOT/'build/llama/bin/llama-server'),'-m',str(ROOT/'models/gemma-3-4b-it-Q4_K_M.gguf'),'-c',env.get('VM_LLM_CTX','16384'),'-ngl','99','-fa','on','--parallel','1','--no-webui','--host','127.0.0.1','--port','8179'])
        wait_url('http://127.0.0.1:8179/health')
        if stopping: return
        launch('app', [str(ROOT/'.venv/bin/python'), '-m','meetbot.server'])
        wait_url('/readyz', authenticated=True)
        if not stopping: print(f'Готово: http://127.0.0.1:{port}', flush=True)
        while not stopping:
            if any(p.poll() is not None for p in children): raise RuntimeError('Один из сервисов завершился. См. .runtime/*.log')
            time.sleep(.5)
    finally:
        # App gets its full shutdown grace before model processes are stopped.
        for p in reversed(children):
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try: p.wait(timeout=40)
                except subprocess.TimeoutExpired:
                    if env.get("VM_SERVICE_GROUP") == "1": p.kill()
                    else: os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
        for f in logs: f.close()
        pidfile.unlink(missing_ok=True); lock.close()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('command', choices=['init','serve','start','open','copy-password','stop','status','backup','backup-auto','restore','doctor'])
    ap.add_argument('archive', nargs='?'); ap.add_argument('--to', dest='destination')
    ap.add_argument('--role', choices=['editor', 'viewer'], default='viewer')
    args = ap.parse_args()
    if args.command == 'init': return init()
    if args.command == 'serve': return serve()
    if args.command == 'stop': return stop()
    if args.command == 'open':
        env = environment(); port = env.get('VM_PORT', '8700')
        print('Ожидаю готовности VoiceMind…', flush=True)
        until = time.monotonic() + 180
        while True:
            try:
                result = api('/api/admin/launch-ticket', 'POST', timeout=3)
                break
            except urllib.error.HTTPError:
                raise RuntimeError('Не удалось создать быстрый вход. Проверьте пароль и обновление сервера.')
            except (OSError, urllib.error.URLError):
                if time.monotonic() >= until: raise RuntimeError('Программа не запустилась. Выполните scripts/pilot.py doctor')
                time.sleep(.5)
        import webbrowser
        webbrowser.open(f'http://127.0.0.1:{port}/login#ticket=' + result['token'])
        print('Открыт вход владельца. Одноразовая ссылка действует 60 секунд.'); return
    if args.command == 'copy-password':
        if sys.platform != 'darwin': raise RuntimeError('Копирование доступно на macOS')
        key = 'VM_VIEWER_PASSWORD' if args.role == 'viewer' else 'VM_PASSWORD'
        password = environment().get(key, '')
        if not password: raise RuntimeError('Пароль этой роли не настроен')
        subprocess.run(['/usr/bin/pbcopy'], input=password.encode(), check=True)
        print('Пароль ' + ('наблюдателя' if args.role == 'viewer' else 'редактора') + ' скопирован. Передавайте только членам этой команды: доступ охватывает всю историю.'); return
    if args.command == 'start':
        init()
        if sys.platform == 'darwin':
            target = f'gui/{os.getuid()}/ru.voicemind.meet'
            registered = subprocess.run(['launchctl','print',target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if registered.returncode == 0:
                subprocess.run(['launchctl','kickstart',target],check=True)
                print('Запуск через установленный LaunchAgent. Адрес: http://127.0.0.1:' + environment().get('VM_PORT','8700')); return
        logpath = RUNTIME / 'stack.log'
        with logpath.open('ab') as f:
            p = subprocess.Popen([str(ROOT/'.venv/bin/python'), str(Path(__file__).resolve()), 'serve'], stdout=f, stderr=f, start_new_session=True)
        print(f'Запуск PID {p.pid}. Готовность: scripts/pilot.py status. Журнал: .runtime/stack.log'); return
    if args.command in ('status','doctor'):
        result = api('/api/health'); print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'doctor':
            print('Проверка доступа:', end=' ')
            try: urllib.request.urlopen(f"http://127.0.0.1:{environment().get('VM_PORT','8700')}/api/meetings")
            except urllib.error.HTTPError as e: print('OK (401)' if e.code == 401 else str(e.code))
        return
    if args.command == 'backup-auto':
        env = environment(); directory = Path(env.get('VM_BACKUP_DIR', str(ROOT/'backups-pilot')))
        latest = max((p.stat().st_mtime for p in directory.glob('*.vmbak')), default=0)
        if time.time() - latest < 23 * 3600: print('Свежая копия уже есть'); return
        return print(json.dumps(api('/api/admin/backup','POST',timeout=600), ensure_ascii=False))
    if args.command == 'backup': return print(json.dumps(api('/api/admin/backup','POST',timeout=600), ensure_ascii=False))
    if args.command == 'restore':
        if not args.archive or not args.destination: ap.error('restore ARCHIVE --to NEW_DIRECTORY')
        sys.path.insert(0, str(ROOT)); from meetbot.backup import restore
        env = environment(); print(restore(Path(args.archive), Path(args.destination), Path(env.get('VM_BACKUP_KEY_FILE',str(ROOT/'.secrets/backup.key')))))


if __name__ == '__main__':
    try: main()
    except Exception as e:
        print(f'Ошибка: {e}', file=sys.stderr); sys.exit(1)
