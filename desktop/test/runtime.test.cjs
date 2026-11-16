'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const { configuration, request, Runtime } = require('../src/runtime.cjs');

async function fixture(t) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'vm-desktop-test-'));
  for (const dir of ['scripts', 'meetbot']) await fs.mkdir(path.join(root, dir));
  await fs.writeFile(path.join(root, 'scripts/pilot.py'), ''); await fs.writeFile(path.join(root, 'meetbot/server.py'), '');
  await fs.writeFile(path.join(root, '.env'), 'VM_HOST=127.0.0.1\nVM_PORT=8700\nVM_PASSWORD=private-test\n', { mode: 0o600 });
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  return root;
}
async function listen(t, handler) {
  const server = http.createServer(handler);
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  return { origin: 'http://127.0.0.1:' + server.address().port, password: 'private-test' };
}
test('reads a private local runtime without interpreting shell syntax', async t => {
  const root = await fixture(t);
  await fs.appendFile(path.join(root, '.env'), 'VM_DEPLOYMENT_NAME=$(touch /tmp/not-executed)\n');
  const cfg = await configuration(root);
  assert.equal(cfg.origin, 'http://127.0.0.1:8700'); assert.equal(cfg.password, 'private-test');
  await fs.appendFile(path.join(root, '.env'), 'VM_HOST=0.0.0.0\n');
  await assert.rejects(configuration(root), /этом компьютере/);
});
test('does not accept world-readable configuration', { skip: process.platform === 'win32' }, async t => {
  const root = await fixture(t); await fs.chmod(path.join(root, '.env'), 0o644);
  await assert.rejects(configuration(root), /только владельцу/);
});
test('local transport never follows a redirect carrying the runtime password', async t => {
  let calls = 0;
  const cfg = await listen(t, (_req, res) => { calls++; res.writeHead(302, { Location: 'https://evil.test/' }); res.end(); });
  await assert.rejects(request(cfg, '/api/session'), /302/); assert.equal(calls, 1);
  await assert.rejects(request(cfg, 'https://evil.test/'), /Unsupported/);
});
test('renderer status excludes password and session tokens', async t => {
  const root = await fixture(t);
  const cfg = await listen(t, (req, res) => {
    assert.equal(req.headers.authorization, 'Basic ' + Buffer.from('desktop:private-test').toString('base64'));
    res.setHeader('content-type', 'application/json');
    res.end(JSON.stringify(req.url === '/api/session' ? { role: 'editor', workspace: 'Test', local_inference: true } :
      { status: 'ok', whisper: true, llm: true, browser: true, live: 0, joining: 0, processing: 0, features: [] }));
  });
  await fs.appendFile(path.join(root, '.env'), 'VM_PORT=' + new URL(cfg.origin).port + '\n');
  const runtime = new Runtime(root); const result = await runtime.status();
  assert.equal(result.ready, true); assert.ok(!JSON.stringify(result).includes('private-test'));
  assert.equal(result.capture, 'not-integrated'); assert.equal(result.encryption, 'not-verified');
});
test('rejects oversized local responses rather than accumulating arbitrary data', async t => {
  const cfg = await listen(t, (_req, res) => { res.end('x'.repeat(2 * 1024 * 1024)); });
  await assert.rejects(request(cfg, '/api/health'), /too large|aborted/);
});

test('desktop refuses notes access when backend uses remote or unknown inference', async t => {
  const root = await fixture(t); let ticketCalls = 0;
  const cfg = await listen(t, (req, res) => {
    if (req.url === '/api/admin/launch-ticket') ticketCalls++;
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(req.url === '/api/session' ? { role: 'editor', local_inference: false } :
      { status: 'ok', features: [], whisper: true, llm: true, live: 0, joining: 0, processing: 0 }));
  });
  await fs.appendFile(path.join(root, '.env'), 'VM_PORT=' + new URL(cfg.origin).port + '\n');
  const runtime = new Runtime(root); const result = await runtime.status();
  assert.equal(result.ready, false); assert.equal(result.notes_available, false);
  await assert.rejects(runtime.notesURL(), /локальную обработку/); assert.equal(ticketCalls, 0);
});

test('call configuration needs no AI requests and never exposes credentials', async t => {
  const root = await fixture(t); let requests = 0;
  const cfg = await listen(t, (_req, res) => { requests++; res.end('{}'); });
  await fs.appendFile(path.join(root, '.env'), `VM_PORT=${new URL(cfg.origin).port}\nVM_ALLOWED_HOSTS=private.example.test\nVM_RESOURCE_HOSTS=cdn.example.test\n`);
  const result = await new Runtime(root).callConfiguration();
  assert.deepEqual(result, { hosts: ['private.example.test'], resources: ['cdn.example.test'] });
  assert.equal(requests, 0);
  assert.equal(JSON.stringify(result).includes('private-test'), false);
});

test('calls use safe defaults if optional AI configuration is absent or invalid', async t => {
  const root = await fixture(t); const runtime = new Runtime(root);
  await fs.appendFile(path.join(root, '.env'), 'VM_ALLOWED_HOSTS=previous.example.test\n');
  assert.deepEqual((await runtime.callConfiguration()).hosts, ['previous.example.test']);
  await fs.appendFile(path.join(root, '.env'), 'VM_HOST=0.0.0.0\n');
  assert.deepEqual(await runtime.callConfiguration(), { hosts: ['meet.ffmuc.net', 'meet.jit.si'], resources: ['web-cdn.jitsi.net'] });
  await fs.unlink(path.join(root, '.env'));
  assert.deepEqual((await runtime.callConfiguration()).hosts, ['meet.ffmuc.net', 'meet.jit.si']);
});

test('local request deadline applies even while a backend trickles response bytes', async t => {
  const cfg = await listen(t, (_req, res) => {
    res.write('[');
    const timer = setInterval(() => res.write(' '), 10);
    const finish = setTimeout(() => { clearInterval(timer); res.end(']'); }, 250);
    res.once('close', () => { clearInterval(timer); clearTimeout(finish); });
  });
  await assert.rejects(request(cfg, '/api/health', 'GET', 50), /не отвечает/);
});
