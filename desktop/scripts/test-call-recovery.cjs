'use strict';
// Lifecycle fixture: no WebRTC, public network, camera or microphone is used.
// The optional AI backend stalls while invitations and the call window must remain responsive.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const { _electron } = require('playwright-core');

(async () => {
  const root = path.resolve(__dirname, '..');
  const packaged = process.argv.includes('--packaged');
  const packagedRoot = path.join(root, `dist/VoiceMind Meet-${process.platform}-${process.arch}`);
  const packagedBinary = process.platform === 'darwin' ? path.join(packagedRoot, 'VoiceMind Meet.app/Contents/MacOS/VoiceMind Meet') : path.join(packagedRoot, 'VoiceMind Meet.exe');
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-call-recovery-'));
  const timers = new Set();
  let application, backend, requestCount = 0;
  const report = { packaged, fixture: true, realMedia: false, aiDelayMs: 10000, timingsMs: {} };
  try {
    const runtime = path.join(scratch, 'runtime');
    await fs.mkdir(path.join(runtime, 'scripts'), { recursive: true });
    await fs.mkdir(path.join(runtime, 'meetbot'));
    await fs.writeFile(path.join(runtime, 'scripts/pilot.py'), '');
    await fs.writeFile(path.join(runtime, 'meetbot/server.py'), '');
    backend = http.createServer((req, res) => {
      requestCount++;
      const timer = setTimeout(() => {
        timers.delete(timer); res.setHeader('content-type', 'application/json');
        res.end(JSON.stringify(req.url === '/api/session' ? { role: 'editor', local_inference: true } : { status: 'ok', features: [] }));
      }, report.aiDelayMs);
      timers.add(timer);
      res.on('close', () => { clearTimeout(timer); timers.delete(timer); });
    });
    await new Promise(resolve => backend.listen(0, '127.0.0.1', resolve));
    await fs.writeFile(path.join(runtime, '.env'), `VM_PASSWORD=fixture-only\nVM_HOST=127.0.0.1\nVM_PORT=${backend.address().port}\n`, { mode: 0o600 });
    await fs.writeFile(path.join(scratch, 'runtime.json'), JSON.stringify({ root: runtime }), { mode: 0o600 });
    const env = { ...process.env, VOICEMIND_DESKTOP_TEST: '1', VOICEMIND_DESKTOP_DATA: scratch };
    delete env.ELECTRON_RUN_AS_NODE;
    application = await _electron.launch({ executablePath: packaged ? packagedBinary : require('electron'), args: packaged ? [`--user-data-dir=${scratch}`] : [root], env });
    assert.equal(await fs.realpath(await application.evaluate(({app}) => app.getPath('userData'))), await fs.realpath(scratch));
    const home = await application.firstWindow();
    const errors = []; home.on('pageerror', error => errors.push(error.message));
    await home.waitForFunction(() => Boolean(window.voiceMind?.callState));
    await home.evaluate(() => {
      window.__callStates = [];
      window.__unsubscribeCall = window.voiceMind.onCallState(state => window.__callStates.push(state));
    });
    // Override HTTPS only in isolated call sessions created by this test process.
    await application.evaluate(({ app }) => {
      app.on('session-created', ses => {
        ses.protocol.handle('https', request => {
          if (new URL(request.url).hostname === 'meet.jit.si') return new Promise(() => {});
          if (new URL(request.url).hostname !== 'meet.ffmuc.net') return new Response('Fixture blocked this host', { status: 403 });
          return new Response('<!doctype html><title>Call lifecycle fixture</title><h1>Call lifecycle fixture</h1>', { headers: { 'content-type': 'text/html' } });
        });
      });
    });
    const time = async (name, fn) => {
      const begin = performance.now(); const result = await fn();
      report.timingsMs[name] = Math.round(performance.now() - begin);
      assert.ok(report.timingsMs[name] < 1500, `${name} waited ${report.timingsMs[name]}ms for optional AI`);
      assert.equal(result.ok, true, result.error);
      return result.value;
    };
    const settings = await time('connectionSettings', () => home.evaluate(() => window.voiceMind.connectionSettings()));
    assert.deepEqual(settings.hosts, ['meet.ffmuc.net', 'meet.jit.si']);
    assert.equal(JSON.stringify(settings).includes('fixture-only'), false);
    const room = await time('createInvitation', () => home.evaluate(() => window.voiceMind.createRoom('meet.ffmuc.net')));
    await time('copyInvitation', () => home.evaluate(url => window.voiceMind.copyInvitation(url), room));
    assert.equal(await application.evaluate(({ clipboard }) => clipboard.readText()), room);
    assert.ok(requestCount > 0, 'AI fixture must receive the automatic health check');

    const next = application.waitForEvent('window');
    const opened = await time('openCallWindow', () => home.evaluate(url => window.voiceMind.openCall(url), room));
    assert.equal(opened.opened, true);
    const call = await next;
    await call.getByRole('heading', { name: 'Call lifecycle fixture' }).waitFor();
    await home.waitForFunction(async () => (await window.voiceMind.callState()).value.phase === 'open');
    const windowId = await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find(w => w.webContents.getURL().startsWith('https:')).id);
    const duplicate = await home.evaluate(url => window.voiceMind.openCall(url), room);
    assert.equal(duplicate.ok, false);
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().length), 2);
    await application.evaluate(({ BrowserWindow }, id) => BrowserWindow.fromId(id).minimize(), windowId);
    await home.locator('#return-to-call').click();
    await home.waitForTimeout(200);
    assert.deepEqual(await application.evaluate(({ BrowserWindow }, id) => {
      const win = BrowserWindow.fromId(id);
      return { exists: Boolean(win), minimized: win.isMinimized(), visible: win.isVisible(), count: BrowserWindow.getAllWindows().length };
    }, windowId), { exists: true, minimized: false, visible: true, count: 2 });
    report.resumeExistingWindow = true;
    await fs.mkdir(path.join(root, 'artifacts'), { recursive: true });
    await home.screenshot({ path: path.join(root, 'artifacts/call-resume.png') });

    // Windows can publish the idle state before native window disposal completes.
    // Synchronize with the tested window's lifecycle before counting remaining windows.
    await application.evaluate(({ BrowserWindow }, id) => new Promise(resolve => {
      const target = BrowserWindow.fromId(id);
      target.once('closed', () => resolve());
      target.webContents.forcefullyCrashRenderer();
    }), windowId);
    await home.waitForFunction(async () => {
      const state = (await window.voiceMind.callState()).value;
      return state.phase === 'idle' && Boolean(state.error);
    });
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().length), 1);
    assert.equal((await home.evaluate(() => window.voiceMind.focusCall())).ok, false);
    await home.locator('#call-recovery:visible').waitFor();
    report.crashReleasesWindow = true;

    const nextAgain = application.waitForEvent('window');
    assert.equal((await home.evaluate(url => window.voiceMind.openCall(url), room)).ok, true);
    const again = await nextAgain;
    await again.getByRole('heading', { name: 'Call lifecycle fixture' }).waitFor();
    const state = await home.evaluate(() => window.voiceMind.callState());
    assert.equal(state.value.phase, 'open'); assert.equal(state.value.error, '');
    report.reenterAfterCrash = true;
    assert.ok(await home.evaluate(() => window.__callStates.some(state => state.phase === 'open') && window.__callStates.some(state => state.phase === 'idle' && state.error)));
    await home.evaluate(() => window.__unsubscribeCall());
    assert.deepEqual(errors, []);
    // Closing the home window during a call must not turn crash recovery into app exit.
    await home.close();
    const restoredHomePromise = application.waitForEvent('window');
    await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find(w => w.webContents.getURL().startsWith('https:')).webContents.forcefullyCrashRenderer());
    const restoredHome = await restoredHomePromise;
    await restoredHome.waitForURL('voicemind-app://desktop/index.html');
    await restoredHome.waitForFunction(async () => {
      const state = (await window.voiceMind.callState()).value;
      return state.phase === 'idle' && Boolean(state.error);
    });
    report.recoveryWithoutHomeWindow = true;
    const embeddedPromise = application.waitForEvent('window');
    assert.equal((await restoredHome.evaluate(() => window.voiceMind.openCall('https://meet.jit.si/fixture'))).ok, true);
    const embedded = await embeddedPromise;
    await embedded.locator('#status').filter({ hasText: 'за 15 секунд' }).waitFor({ timeout: 20000 });
    await embedded.locator('#leave').click();
    await restoredHome.waitForFunction(async () => (await window.voiceMind.callState()).value.phase === 'idle');
    report.embeddedAPILoadDeadline = true;
    assert.equal((await restoredHome.evaluate(url => window.voiceMind.openCall(url), room)).ok, true);
    const exited = application.waitForEvent('close', { timeout: 10000 });
    await application.evaluate(({ app }) => { setTimeout(() => app.quit(), 0); });
    await exited; application = null;
    report.quitWithCallOpen = true;
    await fs.writeFile(path.join(root, 'artifacts', packaged ? 'recovery-packaged.json' : 'recovery-fixture.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report, null, 2));
  } finally {
    if (application) await application.close();
    for (const timer of timers) clearTimeout(timer);
    if (backend) { backend.closeAllConnections(); await new Promise(resolve => backend.close(resolve)); }
    await fs.rm(scratch, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
