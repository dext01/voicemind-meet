#!/usr/bin/env python3
"""Private HTTPS via Tailscale Serve; never enables Funnel or router forwarding."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import webbrowser
import pilot


def executable():
    found = shutil.which('tailscale')
    if found: return found
    path = Path('/Applications/Tailscale.app/Contents/MacOS/Tailscale')
    return str(path) if path.is_file() else None


def run_json(exe, *args):
    result = subprocess.run([exe, *args], capture_output=True, text=True, timeout=15)
    if result.returncode: raise RuntimeError('Tailscale не отвечает. Откройте приложение и войдите в аккаунт.')
    value = json.loads(result.stdout or '{}') or {}
    if not isinstance(value, dict): raise RuntimeError('Неожиданный ответ Tailscale; конфигурация не изменена.')
    return value


def hostname(state):
    if state.get('BackendState') != 'Running': raise RuntimeError('Откройте Tailscale и войдите в аккаунт, затем повторите.')
    host = (state.get('Self') or {}).get('DNSName', '').rstrip('.')
    if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net', host):
        raise RuntimeError('Не найден адрес *.ts.net. Включите MagicDNS и HTTPS в настройках Tailscale.')
    return host


def owns_config(cfg, host, port):
    """Refuse to replace any unrelated Serve/Funnel configuration."""
    expected = {'TCP': {'443': {'HTTPS': True}},
                'Web': {host + ':443': {'Handlers': {'/': {'Proxy': f'http://127.0.0.1:{port}'}}}}}
    return (cfg.get('TCP') == expected['TCP'] and cfg.get('Web') == expected['Web'] and
            not any((cfg.get('AllowFunnel') or {}).values()) and
            not any(v for k, v in cfg.items() if k not in ('TCP', 'Web', 'AllowFunnel')))


def configure_env(values):
    path = pilot.ROOT / '.env'
    lines = path.read_text().splitlines()
    names = set(values)
    lines = [line for line in lines if line.partition('=')[0].strip() not in names]
    text = '\n'.join(lines + [f'{k}={v}' for k, v in values.items()]) + '\n'
    tmp = path.with_name('.env.team.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as f: f.write(text); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    finally: tmp.unlink(missing_ok=True)


def require_idle():
    if pilot.api('/api/availability')['active']:
        raise RuntimeError('Дождитесь завершения встреч и обработки. Сеть пока не изменена.')


def restart():
    pilot.stop()
    subprocess.run([str(pilot.ROOT/'.venv/bin/python'), str(pilot.ROOT/'scripts/pilot.py'), 'start'], check=True)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            if pilot.api('/api/health', timeout=2)['status'] == 'ok': return
        except (OSError, urllib.error.URLError): pass
        time.sleep(1)
    raise RuntimeError('Проверьте scripts/pilot.py doctor: запуск после изменения сети ещё не завершён.')


def main(command):
    exe = executable()
    if not exe:
        if command == 'enable': webbrowser.open('https://tailscale.com/download/mac')
        print('Удалённый доступ не настроен: установите Tailscale для Mac, войдите и повторите Team-Access.command.'); return False
    env = pilot.environment()
    port = int(env.get('VM_PORT', '8700'))
    host = hostname(run_json(exe, 'status', '--json'))
    cfg = run_json(exe, 'serve', 'status', '--json')
    owned = owns_config(cfg, host, port)
    address = 'https://' + host
    if command == 'status':
        print('Закрытый HTTPS-прокси настроен.' if owned else 'Прокси VoiceMind не настроен или используется другая конфигурация.')
        if owned: print('Адрес:', address, '\nПроверьте вход с другого устройства с Tailscale. Это не проверка внешней доступности.')
        return owned
    if command == 'disable':
        if not owned: raise RuntimeError('Конфигурация не принадлежит VoiceMind. Другие сервисы не изменены.')
        require_idle()
        subprocess.run([exe, 'serve', '--bg', '--https=443', f'http://127.0.0.1:{port}', 'off'], check=True, timeout=60)
        configure_env({'VM_PUBLIC_URL': ''}); restart()
        print('Доступ к VoiceMind через этот прокси отключён. Tailscale и остальные подключения сохранены.'); return True
    if env.get('VM_HOST', '127.0.0.1') != '127.0.0.1' or not env.get('VM_PASSWORD'):
        raise RuntimeError('Для этого помощника нужны VM_HOST=127.0.0.1 и пароль редактора.')
    if env.get('VM_AUTH_HEADER') or env.get('VM_COOKIE_SECURE', 'auto') != 'auto':
        raise RuntimeError('Установка уже использует специальные настройки входа. Настройте HTTPS вручную по docs/TEAM_ACCESS.md.')
    if any(cfg.values()) and not owned:
        raise RuntimeError('Tailscale уже обслуживает другой сервис или Funnel. Конфигурация не изменена.')
    proxies = [x.strip() for x in env.get('VM_TRUSTED_PROXIES', '').split(',') if x.strip()]
    if '*' in proxies: raise RuntimeError('Удалите доверие ко всем прокси (*) и повторите.')
    require_idle()
    if not owned:
        subprocess.run([exe, 'serve', '--bg', '--https=443', f'http://127.0.0.1:{port}'], check=True, timeout=60)
        if not owns_config(run_json(exe, 'serve', 'status', '--json'), host, port):
            raise RuntimeError('Не удалось подтвердить конфигурацию. Проверьте tailscale serve status; приложение не перенастроено.')
    configure_env({'VM_PUBLIC_URL': address, 'VM_TRUSTED_PROXIES': ','.join(dict.fromkeys(proxies + ['127.0.0.1', '::1']))})
    restart()
    print('Настроен закрытый адрес:', address)
    print('Откройте его на втором устройстве с Tailscale и проверьте вход. Пригласите нужных людей через админ-панель Tailscale и передайте пароль отдельным сообщением.')
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('command', choices=['status', 'enable', 'disable', 'wizard'])
    command = parser.parse_args().command
    try:
        if command == 'wizard':
            print('VoiceMind · доступ одной команде\n1 — Настроить закрытый HTTPS-доступ\n2 — Проверить состояние\n3 — Скопировать пароль наблюдателя\n4 — Скопировать пароль редактора\n5 — Отключить HTTPS-доступ\nEnter — выйти')
            choice = input('Выберите действие: ').strip()
            if choice in ('3', '4'):
                subprocess.run([str(pilot.ROOT/'.venv/bin/python'), str(pilot.ROOT/'scripts/pilot.py'), 'copy-password', '--role', 'viewer' if choice == '3' else 'editor'], check=True)
            elif choice in ('1', '2', '5'): main({'1':'enable', '2':'status', '5':'disable'}[choice])
            elif choice: raise RuntimeError('Неизвестный пункт')
        else: main(command)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
        print('Не завершено:', str(e), file=sys.stderr); sys.exit(1)
