'use strict';
const { randomUUID } = require('node:crypto');
const { uuid } = require('./lessons.cjs');
const { max_grant_ttl_seconds } = require('../config/mvp.json');

// One instance per call window. Peer IDs come from the conference transport.
class LessonControl {
  constructor({ remote, source, send, notify, allowControl = true, now = Date.now }) {
    Object.assign(this, { remote, source, send, notify, allowControl, now });
    this.sessionId = randomUUID(); this.seen = new Set(); this.peer = null;
    this.grant = null; this.pending = null; this.sharing = false;
  }
  update(peer, sharing) {
    if (this.peer !== peer || !sharing) {
      if (this.grant || this.pending) this.revoke();
    }
    this.peer = peer; this.sharing = sharing;
    if (sharing) this.remote.heartbeat(true);
  }
  async receive(peer, msg) {
    if (!this.peer || peer !== this.peer || !msg || typeof msg !== 'object' || !this.sharing) return;
    if (msg.kind === 'request') {
      if (!this.allowControl) return;
      if (msg.scope !== 'screen_control' || msg.sessionId !== this.sessionId || typeof msg.requestId !== 'string' || !uuid.test(msg.requestId) || this.seen.has(msg.requestId) || this.seen.size >= 256) return;
      this.seen.add(msg.requestId);
      const id = this.source()?.id;
      if (!id || this.pending || this.grant) return this.send(peer, { kind: 'denied', requestId: msg.requestId });
      const request = this.pending = { id: msg.requestId, deadline: this.now() + 30000 };
      const answer = await this.remote.start(id);
      if (this.pending !== request) return;
      this.pending = null;
      if (!answer.result || !Number.isInteger(answer.ttlSeconds) || answer.ttlSeconds < 1 || answer.ttlSeconds > max_grant_ttl_seconds || this.now() >= request.deadline) {
        this.remote.stop(); return this.send(peer, { kind: 'denied', requestId: request.id });
      }
      const grant = this.grant = { grantId: randomUUID(), sessionId: this.sessionId,
        expiresAt: this.now() + answer.ttlSeconds * 1000, sequence: 0, lastPeerBeat: this.now() };
      this.notify(grant.expiresAt);
      this.send(peer, { kind: 'granted', requestId: request.id, grantId: grant.grantId,
        sessionId: grant.sessionId, expiresAt: grant.expiresAt, ttlSeconds: answer.ttlSeconds });
      return;
    }
    this.tick();
    const grant = this.grant;
    if (!grant || msg.sessionId !== grant.sessionId || msg.grantId !== grant.grantId ||
      !Number.isSafeInteger(msg.sequence) || msg.sequence <= grant.sequence) {
      if (msg.kind === 'input' && typeof msg.grantId === 'string' && msg.grantId.length <= 64 && typeof msg.sessionId === 'string' && msg.sessionId.length <= 64 && Number.isSafeInteger(msg.sequence)) this.send(peer, { kind: 'CONTROL_REJECTED', grantId: msg.grantId, sessionId: msg.sessionId, sequence: msg.sequence });
      return;
    }
    grant.sequence = msg.sequence;
    if (msg.kind === 'sync') this.send(peer, { kind: 'synced', grantId: grant.grantId, sessionId: grant.sessionId, sequence: msg.sequence, remainingMs: Math.max(0, grant.expiresAt - this.now()) });
    if (msg.kind === 'release') this.revoke();
    if (msg.kind === 'beat') grant.lastPeerBeat = this.now();
    if (msg.kind === 'input') {
      const accepted = this.remote.event(msg.event) === true;
      this.send(peer, { kind: accepted ? 'ACK' : 'CONTROL_REJECTED', grantId: grant.grantId, sessionId: grant.sessionId, sequence: msg.sequence });
    }
    if (this.grant && !this.remote.active) this.revoke();
  }
  tick() {
    this.remote.tick();
    if (this.pending && this.now() >= this.pending.deadline) this.revoke();
    if (this.grant && (!this.remote.active || this.now() >= this.grant.expiresAt ||
      this.now() - this.grant.lastPeerBeat > 4000)) this.revoke();
  }
  revoke() {
    const grant = this.grant, request = this.pending;
    this.grant = null; this.pending = null;
    this.remote.stop(); this.notify(0);
    if (grant) this.send(this.peer, { kind: 'revoked', grantId: grant.grantId });
    if (request) this.send(this.peer, { kind: 'denied', requestId: request.id });
  }
}
module.exports = { LessonControl };
