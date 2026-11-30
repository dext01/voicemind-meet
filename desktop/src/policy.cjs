'use strict';
const { URL } = require('node:url');
const { randomBytes } = require('node:crypto');
const APP_ORIGIN = 'voicemind-app://desktop';
const ASSETS = new Set(['/index.html', '/access.html', '/consent.html', '/consent.js', '/consent.css', '/access.js', '/lesson.js', '/app.js', '/history.js', '/style.css', '/icon.svg', '/call.html', '/call.js', '/call.css', '/picker.html', '/picker.js', '/picker.css']);

function uiAsset(raw) {
  const u = new URL(raw);
  if (u.protocol !== 'voicemind-app:' || u.host !== 'desktop' || u.username || u.password || u.search || !ASSETS.has(u.pathname)) throw new Error('Unknown application asset');
  return u.pathname.slice(1);
}
function trustedSender(event, contents) {
  return Boolean(contents && !contents.isDestroyed() && event.sender === contents &&
    event.senderFrame === contents.mainFrame && event.senderFrame.url === APP_ORIGIN + '/index.html');
}
function authority(raw) {
  if (typeof raw !== 'string' || !raw || raw.length > 253 || !/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::\d{1,5})?$/i.test(raw)) throw new Error('Invalid server hostname');
  const u = new URL('https://' + raw);
  if (u.host !== raw.toLowerCase() || u.hostname === 'localhost' || !u.hostname.includes('.')) throw new Error('Use an explicit HTTPS server hostname');
  return u.host;
}
function hostList(value, fallback = []) {
  return value ? value.split(',').map(h => authority(h.trim())) : fallback;
}
function conferenceURL(raw, allowed) {
  if (typeof raw !== 'string' || raw.length > 1500) throw new Error('Вставьте ссылку на комнату Jitsi');
  let u;
  try { u = new URL(raw.trim()); } catch { throw new Error('Нужна полная ссылка https://сервер/комната'); }
  if (u.protocol !== 'https:' || u.username || u.password || !allowed.includes(u.host.toLowerCase()) || u.pathname === '/' || /[\\\x00-\x20]/.test(raw.trim())) throw new Error('Комната должна находиться на разрешённом HTTPS-сервере');
  // Advanced room config can weaken the call; the user supplies a room, not executable settings.
  u.hash = '';
  return u.href;
}
function createRoom(host, allowed) {
  if (!allowed.includes(host)) throw new Error('Выберите разрешённый сервер');
  return conferenceURL(`https://${host}/VoiceMind-${randomBytes(16).toString('hex')}`, allowed);
}
function networkAllowed(raw, hosts) {
  try {
    const u = new URL(raw);
    return ['https:', 'wss:'].includes(u.protocol) && !u.username && !u.password && hosts.includes(u.host.toLowerCase());
  } catch { return false; }
}
function navigationAllowed(raw, origin) {
  try { const u = new URL(raw); return u.origin === origin && !u.username && !u.password; } catch { return false; }
}
function isCallExit(raw, origin) {
  try { return navigationAllowed(raw, origin) && new URL(raw).pathname === '/'; } catch { return false; }
}
function privateServer(raw) {
  if (typeof raw !== 'string' || raw.length > 300) throw new Error('Нужен HTTPS-адрес сервера');
  const u = new URL(raw);
  if (u.protocol !== 'https:' || u.username || u.password || u.pathname !== '/' || u.search || u.hash) throw new Error('Укажите HTTPS-адрес без комнаты и параметров');
  return authority(u.host);
}
function localOrigin(port) {
  if (!/^\d{1,5}$/.test(String(port)) || Number(port) < 1 || Number(port) > 65535) throw new Error('Некорректный локальный порт');
  return `http://127.0.0.1:${Number(port)}`;
}
module.exports = { APP_ORIGIN, uiAsset, trustedSender, hostList, conferenceURL, createRoom, networkAllowed, navigationAllowed, isCallExit, privateServer, localOrigin };
