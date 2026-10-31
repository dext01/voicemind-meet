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
let session = {role:'editor', workspace:'Рабочее пространство'};
const readOnly = () => session.role === 'viewer';
const STATUS = { joining: 'Подключается', live: 'Идёт запись', processing: 'Пишу протокол', done: 'Готово', error: 'Ошибка', reconnecting: 'Переподключается', interrupted: 'Прервано' };

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opts });
  if (r.status === 401) { location.replace('/login'); throw new Error('Войдите в рабочее пространство'); }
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
  view = location.pathname === '/help' ? new HelpView() : location.pathname === '/access' ? new AccessView() : location.pathname === '/settings' ? new SystemView() : m ? new MeetingView(m[1]) : new HomeView();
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
    $('#workspace-name').textContent = session.workspace;
    $('#viewer-notice').hidden = !readOnly();
    $('#source-modes').hidden = readOnly();
    const form = $('#join-form');
    if(readOnly()) form.hidden=true;
    for(const b of document.querySelectorAll('[data-mode]')) b.onclick=()=>{
      const upload=b.dataset.mode==='upload';form.hidden=upload;$('#upload-section').hidden=!upload;
      for(const x of document.querySelectorAll('[data-mode]'))x.classList.toggle('active',x===b);
    };
    $('#upload-form').onsubmit=e=>this.upload(e);
    $('#cancel-upload').onclick=()=>this.uploadRequest?.abort();
    $('#file-limits').textContent=`До ${Math.floor(session.limits.upload_bytes/1024**2)} МБ и ${session.limits.minutes} минут на запись. Одновременно: ${session.limits.meetings}.`;
    $('#storage-note').textContent=`Перед записью предупредите участников. Аудио: ${session.limits.audio_days ? session.limits.audio_days+' дней' : 'без автоматического удаления'}, история: ${session.limits.meeting_days ? session.limits.meeting_days+' дней' : 'без автоматического удаления'}. Скачайте нужное заранее.`;
    $('#jitsi-hint').textContent='Сначала войдите в комнату сами, затем позовите бота. Доступные серверы: '+session.allowed_hosts.join(', ')+'.';
    try { const last = localStorage.getItem('vm-last-host'); if (last) $('#url').placeholder = last + '/planerka'; } catch (e) {}
    form.addEventListener('submit', (e) => this.submit(e));
    this.query = '';
    $('#meeting-search').addEventListener('input', (e) => { this.query = e.target.value; clearTimeout(this.searchTimer); this.searchTimer = setTimeout(() => this.load(), 200); });
    this.load();
    this.availability();
    this.timer = setInterval(() => this.load(), 5000);
    this.availabilityTimer = setInterval(() => this.availability(), 5000);
  }
  destroy() { this.destroyed=true;this.uploadRequest?.abort();clearInterval(this.timer);clearInterval(this.availabilityTimer); clearTimeout(this.searchTimer); }
  async availability(){
    if(readOnly())return;
    try{
      const r=await api('/api/availability');if(this.destroyed)return;
      $('#availability').innerHTML=r.busy?`<p class="notice">Сейчас обрабатывается ${r.active.length} ${plural(r.active.length,'встреча','встречи','встреч')}. Начните следующую после завершения. ${r.active.map(m=>`<a href="/m/${esc(m.id)}" data-link>${esc(m.title)}</a>`).join(' · ')}</p>`:'';
      this.busy=r.busy;
    }catch(e){if(!this.destroyed)$('#availability').innerHTML='<p class="notice">Нет связи с VoiceMind. Проверьте, что компьютер с программой включён и подключён к сети.</p>';}
  }
  upload(e) {
    e.preventDefault();const form=e.target,file=form.elements.recording.files[0],error=$('#upload-error'),progress=$('#upload-progress'),button=form.querySelector('[type=submit]'),cancel=$('#cancel-upload');
    if(!file)return;
    if(this.busy){error.textContent='Дождитесь завершения текущей обработки — ссылка на неё выше.';error.hidden=false;return;}
    if(!file.size || file.size>session.limits.upload_bytes){error.textContent=`Выберите непустой файл до ${Math.floor(session.limits.upload_bytes/1024**2)} МБ.`;error.hidden=false;return;}
    error.hidden=true;button.disabled=true;cancel.hidden=false;progress.hidden=false;progress.value=0;
    const xhr=this.uploadRequest=new XMLHttpRequest();
    xhr.open('POST','/api/import?filename='+encodeURIComponent(file.name)+'&title='+encodeURIComponent(form.elements.title.value));
    xhr.setRequestHeader('Content-Type','application/octet-stream');
    xhr.upload.onprogress=e=>{if(e.lengthComputable)progress.value=e.loaded/e.total*100;};
    const done=msg=>{if(this.destroyed)return;button.disabled=false;cancel.hidden=true;error.textContent=msg;error.hidden=!msg;};
    xhr.onload=()=>{let data={};try{data=JSON.parse(xhr.responseText);}catch(e){}if(xhr.status===202){this.uploadRequest=null;go('/m/'+data.id);}else done(typeof data.detail==='string'?data.detail:'Не удалось загрузить запись ('+xhr.status+')');};
    xhr.onerror=()=>done('Связь прервалась. Повторите загрузку');xhr.onabort=()=>done('Загрузка отменена');xhr.send(file);
  }
  async submit(e) {
    e.preventDefault();
    const f = e.target, err = $('#join-error'), btn = f.querySelector('button[type=submit]');
    err.hidden = true;
    btn.disabled = true;
    try {
      if(this.busy)throw new Error('Сначала завершите текущую встречу или дождитесь обработки — ссылка на неё выше.');
      let address;try{address=new URL(f.url.value.trim());}catch(e){throw new Error('Вставьте полную ссылку на комнату Jitsi, начиная с https://');}
      if(address.protocol!=='https:' || !session.allowed_hosts.includes(address.host.toLowerCase()))throw new Error('Поддерживается Jitsi на '+session.allowed_hosts.join(', ')+'. Запись из другого сервиса можно загрузить файлом.');
      const m = await api('/api/meetings', { method: 'POST', body: JSON.stringify({
        url: f.url.value, title: f.title.value, glossary: f.glossary.value, password: f.password.value }) });
      try { localStorage.setItem('vm-last-host', new URL(m.url).origin); } catch (e) {}
      go('/m/' + m.id);
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
    } finally { btn.disabled = false; }
  }
  async load() {
    let list;
    try { list = await api('/api/meetings?q=' + encodeURIComponent(this.query || '')); } catch (e) { return; }
    const box = $('#meetings');
    if (!box || this.destroyed) return;
    if (!list.length) {
      box.innerHTML = `<div class="empty">${this.query ? 'Ничего не найдено. Попробуйте другое слово или имя.' : 'Здесь появятся ваши встречи. Подключите бота или загрузите первую запись.'}</div>`;
      return;
    }
    box.innerHTML = list.map((m) => `
      <a class="mcard" href="/m/${esc(m.id)}" data-link>
        <div class="mcard-top"><span class="chip ${m.status}">${STATUS[m.status] || m.status}</span><span class="meta">${dateStr(m.started_at || m.created_at)}</span></div>
        <h3>${esc(m.title)}</h3>
        <div class="mcard-bottom">
          <div class="stack">${m.participants.slice(0, 6).map((n, i) => avatar({ name: n, color: i })).join('')}</div>
          <span class="meta">${m.duration ? minutes(m.duration) : ''}${m.has_notes ? (m.review_status==='approved'?' · проверен':' · черновик') : ''}</span>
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
    $('#transcript-search').oninput=()=>this.renderTranscript();
    this.connect();
    this.clock = setInterval(() => this.renderMeta(), 1000);
  }
  destroy() {
    this.closed = true;
    clearInterval(this.clock);
    if (this.ws) this.ws.close();
    clearTimeout(this.reconnectTimer);
    this.editor?.close();
    this.shareDialog?.close();
    const audio = $('#audio-player'); if (audio) audio.pause();
  }

  connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = (this.ws = new WebSocket(`${proto}://${location.host}/api/meetings/${this.id}/ws`));
    ws.onopen=()=>{if(this.closed)return;$('#connection-status').hidden=true;this.retryCount=0;};
    ws.onmessage = (e) => this.onEvent(JSON.parse(e.data));
    ws.onclose = (e) => {
      if (this.closed) return;
      if(e.code===4401){location.replace('/login?next='+encodeURIComponent('/m/'+this.id));return;}
      if (e.code === 4404) { $('#app').innerHTML = '<div class="placeholder"><div class="big">🔍</div>Встреча не найдена. <a href="/" data-link>Ко всем встречам</a></div>'; return; }
      const status=$('#connection-status');status.hidden=false;status.className='banner error';status.textContent='Связь с VoiceMind потеряна. Пытаюсь подключиться. Если Mac уснул или выключен, попросите владельца включить его.';
      this.reconnectTimer=setTimeout(() => !this.closed && this.connect(), Math.min(1500*2**(this.retryCount||0),15000));this.retryCount=(this.retryCount||0)+1;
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
        if (['done','error','interrupted','processing'].includes(ev.status)) { m.ended_at = m.ended_at || Date.now() / 1000; this.partials.clear(); }
        if (['live','done','error','interrupted'].includes(ev.status)) this.resync();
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
      case 'import_progress': m.source=ev.source;m.pending=ev.pending;this.renderHead();return;
      case 'joining_phase':
        m.join_phase = ev.phase; this.renderHead(); return;
      case 'segment_update': {
        const i = m.transcript.findIndex(s => s.id === ev.segment.id);
        if (i >= 0) m.transcript[i] = ev.segment;
        this.renderTranscript(); this.resync(); return;
      }
      case 'title': m.title = ev.title; this.renderHead(); return;
      case 'task_done':
        if (m.notes?.action_items[ev.index]) m.notes.action_items[ev.index].done = ev.done;
        m.notes_version = ev.notes_version; this.renderNotes(); return;
      case 'chat':
        m.chat.push(ev.message); this.renderChat(); return;
      case 'notes_status':
        m.notes_status = ev.status; m.notes_error = ev.error || '';
        this.renderNotes(); this.renderHead();
        return;
      case 'notes':
        m.notes = ev.notes; m.notes_status = 'ready'; m.title = ev.title || m.title; m.notes_at = Date.now() / 1000; m.notes_version = ev.notes_version || m.notes_version;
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
    if(m.source?.kind==='upload')bits.push(`<span>Загруженная запись · ${esc(m.source.name)}</span>`);
    else bits.push(`<a href="${esc(m.url)}" target="_blank" rel="noopener" class="muted">${esc(m.url.replace(/^https:\/\//, ''))}</a>`);
    $('#mt-meta').innerHTML = bits.join('');
  }

  renderHead() {
    const m = this.m;
    $('#mt-title').textContent = m.title;
    document.title = m.title + ' — VoiceMind Meet';
    this.renderMeta();
    const acts = [];
    if (['live', 'joining', 'reconnecting'].includes(m.status)) acts.push(`<button class="btn danger" id="a-stop">${icon('stop')}Завершить и сделать протокол</button>`);
    if (m.transcript.length && m.status !== 'processing' && m.status !== 'joining') {
      acts.push(`<button class="btn" id="a-notes" ${m.notes_status === 'working' ? 'disabled' : ''}>${icon('spark')}${m.notes ? 'Обновить протокол' : 'Сделать протокол'}</button>`);
    }
    if (m.transcript.length) acts.push(`<div class="menu"><button class="btn primary" id="a-export">${icon('down')}Скачать</button></div>`);
    if(m.notes)acts.push('<button class="btn" id="a-share">Передать команде</button>');
    if (['done', 'error', 'interrupted'].includes(m.status) && (m.failures?.length || m.status === 'interrupted' || (m.source?.kind==='upload' && m.status==='error'))) acts.push('<button class="btn" id="a-retry">Дораспознать сохранённый звук</button>');
    if (['done', 'error', 'interrupted'].includes(m.status)) acts.push(`<button class="btn ghost" id="a-del" title="Удалить встречу">${icon('trash')}</button>`);
    $('#mt-actions').innerHTML = readOnly() ? acts.filter(x=>x.includes('a-export')||x.includes('a-share')).join('') : acts.join('');
    $('#a-retry')?.addEventListener('click', async e => {
      e.currentTarget.disabled = true;
      try { await api(`/api/meetings/${this.id}/retry-asr`, { method: 'POST' }); await this.resync(); }
      catch (ex) { toast(ex.message); e.currentTarget.disabled = false; }
    });
    $('#a-stop')?.addEventListener('click', async (e) => {
      e.currentTarget.disabled = true;
      try { await api(`/api/meetings/${this.id}/stop`, { method: 'POST' }); } catch (ex) { toast(ex.message); }
    });
    $('#a-notes')?.addEventListener('click', async () => {
      try { await api(`/api/meetings/${this.id}/notes`, { method: 'POST' }); this.setTab('notes', true); } catch (ex) { toast(ex.message); }
    });
    $('#a-export')?.addEventListener('click', (e) => this.exportMenu(e.currentTarget.parentElement));
    $('#a-share')?.addEventListener('click',()=>{this.shareDialog=showShare(this.m);});
    $('#a-del')?.addEventListener('click', async () => {
      if (!confirm('Удалить встречу вместе с записью и протоколом? Это нельзя отменить.')) return;
      try { await api(`/api/meetings/${this.id}`, { method: 'DELETE' }); go('/'); } catch (ex) { toast(ex.message); }
    });

    const banner = $('#mt-banner');
    if (m.status === 'joining') banner.innerHTML = `<div class="banner info"><span class="spinner"></span>${esc(({lobby:'Бот ждёт в лобби. Впустите «VoiceMind · протокол» в комнате.', password:'Ожидаю пароль комнаты…', moderator:'Сервер ждёт модератора. Войдите в комнату первым.'})[m.join_phase] || 'Бот подключается к встрече…')}</div>`;
    else if (m.status === 'reconnecting') banner.innerHTML = '<div class="banner info">Восстанавливаю соединение. Пропуск звука будет отмечен в протоколе.</div>';
    else if (m.status === 'interrupted') banner.innerHTML = `<div class="banner error">${esc(m.error || 'Запись была прервана. Сохранённые реплики можно восстановить.')}</div>`;
    else if (m.status === 'error') banner.innerHTML = `<div class="banner error">⚠ ${esc(m.error || 'Что-то пошло не так')}</div>`;
    else if(m.status==='processing' && m.source?.kind==='upload') banner.innerHTML = `<div class="banner info"><span class="spinner"></span>${esc(({queued:'Запись сохранена. Готовлю обработку…',decoding:'Подготавливаю аудиодорожку…',transcribing:'Распознаю запись',notes:'Проверяю протокол по расшифровке…'})[m.source.stage] || 'Обрабатываю запись…')}${m.source.stage==='transcribing'?' · '+Math.round((m.source.progress||0)*100)+'% аудио':''}</div>`;
    else if (m.status === 'processing') banner.innerHTML = `<div class="banner info"><span class="spinner"></span>Встреча завершена. Дораспознаю последние реплики и пишу протокол…</div>`;
    else banner.innerHTML = '';
    if (m.incomplete) banner.innerHTML += `<div class="banner error">⚠ Расшифровка неполная: не обработано реплик — ${(m.failures || []).length}, разрывов записи — ${(m.incidents || []).length}. Аудио сохранено; протокол может пропускать детали.</div>`;
  }

  exportMenu(host) {
    const old = host.querySelector('.menu-list');
    if (old) { old.remove(); return; }
    const list = document.createElement('div');
    list.className = 'menu-list';
    list.innerHTML = `
      <a href="/api/meetings/${this.id}/export.html">${icon('doc')}Протокол для отправки (.html)</a>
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
    const term=($('#transcript-search').value||'').trim().toLocaleLowerCase('ru');
    if(term){for(let i=items.length-1;i>=0;i--)if(!((items[i].text||'')+' '+(byId[items[i].speaker_id]?.name||'')).toLocaleLowerCase('ru').includes(term))items.splice(i,1);}
    items.sort((a, b) => a.start - b.start);
    $('#seg-count').textContent = m.transcript.length || '';

    if (!items.length) {
      tr.innerHTML = term ? '<div class="placeholder">Совпадений нет. Попробуйте другое слово.</div>' : m.status === 'live'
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
        ${g.items.map((it) => `<div class="utterance ${it.partial ? 'partial' : ''}">${!it.partial ? `<button class="time-link" data-play="${it.id}" title="Прослушать реплику">${mmss(it.start)}</button>` : ''}<p>${esc(it.text)}</p>${!it.partial ? `<button class="edit-segment" data-edit="${it.id}" aria-label="Исправить реплику">Изменить</button>` : ''}</div>`).join('')}
      </div></div>`;
    }).join('');
    for (const button of tr.querySelectorAll('[data-play]')) button.onclick = () => this.playSegment(Number(button.dataset.play));
    for (const button of tr.querySelectorAll('[data-edit]')) button.onclick = () => this.editSegment(Number(button.dataset.edit));
    if (this.stick) tr.scrollTop = tr.scrollHeight;
    else if (m.status === 'live') $('#jump').hidden = false;
  }

  async playSegment(id) {
    const seg = this.m.transcript.find(s => s.id === id); if (!seg) return;
    const player = $('#audio-player');
    const url = `/api/meetings/${this.id}/audio/${encodeURIComponent(seg.speaker_id)}`;
    $('#audio-label').textContent = `${seg.speaker} · ${mmss(seg.start)}`;
    try {
      if (player.getAttribute('src') !== url) {
        player.src = url;
        await new Promise((resolve, reject) => { player.onloadedmetadata = resolve; player.onerror = reject; player.load(); });
      }
      player.currentTime = seg.start; await player.play();
    } catch (e) { toast('Не удалось воспроизвести запись. Возможно, срок хранения аудио истёк.'); }
  }

  editSegment(id) {
    const seg = this.m.transcript.find(s => s.id === id); if (!seg) return;
    this.editor = editDialog('Исправить реплику', `<label>${esc(seg.speaker)} · ${mmss(seg.start)}<textarea name="text" rows="5" maxlength="4000" required>${esc(seg.text)}</textarea></label>`, async form => {
      await api(`/api/meetings/${this.id}/segments/${id}`, {method:'PUT',body:JSON.stringify({text:form.elements.text.value,base_text:seg.text})});
      await this.resync();
    });
  }

  editNotes() {
    const n = this.m.notes, version = this.m.notes_version;
    const text = (name, label, value) => `<label>${label}<textarea name="${name}" rows="4">${esc(value)}</textarea></label>`;
    const taskRow = a => `<div class="task-editor" data-index="${n.action_items.indexOf(a)}"><label>Задача<textarea name="task" maxlength="600" rows="2">${esc(a.task || '')}</textarea></label><label>Ответственный<input name="owner" value="${esc(a.owner || '')}" maxlength="80"></label><label>Срок<input name="due" value="${esc(a.due || '')}" maxlength="80"></label><button type="button" class="btn" data-remove>Удалить</button></div>`;
    const body = text('summary','Кратко',n.summary) + text('decisions','Решения — по одному в строке',n.decisions.join('\n')) +
      `<fieldset><legend>Задачи</legend><div id="task-rows">${n.action_items.map(taskRow).join('')}</div><button type="button" id="add-task" class="btn">Добавить задачу</button></fieldset>` +
      n.topics.map((t,i)=>text('topic'+i, t.title, t.points.join('\n'))).join('') + text('questions','Открытые вопросы — по одному в строке',n.open_questions.join('\n'));
    const lines = s => s.split('\n').map(s=>s.trim()).filter(Boolean);
    this.editor = editDialog('Проверить и исправить протокол', body, async form => {
      const tasks = [...form.querySelectorAll('.task-editor')].map(r=>{
        const a = {task:r.querySelector('[name=task]').value,owner:r.querySelector('[name=owner]').value,due:r.querySelector('[name=due]').value};
        const old = n.action_items[Number(r.dataset.index)] || {};
        const unchanged = ['task','owner','due'].every(k => a[k] === (old[k] || ''));
        return {...a,done:!!old.done,...(unchanged ? {quote:old.quote || '',source_segment_ids:old.source_segment_ids || []} : {})};
      });
      await api(`/api/meetings/${this.id}/notes`,{method:'PUT',body:JSON.stringify({base_version:version,
        summary:form.elements.summary.value,decisions:lines(form.elements.decisions.value),action_items:tasks,
        topics:n.topics.map((t,i)=>({title:t.title,points:lines(form.elements['topic'+i].value)})),open_questions:lines(form.elements.questions.value)})});
      await this.resync();
    });
    const wire = () => this.editor.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>b.closest('.task-editor').remove());
    this.editor.querySelector('#add-task').onclick=()=>{this.editor.querySelector('#task-rows').insertAdjacentHTML('beforeend',taskRow({}));wire();}; wire();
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
    const parts = [`<div class="review-bar"><span>${n.review_status === 'approved' ? '✓ Проверено человеком' : 'Черновик — проверьте решения и ответственных'}</span><button class="btn" id="edit-notes" ${working ? 'disabled' : ''}>Исправить</button>${n.review_status !== 'approved' ? `<button class="btn primary" id="approve-notes" ${working ? 'disabled' : ''}>Я проверил протокол</button>` : ''}</div>`];
    if (working) parts.push('<div class="banner info" style="margin:0"><span class="spinner"></span>Обновляю протокол по свежей расшифровке…</div>');
    if (n.summary) parts.push(`<p class="summary">${esc(n.summary)}</p>`);
    if (n.decisions.length) parts.push(sec('Решения', n.decisions.length, `<ul class="decisions">${n.decisions.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>`));
    if (n.action_items.length) parts.push(sec('Задачи', n.action_items.length, `<div class="tasks">${n.action_items.map((a, i) => {
      const key = a.task.slice(0, 80);
      const done = !!a.done;
      return `<label class="task ${done ? 'done' : ''}"><input type="checkbox" data-task="${i}" ${done ? 'checked' : ''}>
        <span class="ttext"><span class="task-title">${esc(a.task)}</span>${a.quote ? `<small class="evidence">«${esc(a.quote)}» ${a.source_checked ? '' : '· цитата требует проверки'}${a.source_segment_ids?.length ? `<button type="button" class="source-link" data-source="${a.source_segment_ids[0]}">К реплике →</button>` : ''}</small>` : '<small class="evidence">Проверьте задачу по расшифровке</small>'}</span>
        <span class="tmeta">${owner(a.owner)}${a.due ? `<span class="due">${icon('cal')}${esc(a.due)}</span>` : ''}</span></label>`;
    }).join('')}</div>`));
    if (n.topics.length) parts.push(sec('Что обсуждали', '', `<div class="topics">${n.topics.map((t) => `<div class="topic"><h3>${esc(t.title)}</h3><ul>${t.points.map((p) => `<li>${esc(p)}</li>`).join('')}</ul></div>`).join('')}</div>`));
    if (n.open_questions.length) parts.push(sec('Открытые вопросы', n.open_questions.length, `<ul class="questions">${n.open_questions.map((q) => `<li>${esc(q)}</li>`).join('')}</ul>`));
    const stale = m.transcript.length - (n.based_on_segments || 0);
    const changed = n.based_on_revision !== undefined && n.based_on_revision !== m.revision;
    parts.push(`<div class="nfoot"><span>Составлено автоматически по ${n.based_on_segments || m.transcript.length} ${plural(n.based_on_segments || m.transcript.length, 'реплике', 'репликам', 'репликам')} за ${n.generated_in ?? '—'} с · модель работает на этом сервере</span>${changed ? `<span>Расшифровка изменена — обновите протокол</span>` : stale > 0 ? `<span>После протокола добавилось реплик: ${stale}</span>` : ''}</div>`);
    box.innerHTML = `<div class="notes">${parts.join('')}</div>`;
    $('#edit-notes')?.addEventListener('click', () => this.editNotes());
    $('#approve-notes')?.addEventListener('click', async () => {
      if (this.m.incomplete && !confirm('Есть пропуски записи или ошибки. Вы проверили протокол с учётом этих пропусков?')) return;
      try { await api(`/api/meetings/${this.id}/approve`, {method:'POST', body:JSON.stringify({base_version:this.m.notes_version, acknowledge_incomplete:!!this.m.incomplete})}); await this.resync(); }
      catch (e) { toast(e.message); }
    });
    for (const b of box.querySelectorAll('[data-source]')) b.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); this.setTab('transcript'); this.playSegment(Number(b.dataset.source)); });
    for (const c of box.querySelectorAll('[data-task]')) c.addEventListener('change', async () => {
      const index = Number(c.dataset.task);
      try { await api(`/api/meetings/${this.id}/notes/tasks/${index}`, {method:'PATCH', body:JSON.stringify({done:c.checked, task:m.notes.action_items[index].task})}); }
      catch (e) { c.checked = !c.checked; toast(e.message); }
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

class SystemView {
  constructor(){this.load();this.timer=setInterval(()=>this.load(),30000);}
  destroy(){this.destroyed=true;clearInterval(this.timer);}
  async load(){
    const app=$('#app');
    if(readOnly()){app.innerHTML='<p>Страница доступна редактору.</p>';return;}
    try{
      const r=await api('/api/admin/readiness');if(this.destroyed)return;
      app.innerHTML=`<a href="/" data-link class="back">← Рабочее пространство</a><section class="system-head"><span class="eyebrow">Эксплуатация</span><h1>Всё под контролем.</h1><p class="lead">Проверьте готовность компонентов перед встречей и сохранность данных после неё.</p></section><div class="system-grid"><section class="system-card"><h2>Готовность системы</h2><ul class="check-list">${r.checks.map(c=>`<li><span class="check-state ${c.ok?'good':'warning'}">${c.ok?'✓':'!'}</span>${esc(c.name)}<span class="muted">${c.ok?'Готово':'Требует внимания'}</span></li>`).join('')}</ul><p class="muted">${esc(r.notice)}</p></section><section class="system-card"><h2>Рабочий контур</h2><dl><dt>Созвонов одновременно</dt><dd>${r.limits.meetings}</dd><dt>Максимум минут</dt><dd>${r.limits.minutes}</dd><dt>Загрузка до</dt><dd>${r.limits.upload_mb} МБ</dd><dt>Аудио хранится</dt><dd>${r.limits.audio_days} дней</dd><dt>Встречи хранятся</dt><dd>${r.limits.meeting_days} дней</dd><dt>Доступ для просмотра</dt><dd>${r.viewer_enabled?'Включён':'Не настроен'}</dd><dt>Свободно</dt><dd>${r.health.disk_free_gb??'—'} ГБ</dd><dt>Jitsi</dt><dd>${r.allowed_hosts.map(esc).join(', ')}</dd></dl><p class="muted">Параметры изменяет администратор установки. Отдельный контур обслуживает одну компанию.</p></section><section class="system-card"><h2>Резервирование и поддержка</h2><p>Последняя копия: ${r.health.backup_age_hours===null?'ещё не создана':r.health.backup_age_hours+' ч назад'}. Ключ храните отдельно от архива.</p><button class="btn primary" id="backup-now">Создать копию</button><a class="btn" href="/api/admin/diagnostics" download>Скачать диагностику</a><p class="muted">Диагностика не содержит расшифровок, аудио, паролей и имён встреч.</p><p id="system-result" role="status"></p></section></div>`;
      $('#backup-now').onclick=async e=>{e.currentTarget.disabled=true;try{const b=await api('/api/admin/backup',{method:'POST'});$('#system-result').textContent='Копия создана: '+b.file;}catch(ex){$('#system-result').textContent=ex.message;}finally{const b=$('#backup-now');if(b)b.disabled=false;}};
    }catch(ex){if(!this.destroyed)app.innerHTML=`<p class="banner error">${esc(ex.message)}</p>`;}
  }
}

async function bootstrap(){
  try{session=await api('/api/session');$('#settings-link').hidden=readOnly();$('#access-link').hidden=readOnly();route();}catch(e){$('#app').innerHTML='<p class="banner error">Не удалось открыть пространство. Проверьте подключение и обновите страницу.</p>';}
}
new MutationObserver(()=>{
  if(!readOnly())return;
  for(const el of document.querySelectorAll('[data-edit],#edit-notes,#approve-notes'))el.hidden=true;
  for(const el of document.querySelectorAll('[data-rename],[data-task]'))el.disabled=true;
}).observe($('#app'),{childList:true,subtree:true});
$('#logout-button').onclick=async()=>{try{await api('/api/logout',{method:'POST'});}finally{location.replace('/login');}};
bootstrap();

function editDialog(title, body, save) {
  const dialog = document.createElement('dialog'); dialog.className='editor';
  dialog.innerHTML=`<form><h2>${esc(title)}</h2><div class="editor-body">${body}</div><p class="form-error" hidden></p><div class="editor-actions"><button class="btn" type="button" data-cancel>Отмена</button><button class="btn primary" type="submit">Сохранить</button></div></form>`;
  document.body.append(dialog); dialog.showModal();
  dialog.querySelector('[data-cancel]').onclick=()=>dialog.close();
  dialog.onclose=()=>dialog.remove();
  dialog.querySelector('form').onsubmit=async e=>{
    e.preventDefault(); const button=dialog.querySelector('[type=submit]'),error=dialog.querySelector('.form-error');
    button.disabled=true;error.hidden=true;
    try {await save(e.target);dialog.close();}catch(ex){error.textContent=ex.message;error.hidden=false;button.disabled=false;}
  };
  return dialog;
}
