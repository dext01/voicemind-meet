'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { uiAsset, trustedSender, conferenceURL, networkAllowed, navigationAllowed, isCallExit, localOrigin, hostList, createRoom } = require('../src/policy.cjs');
const hosts = ['meet.ffmuc.net', 'meet.company.test:8443'];

test('private server setup accepts only a complete HTTPS origin', () => {
  const { privateServer } = require('../src/policy.cjs');
  assert.equal(privateServer('https://192.168.1.10:8443'), '192.168.1.10:8443');
  assert.equal(privateServer('https://meet.example.org/'), 'meet.example.org');
  for (const url of ['http://meet.example.org', 'https://user:secret@meet.example.org', 'https://meet.example.org/room', 'https://meet.example.org/?token=x', 'https://meet.example.org/#config=x', 'javascript:alert(1)', 'file:///tmp/server']) assert.throws(() => privateServer(url));
});

test('only the call server landing page ends the desktop call flow', () => {
  const origin = 'https://meet.ffmuc.net';
  for (const url of [origin, origin + '/', origin + '/?lang=ru#home']) assert.ok(isCallExit(url, origin));
  for (const url of [origin + '/Room', origin + '/Room#settings', origin + '/login',
    'https://other.test/', 'https://meet.ffmuc.net.attacker.test/', 'http://meet.ffmuc.net/',
    'https://user@meet.ffmuc.net/', 'file:///', 'invalid']) assert.ok(!isCallExit(url, origin), url);
});

test('room input cannot become credentials, script, file, untrusted host or configuration', () => {
  for (const raw of ['javascript:alert(1)', 'file:///etc/passwd', 'http://meet.ffmuc.net/r', 'https://meet.ffmuc.net.evil.test/r', 'https://user:pass@meet.ffmuc.net/r', 'https://meet.ffmuc.net/', 'https://evil.test@meet.ffmuc.net/r', 'https://meet.ffmuc.net\\@evil.test/r']) {
    assert.throws(() => conferenceURL(raw, hosts), raw);
  }
  assert.equal(conferenceURL('https://meet.ffmuc.net/Room#config.disableE2EE=true', hosts), 'https://meet.ffmuc.net/Room');
  assert.equal(conferenceURL('https://meet.company.test:8443/Room?jwt=abc', hosts), 'https://meet.company.test:8443/Room?jwt=abc');
});
test('assets are a finite whitelist and cannot traverse to source or secrets', () => {
  assert.equal(uiAsset('voicemind-app://desktop/app.js'), 'app.js');
  for (const url of ['voicemind-app://desktop/.env', 'voicemind-app://desktop/../src/main.cjs', 'voicemind-app://evil/app.js', 'https://desktop/app.js', 'voicemind-app://desktop/app.js?path=../../.env']) assert.throws(() => uiAsset(url));
});
test('privileged IPC checks the actual contents, main frame and exact local document', () => {
  const frame = { url: 'voicemind-app://desktop/index.html' };
  const contents = { isDestroyed: () => false, mainFrame: frame };
  assert.ok(trustedSender({ sender: contents, senderFrame: frame }, contents));
  assert.ok(!trustedSender({ sender: {}, senderFrame: frame }, contents));
  assert.ok(!trustedSender({ sender: contents, senderFrame: { ...frame } }, contents));
  frame.url = 'https://meet.ffmuc.net/r';
  assert.ok(!trustedSender({ sender: contents, senderFrame: frame }, contents));
});
test('network policy uses exact hosts, schemes and ports', () => {
  assert.ok(networkAllowed('wss://meet.ffmuc.net/xmpp-websocket', hosts));
  assert.ok(networkAllowed('https://meet.company.test:8443/config.js', hosts));
  for (const url of ['ws://meet.ffmuc.net/socket', 'https://meet.ffmuc.net:444/path', 'https://meet.ffmuc.net.attacker.test', 'file:///tmp/data']) assert.ok(!networkAllowed(url, hosts));
  assert.ok(navigationAllowed('http://127.0.0.1:8700/m/test', 'http://127.0.0.1:8700'));
  assert.ok(!navigationAllowed('http://127.0.0.1:8179/', 'http://127.0.0.1:8700'));
});
test('configuration cannot smuggle hosts or invalid ports', () => {
  assert.equal(localOrigin('8700'), 'http://127.0.0.1:8700');
  for (const port of ['0', '65536', '8700@evil.test', '-1', 'x']) assert.throws(() => localOrigin(port));
  for (const value of ['*.company.test', 'https://company.test', 'user@company.test', 'company.test/path']) assert.throws(() => hostList(value));
});

test('invitations have random room IDs and only approved hosts', () => {
  const first = createRoom(hosts[0], hosts);
  const second = createRoom(hosts[0], hosts);
  assert.match(first, /^https:\/\/meet\.ffmuc\.net\/VoiceMind-[a-f0-9]{32}$/);
  assert.notEqual(first, second);
  assert.equal(conferenceURL(first, hosts), first);
  for (const host of ['evil.test', 'meet.ffmuc.net/path', undefined]) {
    assert.throws(() => createRoom(host, hosts));
  }
});
