// Встраивается в страницу Jitsi Meet, в которую зашёл бот.
// Каждый удалённый аудиотрек идёт в свой AudioWorklet на 16 кГц, куски по 100 мс
// уходят в Python через window.vmAudio(participantId, frame, base64 Int16).
// Время — номер отсчёта общего AudioContext, поэтому реплики разных людей
// стоят на одной шкале. События (вход, выход, имя, чат) — через window.vmEvent.
(() => {
  if (window.__vm) return;
  const vm = (window.__vm = { started: false, nodes: new Map(), ctx: null });

  const WORKLET = `
    class VmCapture extends AudioWorkletProcessor {
      constructor() { super(); this.buf = new Float32Array(1600); this.n = 0; this.start = -1; }
      process(inputs) {
        const ch = inputs[0] && inputs[0][0];
        if (!ch) return true;
        for (let i = 0; i < ch.length; ) {
          if (this.n === 0) this.start = currentFrame + i;
          const k = Math.min(ch.length - i, this.buf.length - this.n);
          this.buf.set(ch.subarray(i, i + k), this.n);
          this.n += k; i += k;
          if (this.n === this.buf.length) {
            this.port.postMessage({ frame: this.start, pcm: this.buf.slice(0) });
            this.n = 0;
          }
        }
        return true;
      }
    }
    registerProcessor('vm-capture', VmCapture);`;

  const emit = (ev) => { try { window.vmEvent(ev); } catch (e) {} };

  function toB64(f32) {
    const i16 = new Int16Array(f32.length);
    for (let i = 0; i < f32.length; i++) {
      const s = Math.max(-1, Math.min(1, f32[i]));
      i16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const u8 = new Uint8Array(i16.buffer);
    let bin = '';
    for (let i = 0; i < u8.length; i += 0x8000) bin += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  function room() { return window.APP && APP.conference && APP.conference._room; }

  function nameOf(id) {
    const r = room();
    const p = r && r.getParticipantById(id);
    return (p && p.getDisplayName()) || '';
  }

  function attach(track) {
    if (!track || track.isLocal() || track.getType() !== 'audio') return;
    const key = track.getId ? track.getId() : (track.getTrack && track.getTrack().id);
    if (!key || vm.nodes.has(key)) return;
    const mst = track.getTrack();
    if (!mst) return;
    const stream = new MediaStream([mst]);
    // Chrome отдаёт звук удалённого WebRTC-потока в WebAudio, только если поток
    // ещё и проигрывается элементом <audio> (звук у элемента выключен).
    const el = new Audio();
    el.muted = true;
    el.srcObject = stream;
    el.play().catch(() => {});
    const src = vm.ctx.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(vm.ctx, 'vm-capture');
    node.port.onmessage = (m) => {
      // С ssrc-rewriting один и тот же трек со временем может перейти к другому
      // участнику, поэтому владельца спрашиваем на каждом куске.
      const pid = track.getParticipantId();
      if (!pid) return;
      try { window.vmAudio(pid, m.data.frame, toB64(m.data.pcm)); } catch (e) {}
    };
    src.connect(node);
    node.connect(vm.sink);
    vm.nodes.set(key, { src, node, el, track });
    emit({ type: 'track', action: 'added', id: track.getParticipantId(), name: nameOf(track.getParticipantId()) });
  }

  function detach(track) {
    const key = track && (track.getId ? track.getId() : null);
    const n = key && vm.nodes.get(key);
    if (!n) return;
    try { n.src.disconnect(); n.node.disconnect(); n.el.srcObject = null; } catch (e) {}
    vm.nodes.delete(key);
    emit({ type: 'track', action: 'removed', id: track.getParticipantId() });
  }

  function roster() {
    const r = room();
    if (!r) return [];
    return r.getParticipants().map((p) => ({ id: p.getId(), name: p.getDisplayName() || '' }));
  }

  vm.start = async (joinMessage) => {
    if (vm.started) return { ok: true, roster: roster() };
    const r = room();
    if (!r) throw new Error('conference not ready');
    vm.ctx = new AudioContext({ sampleRate: 16000 });
    const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }));
    await vm.ctx.audioWorklet.addModule(url);
    vm.sink = vm.ctx.createGain();
    vm.sink.gain.value = 0;
    vm.sink.connect(vm.ctx.destination);
    await vm.ctx.resume();
    vm.started = true;

    const E = JitsiMeetJS.events.conference;
    r.on(E.TRACK_ADDED, attach);
    r.on(E.TRACK_REMOVED, detach);
    r.on(E.USER_JOINED, (id, p) => emit({ type: 'joined', id, name: (p && p.getDisplayName()) || '' }));
    r.on(E.USER_LEFT, (id) => emit({ type: 'left', id }));
    r.on(E.DISPLAY_NAME_CHANGED, (id, name) => emit({ type: 'name', id, name: name || '' }));
    r.on(E.MESSAGE_RECEIVED, (id, text, ts, nick) => {
      if (id === r.myUserId()) return;
      emit({ type: 'chat', id, name: nick || nameOf(id), text: String(text || '') });
    });
    r.on(E.CONFERENCE_LEFT, () => emit({ type: 'ended', reason: 'left' }));
    r.on(E.KICKED, () => emit({ type: 'ended', reason: 'kicked' }));
    if (E.CONFERENCE_FAILED) r.on(E.CONFERENCE_FAILED, (err) => emit({ type: 'ended', reason: 'failed:' + err }));

    for (const p of r.getParticipants()) for (const t of p.getTracks()) attach(t);
    if (joinMessage) { try { r.sendTextMessage(joinMessage); } catch (e) {} }
    return { ok: true, roster: roster(), frame: Math.round(vm.ctx.currentTime * 16000) };
  };

  vm.state = () => {
    const r = room();
    return {
      joined: !!(r && r.isJoined && r.isJoined()),
      started: vm.started,
      tracks: vm.nodes.size,
      ctx: vm.ctx ? vm.ctx.state : null,
      frame: vm.ctx ? Math.round(vm.ctx.currentTime * 16000) : 0,
      roster: roster(),
    };
  };

  vm.leave = async () => {
    try { await APP.conference.hangup(false); } catch (e) {}
    try { const r = room(); if (r) await r.leave(); } catch (e) {}
  };

  vm.say = (text) => { try { room().sendTextMessage(text); return true; } catch (e) { return false; } };
})();
