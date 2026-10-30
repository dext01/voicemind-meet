"""Offline integration acceptance: real Chromium audio capture, VAD, Whisper and Gemma.

The conference adapter is a local fixture, NOT a real Jitsi server or a network test.
    .venv/bin/python tools/check_local.py
Uses synthetic macOS speech only; saves a labelled synthetic meeting and report.
"""
from __future__ import annotations
import asyncio,base64,datetime,hashlib,http.server,json,os,ssl,subprocess,sys,tempfile,threading,time,wave
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from pilot import environment
os.environ.update({k:v for k,v in environment().items() if k.startswith('VM_')})
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import hashes,serialization
from meetbot import config
from meetbot.bot import Browsers
from meetbot.asr import Transcriber
from meetbot.notes import NotesWriter
from meetbot.meeting import Meeting,new_id

SCENARIO=[('Анна','Коллеги, начинаем планёрку. Сегодня обсуждаем запуск пилота и подготовку инструкции.'),
 ('Игорь','Я подготовлю инструкцию для пользователей до пятницы.'),
 ('Марина','Я соберу обратную связь от первых клиентов до понедельника.'),
 ('Анна','Решили запустить пилот в понедельник. Сервер пока не арендуем.'),
 ('Игорь','Подтверждаю, инструкция будет готова до пятницы.'),
 ('Марина','Мне нужен список участников пилота. Кто его подготовит?')]
HTML='''<!doctype html><title>VoiceMind synthetic acceptance fixture</title><body>Local synthetic fixture<script>
window.JitsiMeetJS={events:{conference:{TRACK_ADDED:'track',TRACK_REMOVED:'remove',USER_JOINED:'join',USER_LEFT:'left',DISPLAY_NAME_CHANGED:'name',MESSAGE_RECEIVED:'message',CONFERENCE_LEFT:'end',KICKED:'kick',CONFERENCE_FAILED:'fail'}}};
const events={},people=[],ctx=new AudioContext({sampleRate:48000});let joined=true;
for(const [i,name] of ['Анна','Игорь','Марина'].entries()){
 const dest=ctx.createMediaStreamDestination(),id='p'+i, track=dest.stream.getAudioTracks()[0];
 const jt={isLocal:()=>false,getType:()=>'audio',getId:()=>track.id,getTrack:()=>track,getParticipantId:()=>id};
 people.push({id,name,dest,getId:()=>id,getDisplayName:()=>name,getTracks:()=>[jt]});
}
const room={isJoined:()=>joined,getParticipants:()=>people,getParticipantById:(id)=>people.find(p=>p.id===id),myUserId:()=>'bot',on:(e,f)=>(events[e]??=[]).push(f),sendTextMessage:()=>{},leave:async()=>{joined=false;}};
window.APP={conference:{_room:room,muteAudio:async()=>{},hangup:async()=>{joined=false;(events.end||[]).forEach(f=>f());}}};
window.fixturePlay=async(name,b64)=>{await ctx.resume();const data=Uint8Array.from(atob(b64),c=>c.charCodeAt(0));const buffer=await ctx.decodeAudioData(data.buffer);const source=ctx.createBufferSource();source.buffer=buffer;source.connect(people.find(p=>p.name===name).dest);source.start();return buffer.duration;};
</script></body>'''

class FixtureBrowsers(Browsers):
    async def browser(self):
        browser=await super().browser()
        class Proxy:
            async def new_context(_,**kw):return await browser.new_context(**kw,ignore_https_errors=True)
        return Proxy()

async def main():
    import dataclasses
    with tempfile.TemporaryDirectory(prefix='vm-acceptance-') as td:
        tmp=Path(td); clips=[]
        for i,(who,text) in enumerate(SCENARIO):
            wav=tmp/f'{i}.wav';subprocess.run(['say','-v','Milena','-r','185','-o',str(wav),'--data-format=LEI16@24000',text],check=True)
            with wave.open(str(wav)) as w:assert w.getnframes()>0,'macOS speech unavailable'
            clips.append(wav)
        private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'localhost')]);now=datetime.datetime.now(datetime.timezone.utc)
        cert=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(private.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(minutes=1)).not_valid_after(now+datetime.timedelta(hours=1)).sign(private,hashes.SHA256()))
        (tmp/'cert').write_bytes(cert.public_bytes(serialization.Encoding.PEM));(tmp/'key').write_bytes(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            def log_message(self,*_):pass
        fixture=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(str(tmp/'cert'),str(tmp/'key'));fixture.socket=ctx.wrap_socket(fixture.socket,server_side=True);threading.Thread(target=fixture.serve_forever,daemon=True).start()
        addr=f'127.0.0.1:{fixture.server_port}'
        original=config.settings;config.settings=dataclasses.replace(original,allowed_hosts=(addr,),resource_hosts=())
        asr=Transcriber(original.whisper_url,'ru',5);asr.start();notes=NotesWriter(original.llm_url,original.llm_ctx_tokens);browsers=FixtureBrowsers()
        m=Meeting(new_id(),'https://'+addr+'/synthetic','Проверка аудиотракта — локальный стенд','',asr=asr,notes=notes,browsers=browsers)
        try:
            await m.start();assert m.status=='live',m.error
            print('Capture fixture joined',m.id,flush=True)
            await asyncio.sleep(1)
            for (who,_),wav in zip(SCENARIO,clips):
                dur=await m._bot._page.evaluate('([n,b])=>fixturePlay(n,b)',[who,base64.b64encode(wav.read_bytes()).decode()])
                await asyncio.sleep(dur+1)
            await asyncio.sleep(2)
            await asyncio.wait_for(m.stop(),180)
            assert not m.failures,m.failures
            assert len(m.segments)>=len(SCENARIO),(len(m.segments),m.full())
            assert m.notes_status=='ready' and m.notes,m.notes_error
            names={p.id:p.name for p in m.participants.values()}
            # Compare by utterance order only for this deliberately sequential fixture.
            expected=[w for w,_ in SCENARIO];actual=[s['speaker'] for s in sorted(m.segments,key=lambda s:s['start'])]
            assert actual==expected,(actual,expected)
            report={'kind':'local audio fixture, NOT real Jitsi','meeting_id':m.id,'segments':len(m.segments),'speakers_correct':len(actual),'latency_median':sorted(m.latencies)[len(m.latencies)//2], 'notes_seconds':m.notes.get('generated_in'),'source_checks':[a.get('source_checked') for a in m.notes.get('action_items',[])],'notes_status':m.notes_status,'failures':len(m.failures)}
            m.save();(ROOT/'.runtime/acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));print(json.dumps(report,ensure_ascii=False),flush=True)
        finally:
            await m.dispose();await browsers.close();await asr.close();await notes.close();fixture.shutdown();fixture.server_close();config.settings=original

if __name__=='__main__':asyncio.run(main())
