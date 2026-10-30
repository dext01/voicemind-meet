"""Public Jitsi acceptance, macOS only. Uses synthetic speech, no customer recordings.
Start the local stack first; reports are private in .runtime/. Network test, not CI.
"""
import asyncio,sys,time,json
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'scripts'))
from pilot import ROOT

async def main():
    if sys.platform != 'darwin': raise SystemExit('This synthetic voice test requires macOS say/Milena')
    (ROOT/'.runtime').mkdir(exist_ok=True, mode=0o700)
    script=ROOT/'.runtime/jitsi-script.txt'
    script.write_text('Анна: Коллеги, начинаем планёрку. Сегодня обсуждаем запуск пилота и подготовку инструкции.\nИгорь: Сборка готова. Я подготовлю инструкцию для пользователей до пятницы.\nМарина: Я соберу обратную связь от первых клиентов до понедельника.\nАнна: Решили запустить пилот в понедельник. Сервер пока не арендуем.\nИгорь: Подтверждаю, инструкция будет готова до пятницы.\nМарина: Мне нужен список участников пилота. Кто его подготовит?\n')
    room='https://meet.ffmuc.net/voicemind-pilot-'+str(int(time.time()))
    log=(ROOT/'.runtime/jitsi-participants.log').open('w')
    proc=await asyncio.create_subprocess_exec(str(ROOT/'.venv/bin/python'),str(ROOT/'tools/fake_meeting.py'),room,'--script',str(script),'--wait','25','--truth',str(ROOT/'.runtime/jitsi-truth.json'),'--stay','10',stdout=log,stderr=log)
    try:
        until=time.monotonic()+120
        while time.monotonic()<until:
            if proc.returncode is not None:raise RuntimeError('Synthetic participants failed; see .runtime/jitsi-participants.log')
            if 'в комнате' in (ROOT/'.runtime/jitsi-participants.log').read_text():break
            await asyncio.sleep(1)
        else:raise RuntimeError('Synthetic join timeout')
        # API helper accepts POST data only {}; create directly with private credentials.
        import httpx
        from pilot import environment
        env=environment()
        async with httpx.AsyncClient(base_url='http://127.0.0.1:8700',auth=('pilot',env['VM_PASSWORD']),timeout=15) as c:
            r=await c.post('/api/meetings',json={'url':room,'title':'Проверка пилота — синтетический созвон'});r.raise_for_status();mid=r.json()['id']
            print('MEETING',mid,flush=True)
            until=time.monotonic()+120
            while time.monotonic()<until:
                m=(await c.get('/api/meetings/'+mid)).json()
                if m['status']=='live':print('BOT LIVE',flush=True);break
                if m['status']=='error':raise RuntimeError(m['error'])
                await asyncio.sleep(1)
            else:raise RuntimeError('Bot join timeout')
            await asyncio.wait_for(proc.wait(),180)
            if proc.returncode:raise RuntimeError('Synthetic participants failed')
            await c.post('/api/meetings/'+mid+'/stop',json={})
            until=time.monotonic()+180
            while time.monotonic()<until:
                m=(await c.get('/api/meetings/'+mid)).json()
                if m['status'] in ('done','error'):break
                await asyncio.sleep(1)
            (ROOT/'.runtime/jitsi-result.json').write_text(json.dumps(m,ensure_ascii=False,indent=2))
            assert m['status']=='done',m['status']
            assert len(m['transcript'])>=6,m['transcript']
            assert {s['speaker'] for s in m['transcript']}=={'Анна','Игорь','Марина'}
            assert not m.get('incidents'),m.get('incidents')
            assert not m['failures'],m['failures']
            assert m['notes'] and m['notes_status']=='ready',m['notes_error']
            assert m['notes']['review_status']=='draft'
            for p in m['participants']:
                if any(s['speaker_id']==p['id'] for s in m['transcript']):
                    audio=await c.get(f'/api/meetings/{mid}/audio/{p["id"]}',headers={'Range':'bytes=0-43'})
                    assert audio.status_code==206 and audio.content[:4]==b'RIFF'
            print('RESULT',len(m['transcript']),'segments;',len(m['notes'].get('action_items',[])),'tasks;',m['notes'].get('generated_in'),'sec notes',flush=True)
            print('SOURCE CHECKS',[(a.get('owner'),a.get('source_checked')) for a in m['notes'].get('action_items',[])],flush=True)
            for ext in ('md','docx'):
                export=await c.get(f'/api/meetings/{mid}/export.{ext}');assert export.status_code==200 and len(export.content)>200
            print('EXPORTS and AUDIO OK',flush=True)
    finally:
        if proc.returncode is None:proc.terminate();await proc.wait()
        log.close()
if __name__=='__main__': asyncio.run(main())
