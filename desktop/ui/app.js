'use strict';
const $ = selector => document.querySelector(selector);
const bridge = window.voiceMind;
let pending = false;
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
  $('#allowed-hosts').textContent = 'Разрешённые серверы: ' + status.hosts.join(', ');
}
async function refresh() {
  if (pending) return;
  try { render(await invoke(() => bridge.status())); }
  catch { $('#runtime-message').textContent = 'Не удалось проверить установку. Повторите проверку.'; }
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
  e.preventDefault(); const button = e.target.querySelector('button'); button.disabled = true; $('#call-error').hidden = true;
  try { await invoke(() => bridge.openCall($('#room').value)); }
  catch (error) { $('#call-error').textContent = error.message; $('#call-error').hidden = false; }
  finally { button.disabled = false; }
};
refresh(); setInterval(refresh, 15000);
