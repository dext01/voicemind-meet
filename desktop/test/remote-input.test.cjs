'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { RemoteInput, validEvent } = require('../src/remote-input.cjs');
function fixture(consent = async () => 300) {
  const events = []; let now = 10000;
  let source = { id: 'screen:1:0', bounds: { x: -100, y: 20, width: 200, height: 100 } };
  const robot = Object.fromEntries(['moveMouse','dragMouse','mouseToggle','mouseClick','keyToggle','scrollMouse'].map(name => [name, (...args) => events.push([name, ...args])]));
  const remote = new RemoteInput({ robot, consent, source: () => source, now: () => now });
  remote.heartbeat(true);
  return { remote, events, expire: () => { now += 5000; }, changeSource: () => { source = { ...source }; } };
}
test('remote input requires active sharing and explicit consent', async () => {
  const { remote, events } = fixture(async () => false);
  assert.ok((await remote.start('screen:2')).error);
  assert.ok((await remote.start('screen:1:0')).error);
  remote.event({ type: 'keydown', key: 'a' }); assert.deepEqual(events, []);
});
test('revoking during pending consent cannot reactivate control', async () => {
  let allow; const { remote } = fixture(() => new Promise(resolve => { allow = resolve; }));
  const pending = remote.start('screen:1:0'); remote.stop(); allow(300);
  assert.ok((await pending).error); assert.equal(remote.active, false);
});
test('coordinates stay on selected display and invalid input is ignored', async () => {
  const { remote, events } = fixture(); await remote.start('screen:1:0');
  remote.event({ type: 'mousemove', x: 1, y: 0 });
  assert.deepEqual(events, [['moveMouse', 99, 20]]);
  for (const event of [{ type: 'mousemove', x: 2, y: 0 }, { type: 'mousemove', x: NaN, y: 0 }, { type: 'keydown', key: 'a', modifiers: ['bad'] }, { type: 'mousescroll', x: 1e9, y: 0 }, { type: 'mousedown', button: 'bad' }, { type: 'exec', command: 'test' }]) {
    assert.equal(validEvent(event), false); remote.event(event);
  }
  assert.equal(events.length, 1);
});
test('revocation releases held keys and buttons, then ignores further input', async () => {
  const { remote, events } = fixture(); await remote.start('screen:1:0');
  remote.event({ type: 'keydown', key: 'a', modifiers: ['shift'] }); remote.event({ type: 'mousedown' });
  remote.stop(); const count = events.length;
  assert.ok(events.some(e => e[0] === 'keyToggle' && e[1] === 'a' && e[2] === 'up'));
  assert.ok(events.some(e => e[0] === 'keyToggle' && e[1] === 'shift' && e[2] === 'up'));
  assert.ok(events.some(e => e[0] === 'mouseToggle' && e[1] === 'up'));
  remote.event({ type: 'keydown', key: 'b' }); assert.equal(events.length, count);
});
test('lost heartbeat, changed source, or stopped sharing blocks input', async () => {
  for (const action of ['expire', 'changeSource', 'stop']) {
    const f = fixture(); await f.remote.start('screen:1:0');
    if (action === 'stop') f.remote.heartbeat(false); else f[action]();
    f.remote.event({ type: 'keydown', key: 'x' }); assert.deepEqual(f.events, []);
  }
});

test('event result reflects validation, execution, and rate limit', async () => {
  const f = fixture(); await f.remote.start('screen:1:0');
  assert.equal(f.remote.event({type:'keydown',key:'a'}), true);
  assert.equal(f.remote.event({type:'exec'}), false);
  for (let i=0; i<299; i++) assert.equal(f.remote.event({type:'mousemove',x:0,y:0}), true);
  assert.equal(f.remote.event({type:'mousemove',x:0,y:0}), false);
  assert.equal(f.remote.active, false);
});
