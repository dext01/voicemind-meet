'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { randomUUID } = require('node:crypto');
const { Lessons, lessonText } = require('../src/lessons.cjs');
const { LessonControl } = require('../src/lesson-control.cjs');

test('a lesson survives restart, rejects stale revisions and deletes notes with the lesson', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-lessons-'));
  t.after(() => fs.rm(dir, { recursive:true, force:true }));
  const db = new Lessons(dir), original = await db.create();
  const data = { id: original.id, revision:0, topic:'Дроби', outcome:'Сложение', homework:'№ 12' };
  await db.transition(original.id, 'active');
  const writes = await Promise.allSettled([db.save(data),db.save(data)]);
  assert.deepEqual(writes.map(r => r.status), ['fulfilled','rejected']);
  await db.transition(original.id, 'ended');
  const saved = await new Lessons(dir).read(original.id);
  assert.equal(saved.revision,1); assert.equal(saved.status,'ended'); assert.ok(saved.startedAt <= saved.endedAt);
  assert.match(lessonText(saved), /Домашнее задание\n№ 12/);
  await assert.rejects(db.save({...data, revision:1, outcome:'а'.repeat(50000)}));
  await assert.rejects(db.read('../secret'));
  await db.remove(saved.id); assert.deepEqual(await db.list(), []);
});

function controller() {
  let now = 1000;
  const entered = [], sent = [];
  const remote = { start: async () => { remote.active=true; return { result:true }; }, heartbeat(){}, tick(){}, stop(){remote.active=false;}, event:e => entered.push(e) };
  const c = new LessonControl({ remote, source:() => ({id:'screen:1:0'}), now:() => now, notify(){}, send:(p,m) => sent.push(m) });
  c.update('student', true);
  return { c, remote, entered, sent, advance:n => {now+=n;} };
}
test('events must match the transport peer, call, grant, increasing sequence and expiry', async () => {
  const { c, entered, sent, advance } = controller();
  const request = {kind:'request', sessionId:c.sessionId, requestId:randomUUID()};
  await c.receive('student',request); await c.receive('student',request);
  assert.equal(sent.length,1);
  const packet = {...sent[0],kind:'input', sequence:1,event:{type:'mousemove',x:0,y:1}};
  await c.receive('other',packet); await c.receive('student',{...packet,sessionId:randomUUID()});
  await c.receive('student',{...packet,grantId:randomUUID()}); await c.receive('student',packet); await c.receive('student',packet);
  assert.deepEqual(entered,[packet.event]);
  advance(300000); c.grant.lastPeerBeat += 300000;
  await c.receive('student',{...packet,sequence:2}); assert.equal(c.grant,null); assert.equal(entered.length,1);
});
test('disconnect, missing peer heartbeat and local revoke invalidate outstanding input', async () => {
  for (const action of ['peer','timeout','manual']) {
    const { c, entered,sent,advance } = controller();
    await c.receive('student',{kind:'request', sessionId:c.sessionId,requestId:randomUUID()});
    if(action==='peer') c.update(null,false);
    if(action==='manual') c.revoke();
    if(action==='timeout') {advance(4001);c.tick();}
    await c.receive('student',{...sent[0],kind:'input',sequence:1,event:{}});
    assert.equal(c.grant,null); assert.deepEqual(entered,[]);
  }
});

test('damaged lesson files do not break startup or hide healthy lessons', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-damaged-lessons-'));
  t.after(() => fs.rm(dir, {recursive:true, force:true}));
  const db = new Lessons(dir), good = await db.create();
  for (const bad of [null, 7, { ...good, participants:[null] }, { ...good, homework:[] }]) {
    const id = randomUUID();
    await fs.writeFile(path.join(dir, id + '.json'), JSON.stringify(bad && typeof bad === 'object' ? {...bad,id} : bad));
  }
  assert.deepEqual((await db.list()).map(item => item.id), [good.id]);
});
