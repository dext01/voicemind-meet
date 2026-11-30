'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const { randomUUID } = require('node:crypto');

test('student input closes at the local deadline even if revoke is lost', () => {
  let now = 1000;
  const listeners = {}, sent = [], nodes = [];
  function element(tag) {
    const e = { tag, style:{}, children:[], textContent:'', append(...xs) { this.children.push(...xs); },
      setAttribute(){}, remove(){this.removed=true;}, focus(){}, getBoundingClientRect(){return {width:100,height:100,left:0,top:0};} };
    nodes.push(e); return e;
  }
  const track = {getType:()=> 'video', getVideoType:()=> 'desktop', isMuted:()=>false, getTrack:()=>({})};
  const peer = {getId:()=> 'teacher', getTracks:()=>[track], getDisplayName:()=> 'Teacher'};
  const room = {isJoined:()=>true, getParticipants:()=>[peer], getLocalTracks:()=>[], on:(name,fn)=>{listeners[name]=fn;}, sendEndpointMessage:(id,msg)=>sent.push(msg)};
  const window = { APP:{conference:{_room:room},store:{getState:()=>({'features/base/settings':{}})}} };
  const context = {window, document:{createElement:element,body:element('body')}, crypto:{randomUUID},
    Date:class extends Date { static now(){return now;} }, performance:{now:()=>now}, MediaStream:class {}};
  vm.runInNewContext(fs.readFileSync(require.resolve('../src/classroom-page.js'),'utf8'),context);
  const poll=()=>window.vmLesson.poll('student-session',false);
  poll();
  listeners['conference.endpoint_message_received'](peer,{vmLesson:1,kind:'offer',sessionId:'teacher-session'});
  poll();
  const button = nodes.find(e=>e.tag==='button'); button.onclick();
  const request=sent.find(x=>x.kind==='request');
  listeners['conference.endpoint_message_received'](peer,{vmLesson:1,kind:'granted',sessionId:'teacher-session',requestId:request.requestId,grantId:'grant',expiresAt:9999999,ttlSeconds:300});
  listeners['conference.endpoint_message_received'](peer,{vmLesson:1,kind:'synced',sessionId:'teacher-session',grantId:'grant',sequence:1,remainingMs:300000});
  assert.equal(button.textContent,'Завершить управление');
  now += 300000;
  listeners['conference.endpoint_message_received'](peer,{vmLesson:1,kind:'offer',sessionId:'teacher-session'});
  poll();
  assert.equal(button.textContent,'Попросить управление');
  assert.equal(sent.at(-1).kind,'release');
  assert.ok(nodes.some(e=>e.tag==='div' && e.removed));
});

test('consent form accepts only whole seconds between 1 and 300', async () => {
  const elements = Object.fromEntries(['ttl','details','deny','allow','error'].map(name => [name,{value:'',textContent:''}]));
  const decisions = [];
  const context = {document:{querySelector:selector=>elements[selector.slice(1)]},
    window:{consent:{details:async()=> 'Teacher', decide:value=>decisions.push(value)}}};
  vm.runInNewContext(fs.readFileSync(require.resolve('../ui/consent.js'),'utf8'), context);
  for (const value of ['', '0', '301', '1.5']) {
    elements.ttl.value=value; elements.allow.onclick();
    assert.equal(decisions.length,0);
  }
  for (const value of ['1','300']) {
    elements.ttl.value=value; elements.allow.onclick();
  }
  elements.deny.onclick();
  assert.deepEqual(decisions,[1,300,null]);
  await Promise.resolve(); assert.equal(elements.details.textContent,'Teacher');
});
