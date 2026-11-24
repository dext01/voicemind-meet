#!/usr/bin/env python3
"""Prepare an isolated Jitsi configuration. Does not start Docker or change the OS."""
import argparse
import ipaddress
import secrets
from pathlib import Path
from urllib.parse import urlparse

def prepare(root, public_url, address, test_local=False):
    url = urlparse(public_url)
    ip = ipaddress.ip_address(address)
    if ip.version != 4:
        raise ValueError('This setup currently supports explicit IPv4 addresses')
    if any(char in str(root) for char in '\n\r'):
        raise ValueError('Invalid directory')
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment:
        raise ValueError('Use an HTTPS origin without room, credentials or parameters')
    if test_local and (not ip.is_loopback or url.hostname != '127.0.0.1'):
        raise ValueError('Test mode is restricted to 127.0.0.1')
    if any(char in public_url for char in '\n\r$# '):
        raise ValueError('Invalid URL')
    root = root.resolve()
    env_path = root / '.env'
    if env_path.exists():
        raise ValueError('Configuration exists; refusing to overwrite passwords')
    for folder in ['web', 'web/custom-ca', 'prosody/config', 'prosody/prosody-plugins-custom', 'jicofo', 'jvb', 'storage/web', 'storage/prosody', 'storage/transcripts', 'tmp/web-load-test', 'tmp/web-crontabs']:
        (root / 'config' / folder).mkdir(parents=True, exist_ok=True)
    # Upstream rootless containers require writable data folders. The enclosing
    # workspace is private to its owner; these are not system-wide directories.
    root.chmod(0o700)
    for folder in ['storage/web', 'storage/prosody', 'storage/transcripts', 'tmp/web-load-test', 'tmp/web-crontabs']:
        (root / 'config' / folder).chmod(0o777)
    values = {
        'COMPOSE_PROJECT_NAME': 'voicemind-private-test' if test_local else 'voicemind-private',
        'CONFIG': './config', 'JITSI_IMAGE_VERSION': 'stable-11248-3',
        'HTTP_PORT': f'{address}:8800', 'HTTPS_PORT': f'{address}:{url.port or 443}',
        'PUBLIC_URL': public_url.rstrip('/'), 'TZ': 'UTC', 'RESTART_POLICY': 'no',
        'JVB_ADVERTISE_IPS': address, 'JVB_PORT': '10000',
        'JVB_DISABLE_STUN': '1', 'DISABLE_AWS_HARVESTER': '1', 'ENABLE_P2P': '0',
        'MAX_PARTICIPANTS': '2', 'ENABLE_AUTH': '0' if test_local else '1', 'AUTH_TYPE': 'internal', 'ENABLE_GUESTS': '1',
        'ENABLE_LETSENCRYPT': '0', 'ENABLE_HTTP_REDIRECT': '0', 'ENABLE_XMPP_WEBSOCKET': '1',
        'JICOFO_AUTH_PASSWORD': secrets.token_hex(32), 'JVB_AUTH_PASSWORD': secrets.token_hex(32),
    }
    with env_path.open('x') as f:
        env_path.chmod(0o600)
        f.write(''.join(f'{key}={value}\n' for key, value in values.items()))
    custom = '''config.p2p = { enabled: false, stunServers: [] };
config.analytics = { disabled: true };
config.disableThirdPartyRequests = true;
config.disableGravatar = true;
config.prejoinConfig = { enabled: true };
config.testing = { ...config.testing, electronUseGetDisplayMedia: true };
config.remoteControl = { enabled: true };
'''
    (root / 'config/web/custom-config.js').write_text(custom)
    (root / 'config/web/custom-interface_config.js').write_text("interfaceConfig.APP_NAME = 'VoiceMind Meet';\ninterfaceConfig.PROVIDER_NAME = 'VoiceMind';\n")
    import shutil
    shutil.copyfile(Path(__file__).with_name('compose.yml'), root / 'compose.yml')
    # Bind the video bridge explicitly; upstream otherwise binds every interface.
    compose = (root / 'compose.yml').read_text()
    compose = compose.replace("'${JVB_PORT:-10000}:${JVB_PORT:-10000}/udp'", f"'{address}:${{JVB_PORT:-10000}}:${{JVB_PORT:-10000}}/udp'")
    (root / 'compose.yml').write_text(compose)
    return env_path

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--url', required=True)
    parser.add_argument('--address', required=True, help='IPv4 address reachable by clients; binds only this interface')
    parser.add_argument('--test-local', action='store_true', help='Unauthenticated loopback-only test, never for a classroom')
    args = parser.parse_args()
    print(prepare(args.directory, args.url, args.address, args.test_local))
