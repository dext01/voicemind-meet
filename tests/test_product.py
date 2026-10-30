"""Product acceptance: real decoding, access boundaries and recoverable ingestion."""
import asyncio
import dataclasses
import io
import json
import subprocess
import wave
from contextlib import asynccontextmanager
from types import SimpleNamespace
import numpy as np
import pytest
from fastapi.testclient import TestClient
from meetbot import server, config, security, audit, imports
from meetbot.asr import AsrResult
from meetbot.meeting import Meeting

@pytest.fixture
def client(tmp_path,monkeypatch):
    cfg=dataclasses.replace(config.settings,data_dir=tmp_path,password='editor-test',viewer_password='viewer-test')
    for module in (config,server,imports):monkeypatch.setattr(module,'settings',cfg)
    monkeypatch.setattr('meetbot.meeting.settings',cfg)
    security._auth_failures._hits.clear();security._create_limit._hits.clear()
    @asynccontextmanager
    async def life(app):yield
    monkeypatch.setattr(server.app.router,'lifespan_context',life)
    monkeypatch.setattr(server.S,'meetings',{})
    monkeypatch.setattr(server.S,'maintenance',False)
    monkeypatch.setattr(server.S,'asr',None,raising=False)
    monkeypatch.setattr(server.S,'notes',None,raising=False)
    monkeypatch.setattr(server.S,'browsers',None,raising=False)
    with TestClient(server.app) as c:yield c,cfg


def login(c,pwd='editor-test'):
    r=c.post('/api/session',json={'password':pwd});assert r.status_code==200,r.text


def test_form_login_logout_and_redirect(client):
    c,cfg=client
    assert c.get('/api/session').status_code==401
    assert c.get('/',headers={'Accept':'text/html'},follow_redirects=False).headers['location']=='/login'
    assert c.get('/login').status_code==200
    assert c.post('/api/session',json={'password':'wrong'}).status_code==401
    assert c.post('/api/session',json={'password':'editor-test'},headers={'Origin':'https://evil.example'}).status_code==403
    login(c)
    assert c.get('/api/session').json()['role']=='editor'
    assert security.COOKIE in c.cookies
    assert c.post('/api/logout').status_code==200
    assert c.get('/api/meetings').status_code==401


def test_viewer_cannot_mutate_or_admin_but_can_read_and_ws(client):
    c,cfg=client;login(c,'viewer-test')
    assert c.get('/api/session').json()['role']=='viewer'
    assert c.get('/api/meetings').status_code==200
    assert security.VIEW_COOKIE in c.cookies
    for method,path,data in [('POST','/api/import',b'bad'),('POST','/api/admin/backup',b'{}'),('DELETE','/api/meetings/none',None),('PUT','/api/meetings/none/notes',b'{}')]:
        assert c.request(method,path,content=data).status_code==403
    assert c.get('/api/admin/readiness').status_code==403
    assert c.get('/api/admin/diagnostics').status_code==403
    m=Meeting('v','https://meet.ffmuc.net/v','','',asr=None,notes=None,browsers=None);m.status='done';server.S.meetings['v']=m
    with c.websocket_connect('/api/meetings/v/ws',headers={'Origin':'http://testserver'}) as ws:assert ws.receive_json()['meeting']['id']=='v'
    c.cookies.clear();c.cookies.set(security.COOKIE,security.make_cookie(password='viewer-test'))
    assert c.get('/api/meetings').status_code==401,'viewer signature must not upgrade to editor'


def test_login_throttle_and_audit_excludes_secrets(client):
    c,_=client
    for i in range(20):assert c.post('/api/session',json={'password':'invalid'}).status_code==401
    assert c.post('/api/session',json={'password':'editor-test'}).status_code==429
    security._auth_failures._hits.clear();login(c)
    raw=json.dumps(audit.recent())
    assert '/api/session' in raw and 'editor-test' not in raw and 'invalid' not in raw


def wav_bytes(seconds=1,rate=24000):
    stream=io.BytesIO()
    with wave.open(stream,'wb') as w:
        w.setnchannels(2);w.setsampwidth(2);w.setframerate(rate)
        data=(np.sin(np.arange(rate*seconds)*.1)*6000).astype('<i2')
        w.writeframes(np.column_stack((data,data)).tobytes())
    return stream.getvalue()


def test_real_mp3_normalization_and_limits(tmp_path):
    async def run():
        source=tmp_path/'source.wav';source.write_bytes(wav_bytes())
        mp3=tmp_path/'clip.mp3'
        subprocess.run([imports.decoder(),'-nostdin','-v','error','-i',str(source),str(mp3)],check=True)
        target=tmp_path/'audio/recording.wav'
        duration=await imports.normalize(mp3,target,60)
        assert .9<=duration<=1.1
        raw=target.read_bytes();assert raw[36:40]==b'data','must use our canonical 44-byte header'
        with wave.open(str(target)) as w:assert (w.getframerate(),w.getnchannels(),w.getsampwidth())==(16000,1,2)
        source.write_bytes(wav_bytes(2))
        with pytest.raises(ValueError):await imports.normalize(source,target,1)
        bad=tmp_path/'bad';bad.write_text('https://example.com/secret.m3u8')
        with pytest.raises(ValueError):await imports.normalize(bad,target,60)
        assert not list(target.parent.glob('*.part'))
    asyncio.run(run())


def test_upload_is_streamed_bounded_and_rejects_empty(client,monkeypatch):
    c,cfg=client;login(c)
    started=[]
    async def process(m):started.append(m)
    monkeypatch.setattr(imports,'process_recording',process)
    r=c.post('/api/import?filename=../../private.wav',content=wav_bytes(),headers={'Content-Type':'audio/wav'})
    assert r.status_code==202,r.text
    mid=r.json()['id'];m=server.S.meetings[mid]
    assert m.source['name']=='private.wav' and (m.dir/'source.input').is_file()
    assert (m.dir/'source.input').read_bytes()==wav_bytes()
    assert len(started)==1
    m.status='done'
    assert c.post('/api/import',content=b'').status_code==400
    assert len(server.S.meetings)==1
    smaller=dataclasses.replace(cfg,max_upload_bytes=4096)
    monkeypatch.setattr(config,'settings',smaller);monkeypatch.setattr(server,'settings',smaller)
    assert c.post('/api/import',content=b'x'*5000).status_code==413
    assert len(server.S.meetings)==1


def test_processing_uses_real_vad_and_preserves_retry_audio(tmp_path,monkeypatch):
    async def run():
        cfg=dataclasses.replace(config.settings,data_dir=tmp_path)
        monkeypatch.setattr(imports,'settings',cfg);monkeypatch.setattr('meetbot.meeting.settings',cfg)
        m=Meeting('ingest','','Test recording','',asr=None,notes=None,browsers=None)
        m.source={'kind':'upload','stage':'queued'};m.status='processing';m.dir.mkdir(parents=True)
        # Deterministic segmenter here isolates backpressure/retry; real VAD is covered by local acceptance.
        class Segmenter:
            def __init__(self,cb):self.cb=cb;self.cfg=SimpleNamespace(partial_every=1)
            def feed(self,t,pcm):
                from meetbot.vad import Utterance
                self.cb(Utterance(t,t+len(pcm)/16000,pcm,True))
            def flush(self):pass
        def track(meeting,pid):
            from meetbot.meeting import _Track
            tr=_Track.__new__(_Track);tr.m=meeting;tr.pid=pid;tr.open_start=None;tr.recorder=None;tr.last_text='';tr.seg=Segmenter(tr._utterance);return tr
        monkeypatch.setattr(imports,'_Track',track)
        (m.dir/'source.input').write_bytes(wav_bytes())
        def submit(*args):asyncio.create_task(args[-1](AsrResult(error='offline')));return True
        m.asr=SimpleNamespace(submit=submit)
        await imports.process_recording(m)
        assert m.status=='done' and m.failures and m.full()['incomplete']
        assert (m.dir/'audio/recording.wav').is_file() and not (m.dir/'source.input').exists()
        def retry(*args):asyncio.create_task(args[-1](AsrResult(text='Запускаем пилот.')));return True
        m.asr=SimpleNamespace(submit=retry)
        async def notes():pass
        m.make_notes=notes
        await m.retry_failed()
        assert len(m.segments)==1 and not m.failures
        await m.dispose()
    asyncio.run(run())


def test_private_jitsi_query_is_not_exposed_but_is_persisted(tmp_path):
    m=Meeting('token','https://meet.ffmuc.net/r?jwt=private&tenant=public&Token=hidden','','',asr=None,notes=None,browsers=None)
    assert m.summary()['url']=='https://meet.ffmuc.net/r?tenant=public'
    assert 'private' not in json.dumps(m.full()) and 'hidden' not in json.dumps(m.full())
    assert m.to_json()['url']==m.url


def test_fake_cookie_cannot_bypass_password_lockout(client):
    c,_=client
    import base64
    security._auth_failures._hits.clear()
    for i in range(20):security._auth_failures.hit('testclient')
    c.cookies.set(security.COOKIE,'invalid-cookie')
    assert c.get('/api/meetings',headers={'Authorization':'Basic '+base64.b64encode(b'a:editor-test').decode()}).status_code==429


def test_edit_segment_rejects_stale_base_text(client):
    c,_=client;login(c)
    m=Meeting('conflict','https://meet.ffmuc.net/r','','',asr=None,notes=None,browsers=None)
    m.status='done';m.segments=[{'id':1,'speaker_id':'p','text':'already edited','start':0,'end':1}];server.S.meetings[m.id]=m
    assert c.put('/api/meetings/conflict/segments/1',json={'text':'overwrite','base_text':'old'}).status_code==409
    assert m.segments[0]['text']=='already edited'


def test_chunked_oversize_upload_cleans_reserved_meeting(client,monkeypatch):
    c,cfg=client;login(c)
    small=dataclasses.replace(cfg,max_upload_bytes=4096)
    monkeypatch.setattr(config,'settings',small);monkeypatch.setattr(server,'settings',small)
    def chunks():
        for _ in range(10):yield b'x'*1000
    assert c.post('/api/import',content=chunks()).status_code==413
    assert not server.S.meetings
    assert not list(cfg.meetings_dir.glob('*/source.input'))


def test_audio_retention_also_removes_failed_upload_source(client):
    c,cfg=client
    from meetbot import ops
    import time
    m=Meeting('expired','','','',asr=None,notes=None,browsers=None)
    m.dir.mkdir(parents=True);(m.dir/'source.input').write_bytes(b'audio');m.status='error';m.ended_at=time.time()-8*86400
    assert asyncio.run(ops.apply_retention({'expired':m}))[1]==1
    assert not (m.dir/'source.input').exists() and m.dir.exists()


@pytest.mark.parametrize('extension',['m4a','mp4','flac','ogg','webm'])
def test_promised_media_formats_decode(tmp_path,extension):
    source=tmp_path/'speech.wav';source.write_bytes(wav_bytes())
    encoded=tmp_path/('recording.'+extension)
    subprocess.run([imports.decoder(),'-nostdin','-v','error','-i',str(source),str(encoded)],check=True)
    duration=asyncio.run(imports.normalize(encoded,tmp_path/'canonical.wav',60))
    assert .8<duration<1.2


def test_audio_clock_stall_is_not_reported_as_healthy(monkeypatch):
    from meetbot.bot import JitsiBot
    async def run():
        events=[]
        async def event(ev):events.append(ev)
        b=JitsiBot(None,'https://meet.ffmuc.net/r','test','',None,event)
        class Page:
            async def evaluate(self,*args):return {'joined':True,'tracks':1,'frame':16000,'ctx':'running'}
        b._page=Page()
        original=asyncio.sleep
        async def fast(_):await original(0)
        monkeypatch.setattr('meetbot.bot.asyncio.sleep',fast)
        await b._watchdog()
        assert events[-1]['reason']=='capture_stalled' and b.closed.is_set()
    asyncio.run(run())


def test_launchagent_does_not_throttle_realtime_audio(tmp_path):
    import runpy,plistlib
    runpy.run_path('deploy/mac-launchagent.py')
    from pathlib import Path
    root=Path(__file__).resolve().parent.parent
    service=plistlib.loads((root/'.runtime/ru.voicemind.meet.plist').read_bytes())
    assert service['ProcessType']=='Interactive'
    assert service['EnvironmentVariables']['VM_SERVICE_GROUP']=='1'
    backup=plistlib.loads((root/'.runtime/ru.voicemind.meet.backup.plist').read_bytes())
    assert backup['ProcessType']=='Background'


def test_upload_receive_timeout_is_clear_408():
    from fastapi import HTTPException
    class Slow:
        async def stream(self):
            await asyncio.sleep(.1);yield b'late'
    async def run():
        with pytest.raises(HTTPException) as error:
            async for _ in server._upload_stream(Slow(),timeout=.001):pass
        assert error.value.status_code==408
    asyncio.run(run())


def test_uploaded_duration_is_media_time_not_processing_time(tmp_path):
    import time
    async def run():
        m=Meeting('duration','','','',asr=None,notes=None,browsers=None)
        m.dir=tmp_path/'m';m.source={'kind':'upload','duration':3600}
        m.started_at=time.time()-2;m.ended_at=time.time()
        m.add_segment('recording',3590,3595,'Конец часовой записи')
        assert m.duration()==3600 and m.latencies==[]
        await m.dispose()
    asyncio.run(run())
