'use strict';
const { app, BrowserWindow, ipcMain, protocol, net, dialog, session, Menu, clipboard } = require('electron');
const fs = require('node:fs/promises');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { randomUUID } = require('node:crypto');
const { APP_ORIGIN, uiAsset, trustedSender, conferenceURL, createRoom, networkAllowed, navigationAllowed, isCallExit } = require('./policy.cjs');
const { Runtime } = require('./runtime.cjs');

const testMode = !app.isPackaged && process.env.VOICEMIND_DESKTOP_TEST === '1';
if (testMode) {
  app.commandLine.appendSwitch('use-fake-device-for-media-stream');
  if (process.env.VOICEMIND_DESKTOP_DATA) app.setPath('userData', path.resolve(process.env.VOICEMIND_DESKTOP_DATA));
}
app.setName('VoiceMind Meet');
protocol.registerSchemesAsPrivileged([{ scheme: 'voicemind-app', privileges: { standard: true, secure: true, supportFetchAPI: true } }]);
const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-src 'none'; connect-src 'none'";
let home, notes, call, runtime;
const profilePath = () => path.join(app.getPath('userData'), 'runtime.json');

function secureWindow(options) {
  return new BrowserWindow({ width: 1240, height: 840, minWidth: 720, minHeight: 540,
    backgroundColor: '#f6f4ee', title: 'VoiceMind Meet', show: false, ...options,
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
      allowRunningInsecureContent: false, ...options.webPreferences } });
}
function hardenNavigation(window, allowed) {
  const wc = window.webContents;
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  wc.on('will-navigate', (event, url) => { if (!allowed(url)) event.preventDefault(); });
  wc.on('will-redirect', (event, url) => { if (!allowed(url)) event.preventDefault(); });
  wc.on('will-attach-webview', event => event.preventDefault());
  window.once('ready-to-show', () => window.show());
}
function denyPermissions(ses) {
  ses.setPermissionCheckHandler(() => false);
  ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
}
async function loadProfile() {
  try {
    const stat = await fs.stat(profilePath()); if (stat.size > 8192) throw new Error('profile too large');
    const value = JSON.parse(await fs.readFile(profilePath(), 'utf8'));
    if (typeof value.root === 'string' && path.isAbsolute(value.root)) return value.root;
  } catch { /* A broken profile must not prevent choosing a fresh local runtime. */ }
  return !app.isPackaged ? path.resolve(__dirname, '../..') : '';
}
async function chooseRuntime() {
  const result = await dialog.showOpenDialog(home, { title: 'Выберите каталог установленного локального ядра VoiceMind', properties: ['openDirectory'] });
  if (result.canceled) return { canceled: true };
  const candidate = new Runtime(result.filePaths[0]); await candidate.read();
  await fs.mkdir(app.getPath('userData'), { recursive: true, mode: 0o700 });
  const temp = profilePath() + '.tmp';
  await fs.writeFile(temp, JSON.stringify({ root: candidate.config.root }), { mode: 0o600 });
  await fs.rename(temp, profilePath());
  runtime = candidate;
  // Previously authenticated windows must not silently retain the old workspace.
  if (notes && !notes.isDestroyed()) notes.close();
  return runtime.status();
}
async function openNotes() {
  if (notes && !notes.isDestroyed()) { notes.show(); notes.focus(); return { opened: true }; }
  const url = await runtime.notesURL(); const origin = new URL(url).origin;
  const ses = session.fromPartition('vm-notes-' + randomUUID()); denyPermissions(ses);
  ses.webRequest.onBeforeRequest((details, callback) => {
    let allowed = navigationAllowed(details.url, origin);
    if (details.url.startsWith('ws://')) allowed = navigationAllowed(details.url.replace(/^ws:/, 'http:'), origin);
    callback({ cancel: !allowed });
  });
  const window = notes = secureWindow({ title: 'Протоколы — VoiceMind Meet', webPreferences: { session: ses } });
  hardenNavigation(window, url => navigationAllowed(url, origin));
  window.on('closed', () => { if (notes === window) notes = null; });
  try { await window.loadURL(url); } catch { window.destroy(); throw new Error('Не удалось открыть локальные протоколы'); }
  return { opened: true };
}
async function openCall(raw) {
  if (call && !call.isDestroyed()) throw new Error('Сначала завершите открытый звонок');
  // Calling works without installed models. Read the allowlist if a runtime is configured.
  const status = await runtime.status();
  const url = conferenceURL(raw, status.hosts);
  const origin = new URL(url).origin;
  const hosts = [...new Set([...status.hosts, ...(runtime.config?.resources || ['web-cdn.jitsi.net'])])];
  const ses = session.fromPartition('vm-call-' + randomUUID());
  const grants = new Set();
  ses.webRequest.onBeforeRequest((details, callback) => callback({ cancel: !networkAllowed(details.url, hosts) }));
  ses.setPermissionCheckHandler((wc, permission, requestingOrigin) => Boolean(wc && permission === 'media' && grants.has(wc.id) && requestingOrigin === origin));
  ses.setPermissionRequestHandler(async (wc, permission, callback, details) => {
    if (permission !== 'media' || !wc || !navigationAllowed(wc.getURL(), origin) ||
      (details.requestingUrl && !navigationAllowed(details.requestingUrl, origin))) return callback(false);
    if (testMode) { grants.add(wc.id); return callback(true); }
    try {
      if (!call || call.isDestroyed()) return callback(false);
      const result = await dialog.showMessageBox(call, { type: 'question', title: 'Камера и микрофон',
        message: 'Разрешить этому звонку доступ к камере и микрофону?', detail: origin,
        buttons: ['Не разрешать', 'Разрешить'], defaultId: 0, cancelId: 0 });
      if (result.response === 1 && !wc.isDestroyed()) grants.add(wc.id);
      callback(result.response === 1 && !wc.isDestroyed());
    } catch { callback(false); }
  });
  ses.on('will-download', event => event.preventDefault());
  const window = call = secureWindow({ title: 'Звонок — VoiceMind Meet', webPreferences: { session: ses } });
  hardenNavigation(window, next => navigationAllowed(next, origin));
  window.on('page-title-updated', event => event.preventDefault());
  let returningHome = false;
  const returnHome = () => {
    if (returningHome || window.isDestroyed()) return;
    returningHome = true;
    window.hide();
    // The public server's landing page is outside the desktop call flow.
    const ready = home && !home.isDestroyed() ? Promise.resolve() : createHome();
    ready.then(() => { home.show(); home.focus(); })
      .catch(() => {})
      .finally(() => { if (!window.isDestroyed()) window.close(); });
  };
  for (const eventName of ['will-navigate', 'will-redirect']) {
    window.webContents.on(eventName, (event, next) => {
      if (event.isMainFrame !== false && isCallExit(next, origin)) {
        event.preventDefault();
        returnHome();
      }
    });
  }
  window.webContents.on('did-navigate-in-page', (_event, next, isMainFrame) => {
    if (isMainFrame && isCallExit(next, origin)) returnHome();
  });
  let leaving = false;
  window.on('close', event => {
    event.preventDefault();
    if (leaving) return;
    leaving = true;
    // Give Jitsi time to send the departure before destroying its WebSocket.
    // A failed page or offline server must never prevent closing the call.
    const timeout = setTimeout(() => { if (!window.isDestroyed()) window.destroy(); }, 2000);
    window.webContents.executeJavaScript('window.APP?.conference?._room?.leave?.()')
      .catch(() => {})
      .finally(() => {
        clearTimeout(timeout);
        if (!window.isDestroyed()) window.destroy();
      });
  });
  window.on('closed', () => { if (call === window) call = null; });
  try { await window.loadURL(url); } catch {
    if (returningHome) return { opened: false };
    if (!window.isDestroyed()) window.destroy();
    throw new Error('Сервер звонков недоступен или использует неразрешённый адрес');
  }
  return { opened: true, capture: 'not-integrated', encryption: 'not-verified' };
}

function handle(name, fn) {
  ipcMain.handle(name, async (event, ...args) => {
    if (!trustedSender(event, home?.webContents)) throw new Error('Операция недоступна этому окну');
    try { return { ok: true, value: await fn(...args) }; }
    catch (error) { return { ok: false, error: String(error.message).slice(0, 300) }; }
  });
}
async function createHome() {
  home = secureWindow({ webPreferences: { preload: path.join(__dirname, 'preload.cjs') } });
  hardenNavigation(home, url => url === APP_ORIGIN + '/index.html');
  home.on('closed', () => { home = null; });
  await home.loadURL(APP_ORIGIN + '/index.html');
}
if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => { if (home) { home.show(); home.focus(); } });
  app.whenReady().then(async () => {
    protocol.handle('voicemind-app', async request => {
      try {
        if (request.method !== 'GET') return new Response('', { status: 405 });
        const asset = uiAsset(request.url);
        const response = await net.fetch(pathToFileURL(path.join(__dirname, '../ui', asset)).href);
        const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml' }[path.extname(asset)];
        return new Response(response.body, { headers: { 'Content-Type': mime,
          'Content-Security-Policy': CSP, 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store' } });
      } catch { return new Response('Not found', { status: 404 }); }
    });
    denyPermissions(session.defaultSession);
    runtime = new Runtime(await loadProfile());
    handle('vm:status', () => runtime.status());
    handle('vm:start', () => runtime.start());
    handle('vm:choose-runtime', chooseRuntime);
    handle('vm:notes', openNotes);
    handle('vm:call', openCall);
    handle('vm:create-room', async host => createRoom(host, (await runtime.status()).hosts));
    handle('vm:copy-invitation', async raw => {
      const room = conferenceURL(raw, (await runtime.status()).hosts);
      clipboard.writeText(room);
      return { copied: true };
    });
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      { label: 'VoiceMind Meet', submenu: [{ role: 'about' }, { type: 'separator' }, { role: 'quit' }] },
      { label: 'Правка', submenu: [{ role: 'undo' }, { role: 'redo' }, { type: 'separator' }, { role: 'cut' }, { role: 'copy' }, { role: 'paste' }, { role: 'selectAll' }] },
      { label: 'Окно', submenu: [{ role: 'minimize' }, { role: 'zoom' }, { role: 'front' }] }
    ]));
    await createHome();
    app.on('activate', () => { if (!home) createHome(); });
  }).catch(() => { dialog.showErrorBox('VoiceMind Meet', 'Приложение не смогло запуститься. Локальные записи не изменены.'); app.quit(); });
  app.on('window-all-closed', () => app.quit());
}
// D0 does not own the existing pilot supervisor: quitting must never kill it.
