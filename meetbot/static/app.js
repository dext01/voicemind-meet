'use strict';

// ---------- мелочи ----------
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const PALETTE = 8;
const color = (i) => `var(--p${((i % PALETTE) + PALETTE) % PALETTE})`;
const initials = (name) => {
  const parts = String(name || '?').replace(/[^\p{L}\p{N} ]/gu, ' ').trim().split(/\s+/);
  return ((parts[0] || '?')[0] + (parts[1] ? parts[1][0] : '')).toUpperCase();
};
const avatar = (p, cls = '') => `<span class="av ${cls}" style="--c:${color(p.color)}">${esc(initials(p.name))}</span>`;
const mmss = (s) => {
  s = Math.max(0, Math.floor(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : String(m).padStart(2, '0')) + ':' + String(x).padStart(2, '0');
};
const minutes = (s) => {
  const m = Math.round((s || 0) / 60);
  return m < 1 ? 'меньше минуты' : m + ' мин';
};
const dateStr = (ts) => new Date(ts * 1000).toLocaleString('ru-RU', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
const plural = (n, a, b, c) => { const m10 = n % 10, m100 = n % 100; return m10 === 1 && m100 !== 11 ? a : m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20) ? b : c; };
const STATUS = { joining: 'Подключается', live: 'Идёт запись', processing: 'Пишу протокол', done: 'Готово', error: 'Ошибка' };

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opts });
  if (!r.ok) {
    let msg = 'Ошибка ' + r.status;
    try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : (j.detail?.[0]?.msg || msg); } catch (e) {}
    throw new Error(msg);
  }
  return r.json();
}

let toastTimer;
function toast(text) {
  const t = $('#toast');
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 2600);
}

// ---------- состояние сервисов ----------
async function pollHealth() {
  try {
    const h = await api('/api/health');
    for (const k of ['whisper', 'llm']) {
      const d = $(`#health .dot[data-k="${k}"]`);
      d.className = 'dot ' + (h[k] ? 'ok' : 'bad');
      d.title = h[k] ? 'Работает' : 'Не отвечает';
    }
  } catch (e) {}
}
pollHealth();
setInterval(pollHealth, 15000);

// ---------- маршруты ----------
let view = null;
function route() {
  if (view && view.destroy) view.destroy();
  const m = location.pathname.match(/^\/m\/([\w-]+)/);
  view = m ? new MeetingView(m[1]) : new HomeView();
}
function go(path) { history.pushState(null, '', path); route(); window.scrollTo(0, 0); }
window.addEventListener('popstate', route);
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[data-link]');
  if (a && !e.metaKey && !e.ctrlKey && a.origin === location.origin) { e.preventDefault(); go(a.pathname); }
});

// ---------- главная ----------
class HomeView {
  constructor() {
    const app = $('#app');
    app.replaceChildren($('#t-home').content.cloneNode(true));
    document.title = 'VoiceMind Meet';
    const form = $('#join-form');
    try { const last = localStorage.getItem('vm-last-host'); if (last) $('#url').placeholder = last + '/planerka'; } catch (e) {}
    form.addEventListener('submit', (e) => this.submit(e));
    this.load();
    this.timer = setInterval(() => this.load(), 5000);
  }
  destroy() { clearInterval(this.timer); }
  async submit(e) {
    e.preventDefault();
    const f = e.target, err = $('#join-error'), btn = f.querySelector('button[type=submit]');
    err.hidden = true;
    btn.disabled = true;
    try {
      const m = await api('/api/meetings', { method: 'POST', body: JSON.stringify({
        url: f.url.value, title: f.title.value, glossary: f.glossary.value }) });
      try { localStorage.setItem('vm-last-host', new URL(m.url).origin); } catch (e) {}
      go('/m/' + m.id);
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
    } finally { btn.disabled = false; }
  }
  async load() {
    let list;
    try { list = await api('/api/meetings'); } catch (e) { return; }
    const box = $('#meetings');
    if (!box) return;
    if (!list.length) {
      box.innerHTML = '<div class="empty">Встреч пока нет. Вставьте ссылку на созвон — бот подключится и начнёт расшифровку.</div>';
      return;
    }
    box.innerHTML = list.map((m) => `
      <a class="mcard" href="/m/${esc(m.id)}" data-link>
        <div class="mcard-top"><span class="chip ${m.status}">${STATUS[m.status] || m.status}</span><span class="meta">${dateStr(m.started_at || m.created_at)}</span></div>
        <h3>${esc(m.title)}</h3>
        <div class="mcard-bottom">
          <div class="stack">${m.participants.slice(0, 6).map((n, i) => avatar({ name: n, color: i })).join('')}</div>
          <span class="meta">${m.duration ? minutes(m.duration) : ''}${m.has_notes ? ' · протокол' : ''}</span>
        </div>
      </a>`).join('');
  }
}

// ---------- встреча ----------
class MeetingView {
  constructor(id) {
    this.id = id;
    this.m = null;
    this.partials = new Map();      // id участника → {start, text}
    this.tab = null;
    this.stick = true;
    this.done = new Set();
    try { this.done = new Set(JSON.parse(localStorage.getItem('vm-done-' + id) || '[]')); } catch (e) {}
    $('#app').replaceChildren($('#t-meeting').content.cloneNode(true));
    for (const b of document.querySelectorAll('.tabs button')) b.addEventListener('click', () => this.setTab(b.dataset.tab, true));
    const tr = $('#transcript');
    tr.addEventListener('scroll', () => {
      this.stick = tr.scrollHeight - tr.scrollTop - tr.clientHeight < 80;
      if (this.stick) $('#jump').hidden = true;
    });
    $('#jump').addEventListener('click', () => { this.stick = true; tr.scrollTop = tr.scrollHeight; $('#jump').hidden = true; });
    this.connect();
    this.clock = setInterval(() => this.renderMeta(), 1000);
  }
  destroy() {
    this.closed = true;
    clearInterval(this.clock);
    if (this.ws) this.ws.close();
  }

  connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = (this.ws = new WebSocket(`${proto}://${location.host}/api/meetings/${this.id}/ws`));
    ws.onmessage = (e) => this.onEvent(JSON.parse(e.data));
    ws.onclose = (e) => {
      if (this.closed) return;
      if (e.code === 4404) { $('#app').innerHTML = '<div class="placeholder"><div class="big">🔍</div>Встреча не найдена. <a href="/" data-link>Ко всем встречам</a></div>'; return; }
      setTimeout(() => !this.closed && this.connect(), 1500);
    };
  }

  onEvent(ev) {
    const m = this.m;
    switch (ev.type) {
      case 'snapshot':
        this.m = ev.meeting;
        this.m._clock = { now: ev.meeting.now, at: Date.now() };
        this.partials.clear();
        if (!this.tab) this.setTab(this.m.notes ? 'notes' : 'transcript');
        this.renderAll();
        return;
      case 'status':
        m.status = ev.status; m.error = ev.error;
        if (ev.status === 'live' && !m.started_at) m.started_at = Date.now() / 1000;
        if (ev.status !== 'live') { m.ended_at = m.ended_at || Date.now() / 1000; this.partials.clear(); }
        if (ev.status === 'live') this.resync();
        this.renderHead(); this.renderPeople(); this.renderTranscript(); this.renderNotes();
        return;
      case 'participant': {
        const i = m.participants.findIndex((p) => p.id === ev.participant.id);
        if (i >= 0) m.participants[i] = ev.participant; else m.participants.push(ev.participant);
        for (const s of m.transcript) if (s.speaker_id === ev.participant.id) s.speaker = ev.participant.name;
        this.renderPeople(); this.renderTranscript();
        return;
      }
      case 'speaking': {
        const p = m.participants.find((x) => x.id === ev.id);
        if (p) { p.speaking = ev.on; this.renderPeople(); }
        return;
      }
      case 'partial':
        if (ev.text) this.partials.set(ev.id, { start: ev.start, text: ev.text });
        else this.partials.delete(ev.id);
        this.renderTranscript();
        return;
      case 'segment': {
        const p = this.partials.get(ev.segment.speaker_id);
        if (p && p.start <= ev.segment.start + 0.05) this.partials.delete(ev.segment.speaker_id);
        m.transcript.push(ev.segment);
        m.pending = ev.pending;
        const i = m.participants.findIndex((x) => x.id === ev.participant.id);
        if (i >= 0) m.participants[i] = { ...ev.participant, speaking: m.participants[i].speaking };
        this.renderTranscript(); this.renderPeople();
        return;
      }
      case 'failure':
        m.failures = [...(m.failures || []), ev.failure]; m.incomplete = true;
        m.pending = ev.pending; this.renderHead(); return;
      case 'chat':
        m.chat.push(ev.message); this.renderChat(); return;
      case 'notes_status':
        m.notes_status = ev.status; m.notes_error = ev.error || '';
        this.renderNotes(); this.renderHead();
        return;
      case 'notes':
        m.notes = ev.notes; m.notes_status = 'ready'; m.title = ev.title || m.title; m.notes_at = Date.now() / 1000;
        this.renderHead(); this.renderNotes();
        if (this.tab !== 'notes' && m.status !== 'live') this.setTab('notes');
        return;
      case 'tick':
        m.pending = ev.pending; m._clock = { now: ev.t, at: Date.now() };
        return;
    }
  }

  async resync() {
    try { const full = await api('/api/meetings/' + this.id); full._clock = { now: full.now, at: Date.now() }; this.m = full; this.renderAll(); } catch (e) {}
  }

  setTab(tab, user) {
    this.tab = tab;
    for (const b of document.querySelectorAll('.tabs button')) b.setAttribute('aria-selected', String(b.dataset.tab === tab));
    $('#tab-notes').hidden = tab !== 'notes';
    $('#tab-transcript').hidden = tab !== 'transcript';
    if (tab === 'transcript' && user) { const tr = $('#transcript'); tr.scrollTop = tr.scrollHeight; this.stick = true; }
  }

  renderAll() { this.renderHead(); this.renderPeople(); this.renderTranscript(); this.renderNotes(); this.renderChat(); }

  elapsed() {
    const m = this.m;
    if (!m || !m.started_at) return 0;
    if (m.status === 'live' && m._clock) return m._clock.now + (Date.now() - m._clock.at) / 1000;
    return m.duration || ((m.ended_at || Date.now() / 1000) - m.started_at);
  }

  renderMeta() {
    const m = this.m;
    if (!m) return;
    const bits = [`<span class="chip ${m.status}">${STATUS[m.status] || m.status}${m.status === 'live' ? ' · ' + mmss(this.elapsed()) : ''}</span>`];
    bits.push(`<span>${dateStr(m.started_at || m.created_at)}</span>`);
    if (m.status !== 'live' && m.started_at) bits.push(`<span>${minutes(this.elapsed())}</span>`);
    bits.push(`<a href="${esc(m.url)}" target="_blank" rel="noopener" class="muted">${esc(m.url.replace(/^https:\/\//, ''))}</a>`);
    $('#mt-meta').innerHTML = bits.join('');
  }

  renderHead() {
    const m = this.m;
    $('#mt-title').textContent = m.title;
    document.title = m.title + ' — VoiceMind Meet';
    this.renderMeta();
    const acts = [];
    if (m.status === 'live' || m.status === 'joining') acts.push(`<button class="btn danger" id="a-stop">${icon('stop')}Завершить и сделать протокол</button>`);
    if (m.transcript.length && m.status !== 'processing' && m.status !== 'joining') {
      acts.push(`<button class="btn" id="a-notes" ${m.notes_status === 'working' ? 'disabled' : ''}>${icon('spark')}${m.notes ? 'Обновить протокол' : 'Сделать протокол'}</button>`);
    }
    if (m.transcript.length) acts.push(`<div class="menu"><button class="btn primary" id="a-export">${icon('down')}Скачать</button></div>`);
    if (m.status === 'done' || m.status === 'error') acts.push(`<button class="btn ghost" id="a-del" title="Удалить встречу">${icon('trash')}</button>`);
    $('#mt-actions').innerHTML = acts.join('');
    $('#a-stop')?.addEventListener('click', async (e) => {
      e.currentTarget.disabled = true;
      try { await api(`/api/meetings/${this.id}/stop`, { method: 'POST' }); } catch (ex) { toast(ex.message); }
    });
    $('#a-notes')?.addEventListener('click', async () => {
      try { await api(`/api/meetings/${this.id}/notes`, { method: 'POST' }); this.setTab('notes', true); } catch (ex) { toast(ex.message); }
    });
    $('#a-export')?.addEventListener('click', (e) => this.exportMenu(e.currentTarget.parentElement));
    $('#a-del')?.addEventListener('click', async () => {
      if (!confirm('Удалить встречу вместе с записью и протоколом? Это нельзя отменить.')) return;
      try { await api(`/api/meetings/${this.id}`, { method: 'DELETE' }); go('/'); } catch (ex) { toast(ex.message); }
    });

    const banner = $('#mt-banner');
    if (m.status === 'joining') banner.innerHTML = `<div class="banner info"><span class="spinner"></span>Бот подключается к встрече… Обычно это 5–10 секунд.</div>`;
    else if (m.status === 'error') banner.innerHTML = `<div class="banner error">⚠ ${esc(m.error || 'Что-то пошло не так')}</div>`;
    else if (m.status === 'processing') banner.innerHTML = `<div class="banner info"><span class="spinner"></span>Встреча завершена. Дораспознаю последние реплики и пишу протокол…</div>`;
    else banner.innerHTML = '';
    if (m.incomplete) banner.innerHTML += `<div class="banner error">⚠ Расшифровка неполная: не обработано реплик — ${(m.failures || []).length}. Аудио сохранено; протокол может пропускать детали.</div>`;
  }

  exportMenu(host) {
    const old = host.querySelector('.menu-list');
    if (old) { old.remove(); return; }
    const list = document.createElement('div');
    list.className = 'menu-list';
    list.innerHTML = `
      <a href="/api/meetings/${this.id}/export.docx">${icon('doc')}Word (.docx)</a>
      <a href="/api/meetings/${this.id}/export.md">${icon('md')}Markdown (.md)</a>
      <button data-copy>${icon('copy')}Скопировать протокол</button>
      <button data-print>${icon('print')}Печать / PDF</button>`;
    host.appendChild(list);
    list.querySelector('[data-copy]').addEventListener('click', async () => {
      const r = await fetch(`/api/meetings/${this.id}/export.md`);
      const md = await r.text();
      const cut = md.indexOf('\n## Расшифровка');
      try { await navigator.clipboard.writeText(cut > 0 ? md.slice(0, cut) : md); toast('Протокол скопирован'); } catch (e) { toast('Не удалось скопировать'); }
      list.remove();
    });
    list.querySelector('[data-print]').addEventListener('click', () => { list.remove(); this.setTab('notes'); setTimeout(() => print(), 50); });
    setTimeout(() => document.addEventListener('click', function off(e) { if (!host.contains(e.target)) { list.remove(); document.removeEventListener('click', off); } }), 0);
  }

  renderPeople() {
    const m = this.m;
    const total = Math.max(1, ...m.participants.map((p) => p.talk_time));
    const people = [...m.participants].sort((a, b) => (a.left_at != null) - (b.left_at != null) || b.talk_time - a.talk_time || a.color - b.color);
    $('#people').innerHTML = people.length ? people.map((p) => `
      <li class="person ${p.speaking ? 'speaking' : ''} ${p.left_at != null && m.status === 'live' ? 'gone' : ''}" style="--c:${color(p.color)}">
        ${avatar(p)}
        <div>
          <div class="pname"><button data-rename="${esc(p.id)}" title="Переименовать">${esc(p.name)}</button><span class="tt">${p.talk_time ? mmss(p.talk_time) : ''}</span></div>
          <div class="bar"><i style="width:${(100 * p.talk_time / total).toFixed(1)}%"></i></div>
        </div>
      </li>`).join('') : `<li class="muted">${m.status === 'joining' ? 'Скоро появятся' : 'В комнате пока никого'}</li>`;
    for (const b of document.querySelectorAll('[data-rename]')) b.addEventListener('click', () => this.rename(b.dataset.rename));
  }

  async rename(pid) {
    const p = this.m.participants.find((x) => x.id === pid);
    const name = prompt('Как подписывать этого участника?', p ? p.name : '');
    if (!name || !name.trim()) return;
    try { await api(`/api/meetings/${this.id}/participants/${pid}`, { method: 'POST', body: JSON.stringify({ name: name.trim() }) }); } catch (ex) { toast(ex.message); }
  }

  renderChat() {
    const m = this.m;
    $('#chat-box').hidden = !m.chat.length;
    $('#chat').innerHTML = m.chat.map((c) => `<li><b>${esc(c.name || 'Гость')}</b> <span class="muted">${mmss(c.t)}</span><br>${esc(c.text)}</li>`).join('');
  }

  renderTranscript() {
    const m = this.m;
    const tr = $('#transcript');
    const byId = Object.fromEntries(m.participants.map((p) => [p.id, p]));
    const items = [...m.transcript].sort((a, b) => a.start - b.start).map((s) => ({ ...s, partial: false }));
    for (const [id, p] of this.partials) items.push({ speaker_id: id, start: p.start, text: p.text, partial: true });
    items.sort((a, b) => a.start - b.start);
    $('#seg-count').textContent = m.transcript.length || '';

    if (!items.length) {
      tr.innerHTML = m.status === 'live'
        ? '<div class="placeholder"><div class="big">🎙</div>Бот в комнате и слушает. Текст появится, как только кто-нибудь заговорит.</div>'
        : m.status === 'joining' ? '<div class="placeholder"><div class="big">⏳</div>Подключаюсь…</div>'
        : '<div class="placeholder">Расшифровки нет.</div>';
      return;
    }
    const groups = [];
    for (const it of items) {
      const g = groups[groups.length - 1];
      if (g && g.id === it.speaker_id && it.start - g.end < 30) { g.items.push(it); g.end = Math.max(g.end, it.end || it.start); }
      else groups.push({ id: it.speaker_id, start: it.start, end: it.end || it.start, items: [it] });
    }
    tr.innerHTML = groups.map((g) => {
      const p = byId[g.id] || { name: 'Участник', color: 0 };
      return `<div class="turn" style="--c:${color(p.color)}">${avatar(p)}<div>
        <div class="turn-head"><b>${esc(p.name)}</b><time>${mmss(g.start)}</time></div>
        ${g.items.map((it) => `<p class="${it.partial ? 'partial' : ''}">${esc(it.text)}</p>`).join('')}
      </div></div>`;
    }).join('');
    if (this.stick) tr.scrollTop = tr.scrollHeight;
    else if (m.status === 'live') $('#jump').hidden = false;
  }

  renderNotes() {
    const m = this.m;
    const box = $('#tab-notes');
    const n = m.notes;
    const working = m.notes_status === 'working';
    if (!n) {
      if (working) { box.innerHTML = skeleton('Пишу протокол — обычно это 10–40 секунд…'); return; }
      if (m.notes_status === 'error') { box.innerHTML = `<div class="placeholder"><div class="big">⚠</div>${esc(m.notes_error)}</div>`; return; }
      box.innerHTML = m.status === 'live'
        ? `<div class="placeholder"><div class="big">📝</div>Протокол появится после встречи.<br><span class="muted">${m.transcript.length ? 'Можно собрать черновик уже сейчас — кнопка «Сделать протокол».' : 'Пока никто не говорил.'}</span></div>`
        : `<div class="placeholder">Протокола нет${m.transcript.length ? '' : ': во встрече никто не говорил'}.</div>`;
      return;
    }
    const people = Object.fromEntries(m.participants.map((p) => [p.name.toLowerCase(), p]));
    const owner = (name) => {
      if (!name) return '';
      const p = people[name.toLowerCase()] || { name, color: 7 };
      return `<span class="owner">${avatar(p)}${esc(name)}</span>`;
    };
    const sec = (title, count, body) => `<section class="nsec"><h2>${title}${count ? `<span class="n">${count}</span>` : ''}</h2>${body}</section>`;
    const parts = [];
    if (working) parts.push('<div class="banner info" style="margin:0"><span class="spinner"></span>Обновляю протокол по свежей расшифровке…</div>');
    if (n.summary) parts.push(`<p class="summary">${esc(n.summary)}</p>`);
    if (n.decisions.length) parts.push(sec('Решения', n.decisions.length, `<ul class="decisions">${n.decisions.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>`));
    if (n.action_items.length) parts.push(sec('Задачи', n.action_items.length, `<div class="tasks">${n.action_items.map((a, i) => {
      const key = a.task.slice(0, 80);
      const done = this.done.has(key);
      return `<label class="task ${done ? 'done' : ''}"><input type="checkbox" data-task="${esc(key)}" ${done ? 'checked' : ''}>
        <span class="ttext">${esc(a.task)}</span>
        <span class="tmeta">${owner(a.owner)}${a.due ? `<span class="due">${icon('cal')}${esc(a.due)}</span>` : ''}</span></label>`;
    }).join('')}</div>`));
    if (n.topics.length) parts.push(sec('Что обсуждали', '', `<div class="topics">${n.topics.map((t) => `<div class="topic"><h3>${esc(t.title)}</h3><ul>${t.points.map((p) => `<li>${esc(p)}</li>`).join('')}</ul></div>`).join('')}</div>`));
    if (n.open_questions.length) parts.push(sec('Открытые вопросы', n.open_questions.length, `<ul class="questions">${n.open_questions.map((q) => `<li>${esc(q)}</li>`).join('')}</ul>`));
    const stale = m.transcript.length - (n.based_on_segments || 0);
    parts.push(`<div class="nfoot"><span>Составлено автоматически по ${n.based_on_segments || m.transcript.length} ${plural(n.based_on_segments || m.transcript.length, 'реплике', 'репликам', 'репликам')} за ${n.generated_in ?? '—'} с · модель работает на этом сервере</span>${stale > 0 ? `<span>После протокола добавилось реплик: ${stale}</span>` : ''}</div>`);
    box.innerHTML = `<div class="notes">${parts.join('')}</div>`;
    for (const c of box.querySelectorAll('[data-task]')) c.addEventListener('change', () => {
      if (c.checked) this.done.add(c.dataset.task); else this.done.delete(c.dataset.task);
      c.closest('.task').classList.toggle('done', c.checked);
      try { localStorage.setItem('vm-done-' + this.id, JSON.stringify([...this.done])); } catch (e) {}
    });
  }
}

function skeleton(text) {
  return `<div class="skeleton"><p class="muted" style="margin:0 0 8px">${esc(text)}</p><i style="width:92%"></i><i style="width:78%"></i><i style="width:85%"></i><br><i style="width:40%"></i><i style="width:66%"></i><i style="width:58%"></i></div>`;
}

function icon(name) {
  const p = {
    stop: '<rect x="6" y="6" width="12" height="12" rx="2.5"/>',
    spark: '<path d="M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6L4.5 10.5l5.6-1.9z"/>',
    down: '<path d="M12 4v11m0 0l-4.5-4.5M12 15l4.5-4.5M5 20h14"/>',
    trash: '<path d="M4 7h16M9 7V4.5h6V7m-8 0l1 13h8l1-13"/>',
    doc: '<path d="M7 3h7l5 5v13H7zM14 3v5h5"/>',
    md: '<path d="M3 6h18v12H3zM6.5 15V9l2.5 3 2.5-3v6M17 9v6m0 0l-2-2m2 2l2-2"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 00-1-1H5a1 1 0 00-1 1v10a1 1 0 001 1h3"/>',
    print: '<path d="M7 9V3h10v6M6 18H4v-7h16v7h-2M7 14h10v7H7z"/>',
    cal: '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M4 10h16M9 3v4M15 3v4"/>',
  }[name];
  const fill = name === 'stop' || name === 'spark' ? 'currentColor' : 'none';
  return `<svg viewBox="0 0 24 24" fill="${fill}" stroke="currentColor" stroke-width="${fill === 'none' ? 1.8 : 0}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${p}</svg>`;
}

route();
