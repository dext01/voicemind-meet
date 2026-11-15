'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { _electron } = require('playwright-core');

(async () => {
  const root = path.resolve(__dirname, '..');
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-two-peers-'));
  const applications = [];
  const calls = [];
  const report = { synthetic: true, devices: 1, participants: [] };
  try {
    let room;
    for (const name of ['Anna', 'Igor']) {
      const env = { ...process.env, VOICEMIND_DESKTOP_TEST: '1', VOICEMIND_DESKTOP_DATA: path.join(scratch, name) };
      delete env.ELECTRON_RUN_AS_NODE;
      const application = await _electron.launch({ executablePath: require('electron'), args: [root], env });
      applications.push(application);
      const home = await application.firstWindow();
      await home.locator('#create-room').waitFor();
      if (!room) {
        await home.locator('#create-room').click();
        await home.waitForFunction(() => document.querySelector('#room').value.includes('/VoiceMind-'));
        room = await home.locator('#room').inputValue();
      } else {
        await home.locator('#room').fill(room);
      }
      const next = application.waitForEvent('window');
      await home.locator('#call-form button[type=submit]').click();
      const call = await next;
      calls.push(call);
      await call.waitForLoadState('domcontentloaded');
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
    const artifacts = path.join(root, 'artifacts');
    await fs.mkdir(artifacts, { recursive: true });
    await calls[0].screenshot({ path: path.join(artifacts, 'two-peers.png') });
    console.log(JSON.stringify(report, null, 2));
    const closedWindow = calls[1].waitForEvent('close');
    await applications[1].evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find(window => window.webContents.getURL().startsWith('https://')).close());
    await calls[0].waitForFunction(() => window.APP.conference._room.getParticipants().length === 0, undefined, { timeout: 30000 });
    await closedWindow;
    report.peerLeft = true;
    const secondHome = applications[1].windows().find(page => page.url().startsWith('voicemind-app:'));
    const rejoinedWindow = applications[1].waitForEvent('window');
    await secondHome.locator('#call-form button[type=submit]').click();
    const rejoined = await rejoinedWindow;
    calls[1] = rejoined;
    await rejoined.getByRole('textbox').first().fill('VoiceMind test Igor returned');
    await rejoined.getByRole('button', { name: /^(Join meeting|Присоединиться к встрече)$/ }).click();
    await rejoined.waitForFunction(() => Boolean(window.APP?.conference?._room?.isJoined()), undefined, { timeout: 60000 });
    await calls[0].waitForFunction(() => window.APP.conference._room.getParticipants().length === 1, undefined, { timeout: 30000 });
    report.rejoined = true;
    const hungUp = rejoined.waitForEvent('close', { timeout: 30000 });
    await rejoined.mouse.move(600, 750);
    await rejoined.getByLabel(/^(Leave the meeting|Завершить звонок)$/).click();
    await hungUp;
    await calls[0].waitForFunction(() => window.APP.conference._room.getParticipants().length === 0, undefined, { timeout: 30000 });
    assert.equal(await secondHome.locator('#room').inputValue(), room);
    assert.ok(await applications[1].evaluate(({ BrowserWindow }) => {
      const windows = BrowserWindow.getAllWindows();
      return windows.length === 1 && windows[0].isVisible() && windows[0].webContents.getURL().startsWith('voicemind-app:');
    }));
    report.hangupReturnsHome = true;
    await fs.writeFile(path.join(artifacts, 'two-peers.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report, null, 2));
  } catch (error) {
    for (const [index, call] of calls.entries()) {
      if (call.isClosed()) continue;
      console.error('Peer', index, (await call.locator('body').innerText()).slice(0, 5000));
      console.error('Buttons', await call.getByRole('button').allTextContents());
      await fs.mkdir(path.join(root, 'artifacts'), { recursive: true });
      await call.screenshot({ path: path.join(root, 'artifacts', `peer-failure-${index}.png`) });
    }
    throw error;
  } finally {
    for (const application of applications.reverse()) await application.close();
    await fs.rm(scratch, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
