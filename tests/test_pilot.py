"""Pilot failure/recovery and encrypted restore contracts."""
import asyncio
import io
import json
import secrets
import tarfile
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pytest
from meetbot import backup
from meetbot.audio import Recorder, read_slice
from meetbot.asr import AsrResult
from meetbot.meeting import Meeting


@pytest.fixture
def vault(tmp_path):
    key = tmp_path / 'key'; key.write_bytes(secrets.token_bytes(32))
    data = tmp_path / 'data'; (data/'meetings/a/audio').mkdir(parents=True)
    (data/'meetings/a/meeting.json').write_text('{"text":"Секретная планёрка"}')
    (data/'meetings/a/audio/p.wav').write_bytes(secrets.token_bytes(backup.BLOCK + 23))
    return data, tmp_path/'backups', key


def test_encrypted_backup_restores_every_byte(vault, tmp_path):
    data, dest, key = vault
    info = backup.create(data, dest, key)
    archive = dest/info['file']
    assert 'Секретная'.encode() not in archive.read_bytes()
    target = tmp_path/'restored'
    assert backup.restore(archive, target, key)['files'] == 2
    for src in data.rglob('*'):
        if src.is_file(): assert src.read_bytes() == (target/src.relative_to(data)).read_bytes()
    assert archive.stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError): backup.restore(archive, target, key)


@pytest.mark.parametrize('damage', ['flip','truncate','trailing','wrong-key'])
def test_damaged_backup_never_installs_partial_data(vault,tmp_path,damage):
    data, dest, key = vault; result = backup.create(data,dest,key); path=dest/result['file']
    raw=bytearray(path.read_bytes())
    if damage=='flip': raw[200]^=1
    if damage=='truncate': raw=raw[:-30]
    if damage=='trailing': raw+=b'bad'
    if damage=='wrong-key': key.write_bytes(secrets.token_bytes(32))
    path.write_bytes(raw); target=tmp_path/'restore'
    with pytest.raises(Exception): backup.restore(path,target,key)
    assert not target.exists() and not list(tmp_path.glob('.vm-restore-*'))


def test_backup_refuses_symlinks(vault,tmp_path):
    data,dest,key=vault
    (data/'meetings/a/external').symlink_to(key)
    with pytest.raises(ValueError): backup.create(data,dest,key)
    assert not list(dest.iterdir())


@pytest.mark.parametrize('name', ['../../escape', '/tmp/escape', 'meetings/../escape'])
def test_restore_refuses_tar_traversal(tmp_path,name):
    key=tmp_path/'key';key.write_bytes(secrets.token_bytes(32));path=tmp_path/'bad.vmbak'
    with path.open('wb') as f:
        writer=backup.EncryptWriter(f,key.read_bytes())
        with tarfile.open(mode='w|',fileobj=writer) as tar:
            item=tarfile.TarInfo(name);item.size=3;tar.addfile(item,io.BytesIO(b'bad'))
        writer.finish()
    with pytest.raises(ValueError): backup.restore(path,tmp_path/'out',key)
    assert not (tmp_path/'out').exists()


def test_rejoining_same_participant_preserves_audio(tmp_path):
    path=tmp_path/'p.wav'; pcm=np.ones(1600,np.float32)*.25
    r=Recorder(path);r.write(0,pcm);r.close()
    r=Recorder(path);r.write(.2,pcm);r.close()
    assert np.allclose(read_slice(path,0,.1),pcm,atol=.0001)
    assert np.count_nonzero(read_slice(path,.1,.2))==0
    assert np.allclose(read_slice(path,.2,.3),pcm,atol=.0001)
    with pytest.raises(ValueError):read_slice(path,0,70)


def test_pending_intent_survives_restart_and_retry_is_idempotent(tmp_path):
    async def run():
        m=Meeting('recovery','https://meet.ffmuc.net/test','','',asr=None,notes=None,browsers=None)
        m.dir=tmp_path/'m';m.status='live';m.participant('p','Анна')
        r=Recorder(m.dir/'audio/p.wav');r.write(0,np.ones(16000,np.float32)*.1);r.close()
        m.asr=SimpleNamespace(submit=lambda *args:True)
        m.enqueue_audio('p',0,1,np.ones(16000,np.float32))
        data=json.loads((m.dir/'meeting.json').read_text());assert data['jobs'][0]['status']=='queued'
        recovered=Meeting('recovery',m.url,'','',asr=None,notes=None,browsers=None,data=data);recovered.dir=m.dir
        assert recovered.status=='interrupted' and len(recovered.failures)==1
        calls=[]
        def submit(*args):
            calls.append(1);asyncio.create_task(args[-1](AsrResult(text='Отчёт будет к пятнице.')));return True
        recovered.asr=SimpleNamespace(submit=submit)
        async def notes():pass
        recovered.make_notes=notes
        await recovered.retry_failed();await recovered.retry_failed()
        assert len(calls)==1 and len(recovered.segments)==1 and not recovered.failures
        assert recovered.jobs[0]['status']=='done'
        await recovered.dispose();await m.dispose()
    asyncio.run(run())


def test_rate_limiter_does_not_grow_from_lookup():
    from meetbot.security import RateLimiter
    limit=RateLimiter(2,60)
    for i in range(6000):assert not limit.blocked(str(i),0)
    assert not limit._hits
    for i in range(6000):limit.hit(str(i),0)
    assert len(limit._hits)<=4096


def test_crash_tail_is_recovered_without_queued_intent(tmp_path,monkeypatch):
    from meetbot import meeting as mod,config
    import dataclasses
    cfg=dataclasses.replace(config.settings,data_dir=tmp_path)
    monkeypatch.setattr(mod,'settings',cfg)
    async def run():
        m=Meeting('tail','https://meet.ffmuc.net/t','','',asr=None,notes=None,browsers=None)
        m.status='live';m.participant('p','Анна')
        r=Recorder(m.dir/'audio/p.wav');r.write(0,np.ones(16000,np.float32)*.1);r.close()
        restored=Meeting('tail',m.url,'','',asr=None,notes=None,browsers=None,data=m.to_json())
        assert restored.status=='interrupted' and len(restored.jobs)==1
        assert restored.jobs[0]['start']==0 and restored.jobs[0]['end']==1
        restored.save()
        again=Meeting('tail',m.url,'','',asr=None,notes=None,browsers=None,data=restored.to_json())
        assert len(again.jobs)==1 and len(again.incidents)==1
        await m.dispose();await restored.dispose();await again.dispose()
    asyncio.run(run())


def test_slow_subscriber_gets_snapshot_not_silent_loss(tmp_path):
    async def run():
        m=Meeting('slow','https://meet.ffmuc.net/t','','',asr=None,notes=None,browsers=None)
        m.dir=tmp_path/'m';q=m.subscribe()
        for i in range(q.maxsize+1):m.emit({'type':'tick'})
        assert q.qsize()==1
        event=await q.get();assert event['type']=='snapshot' and event['meeting']['id']=='slow'
        await m.dispose()
    asyncio.run(run())
