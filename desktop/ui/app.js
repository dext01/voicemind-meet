'use strict';
const $ = selector => document.querySelector(selector);
const bridge = window.voiceMind;
let pending = false, refreshing = false;
let callPending = false;
let selectedURL = '';
let undoItems = null;
let preferredHost = '';
try { preferredHost = localStorage.getItem('voicemind-preferred-server') || ''; } catch { /* Keep the default when storage is unavailable. */ }
function renderCallState(state) {
  $('#active-call').hidden = state.phase === 'idle';
  $('#active-call-message').textContent = state.phase === 'opening' ? 'Открываю окно встречи…' : 'Окно встречи открыто';
  $('#return-to-call').hidden = state.phase !== 'open';
  $('#call-recovery').hidden = !state.error;
  $('#call-recovery').textContent = state.error || '';
}
bridge.onCallState(renderCallState);
bridge.callState().then(result => { if (result.ok) renderCallState(result.value); }).catch(() => {});
$('#return-to-call').onclick = async () => {
  try { await invoke(() => bridge.focusCall()); }
  catch (error) { $('#call-recovery').textContent = error.message; $('#call-recovery').hidden = false; }
};
async function invoke(fn) { const result = await fn(); if (!result.ok) throw new Error(result.error); return result.value; }
function render(status) {
  $('#runtime-badge').textContent = status.ready ? 'Готово' : status.connected ? 'Требует внимания' : 'Не подключено';
  $('#runtime-badge').className = 'badge ' + (status.ready ? 'good' : '');
  $('#asr-light').className = 'light ' + (status.whisper ? 'good' : '');
  $('#llm-light').className = 'light ' + (status.llm ? 'good' : '');
  $('#runtime-message').textContent = status.message || (status.busy ? 'Идёт обработка. Можно открыть историю и посмотреть результат.' : 'Можно загрузить запись и получить локальный протокол.');
  $('#runtime-path').textContent = status.root || 'Каталог ядра пока не выбран';
  $('#open-notes').disabled = !status.notes_available;
  $('#start-runtime').hidden = status.connected || !status.root;
  $('.private-server').hidden = status.managed === true;
  renderServers(status);
}
function renderServers(status) {
  const server = $('#server');
  const selected = preferredHost || server.value;
  if (JSON.stringify([...server.options].map(option => option.value)) !== JSON.stringify(status.hosts)) {
    server.replaceChildren(...status.hosts.map(host => new Option(host, host)));
  }
  if (status.hosts.includes(selected)) server.value = selected;
  updateConnection();
}
async function refresh() {
  if (pending || refreshing) return;
  refreshing = true;
  try { render(await invoke(() => bridge.status())); }
  catch { $('#runtime-message').textContent = 'Не удалось проверить установку. Повторите проверку.'; }
  finally { refreshing = false; }
}
async function operation(button, fn) {
  button.disabled = true;
  try { return await invoke(fn); } catch (e) { $('#runtime-message').textContent = e.message; }
  finally { button.disabled = false; }
}
$('#refresh').onclick = refresh;
$('#open-notes').onclick = e => operation(e.currentTarget, () => bridge.openNotes());
$('#choose-runtime').onclick = async e => { const value = await operation(e.currentTarget, () => bridge.chooseRuntime()); if (value && !value.canceled) render(value); };
$('#start-runtime').onclick = async e => {
  pending = true; $('#runtime-message').textContent = 'Запускаю локальные модели. Это может занять несколько минут…';
  const value = await operation(e.currentTarget, () => bridge.start()); pending = false; if (value) render(value);
};
$('#call-form').onsubmit = async e => {
  e.preventDefault();
  if (callPending) return;
  const room = $('#room').value.trim(); const name = $('#meeting-name').value.trim();
  callPending = true; $('#join-call').disabled = true; $('#join-call').textContent = 'Открываю…';
  $('#call-error').hidden = true; $('#call-message').textContent = '';
  try {
    const result = await invoke(() => bridge.openCall(room));
    if (result.opened) {
      saveMeeting(room, name);
      $('#call-message').textContent = 'Окно встречи открыто. Камера и микрофон настраиваются там.';
    }
  } catch (error) { $('#call-error').textContent = error.message; $('#call-error').hidden = false; }
  finally { callPending = false; $('#join-call').disabled = false; $('#join-call').textContent = 'Войти во встречу'; }
};
bridge.connectionSettings().then(result => { if (result.ok) renderServers(result.value); }).catch(() => {});
refresh(); setInterval(() => { if ($('#settings').open && !document.hidden) refresh(); }, 15000);

async function invitation(button, action, target = 'call') {
  button.disabled = true;
  $('#' + target + '-error').hidden = true;
  $('#' + target + '-message').textContent = '';
  try {
    await action();
  } catch (error) {
    $('#' + target + '-error').textContent = error.message;
    $('#' + target + '-error').hidden = false;
  } finally {
    button.disabled = false;
  }
}
$('#create-room').onclick = event => invitation(event.currentTarget, async () => {
  const room = await invoke(() => bridge.createRoom($('#server').value));
  selectConversation(room, '', 'Приглашение готово');
  $('#room').focus();
  $('#copy-invitation').focus();
});
$('#copy-invitation').onclick = event => invitation(event.currentTarget, async () => {
  await invoke(() => bridge.copyInvitation($('#room').value));
  $('#call-message').textContent = 'Ссылка скопирована. Отправьте её другу.';
});

$('#add-server').onclick = event => invitation(event.currentTarget, async () => {
  const result = await invoke(() => bridge.addServer($('#private-server').value));
  render(result);
  if (result.serverAdded) { $('#server').value = new URL($('#private-server').value).host; rememberServer(); }
  updateConnection();
  $('#settings-message').textContent = result.serverAdded ? 'Сервер выбран для новых встреч.' : 'Добавление сервера отменено.';
}, 'settings');

function readHistory() {
  try { return MeetingHistory.normalize(JSON.parse(localStorage.getItem(MeetingHistory.key) || '[]')); }
  catch { return []; }
}
function writeHistory(items) {
  try { localStorage.setItem(MeetingHistory.key, JSON.stringify(items)); return true; }
  catch { $('#call-error').textContent = 'Не удалось сохранить историю на этом устройстве. Звонок по ссылке доступен.'; $('#call-error').hidden = false; return false; }
}
function currentURL() {
  try { return MeetingHistory.cleanURL($('#room').value.trim()); } catch { return ''; }
}
function updateConnection() {
  const room = currentURL();
  $('#connection-note').textContent = 'Связь через ' + (room ? new URL(room).host : $('#server').value) + ' · Jitsi';
  $('#copy-invitation').disabled = !room;
}
function renderHistory() {
  const list = $('#history-list'); list.replaceChildren();
  const history = readHistory(); const query = $('#history-search').value.trim().toLocaleLowerCase('ru');
  const filtered = history.filter(item => (MeetingHistory.title(item) + ' ' + item.url).toLocaleLowerCase('ru').includes(query));
  $('#clear-history').hidden = history.length === 0;
  $('#history-empty').hidden = filtered.length > 0;
  $('#history-empty').textContent = history.length && query ? 'Ничего не найдено. Попробуйте другое название.' : 'Пока нет разговоров. Они появятся здесь после открытия встречи.';
  for (const item of filtered) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'history-item';
    button.setAttribute('aria-current', String(item.url === selectedURL));
    const title = MeetingHistory.title(item);
    button.title = title;
    const icon = document.createElement('span'); icon.className = 'history-icon'; icon.textContent = Array.from(title)[0]?.toUpperCase() || 'Р'; icon.setAttribute('aria-hidden', 'true');
    const text = document.createElement('span'); text.className = 'history-text';
    const name = document.createElement('strong'); name.textContent = title;
    const detail = document.createElement('small'); detail.textContent = new Date(item.time).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }) + ' · ' + new Date(item.time).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    text.append(name, detail); button.append(icon, text);
    button.onclick = () => {
      selectConversation(item.url, item.name, title);
      $('#conversation-description').textContent = 'Открывали ' + new Date(item.time).toLocaleString('ru-RU', { dateStyle: 'long', timeStyle: 'short' });
      $('#call-message').textContent = '';
      $('#room').focus();
    };
    list.append(button);
  }
}
function selectConversation(url, name = '', title = 'Встреча по ссылке') {
  $('#room').value = url;
  selectedURL = currentURL();
  $('#meeting-name').value = name;
  $('#conversation-title').textContent = title;
  $('#conversation-description').textContent = 'Отправьте ссылку собеседнику и войдите во встречу.';
  $('#conversation-details').hidden = !selectedURL;
  $('#conversation-details').open = false;
  $('#forget-meeting').hidden = !readHistory().some(item => item.url === selectedURL);
  $('.field-note').textContent = $('#forget-meeting').hidden ? 'Название появится в истории после открытия встречи.' : 'Сохраняется при выходе из поля. Собеседник его не видит.';
  $('#call-error').hidden = true; $('#call-message').textContent = '';
  updateConnection(); renderHistory();
}
function saveMeeting(raw, name) {
  // Invitations with authentication parameters must be supplied again; do not persist credentials.
  const original = new URL(raw);
  if (original.search || original.hash) return;
  const history = MeetingHistory.upsert(readHistory(), raw, name);
  if (!writeHistory(history)) return;
  // The user might have selected another conversation while the window was opening.
  if (currentURL() === MeetingHistory.cleanURL(raw)) {
    selectedURL = currentURL();
    $('#conversation-details').hidden = false;
    $('#forget-meeting').hidden = false;
  }
  renderHistory();
}
$('#room').oninput = () => {
  selectedURL = currentURL();
  const existing = readHistory().find(item => item.url === selectedURL);
  $('#meeting-name').value = existing?.name || '';
  $('#conversation-title').textContent = existing ? MeetingHistory.title(existing) : 'Встреча по ссылке';
  $('#conversation-description').textContent = 'Перед входом проверьте, кто прислал приглашение.';
  $('#conversation-details').hidden = !selectedURL;
  $('#forget-meeting').hidden = !existing;
  $('.field-note').textContent = existing ? 'Сохраняется при выходе из поля. Собеседник его не видит.' : 'Название появится в истории после открытия встречи.';
  $('#call-error').hidden = true; $('#call-message').textContent = '';
  updateConnection(); renderHistory();
};
$('#meeting-name').onchange = () => {
  const name = $('#meeting-name').value.trim();
  const history = readHistory(); const item = history.find(item => item.url === currentURL());
  if (item) { item.name = name; if (!writeHistory(history)) return; renderHistory(); }
  $('#conversation-title').textContent = name || (item ? MeetingHistory.title(item) : 'Новый разговор');
};
function deleteHistory(items) {
  const remaining = readHistory().filter(item => !items.some(removed => removed.url === item.url));
  if (!writeHistory(remaining)) return;
  undoItems = items;
  $('#history-message').textContent = items.length === 1 ? 'Разговор убран из недавних' : 'История очищена';
  $('#history-notice').hidden = false;
  $('#forget-meeting').hidden = !remaining.some(item => item.url === currentURL());
  renderHistory(); $('#undo-history').focus();
}
$('#history-search').oninput = renderHistory;
$('#clear-history').onclick = () => deleteHistory(readHistory());
$('#forget-meeting').onclick = () => deleteHistory(readHistory().filter(item => item.url === currentURL()));
$('#undo-history').onclick = () => {
  if (!undoItems) return;
  const current = readHistory();
  const merged = [...current, ...undoItems.filter(item => !current.some(saved => saved.url === item.url))].sort((a, b) => b.time - a.time);
  if (!writeHistory(MeetingHistory.normalize(merged))) return;
  undoItems = null; $('#history-notice').hidden = true;
  $('#forget-meeting').hidden = !readHistory().some(item => item.url === currentURL());
  renderHistory(); $('#history-search').focus();
};
$('#dismiss-history').onclick = () => { undoItems = null; $('#history-notice').hidden = true; $('#room').focus(); };
function openSettings() { if (!$('#settings').open) $('#settings').showModal(); refresh(); }
$('#open-settings').onclick = openSettings;
$('#close-settings').onclick = () => $('#settings').close();
function rememberServer() {
  preferredHost = $('#server').value;
  try { localStorage.setItem('voicemind-preferred-server', preferredHost); } catch { /* Current-session selection still works. */ }
  updateConnection();
}
$('#server').onchange = rememberServer;
document.addEventListener('keydown', event => {
  if (!(event.metaKey || event.ctrlKey) || event.altKey || $('#settings').open) return;
  if (event.key.toLowerCase() === 'f') { event.preventDefault(); $('#history-search').focus(); }
  if (event.key === ',') { event.preventDefault(); openSettings(); }
});
renderHistory(); updateConnection();

const preflight = $('#lesson-preflight');
async function checkPermissions() {
  const button = $('#check-permissions'), list = $('#permission-list'), hint = $('#permission-hint');
  button.disabled = true;
  try {
    const state = await invoke(() => bridge.permissions());
    const names = { microphone: 'Микрофон', camera: 'Камера', screen: 'Показ экрана', accessibility: 'Управление мышью и клавиатурой' };
    const labels = { granted: 'Разрешено', denied: 'Доступ закрыт', restricted: 'Ограничено системой', 'not-determined': 'Запрос при использовании' };
    list.replaceChildren();
    for (const [key, name] of Object.entries(names)) {
      if (!(key in state)) continue;
      const row = document.createElement('div');
      const title = document.createElement('span'), value = document.createElement('strong');
      title.textContent = name; value.textContent = labels[state[key]] || 'Статус неизвестен';
      value.dataset.state = state[key]; row.append(title, value); list.append(row);
    }
    if (state.platform === 'darwin') {
      hint.textContent = Object.values(state).some(v => v === 'denied' || v === 'restricted')
        ? 'Откройте «Системные настройки» → «Конфиденциальность и безопасность». Для показа нужен доступ к записи экрана, для ввода ученика — «Универсальный доступ». После изменения macOS может попросить перезапустить приложение.'
        : 'При входе вы сможете выбрать устройства. Ученик получает управление только с вашего согласия.';
    } else {
      hint.textContent = 'Камеру и микрофон можно проверить при входе. Экран выбирает преподаватель во время встречи.';
    }
  } catch { hint.textContent = 'Не удалось прочитать системные разрешения. Повторите проверку.'; }
  finally { button.disabled = false; }
}
preflight.ontoggle = () => { if (preflight.open) checkPermissions(); };
$('#check-permissions').onclick = checkPermissions;
window.addEventListener('focus', () => { if (preflight.open && !$('#check-permissions').disabled) checkPermissions(); });
