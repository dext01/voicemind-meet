'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { _electron } = require('playwright-core');

(async () => {
  const root = path.resolve(__dirname, '..');
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-two-peers-'));
  const videoFile = path.join(scratch, 'orientation.y4m');
  const frames = [Buffer.from('YUV4MPEG2 W320 H240 F30:1 Ip A1:1 C420jpeg\n')];
  const planes = Buffer.alloc(320 * 240 * 3 / 2);
  for (let y = 0; y < 240; y++) for (let x = 0; x < 320; x++) planes[y * 320 + x] = x < 160 ? 81 : 41;
  for (let y = 0; y < 120; y++) for (let x = 0; x < 160; x++) {
    planes[320 * 240 + y * 160 + x] = x < 80 ? 90 : 240;
    planes[320 * 240 + 160 * 120 + y * 160 + x] = x < 80 ? 240 : 110;
  }
  for (let i = 0; i < 60; i++) frames.push(Buffer.from('FRAME\n'), planes);
  await fs.writeFile(videoFile, Buffer.concat(frames));
  const applications = [];
  const calls = [];
  const windows = [];
  const report = { synthetic: true, devices: 1, participants: [] };
  try {
    let room;
    for (const name of ['Anna', 'Igor']) {
      const dataPath = path.join(scratch, name);
      const localServer = process.env.VM_TEST_JITSI_ORIGIN;
      if (localServer) {
        assert.equal(new URL(localServer).hostname, '127.0.0.1');
        await fs.mkdir(dataPath, { recursive: true });
        await fs.writeFile(path.join(dataPath, 'servers.json'), JSON.stringify([new URL(localServer).host]));
      }
      const env = { ...process.env, VOICEMIND_DESKTOP_TEST: '1', VM_TEST_VIDEO_FILE: videoFile, VOICEMIND_DESKTOP_DATA: path.join(scratch, name) };
      delete env.ELECTRON_RUN_AS_NODE;
      const application = await _electron.launch({ executablePath: require('electron'), args: [root], env });
      applications.push(application);
      if (localServer) {
        const certificate = (await fs.readFile(process.env.VM_TEST_JITSI_CERT, 'utf8')).replace(/\s/g, '');
        await application.evaluate(({ app }, pem) => {
          app.on('session-created', ses => ses.setCertificateVerifyProc((request, callback) => {
            const matches = request.certificate.data.replace(/\s/g, '') === pem;
            (globalThis.__vmCertificates ||= []).push({ host: request.hostname, matches });
            callback(request.hostname === '127.0.0.1' && matches ? 0 : -3);
          }));
        }, certificate);
      }
      const home = await application.firstWindow();
      await home.locator('#create-room').waitFor();
      if (!room) {
        if (localServer) {
          await home.waitForFunction(host => Array.from(document.querySelector('#server').options).some(option => option.value === host), new URL(localServer).host);
          await home.locator('#open-settings').click();
          await home.locator('#server').selectOption(new URL(localServer).host);
          await home.locator('#close-settings').click();
        }
        await home.locator('#create-room').click();
        await home.waitForFunction(() => document.querySelector('#room').value.includes('/VoiceMind-'));
        room = await home.locator('#room').inputValue();
      } else {
        await home.locator('#room').fill(room);
      }
      const next = application.waitForEvent('window');
      await home.locator('#call-form button[type=submit]').click();
      const shell = await next; windows.push(shell);
      shell.on('console', message => { if (message.type() === 'error') console.error('page console', message.text()); });
      shell.on('requestfailed', request => console.error('request failed', request.url().split('?')[0], request.failure()));
      shell.on('pageerror', error => console.error('page error', error.message));
      const call = await shell.waitForURL(/https:|call\.html/).then(async () => shell.url().startsWith('https:') ? shell : (await shell.locator('iframe').waitFor({ timeout: 45000 }), await shell.locator('iframe').elementHandle().then(e => e.contentFrame())));
      calls.push(call);
      await home.locator('.history-item').first().waitFor({ timeout: 30000 });
      assert.equal(await home.locator('.history-item').count(), 1);
      console.log('Preparing', name);
      await call.getByRole('textbox').first().fill(`VoiceMind test ${name}`);
      await call.getByRole('button', { name: /^(Join meeting|Присоединиться к встрече)$/ }).click();
      await call.waitForFunction(() => Boolean(window.APP?.conference?._room?.isJoined()), undefined, { timeout: 60000 });
      assert.equal(await call.evaluate(() => typeof window.voiceMind), 'undefined');
      assert.equal(await call.evaluate(() => typeof require), 'undefined');
      const duplicate = await home.evaluate(url => window.voiceMind.openCall(url), room);
      assert.equal(duplicate.ok, false);
    }
    for (const call of calls) {
      await call.waitForFunction(() => window.APP.conference._room.getParticipants().some(participant =>
        participant.getTracks().some(track => track.getType() === 'audio' && track.getTrack().readyState === 'live')),
        undefined, { timeout: 60000 });
      report.participants.push(await call.evaluate(() => {
        const room = window.APP.conference._room;
        return {
          joined: room.isJoined(),
          remoteParticipants: room.getParticipants().length,
          tracks: room.getParticipants().flatMap(participant => participant.getTracks().map(track => ({ type: track.getType(), state: track.getTrack().readyState }))),
          e2eeSupported: typeof room.isE2EESupported === 'function' ? room.isE2EESupported() : null,
          e2eeEnabled: typeof room.isE2EEEnabled === 'function' ? room.isE2EEEnabled() : null,
        };
      }));
    }
    await calls[0].evaluate(async () => {
      const track = window.APP.conference._room.getLocalAudioTrack();
      await track.mute();
    });
    await calls[0].waitForFunction(() => window.APP.conference._room.getLocalAudioTrack().isMuted());
    await calls[0].evaluate(() => window.APP.conference._room.getLocalAudioTrack().unmute());
    await calls[0].waitForFunction(() => !window.APP.conference._room.getLocalAudioTrack().isMuted());
    report.muteAndUnmute = true;
    for (const frame of calls) {
      await frame.waitForFunction(() => window.APP.store.getState()['features/base/settings'].localFlipX === false);
    }
    report.unmirroredPreview = true;
    for (const frame of calls) {
      const colors = await frame.evaluate(async () => {
        const room = window.APP.conference._room;
        const track = room.getParticipants().flatMap(p => p.getTracks()).find(t => t.getType() === 'video').getTrack();
        const video = document.createElement('video'); video.muted = true; video.srcObject = new MediaStream([track]);
        await video.play(); await new Promise(resolve => video.requestVideoFrameCallback(resolve));
        const canvas = document.createElement('canvas'); canvas.width = 320; canvas.height = 240;
        const ctx = canvas.getContext('2d'); ctx.drawImage(video, 0, 0, 320, 240);
        const left = Array.from(ctx.getImageData(40, 100, 1, 1).data);
        const right = Array.from(ctx.getImageData(280, 100, 1, 1).data);
        video.pause(); video.srcObject = null; return { left, right };
      });
      assert.ok(colors.left[0] > 180 && colors.left[2] < 80, JSON.stringify(colors));
      assert.ok(colors.right[2] > 180 && colors.right[0] < 80, JSON.stringify(colors));
    }
    report.remoteVideoNotMirrored = true;
    if (process.env.VM_TEST_PUBLIC_CHANNEL === '1') {
      assert.equal(new URL(room).hostname, 'meet.ffmuc.net');
      const [teacher, student] = calls;
      await teacher.waitForFunction(() => Boolean(window.vmLesson));
      await student.waitForFunction(() => Boolean(window.vmLesson));
      await student.evaluate(() => {
        window.APP.conference._room.on('conference.endpoint_message_received', (peer, packet) => {
          if (packet.vmChannelProbe === 'test' && peer.getId() === window.APP.conference._room.getParticipants()[0]?.getId()) window.vmProbeReceived = true;
        });
      });
      await teacher.evaluate(() => {
        const room = window.APP.conference._room;
        room.sendEndpointMessage(room.getParticipants()[0].getId(), {vmChannelProbe:'test'});
      });
      await student.waitForFunction(() => window.vmProbeReceived, undefined, {timeout:10000});
      report.publicPeerChannel = true;
      // A canvas carries only test pixels. No OS display is selected, so the
      // receiving main process must deny the request before native input starts.
      await teacher.evaluate(() => {
        navigator.mediaDevices.getDisplayMedia = async () => {
          const canvas = document.createElement('canvas'); canvas.width = 640; canvas.height = 360;
          const ctx = canvas.getContext('2d');
          setInterval(() => { ctx.fillStyle='#123456'; ctx.fillRect(0,0,640,360); ctx.fillStyle='white'; ctx.fillText('VoiceMind test ' + Date.now(), 20,30); }, 120);
          return canvas.captureStream(8);
        };
      });
      await windows[0].mouse.move(610, 735);
      await teacher.getByRole('button',{name:/share.*screen|демонстраци.*экрана|показ.*экран|поделиться экраном/i}).first().click({timeout:8000});
      const request = student.locator('#vm-lesson-panel button');
      await request.click({timeout:20000});
      await student.getByText('Доступ не предоставлен',{exact:false}).waitFor({timeout:10000});
      report.publicScreenAndControlDenial = true;
      await windows[0].mouse.move(610, 735);
      await teacher.getByRole('button',{name:/share.*screen|демонстраци.*экрана|показ.*экран|поделиться экраном/i}).first().click({timeout:8000});
    }
    if (process.env.VM_TEST_CLASSROOM === '1') {
      assert.equal(new URL(process.env.VM_TEST_JITSI_ORIGIN).hostname, '127.0.0.1');
      const timings = await require('./classroom-fixture.cjs')({ applications, calls, windows, scratch });
      report.classroom = { ...timings, syntheticScreen: true, simulatedConsentAndOSInput: true, revoke: true, persistedAndExportedNotes: true };
    }
    const artifacts = path.join(root, 'artifacts');
    await fs.mkdir(artifacts, { recursive: true });
    await windows[0].screenshot({ path: path.join(artifacts, 'two-peers.png') });
    console.log(JSON.stringify(report, null, 2));
    const closedWindow = windows[1].waitForEvent('close');
    await applications[1].evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find(window => (window.webContents.getURL().endsWith('/call.html') || window.webContents.getURL().startsWith('https://'))).close());
    await calls[0].waitForFunction(() => window.APP.conference._room.getParticipants().length === 0, undefined, { timeout: 30000 });
    await closedWindow;
    report.peerLeft = true;
    const secondHome = applications[1].windows().find(page => page.url().startsWith('voicemind-app:'));
    const rejoinedWindow = applications[1].waitForEvent('window');
    await secondHome.locator('#call-form button[type=submit]').click();
    const rejoinedShell = await rejoinedWindow; windows[1] = rejoinedShell;
    await rejoinedShell.waitForURL(/https:|call\.html/);
    const rejoined = rejoinedShell.url().startsWith('https:') ? rejoinedShell : (await rejoinedShell.locator('iframe').waitFor({ timeout: 45000 }), await rejoinedShell.locator('iframe').elementHandle().then(e => e.contentFrame()));
    calls[1] = rejoined;
    await rejoined.getByRole('textbox').first().fill('VoiceMind test Igor returned');
    await rejoined.getByRole('button', { name: /^(Join meeting|Присоединиться к встрече)$/ }).click();
    await rejoined.waitForFunction(() => Boolean(window.APP?.conference?._room?.isJoined()), undefined, { timeout: 60000 });
    await calls[0].waitForFunction(() => window.APP.conference._room.getParticipants().length === 1, undefined, { timeout: 30000 });
    report.rejoined = true;
    const hungUp = rejoinedShell.waitForEvent('close', { timeout: 30000 });
    await rejoinedShell.mouse.move(600, 750);
    await rejoined.getByLabel(/^(Leave the meeting|Завершить звонок)$/).click();
    await hungUp;
    await calls[0].waitForFunction(() => window.APP.conference._room.getParticipants().length === 0, undefined, { timeout: 30000 });
    assert.equal(await secondHome.locator('#room').inputValue(), room);
    assert.ok(await applications[1].evaluate(({ BrowserWindow }) => {
      const windows = BrowserWindow.getAllWindows();
      return windows.length === 1 && windows[0].isVisible() && windows[0].webContents.getURL().startsWith('voicemind-app:');
    }));
    report.hangupReturnsHome = true;
    await secondHome.locator('#history-search').fill('неизвестная комната');
    assert.equal(await secondHome.locator('.history-item').count(), 0);
    await secondHome.locator('#history-search').fill('');
    await secondHome.locator('.history-item').first().click();
    assert.equal(await secondHome.locator('#room').inputValue(), room);
    await secondHome.locator('#clear-history').click();
    assert.equal(await secondHome.locator('.history-item').count(), 0);
    report.historySearchAndClear = true;
    await fs.writeFile(path.join(artifacts, 'two-peers.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report, null, 2));
  } catch (error) {
    for (const application of applications) console.error('Certificates', await application.evaluate(() => globalThis.__vmCertificates || []));
    for (const [index, call] of calls.entries()) {
      if (windows[index].isClosed()) continue;
      console.error('Frame URL', call.url(), 'frame element', await windows[index].locator('iframe').count());
      console.error('Peer', index, (await call.locator('body').innerText()).slice(0, 5000));
      console.error('Buttons', await call.getByRole('button').evaluateAll(items => items.map(b => b.getAttribute('aria-label') || b.textContent)));
      await fs.mkdir(path.join(root, 'artifacts'), { recursive: true });
      await windows[index].screenshot({ path: path.join(root, 'artifacts', `peer-failure-${index}.png`) });
    }
    throw error;
  } finally {
    for (const application of applications.reverse()) await application.close();
    await fs.rm(scratch, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
