'use strict';
const { app, BrowserWindow, ipcMain, protocol, net, dialog, session, Menu, clipboard, systemPreferences } = require('electron');
const fs = require('node:fs/promises');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { randomUUID } = require('node:crypto');
const { APP_ORIGIN, uiAsset, trustedSender, conferenceURL, createRoom, networkAllowed, navigationAllowed, privateServer } = require('./policy.cjs');
const { Lessons, lessonText } = require('./lessons.cjs');
const { hostList } = require('./policy.cjs');
const { Runtime } = require('./runtime.cjs');
const { createMeeting } = require('./meeting.cjs');

const testMode = !app.isPackaged && process.env.VOICEMIND_DESKTOP_TEST === '1';
if (testMode) {
  app.commandLine.appendSwitch('use-fake-device-for-media-stream');
  if (process.env.VM_TEST_VIDEO_FILE) app.commandLine.appendSwitch('use-file-for-fake-video-capture', process.env.VM_TEST_VIDEO_FILE);
  if (process.env.VOICEMIND_DESKTOP_DATA) app.setPath('userData', path.resolve(process.env.VOICEMIND_DESKTOP_DATA));
}
app.setName('VoiceMind Meet');
protocol.registerSchemesAsPrivileged([{ scheme: 'voicemind-app', privileges: { standard: true, secure: true, supportFetchAPI: true } }]);
const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-src 'none'; connect-src 'none'";
let home, notes, call, runtime;
let lessons, activeLesson;
const invitations = new Set();
const managedHosts = process.env.VM_ALLOWED_HOSTS ? hostList(process.env.VM_ALLOWED_HOSTS) : null;
let callOpening = false, customHosts = [];
let quitting = false, callFailure = '';
const profilePath = () => path.join(app.getPath('userData'), 'runtime.json');

function secureWindow(options) {
  return new BrowserWindow({ width: 1240, height: 840, minWidth: 720, minHeight: 540,
    backgroundColor: '#ffffff', title: 'VoiceMind Meet', show: false, ...options,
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
function callState() {
  return { phase: callOpening ? 'opening' : call && !call.isDestroyed() ? 'open' : 'idle', error: callFailure };
}
function publishCallState() {
  if (home && !home.isDestroyed()) home.webContents.send('vm:call-state-changed', callState());
}
function focusCall() {
  if (!call || call.isDestroyed()) throw new Error('Окно встречи уже закрыто. Войдите по ссылке снова.');
  if (call.isMinimized()) call.restore();
  call.show(); call.focus();
  return { focused: true };
}
async function callConfiguration() {
  if (managedHosts) return { hosts: managedHosts, resources: hostList(process.env.VM_RESOURCE_HOSTS, []) };
  const config = await runtime.callConfiguration();
  return { ...config, hosts: [...new Set([...customHosts, ...config.hosts])] };
}
async function openCall(raw) {
  if (callOpening || (call && !call.isDestroyed())) throw new Error('Сначала завершите открытый звонок или нажмите «Вернуться к встрече».');
  callOpening = true; callFailure = ''; publishCallState();
  let lesson;
  try {
    const config = await callConfiguration();
    if (quitting) throw new Error('Открытие встречи отменено при выходе из приложения.');
    const url = conferenceURL(raw, config.hosts);
    const host = new URL(url).host;
    const resources = customHosts.includes(host) ? [] : config.resources;
    lesson = await lessons.create(); activeLesson = lesson.id;
    const window = await createMeeting({ room: url, hosts: [host, ...resources], secureWindow, testMode, embedded: host !== 'meet.ffmuc.net',
      isOrganizer: invitations.has(url), onParticipants: people => lessons.participants(lesson.id, people).catch(() => {}),
      onJoined: () => lessons.transition(lesson.id, 'active').catch(() => {}),
      isQuitting: () => quitting,
      returnHome: (message = '') => {
        if (quitting) return;
        if (message) callFailure = message;
        if (home && !home.isDestroyed()) { home.show(); home.focus(); }
        else createHome().catch(() => {});
        publishCallState();
      }
    });
    if (window.isDestroyed()) throw new Error('Окно встречи было закрыто. Можно войти снова.');
    call = window;
    window.on('closed', () => {
      if (call === window) call = null;
      activeLesson = null;
      lessons.transition(lesson.id, callFailure ? 'interrupted' : 'ended').then(() => {
        if (home && !home.isDestroyed()) home.webContents.send('vm:lesson-ended', lesson.id);
      }).catch(() => {});
      publishCallState();
    });
    return { opened: true, encryption: 'not-verified' };
  } catch (error) {
    if (lesson) { activeLesson = null; await lessons.transition(lesson.id, 'interrupted'); }
    // Synchronous entry failures belong to the invitation form. Only a running
    // call that ended unexpectedly should leave a persistent recovery notice.
    throw error;
  } finally { callOpening = false; publishCallState(); }
}
async function desktopStatus() {
  const status = await runtime.status();
  return { ...status, hosts: managedHosts || [...new Set([...customHosts, ...status.hosts])], managed: Boolean(managedHosts) };
}
async function addServer(raw) {
  if (managedHosts) throw Error('Список серверов задан для этого пилота');
  const host = privateServer(raw);
  if (customHosts.includes(host)) return { ...(await desktopStatus()), serverAdded: true };
  if (customHosts.length >= 16) throw new Error('Сохранено слишком много серверов');
  const { response } = await dialog.showMessageBox(home, { type: 'question',
    message: 'Добавить собственный сервер?', detail: `https://${host}\nС этого адреса загружается клиент встречи. Добавляйте только сервер, которому доверяете. HTTPS-сертификат должен быть доверенным для ОС.`,
    buttons: ['Отмена', 'Добавить'], defaultId: 0, cancelId: 0 });
  if (response !== 1) return { ...(await desktopStatus()), serverAdded: false };
  const updated = [...customHosts, host];
  await fs.mkdir(app.getPath('userData'), { recursive: true, mode: 0o700 });
  const file = path.join(app.getPath('userData'), 'servers.json');
  await fs.writeFile(file + '.tmp', JSON.stringify(updated), { mode: 0o600 });
  await fs.rename(file + '.tmp', file); customHosts = updated;
  return { ...(await desktopStatus()), serverAdded: true };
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
  app.on('before-quit', () => { quitting = true; });
  app.on('second-instance', () => {
    if (call && !call.isDestroyed()) focusCall();
    else if (home && !home.isDestroyed()) { if (home.isMinimized()) home.restore(); home.show(); home.focus(); }
  });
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
    lessons = new Lessons(path.join(app.getPath('userData'), 'lessons'));
    for (const item of await lessons.list()) {
      if (['draft', 'active'].includes(item.status)) await lessons.transition(item.id, 'interrupted');
    }
    runtime = new Runtime(await loadProfile());
    try {
      const file = path.join(app.getPath('userData'), 'servers.json');
      if ((await fs.stat(file)).size <= 8192) {
        const saved = JSON.parse(await fs.readFile(file, 'utf8'));
        if (Array.isArray(saved) && saved.length <= 16) customHosts = saved.map(host => privateServer('https://' + host));
      }
    } catch { customHosts = []; }
    handle('vm:lessons', () => lessons.list());
    handle('vm:lesson', id => lessons.read(id));
    handle('vm:save-lesson', data => lessons.save(data));
    handle('vm:export-lesson', async id => {
      const lesson = await lessons.read(id);
      if (!lesson.revision) throw Error('Сначала сохраните итоги');
      const result = await dialog.showSaveDialog(home, { title: 'Сохранить копию для ученика',
        defaultPath: 'Урок-' + new Date(lesson.createdAt).toISOString().slice(0,10) + '.txt',
        filters: [{ name: 'Текст', extensions: ['txt'] }] });
      if (result.canceled) return false;
      await fs.writeFile(result.filePath, lessonText(lesson), { mode: 0o600 });
      return true;
    });
    handle('vm:delete-lesson', async id => {
      if (activeLesson === id) throw Error('Сначала завершите урок');
      const lesson = await lessons.read(id);
      const { response } = await dialog.showMessageBox(home, { type: 'question',
        message: 'Удалить урок и его итоги?', detail: lesson.topic || new Date(lesson.createdAt).toLocaleString('ru-RU'),
        buttons: ['Оставить', 'Удалить'], defaultId: 0, cancelId: 0 });
      if (response === 1) await lessons.remove(id);
      return response === 1;
    });
    handle('vm:permissions', () => {
      const state = { platform: process.platform };
      if (['darwin', 'win32'].includes(process.platform)) {
        for (const device of ['camera', 'microphone']) state[device] = systemPreferences.getMediaAccessStatus(device);
      }
      if (process.platform === 'darwin') {
        state.screen = systemPreferences.getMediaAccessStatus('screen');
        state.accessibility = systemPreferences.isTrustedAccessibilityClient(false) ? 'granted' : 'denied';
      }
      return state;
    });
    handle('vm:status', desktopStatus);
    handle('vm:add-server', addServer);
    handle('vm:start', () => runtime.start());
    handle('vm:choose-runtime', chooseRuntime);
    handle('vm:notes', openNotes);
    handle('vm:call', openCall);
    handle('vm:call-state', callState);
    handle('vm:connection-settings', callConfiguration);
    handle('vm:focus-call', focusCall);
    handle('vm:create-room', async host => {
      const room = createRoom(host, (await callConfiguration()).hosts);
      invitations.add(room);
      if (invitations.size > 512) invitations.delete(invitations.values().next().value);
      return room;
    });
    handle('vm:copy-invitation', async raw => {
      const room = conferenceURL(raw, (await callConfiguration()).hosts);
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
