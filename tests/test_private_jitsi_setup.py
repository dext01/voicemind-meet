import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('private_jitsi_setup', Path(__file__).resolve().parents[1] / 'deploy/jitsi/prepare.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def test_private_server_defaults_and_secret_preservation(tmp_path):
    root = tmp_path / 'server'
    env = setup.prepare(root, 'https://meet.home.test:8443', '192.168.1.20')
    text = env.read_text()
    assert 'ENABLE_AUTH=1\n' in text
    assert 'JVB_DISABLE_STUN=1\n' in text
    assert 'ENABLE_P2P=0\n' in text
    assert 'HTTPS_PORT=192.168.1.20:8443\n' in text
    assert 'RESTART_POLICY=no\n' in text
    assert '192.168.1.20:${JVB_PORT:-10000}' in (root / 'compose.yml').read_text()
    with pytest.raises(ValueError, match='exists'):
        setup.prepare(root, 'https://meet.home.test:8443', '192.168.1.20')
    assert env.read_text() == text


def test_unauthenticated_test_cannot_bind_public_or_lan(tmp_path):
    for url, address in [('https://meet.home.test', '192.168.1.20'), ('https://meet.home.test', '127.0.0.1')]:
        with pytest.raises(ValueError, match='127.0.0.1'):
            setup.prepare(tmp_path / 'server', url, address, True)
    env = setup.prepare(tmp_path / 'local', 'https://127.0.0.1:8843', '127.0.0.1', True)
    assert 'HTTPS_PORT=127.0.0.1:8843' in env.read_text()


@pytest.mark.parametrize('url', ['http://host.test', 'https://u:p@host.test', 'https://host.test/room', 'https://host.test/?x=y', 'https://host.test/#x', 'https://host.test/$VAR'])
def test_setup_rejects_unsafe_origins(tmp_path, url):
    with pytest.raises(ValueError):
        setup.prepare(tmp_path / 'server', url, '192.168.1.20')
