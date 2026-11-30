// Runs in the conference web page, without Node or Electron permissions.
(() => {
  if (window.vmLesson) return;
  const room = window.APP?.conference?._room;
  if (!room?.isJoined()) return;
  let inbox = [], requestId, grant, seq = 0, overlay, video, lastMove = 0, lastBeat = 0;
  let remoteSession = '', lastOffer = 0, lastRemoteOffer = 0, connected = true;
  let requestAt = 0, overflow = false, lastPeer, isOrganizer = true;
  const peers = () => room.getParticipants();
  const peer = () => peers().length === 1 ? peers()[0] : null;
  const screenTrack = tracks => tracks.find(t => t.getType() === 'video' && t.getVideoType() === 'desktop' && !t.isMuted());
  const send = (id, msg) => {
    if (!id || peer()?.getId() !== id) return;
    try { room.sendEndpointMessage(id, { vmLesson: 1, ...msg }); }
    catch { label.textContent = ' Канал управления недоступен. Используйте сервер занятия.'; }
  };
  const panel = document.createElement('div');
  panel.id = 'vm-lesson-panel';
  Object.assign(panel.style, { position: 'fixed', zIndex: 2147483646, top: '8px', left: '50%',
    transform: 'translateX(-50%)', padding: '6px 12px', background: '#203b32', color: 'white', borderRadius: '9px', font: '14px system-ui' });
  const button = document.createElement('button');
  button.type = 'button'; button.textContent = 'Попросить управление';
  const label = document.createElement('span'); label.setAttribute('role', 'status');
  panel.append(button, label); document.body.append(panel);
  const command = (kind, event) => {
    if (grant && performance.now() >= grant.deadline) stop(' Срок управления истёк');
    if (grant) send(grant.peer, { kind, grantId: grant.grantId, sessionId: grant.sessionId, sequence: ++seq, event });
  };
  function stop(text) {
    const old = grant; grant = null; requestId = null;
    overlay?.remove(); overlay = null; if (video) video.srcObject = null;
    if (old) send(old.peer, { kind: 'release', grantId: old.grantId, sessionId: old.sessionId, sequence: ++seq });
    label.textContent = text; button.textContent = 'Попросить управление';
  }
  function showScreen(track) {
    overlay = document.createElement('div'); overlay.tabIndex = 0;
    Object.assign(overlay.style, { position: 'fixed', inset: '50px 0 0', background: '#121613', zIndex: 2147483645, outline: 'none' });
    video = document.createElement('video'); video.autoplay = true; video.muted = true;
    Object.assign(video.style, { width: '100%', height: '100%', objectFit: 'contain' });
    video.srcObject = new MediaStream([track.getTrack()]); overlay.append(video); document.body.append(overlay); overlay.focus();
    function move(e) {
      const b = video.getBoundingClientRect(), scale = Math.min(b.width / video.videoWidth, b.height / video.videoHeight);
      const w = video.videoWidth * scale, h = video.videoHeight * scale;
      const x = (e.clientX - b.left - (b.width-w)/2)/w, y = (e.clientY - b.top - (b.height-h)/2)/h;
      if (!(x >= 0 && x <= 1 && y >= 0 && y <= 1)) return false;
      command('input', { type: 'mousemove', x, y }); return true;
    }
    overlay.onpointermove = e => { if (performance.now() - lastMove >= 32) { lastMove = performance.now(); move(e); } };
    overlay.onpointerdown = e => { e.preventDefault(); if (move(e)) { overlay.setPointerCapture(e.pointerId); command('input', { type: 'mousedown', button: e.button+1 }); } };
    overlay.onpointerup = e => { move(e); command('input', { type: 'mouseup', button: e.button+1 }); };
    overlay.oncontextmenu = e => e.preventDefault();
    overlay.onpointercancel = () => stop(' Управление завершено');
    overlay.onwheel = e => { e.preventDefault(); command('input', { type: 'mousescroll', x: -Math.sign(e.deltaX), y: -Math.sign(e.deltaY) }); };
    const named = { ArrowUp:'up', ArrowDown:'down', ArrowLeft:'left', ArrowRight:'right', ' ':'space', Control:'control', Meta:'command' };
    overlay.onkeydown = overlay.onkeyup = e => {
      e.preventDefault(); e.stopPropagation();
      if (e.key === 'Escape') { stop(' Управление завершено'); return; }
      // Physical positions also work when the teacher has a Cyrillic layout.
      const key = named[e.key] || (/^Key[A-Z]$/.test(e.code) ? e.code.slice(3).toLowerCase() : e.key.toLowerCase());
      command('input', { type: e.type, key });
    };
    overlay.onblur = e => { if (grant && e.relatedTarget !== button) stop(' Управление завершено'); };
  }
  button.onclick = () => {
    if (isOrganizer) return;
    if (grant) return stop(' Управление завершено');
    const p = peer(); if (!p || requestId || !screenTrack(p.getTracks())) return;
    requestId = crypto.randomUUID(); requestAt = Date.now(); label.textContent = ' Ожидаем разрешения';
    send(p.getId(), { kind: 'request', requestId, sessionId: remoteSession, scope: 'screen_control' });
  };
  room.on('conference.endpoint_message_received', (p, msg) => {
    if (msg?.vmLesson !== 1 || peer()?.getId() !== p.getId()) return;
    if (msg.kind === 'offer' && typeof msg.sessionId === 'string') {
      if (remoteSession && remoteSession !== msg.sessionId) stop(' Сессия управления обновилась');
      remoteSession = msg.sessionId;
      lastRemoteOffer = performance.now();
      return;
    }
    if (msg.kind === 'granted' && msg.sessionId === remoteSession && requestId && msg.requestId === requestId) {
      const track = screenTrack(p.getTracks()); if (!track || !Number.isSafeInteger(msg.expiresAt) || !Number.isInteger(msg.ttlSeconds) || msg.ttlSeconds < 1 || msg.ttlSeconds > 300) return;
      grant = { ...msg, deadline: performance.now() + msg.ttlSeconds * 1000, peer: p.getId(), syncAt: performance.now(), ready: false };
      requestId = null; seq = 0; command('sync'); label.textContent = ' Проверяем срок доступа'; return;
    }
    if (msg.kind === 'synced' && grant && !grant.ready && grant.grantId === msg.grantId && grant.sessionId === msg.sessionId &&
      msg.sequence === 1 && Number.isSafeInteger(msg.remainingMs) && msg.remainingMs >= 0 && msg.remainingMs <= grant.ttlSeconds * 1000) {
      grant.deadline = Math.min(grant.deadline, grant.syncAt + msg.remainingMs);
      const track = screenTrack(p.getTracks());
      if (!track || performance.now() >= grant.deadline) { stop(' Срок управления истёк'); return; }
      grant.ready = true; showScreen(track); button.textContent = 'Завершить управление'; label.textContent = ' Esc для выхода'; return;
    }
    if (msg.kind === 'CONTROL_REJECTED' && grant?.grantId === msg.grantId && grant.sessionId === msg.sessionId) { stop(' Команда управления отклонена'); return; }
    if (msg.kind === 'denied' && msg.requestId === requestId) { stop(' Доступ не предоставлен'); return; }
    if (msg.kind === 'revoked' && grant?.grantId === msg.grantId) { stop(' Доступ отозван'); return; }
    if (['request','input','release','beat','sync'].includes(msg.kind)) {
      if (inbox.length < 128) inbox.push({ sender: p.getId(), msg }); else overflow = true;
    }
  });
  room.on('conference.connectionInterrupted', () => {
    connected = false; inbox = []; stop(' Связь прервалась');
  });
  room.on('conference.connectionRestored', () => { connected = true; });
  room.on('conference.left', () => { connected = false; stop(''); panel.remove(); delete window.vmLesson; });
  window.vmLesson = {
    send,
    poll(sessionId, organizer) {
      isOrganizer = organizer === true;
      const p = peer(), id = p?.getId(), joined = connected && room.isJoined(), count = peers().length;
      if (lastPeer !== id) { inbox = []; remoteSession = ''; stop(''); lastPeer = id; }
      const sharing = Boolean(screenTrack(room.getLocalTracks()));
      if (!sharing) lastOffer = 0;
      if (isOrganizer && joined && sharing && id && Date.now() - lastOffer > 950) {
        send(id, { kind: 'offer', sessionId }); lastOffer = Date.now();
      }
      const remoteScreen = p && screenTrack(p.getTracks());
      if (!remoteScreen || !joined || performance.now() - lastRemoteOffer > 4500) {
        remoteSession = '';
        if (grant || requestId) stop(' Связь с демонстрацией прервалась');
      }
      if (grant && !grant.ready && performance.now() - grant.syncAt >= 4500) stop(' Не удалось подтвердить срок доступа');
      if (grant && performance.now() >= grant.deadline) stop(' Срок управления истёк');
      if (grant && Date.now() - lastBeat > 900) { command('beat'); lastBeat = Date.now(); }
      if (requestId && Date.now() - requestAt > 30000) stop(' Запрос истёк');
      panel.hidden = isOrganizer || (!remoteScreen && count <= 1);
      if (remoteScreen && !remoteSession) label.textContent = ' Ожидаем канал управления VoiceMind';
      else if (remoteSession && label.textContent.includes('Ожидаем канал')) label.textContent = '';
      button.disabled = !joined || !remoteScreen || !remoteSession || Boolean(requestId);
      if (count > 1) label.textContent = ' Урок рассчитан на двух участников';
      const events = inbox; inbox = []; const failed = overflow; overflow = false;
      return { joined, count, selfName: String(window.APP.store.getState()['features/base/settings']?.displayName || '').slice(0,80), peer: id, name: String(p?.getDisplayName() || '').slice(0,80),
        sharing, events, failed };
    }
  };
})()
