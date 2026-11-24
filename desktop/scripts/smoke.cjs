'use strict';
// Fake backend verifies desktop boundaries in CI; --live verifies the existing local pilot.
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const assert = require('node:assert/strict');
const { _electron } = require('playwright-core');

(async () => {
  const root = path.resolve(__dirname, '..'); const packaged = process.argv.includes('--packaged');
  const live = process.argv.includes('--live');
  if (packaged && process.argv.includes('--jitsi')) throw new Error('Packaged smoke never opens real media devices');
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-desktop-smoke-'));
  const artifacts = path.join(root, 'artifacts'); await fs.mkdir(artifacts, { recursive: true });
  let backend, application;
  try {
    if (!live) {
      const runtime = path.join(scratch, 'runtime');
      await fs.mkdir(path.join(runtime, 'scripts'), { recursive: true }); await fs.mkdir(path.join(runtime, 'meetbot'));
      await fs.writeFile(path.join(runtime, 'scripts/pilot.py'), ''); await fs.writeFile(path.join(runtime, 'meetbot/server.py'), '');
      const token = 'a'.repeat(43);
      backend = http.createServer((req, res) => {
        if (req.url.startsWith('/login')) { res.setHeader('Content-Type', 'text/html'); return res.end('<title>Local notes fixture</title><h1>Local notes fixture</h1>'); }
        res.setHeader('Content-Type', 'application/json');
        if (req.url === '/api/session') return res.end(JSON.stringify({ role: 'editor', workspace: 'Smoke fixture', local_inference: true }));
        if (req.url === '/api/admin/launch-ticket') return res.end(JSON.stringify({ token }));
        res.end(JSON.stringify({ status: 'ok', whisper: true, llm: true, browser: true, live: 0, joining: 0, processing: 0, features: [] }));
      });
      await new Promise(resolve => backend.listen(0, '127.0.0.1', resolve));
      await fs.writeFile(path.join(runtime, '.env'), `VM_PASSWORD=fixture-only\nVM_HOST=127.0.0.1\nVM_PORT=${backend.address().port}\n`, { mode: 0o600 });
      await fs.writeFile(path.join(scratch, 'runtime.json'), JSON.stringify({ root: runtime }), { mode: 0o600 });
    }
    const env = { ...process.env, VOICEMIND_DESKTOP_TEST: '1', VOICEMIND_DESKTOP_DATA: scratch };
    delete env.ELECTRON_RUN_AS_NODE;
    const packagedRoot = path.join(root, `dist/VoiceMind Meet-${process.platform}-${process.arch}`);
    const packagedBinary = process.platform === 'darwin' ? path.join(packagedRoot, 'VoiceMind Meet.app/Contents/MacOS/VoiceMind Meet') : path.join(packagedRoot, 'VoiceMind Meet.exe');
    const binary = process.env.VM_TEST_EXECUTABLE || (packaged ? packagedBinary : require('electron'));
    application = await _electron.launch({ executablePath: binary, args: packaged ? [`--user-data-dir=${scratch}`] : [root], env });
    assert.equal(await fs.realpath(await application.evaluate(({ app }) => app.getPath('userData'))), await fs.realpath(scratch));
    const page = await application.firstWindow(); const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    if (packaged) {
      // Exercise the real picker flow without changing an existing user's profile.
      await application.evaluate(({ app, dialog }, data) => {
        app.setPath('userData', data.scratch);
        dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [data.runtime] });
      }, { scratch, runtime: live ? path.resolve(root, '..') : path.join(scratch, 'runtime') });
      await page.locator('#open-settings').click(); await page.locator('#workspace summary').click(); await page.locator('#choose-runtime').click(); await page.locator('#close-settings').click();
    }
    await page.waitForFunction(() => document.querySelector('#runtime-badge')?.textContent === 'Готово', undefined, { timeout: 20000 });
    assert.equal(await page.evaluate(() => typeof require), 'undefined');
    assert.equal(await page.evaluate(() => typeof process), 'undefined');
    assert.deepEqual(await page.evaluate(() => Object.keys(window.voiceMind).sort()), ['addServer', 'callState', 'chooseRuntime', 'connectionSettings', 'copyInvitation', 'createRoom', 'deleteLesson', 'exportLesson', 'focusCall', 'lesson', 'lessons', 'onCallState', 'onLessonEnded', 'openCall', 'openNotes', 'permissions', 'saveLesson', 'start', 'status']);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({ path: path.join(artifacts, live ? 'desktop-live.png' : 'desktop-fixture.png') });
    await page.locator('#create-room').click();
    await page.waitForFunction(() => document.querySelector('#room').value.includes('/VoiceMind-'));
    assert.match(await page.locator('#room').inputValue(), /^https:\/\/meet\.ffmuc\.net\/VoiceMind-[a-f0-9]{32}$/);
    const invalidCopy = await page.evaluate(() => window.voiceMind.copyInvitation('https://evil.test/room'));
    assert.equal(invalidCopy.ok, false);
    await page.locator('#open-settings').click();
    await page.locator('#workspace').evaluate(element => { element.open = true; });
    const blocked = await page.evaluate(() => window.voiceMind.openCall('https://evil.test/room'));
    assert.equal(blocked.ok, false);
    const next = application.waitForEvent('window'); await page.locator('#open-notes').click();
    const notes = await next; await notes.waitForLoadState('domcontentloaded');
    if (live) await notes.waitForSelector('#workspace-name'); else await notes.getByRole('heading', { name: 'Local notes fixture' }).waitFor();
    assert.equal(await notes.evaluate(() => typeof window.voiceMind), 'undefined');
    assert.equal(await notes.evaluate(() => typeof require), 'undefined');
    await notes.close();
    await page.locator('#close-settings').click();
    if (process.argv.includes('--jitsi')) {
      const room = 'https://meet.ffmuc.net/VoiceMindDesktopSynthetic' + Date.now();
      const nextCall = application.waitForEvent('window');
      await page.locator('#room').fill(room); await page.locator('#call-form button').click();
      const call = await nextCall; await call.waitForLoadState('domcontentloaded');
      await call.waitForFunction(() => document.body.innerText.length > 100, undefined, { timeout: 30000 });
      assert.equal(await call.evaluate(() => typeof window.voiceMind), 'undefined');
      assert.equal(await call.evaluate(() => typeof require), 'undefined');
      await call.getByRole('textbox').first().fill('VoiceMind desktop test');
      await call.getByRole('button', { name: 'Join meeting', exact: true }).click();
      await call.waitForFunction(() => Boolean(window.APP?.conference?._room?.isJoined()), undefined, { timeout: 45000 });
      await call.screenshot({ path: path.join(artifacts, 'jitsi-window.png') });
      await call.close();
    }
    const preferences = await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().map(w => {
      const p = w.webContents.getLastWebPreferences(); return { sandbox: p.sandbox, nodeIntegration: p.nodeIntegration, contextIsolation: p.contextIsolation };
    }));
    for (const p of preferences) assert.deepEqual(p, { sandbox: true, nodeIntegration: false, contextIsolation: true });
    assert.deepEqual(errors, []);
    const report = { mode: `${packaged ? 'packaged app' : 'development app'} + ${live ? 'local pilot' : 'fake backend'}`, jitsiJoined: process.argv.includes('--jitsi'), javascriptErrors: errors, preferences,
      checks: ['local interface', 'no Node in renderer', 'finite bridge', 'untrusted call rejected', 'notes window isolated', 'no horizontal overflow'] };
    await fs.writeFile(path.join(artifacts, packaged ? 'smoke-packaged.json' : live ? 'smoke-live.json' : 'smoke-fixture.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report, null, 2));
  } finally {
    if (application) await application.close();
    if (backend) await new Promise(resolve => backend.close(resolve));
    await fs.rm(scratch, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
