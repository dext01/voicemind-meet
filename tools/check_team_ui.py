"""Run from repo root against a running pilot containing a completed test meeting.

Uses the existing private .env locally; never prints credentials or launch tokens.
Only empty upload validation is exercised; existing meetings are not modified.
"""
import asyncio, json, sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'scripts'))
from pilot import environment, api
from playwright.async_api import async_playwright
ROOT=Path.cwd();ENV=environment();BASE='http://127.0.0.1:'+ENV.get('VM_PORT','8700')

async def check():
    results=[];errors=[]
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        context=await browser.new_context(viewport={'width':1440,'height':1000},accept_downloads=True)
        page=await context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
        ticket=api('/api/admin/launch-ticket','POST')['token']
        await page.goto(BASE+'/login#ticket='+ticket)
        await page.wait_for_url(BASE+'/')
        await page.wait_for_selector('#jitsi-hint')
        assert '#ticket' not in page.url
        assert 'meet.ffmuc.net' in await page.locator('#jitsi-hint').inner_text()
        await page.screenshot(path=str(ROOT/'.runtime/team-home.png'),full_page=True)
        results.append('owner one-use login -> home')
        await page.get_by_role('link',name='Как пользоваться').click()
        await page.get_by_role('heading',name='Созвон в Jitsi').wait_for()
        await page.screenshot(path=str(ROOT/'.runtime/team-help.png'),full_page=True)
        await page.get_by_role('link',name='Доступ команде').click()
        assert 'ещё не настроен' in await page.locator('#app').inner_text()
        await page.set_viewport_size({'width':390,'height':844})
        for path in ['/access','/help','/']:
            await page.goto(BASE+path);await page.wait_for_timeout(150)
            assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth'),path
        await page.screenshot(path=str(ROOT/'.runtime/team-mobile.png'),full_page=True)
        results.append('help/access/home desktop and mobile no overflow')
        await page.get_by_role('button',name='Загрузить запись',exact=True).click()
        await page.locator('input[name=recording]').set_input_files({'name':'empty.wav','mimeType':'audio/wav','buffer':b''})
        await page.get_by_role('button',name='Получить протокол').click()
        assert 'непустой' in await page.locator('#upload-error').inner_text()
        results.append('empty file rejected before upload')
        items=api('/api/meetings');m=next(m for m in items if m.get('has_notes'))
        await page.goto(BASE+'/m/'+m['id'])
        await page.get_by_role('button',name='Передать команде').click()
        assert not await page.locator('#include-transcript').is_checked()
        async with page.expect_download() as download:
            await page.locator('#download-handout').click()
        file=ROOT/'.runtime/team-handout.html';await (await download.value).save_as(str(file))
        await page.screenshot(path=str(ROOT/'.runtime/team-share-mobile.png'),full_page=True)
        await page.get_by_role('button',name='Закрыть',exact=True).click()
        offline=await browser.new_context(viewport={'width':390,'height':844},offline=True)
        handout=await offline.new_page();requests=[]
        handout.on('request',lambda r:requests.append(r.url))
        await handout.goto(file.as_uri());await handout.wait_for_timeout(200)
        assert await handout.locator('h1').inner_text()
        assert await handout.locator('script').count()==0
        assert not any(u.startswith(('http://','https://')) for u in requests)
        assert await handout.evaluate('document.documentElement.scrollWidth <= innerWidth')
        await handout.screenshot(path=str(ROOT/'.runtime/team-handout-mobile.png'),full_page=True)
        results.append('portable HTML opens offline on mobile without remote requests')
        viewer=await browser.new_context();vp=await viewer.new_page()
        await vp.goto(BASE+'/m/'+m['id']);await vp.wait_for_url('**/login?next=*')
        await vp.locator('input[name=password]').fill(ENV['VM_VIEWER_PASSWORD'])
        await vp.get_by_role('button',name='Войти в пространство').click()
        await vp.wait_for_url(BASE+'/m/'+m['id'])
        await vp.get_by_role('button',name='Передать команде').wait_for()
        assert await vp.locator('#access-link').is_hidden()
        assert (await viewer.request.post(BASE+'/api/admin/launch-ticket')).status==403
        results.append('viewer deep link preserved + export allowed + admin forbidden')
        assert not errors,errors
        await browser.close()
    print(json.dumps({'passed':results,'browser_errors':errors},ensure_ascii=False,indent=2))
    (ROOT/'.runtime/team-ux.json').write_text(json.dumps({'passed':results,'browser_errors':errors},ensure_ascii=False,indent=2))
asyncio.run(check())
