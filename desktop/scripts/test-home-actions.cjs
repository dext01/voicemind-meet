'use strict';
const { _electron } = require('playwright-core');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert/strict');
(async () => {
 const root = path.resolve(__dirname, '..'); const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-home-actions-'));
 const env = { ...process.env, VOICEMIND_DESKTOP_TEST:'1', VOICEMIND_DESKTOP_DATA:scratch }; delete env.ELECTRON_RUN_AS_NODE;
 const app = await _electron.launch({ executablePath:require('electron'), args:[root], env });
 try {
  const page = await app.firstWindow(); const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.waitForFunction(() => document.querySelector('#runtime-badge').textContent === 'Не подключено');
  assert.equal(await page.locator('#copy-invitation').isDisabled(), true);
  await page.locator('#create-room').click(); const room = await page.locator('#room').inputValue(); assert.match(room, /^https:\/\/meet\.ffmuc\.net\/VoiceMind-[a-f0-9]{32}$/);
  await page.locator('#copy-invitation').click(); await page.getByText('Ссылка скопирована. Отправьте её другу.').waitFor();
  assert.equal(await app.evaluate(({ clipboard }) => clipboard.readText()), room);
  await page.locator('#room').fill('https://evil.test/room'); await page.locator('#copy-invitation').click(); await page.locator('#call-error:visible').waitFor(); assert.equal(await page.locator('#call-message').textContent(), '');
  await page.locator('#call-form button[type=submit]').click(); await page.locator('#call-error:visible').waitFor();
  assert.equal(await page.locator('.history-item').count(), 0);
  await page.locator('#open-settings').click();
  assert.equal(await page.locator('#close-settings').evaluate(el => el === document.activeElement), true);
  await page.keyboard.press('Escape'); assert.equal(await page.locator('#settings').isVisible(), false);
  assert.equal(await page.locator('#open-settings').evaluate(el => el === document.activeElement), true);
  await page.locator('#open-settings').click();
  await page.locator('.private-server summary').click(); await page.locator('#private-server').fill('http://invalid.test'); await page.locator('#add-server').click(); await page.locator('#settings-error:visible').waitFor();
  await app.evaluate(({dialog}) => { dialog.showMessageBox = async () => ({response:0}); dialog.showOpenDialog = async () => ({canceled:true,filePaths:[]}); });
  await page.locator('#private-server').fill('https://example.test'); await page.locator('#add-server').click(); await page.getByText('Добавление сервера отменено.').waitFor();
  await page.locator('#workspace summary').click(); assert.equal(await page.locator('#open-notes').isDisabled(),true);
  await page.locator('#refresh').click(); await page.locator('#choose-runtime').click();
  await app.evaluate(({dialog}) => { dialog.showMessageBox = async () => ({response:1}); });
  await page.locator('#add-server').click(); await page.getByText('Сервер выбран для новых встреч.').waitFor();
  assert.equal(await page.locator('#server').inputValue(),'example.test');
  await page.locator('#close-settings').click(); await page.reload();
  await page.waitForFunction(() => document.querySelector('#server').value === 'example.test');
  await page.locator('#create-room').click();
  assert.match(await page.locator('#room').inputValue(), /^https:\/\/example\.test\/VoiceMind-/);
  // Seed only this isolated test profile; the user's real history is never touched.
  await page.evaluate(room => localStorage.setItem('voicemind-recent-meetings-v1', JSON.stringify([
    {url:room,time:Date.now(),name:'Занятие с Сашей'},
    {url:'https://meet.ffmuc.net/weekend',time:Date.now()-86400000,name:'Планы на выходные'},
    {url:'javascript:alert(1)',time:Date.now(),name:'Corrupt'},
  ])), room);
  await page.reload(); await page.locator('.history-item').first().waitFor();
  assert.equal(await page.locator('.history-item').count(), 2);
  await page.locator('.history-item').first().click();
  assert.equal(await page.locator('#room').inputValue(),room);
  assert.equal(await page.locator('.history-item[aria-current=true]').count(),1);
  assert.equal(await page.locator('#conversation-title').textContent(),'Занятие с Сашей');
  await page.screenshot({path:path.join(root,'artifacts/product-conversation.png')});
  await page.locator('#conversation-details summary').click();
  await page.locator('#meeting-name').fill('Урок <img src=x onerror=alert(1)>'); await page.locator('#meeting-name').press('Tab');
  assert.equal(await page.locator('.history-item strong').first().textContent(),'Урок <img src=x onerror=alert(1)>');
  assert.equal(await page.locator('.history-item img').count(),0);
  await page.reload(); await page.locator('#history-search').fill('урок'); assert.equal(await page.locator('.history-item').count(),1);
  await page.locator('#history-search').fill('нет совпадений'); assert.equal(await page.locator('.history-item').count(),0);
  await page.locator('#history-search').fill(''); await page.locator('.history-item').first().click();
  await page.locator('#conversation-details summary').click(); await page.locator('#forget-meeting').click(); assert.equal(await page.locator('.history-item').count(),1);
  await page.locator('#undo-history').click(); assert.equal(await page.locator('.history-item').count(),2);
  await page.locator('#clear-history').click(); assert.equal(await page.locator('.history-item').count(),0);
  await page.locator('#undo-history').click(); assert.equal(await page.locator('.history-item').count(),2);
  await page.keyboard.press(process.platform === 'darwin' ? 'Meta+f' : 'Control+f');
  assert.equal(await page.locator('#history-search').evaluate(el => el === document.activeElement),true);
  await page.setViewportSize({width:720,height:540}); assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
  await page.locator('#open-settings').click();
  assert.equal(await page.locator('#settings').evaluate(el => el.scrollWidth <= el.clientWidth),true);
  await page.setViewportSize({width:1240,height:808});
  await page.screenshot({path:path.join(root,'artifacts/product-settings.png')});
  await page.keyboard.press('Escape');
  await page.locator('#clear-history').click(); await page.locator('#dismiss-history').click(); await page.reload();
  assert.equal(await page.locator('.history-item').count(),0);
  assert.deepEqual(errors,[]);
  console.log('PASS create, copy, invalid link, join rejection, settings focus/Escape, server validation/cancel/accept/persistence, runtime controls, history migration/rename/search/reload/delete/undo, safe text, keyboard search, 720px layout, no page errors');
 } finally { await app.close(); await fs.rm(scratch,{recursive:true,force:true}); }
})().catch(error => { console.error(error); process.exitCode=1; });
