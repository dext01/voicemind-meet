'use strict';
// Runs only inside the two-peer test on loopback. The shared pixels are synthetic.
// Replace the physical screen selection, OS consent UI and native input sink.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
module.exports = async function exerciseClassroom({ applications, calls, windows, scratch }) {
  const [teacher, student] = calls;
  await applications[0].evaluate(({app, dialog, systemPreferences}) => {
    const load = process.getBuiltinModule('node:module').createRequire(app.getAppPath() + '/src/main.cjs');
    const {LessonControl} = load('./lesson-control.cjs');
    const original = LessonControl.prototype.receive;
    globalThis.vmInput = [];
    const source = { id:'screen:123:0', bounds:{x:0,y:0,width:640,height:480} };
    systemPreferences.isTrustedAccessibilityClient = () => true;
    const revoke = LessonControl.prototype.revoke;
    LessonControl.prototype.revoke = function() {
      const active = Boolean(this.grant); revoke.call(this);
      if (active) globalThis.vmRevokedAt = Date.now();
    };
    LessonControl.prototype.receive = function(peer,msg) {
      this.source = this.remote.source = () => source;
      this.remote.robot = new Proxy({}, {get:(_,method) => (...args) => globalThis.vmInput.push([method,...args])});
      return original.call(this,peer,msg);
    };
  });
  await teacher.evaluate(() => {
    navigator.mediaDevices.getDisplayMedia = async () => {
      const canvas = document.createElement('canvas'); canvas.width=640; canvas.height=480;
      const ctx=canvas.getContext('2d');
      setInterval(() => {ctx.fillStyle='#234';ctx.fillRect(0,0,640,480);ctx.fillStyle='white';ctx.fillText(String(Date.now()),30,40);},80);
      return canvas.captureStream(12);
    };
  });
  await windows[0].locator('#share').click();
  const request = student.locator('#vm-lesson-panel button');
  await request.waitFor({state:'visible',timeout:30000});
  await request.evaluate(b=>b.addEventListener('click',()=>{window.vmClickAt=Date.now();},{capture:true,once:true}));
  const nextConsent = applications[0].waitForEvent('window', {timeout:12000});
  await request.click();
  const consent = await nextConsent; await consent.waitForURL('**/consent.html');
  assert.ok(consent);
  await applications[0].evaluate(() => { globalThis.vmDialogAt = Date.now(); });
  await consent.locator('#ttl').fill('180');
  await consent.locator('#allow').click();
  await student.waitForFunction(() => document.querySelector('#vm-lesson-panel button')?.textContent === 'Завершить управление',undefined,{timeout:12000});
  const overlay = student.locator('[tabindex="0"]').filter({has:student.locator(':scope > video')}).last();
  await overlay.locator('video').evaluate(v => v.play());
  await overlay.click({position:{x:300,y:200}}); await overlay.press('a');
  await new Promise(r=>setTimeout(r,350));
  const events = await applications[0].evaluate(() => globalThis.vmInput);
  assert.ok(events.some(e=>e[0]==='keyToggle' && e[1]==='a' && e[2]==='down'), JSON.stringify(events));
  assert.ok(events.some(e=>e[0]==='mouseToggle' && e[1]==='down'));
  const bar = applications[0].windows().find(w=>w.url().includes('/access.html'));
  assert.ok(bar);
  await bar.locator('#stop').evaluate(b=>b.addEventListener('click',()=>{console.info('vm-test-revoke', Date.now());},{capture:true,once:true}));
  const clickAt = bar.waitForEvent('console', { predicate: m=>m.text().startsWith('vm-test-revoke ') }).then(m=>Number(m.text().split(' ')[1]));
  await bar.locator('#stop').click();
  await student.getByText('Доступ отозван',{exact:false}).waitFor();
  const home = applications[0].windows().find(w=>w.url().endsWith('/index.html'));
  await home.locator('#lesson-book summary').click(); await home.locator('#lesson-topic').fill('Дроби');
  await home.locator('#lesson-outcome').fill('Сложили две дроби'); await home.locator('#lesson-homework').fill('Решить № 12');
  await home.locator('#lesson-save').click(); await home.getByText('Сохранено на этом компьютере',{exact:true}).waitFor();
  await home.reload(); await home.locator('#lesson-book summary').click();
  await home.getByText('Сохранено на этом компьютере',{exact:true}).waitFor();
  assert.equal(await home.locator('#lesson-homework').inputValue(),'Решить № 12');
  const file = path.join(scratch,'lesson.txt');
  await applications[0].evaluate(({dialog},filePath)=>{dialog.showSaveDialog=async()=>({filePath,canceled:false});},file);
  await home.locator('#lesson-export').click(); await home.getByText('Копия сохранена.',{exact:false}).waitFor();
  assert.match(await fs.readFile(file,'utf8'),/Домашнее задание\nРешить № 12/);
  const requestToDialogMs = await applications[0].evaluate(()=>globalThis.vmDialogAt) - await student.evaluate(()=>window.vmClickAt);
  const revokeMs = await applications[0].evaluate(()=>globalThis.vmRevokedAt) - await clickAt;
  const limit = require('../config/mvp.json').ui_ack_timeout_seconds * 1000;
  assert.ok(requestToDialogMs >= 0 && requestToDialogMs <= limit, 'request latency ' + requestToDialogMs);
  assert.ok(revokeMs >= 0 && revokeMs <= limit, 'revoke latency ' + revokeMs);
  // Stop only teacher-to-student control advertisements; audio and video continue.
  // The student must leave input mode without receiving a revoke message.
  const nextConsentAgain = applications[0].waitForEvent('window', {timeout:12000});
  await request.click();
  const consentAgain = await nextConsentAgain; await consentAgain.waitForURL('**/consent.html');
  await consentAgain.locator('#allow').click();
  await student.getByRole('button',{name:'Завершить управление'}).waitFor();
  await teacher.evaluate(() => {
    const room = window.APP.conference._room;
    const send = room.sendEndpointMessage.bind(room);
    room.sendEndpointMessage = (id, msg) => msg?.vmLesson && msg.kind === 'offer' ? undefined : send(id,msg);
  });
  await student.waitForFunction(() => {
    const button = document.querySelector('#vm-lesson-panel button');
    return button.disabled && button.textContent === 'Попросить управление';
  }, undefined, {timeout:9000});
  assert.equal(await overlay.count(),0);
  await windows[0].locator('#share').click();
  return {requestToDialogMs, revokeMs, oneWayControlLossRecovered:true};
};
