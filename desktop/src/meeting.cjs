'use strict';
const { BrowserWindow, session, net, ipcMain, dialog, desktopCapturer, screen, systemPreferences, globalShortcut, powerMonitor } = require('electron');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { randomUUID } = require('node:crypto');
const { APP_ORIGIN, uiAsset, networkAllowed, navigationAllowed } = require('./policy.cjs');
const { RemoteInput } = require('./remote-input.cjs');
const { LessonControl } = require('./lesson-control.cjs');
const pageAgent = require('node:fs').readFileSync(path.join(__dirname, 'classroom-page.js'), 'utf8');
const CALL_URL = APP_ORIGIN + '/call.html';
const PICKER_URL = APP_ORIGIN + '/picker.html';
function localUI(ses, origin) {
  ses.protocol.handle('voicemind-app', async request => {
    try {
      if (request.method !== 'GET') return new Response('', { status: 405 });
      const asset = uiAsset(request.url);
      const response = await net.fetch(pathToFileURL(path.join(__dirname, '../ui', asset)).href);
      const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' }[path.extname(asset)];
      const csp = `default-src 'none'; script-src 'self' ${origin || ''}; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src ${origin || "'none'"}; connect-src 'none'; base-uri 'none'; form-action 'none'`;
      return new Response(response.body, { headers: { 'Content-Type': mime, 'Content-Security-Policy': csp, 'X-Content-Type-Options': 'nosniff' } });
    } catch { return new Response('Not found', { status: 404 }); }
  });
}
function isSender(event, window, url) {
  return Boolean(window && !window.isDestroyed() && event.sender === window.webContents && event.senderFrame === window.webContents.mainFrame && event.senderFrame.url === url);
}
async function createMeeting({ room, hosts, secureWindow, returnHome, testMode, embedded = true, isQuitting = () => false, onJoined = () => {}, onParticipants = () => {}, isOrganizer }) {
  const origin = new URL(room).origin;
  const ses = session.fromPartition('vm-call-' + randomUUID());
  localUI(ses, origin);
  ses.webRequest.onBeforeRequest((details, callback) => callback({ cancel: !(details.url.startsWith(APP_ORIGIN + '/') || networkAllowed(details.url, hosts)) }));
  const initialURL = embedded ? CALL_URL : room + '#config.testing.electronUseGetDisplayMedia=true';
  const window = secureWindow({ title: 'Звонок — VoiceMind Meet', webPreferences: { session: ses, ...(embedded ? { preload: path.join(__dirname, '../build/call-preload.cjs') } : {}) } });
  window.once('ready-to-show', () => window.show());
  const wc = window.webContents;
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  const navigate = (event, url) => {
    if (!embedded && navigationAllowed(url, origin)) {
      if (new URL(url).pathname === '/') { event.preventDefault(); window.close(); }
      return;
    }
    if (event.isMainFrame !== false && url !== CALL_URL) event.preventDefault();
  };
  wc.on('will-navigate', navigate); wc.on('will-redirect', navigate);
  wc.on('did-navigate-in-page', (_event, url, main) => { if (!embedded && main && navigationAllowed(url, origin) && new URL(url).pathname === '/') window.close(); });
  if (!embedded) wc.on('dom-ready', () => {
    wc.executeJavaScript(`(() => { let attempts = 0; const timer = setInterval(() => { const s = window.APP?.store; if (s?.getState()['features/base/settings']) { s.dispatch({ type: 'SETTINGS_UPDATED', settings: { localFlipX: false } }); clearInterval(timer); } else if (++attempts >= 120) clearInterval(timer); }, 250); })()`).catch(() => {});
  });
  wc.on('will-frame-navigate', event => {
    if (!event.isMainFrame && !navigationAllowed(event.url, origin)) event.preventDefault();
  });
  wc.on('will-attach-webview', event => event.preventDefault());
  window.on('page-title-updated', event => event.preventDefault());
  ses.on('will-download', event => event.preventDefault());
  let mediaAllowed = false, mediaPending = false, picker, selected, closing = false;
  let robot, accessWindow, accessURL, currentFrame, peerName = '', joined = false, cancelConsent;
  const consentURL = APP_ORIGIN + '/consent.html';
  function askConsent() {
    return new Promise(resolve => {
      const prompt = new BrowserWindow({ parent: window, modal: true, width: 520, height: 400, resizable: false, show: false,
        webPreferences: { session: ses, sandbox: true, contextIsolation: true, nodeIntegration: false, preload: path.join(__dirname, 'consent-preload.cjs') } });
      let settled = false;
      const finish = value => {
        if (settled) return; settled = true; clearTimeout(deadline);
        ipcMain.removeHandler('vm:consent-details'); ipcMain.removeListener('vm:consent-decision', decision);
        cancelConsent = null; if (!prompt.isDestroyed()) prompt.destroy(); resolve(value);
      };
      const decision = (event, value) => {
        if (!isSender(event, prompt, consentURL)) return;
        if (value === null || (Number.isInteger(value) && value >= 1 && value <= require('../config/mvp.json').max_grant_ttl_seconds)) finish(value);
      };
      const deadline = setTimeout(() => finish(null), 30000);
      cancelConsent = () => finish(null);
      ipcMain.handle('vm:consent-details', event => isSender(event, prompt, consentURL) ? `Участник «${peerName || 'Ученик'}». Сервер ${origin}. Отзыв — ${shortcut} или кнопка «Отозвать доступ».` : '');
      ipcMain.on('vm:consent-decision', decision);
      prompt.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      prompt.webContents.on('will-navigate', event => event.preventDefault());
      prompt.once('closed', () => finish(null));
      prompt.loadURL(consentURL).then(() => { if (!prompt.isDestroyed()) prompt.show(); }).catch(() => finish(null));
    });
  }
  // Loading the native module does not grant Accessibility or generate input.
  try { robot = require('@jitsi/robotjs'); } catch { robot = null; }
  const remote = new RemoteInput({
    robot, source: () => selected,
    point: p => process.platform === 'win32' ? screen.dipToScreenPoint(p) : p,
    changed: active => { if (!window.isDestroyed()) window.setTitle(active ? 'УПРАВЛЕНИЕ РАЗРЕШЕНО — Ctrl/Cmd + Shift + Esc' : 'Звонок — VoiceMind Meet'); },
    consent: async () => {
      if (!robot || closing) return false;
      if (process.platform === 'darwin' && !systemPreferences.isTrustedAccessibilityClient(false)) {
        await dialog.showMessageBox(window, { message: 'Для управления нужно разрешение macOS', detail: 'Разрешите VoiceMind Meet в Системных настройках → Конфиденциальность и безопасность → Универсальный доступ, затем повторите запрос.', buttons: ['Понятно'] });
        return false;
      }
      if (!shortcutRegistered) return false;
      return askConsent();
    }
  });
  remote.cancelConsent = () => cancelConsent?.();
  const control = new LessonControl({
    remote, source: () => selected, allowControl: isOrganizer,
    send: (peer, msg) => {
      if (!closing && currentFrame && !currentFrame.detached && peer) currentFrame.executeJavaScript(
        'window.vmLesson?.send(' + JSON.stringify(peer) + ',' + JSON.stringify(msg) + ')'
      ).catch(() => {});
    },
    notify: expiresAt => {
      if (!expiresAt) { if (accessWindow && !accessWindow.isDestroyed()) accessWindow.destroy(); return; }
      accessURL = APP_ORIGIN + '/access.html#' + expiresAt;
      const bar = accessWindow = new BrowserWindow({ width: 440, height: 64, resizable: false,
        frame: false, alwaysOnTop: true, show: false, skipTaskbar: true,
        webPreferences: { session: ses, sandbox: true, contextIsolation: true, preload: path.join(__dirname,'access-preload.cjs') } });
      bar.webContents.setWindowOpenHandler(() => ({action:'deny'}));
      bar.webContents.on('will-navigate', e => e.preventDefault());
      bar.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
      bar.once('closed', () => { if (accessWindow === bar) { accessWindow = null; if (control.grant) control.revoke(); } });
      bar.loadURL(accessURL).then(() => { if (!bar.isDestroyed()) bar.showInactive(); }).catch(() => control.revoke());
    }
  });
  const revoke = () => control.revoke();
  let shortcut = 'CommandOrControl+Shift+Escape';
  let shortcutRegistered = globalShortcut.register(shortcut, revoke);
  if (!shortcutRegistered) { shortcut = 'CommandOrControl+Alt+Shift+F12'; shortcutRegistered = globalShortcut.register(shortcut, revoke); }
  const stopAccess = event => { if (isSender(event, accessWindow, accessURL)) revoke(); };
  ipcMain.on('vm:access-stop', stopAccess);
  const localId = randomUUID(), maxParticipants = require('../config/mvp.json').max_participants;
  let reading = false, nextReadAt = 0, lastRoster = '', remoteId, previousPeer;
  const poll = 'window.vmLesson ? window.vmLesson.poll(' + JSON.stringify(control.sessionId) + "," + JSON.stringify(isOrganizer) + ") : (window.APP?.conference?._room?.isJoined() ? 'attach' : null)";
  const timer = setInterval(async () => {
    control.tick();
    if (reading || closing || wc.isDestroyed() || performance.now() < nextReadAt) return;
    reading = true;
    try {
      const frame = embedded ? wc.mainFrame.frames.find(f => navigationAllowed(f.url, origin)) : wc.mainFrame;
      if (!frame || !navigationAllowed(frame.url, origin)) {
        control.update(null, false); nextReadAt = performance.now() + 400; return;
      }
      currentFrame = frame;
      let state = await frame.executeJavaScript(poll);
      if (!state || state === 'attach') {
        control.update(null, false);
        if (state === 'attach') await frame.executeJavaScript(pageAgent);
        else nextReadAt = performance.now() + 400;
        return;
      }
      if (closing || wc.isDestroyed()) return;
      if (state.count === 0) nextReadAt = performance.now() + 400;
      if (state.joined && !joined) { joined = true; onJoined(); }
      if (state.count >= maxParticipants) {
        revoke(); returnHome('В комнате больше двух участников. Урок завершён.'); window.close(); return;
      }
      if (control.sharing && !state.sharing) selected = null;
      peerName = typeof state.name === 'string' ? state.name.slice(0, 80) : '';
      if (state.joined) {
        if (state.peer !== previousPeer) { previousPeer = state.peer; remoteId = randomUUID(); }
        const people = [{ id: localId, role: isOrganizer ? 'tutor' : 'student', name: String(state.selfName || 'Вы').slice(0,80) }];
        if (state.peer) people.push({ id: remoteId, role: isOrganizer ? 'student' : 'tutor', name: peerName || 'Собеседник' });
        const roster = JSON.stringify(people);
        if (roster !== lastRoster) { lastRoster = roster; onParticipants(people); }
      }
      control.update(state.joined && !state.failed ? state.peer : null, state.sharing === true);
      if (Array.isArray(state.events) && state.events.length <= 128) {
        for (const packet of state.events) control.receive(packet?.sender, packet?.msg).catch(revoke);
      }
    } catch { control.update(null, false); } finally { reading = false; }
  }, 80);
  powerMonitor.on('suspend', revoke); powerMonitor.on('lock-screen', revoke);
  ses.setPermissionCheckHandler((contents, permission, requestingOrigin) => contents === wc && requestingOrigin === origin &&
    ((permission === 'media' && mediaAllowed) || permission === 'display-capture'));
  ses.setPermissionRequestHandler(async (contents, permission, callback, details) => {
    if (contents !== wc || !navigationAllowed(details.requestingUrl || details.securityOrigin || '', origin)) return callback(false);
    if (permission === 'display-capture') return callback(true); // Source is always chosen in our isolated picker below.
    if (permission !== 'media' || mediaPending) return callback(false);
    if (mediaAllowed || testMode) { mediaAllowed = true; return callback(true); }
    mediaPending = true;
    try {
      const { response } = await dialog.showMessageBox(window, { message: 'Разрешить камеру и микрофон для этой встречи?', detail: origin, buttons: ['Не разрешать', 'Разрешить'], defaultId: 0, cancelId: 0 });
      mediaAllowed = response === 1 && !closing; callback(mediaAllowed);
    } catch { callback(false); } finally { mediaPending = false; }
  });
  ses.setDisplayMediaRequestHandler(async (request, callback) => {
    if (picker || closing || !request.frame || request.frame.top !== wc.mainFrame || !navigationAllowed(request.frame.url, origin)) return callback({});
    if (process.platform === 'darwin' && systemPreferences.getMediaAccessStatus('screen') === 'denied') {
      callback({});
      await dialog.showMessageBox(window, { message: 'macOS не разрешила запись экрана', detail: 'Разрешите VoiceMind Meet в Системных настройках → Конфиденциальность и безопасность → Запись экрана. Затем полностью закройте и откройте приложение.', buttons: ['Понятно'] });
      return;
    }
    let answered = false;
    const finish = source => {
      if (answered) return; answered = true;
      if (source) {
        revoke();
        const display = screen.getAllDisplays().find(d => String(d.id) === source.display_id);
        selected = source.id.startsWith('screen:') && display ? { id: source.id, bounds: display.bounds } : null;
        callback({ video: source });
      } else callback({});
      if (picker && !picker.isDestroyed()) picker.destroy();
      picker = null;
    };
    try {
      // Reserve picker state before the asynchronous source enumeration.
      picker = secureWindow({ title: 'Демонстрация экрана', width: 780, height: 650, parent: window, modal: true,
        webPreferences: { session: ses, preload: path.join(__dirname, 'picker-preload.cjs') } });
      picker.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      picker.webContents.on('will-navigate', event => event.preventDefault());
      picker.on('closed', () => finish(null));
      const sources = await desktopCapturer.getSources({ types: ['screen', 'window'], thumbnailSize: { width: 320, height: 180 } });
      if (answered || closing) return finish(null);
      const getSources = event => isSender(event, picker, PICKER_URL) ? sources.map(s => ({ id: s.id, name: s.name, thumbnail: s.thumbnail.toDataURL() })) : [];
      const choose = (event, id) => { if (isSender(event, picker, PICKER_URL)) finish(sources.find(s => s.id === id)); };
      ipcMain.handle('vm:screen-sources', getSources); ipcMain.on('vm:screen-choice', choose);
      picker.once('closed', () => { ipcMain.removeHandler('vm:screen-sources'); ipcMain.removeListener('vm:screen-choice', choose); });
      await picker.loadURL(PICKER_URL); if (picker && !picker.isDestroyed()) picker.show();
    } catch { finish(null); }
  });
  const handlers = [];
  const handle = (name, fn) => { ipcMain.handle(name, (event, ...args) => { if (!isSender(event, window, CALL_URL)) throw Error('Недоступно'); return fn(...args); }); handlers.push(() => ipcMain.removeHandler(name)); };
  const on = (name, fn) => { const listener = (event, ...args) => { if (isSender(event, window, CALL_URL)) fn(...args); }; ipcMain.on(name, listener); handlers.push(() => ipcMain.removeListener(name, listener)); };
  handle('vm:meeting-settings', () => ({ room }));
  handle('vm:meeting-mirror', async value => {
    if (typeof value !== 'boolean') return false;
    const frame = embedded ? wc.mainFrame.frames.find(frame => navigationAllowed(frame.url, origin)) : wc.mainFrame;
    if (!frame) return false;
    try { return await frame.executeJavaScript(`(() => { const s = window.APP?.store; if (!s?.getState()['features/base/settings']) return false; s.dispatch({ type: 'SETTINGS_UPDATED', settings: { localFlipX: ${value} } }); return s.getState()['features/base/settings'].localFlipX === ${value}; })()`); } catch { return false; }
  });
  on('vm:meeting-close', () => window.close());
  on('vm:meeting-revoke', revoke);
  on('vm:meeting-sharing', sharing => { if (typeof sharing === 'boolean') { if (!sharing) { selected = null; revoke(); } } });

  wc.on('render-process-gone', () => {
    if (closing) return;
    closing = true; revoke();
    if (picker && !picker.isDestroyed()) picker.destroy();
    // Restore home before destroying the last window, or window-all-closed quits the app.
    returnHome('Окно встречи завершилось с ошибкой. Войдите по ссылке снова.');
    if (!window.isDestroyed()) window.destroy();
  });
  window.on('close', event => {
    if (isQuitting()) { closing = true; revoke(); if (picker && !picker.isDestroyed()) picker.destroy(); return; }
    event.preventDefault(); if (closing) return;
    closing = true; revoke(); if (picker && !picker.isDestroyed()) picker.close();
    window.hide(); returnHome();
    const timeout = setTimeout(() => { if (!window.isDestroyed()) window.destroy(); }, 2000);
    const frame = embedded ? wc.mainFrame.frames.find(frame => navigationAllowed(frame.url, origin)) : wc.mainFrame;
    Promise.resolve(frame?.executeJavaScript('window.APP?.conference?._room?.leave?.()')).catch(() => {}).finally(() => {
      clearTimeout(timeout); if (!window.isDestroyed()) window.destroy();
    });
  });
  window.once('closed', () => {
    revoke(); clearInterval(timer); ipcMain.removeListener('vm:access-stop', stopAccess); if (shortcutRegistered) globalShortcut.unregister(shortcut);
    powerMonitor.removeListener('suspend', revoke); powerMonitor.removeListener('lock-screen', revoke);
    handlers.forEach(remove => remove());
  });
  let loadTimeout;
  try {
    await Promise.race([
      window.loadURL(initialURL),
      new Promise((_, reject) => { loadTimeout = setTimeout(() => reject(new Error('load timeout')), 30000); })
    ]);
  } catch {
    if (!window.isDestroyed()) window.destroy();
    throw new Error('Не удалось открыть встречу. Проверьте интернет и доступность сервера, затем повторите вход.');
  } finally { clearTimeout(loadTimeout); }
  return window;
}
module.exports = { createMeeting, isSender };
