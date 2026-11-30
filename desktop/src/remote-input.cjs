'use strict';
// Jitsi's remote-control protocol; native input stays in the main process.
const path = require('node:path');
const { KEY_NAMES, KEY_MODIFIERS, MOUSE_BUTTONS } = require(path.join(path.dirname(require.resolve('@jitsi/electron-sdk/package.json')), 'remotecontrol/constants.js'));
function validEvent(data) {
  if (!data || typeof data !== 'object') return false;
  if (data.type === 'mousemove') return Number.isFinite(data.x) && Number.isFinite(data.y) && data.x >= 0 && data.x <= 1 && data.y >= 0 && data.y <= 1;
  if (data.type === 'mousescroll') return Number.isInteger(data.x) && Number.isInteger(data.y) && Math.abs(data.x) <= 100 && Math.abs(data.y) <= 100;
  if (['mousedown', 'mouseup', 'mousedblclick'].includes(data.type)) return data.button === undefined || Object.hasOwn(MOUSE_BUTTONS, data.button);
  if (['keydown', 'keyup'].includes(data.type)) return typeof data.key === 'string' && (/^[\x20-\x7e]$/.test(data.key) || KEY_NAMES.includes(data.key)) &&
    (data.modifiers === undefined || (Array.isArray(data.modifiers) && data.modifiers.length <= 8 && data.modifiers.every(value => KEY_MODIFIERS.includes(value))));
  return false;
}
class RemoteInput {
  constructor({ robot, consent, source, point = value => value, now = Date.now, changed = () => {} }) {
    Object.assign(this, { robot, consent, source, point, now, changed });
    this.active = false; this.pending = false; this.epoch = 0; this.keys = new Set(); this.buttons = new Set(); this.lastBeat = 0;
    this.rateStart = 0; this.rateCount = 0;
  }
  async start(id) {
    if (this.pending || this.active) return { error: 'Управление уже включено или ожидает разрешения' };
    const selected = this.source();
    if (!selected || selected.id !== id || !id.startsWith('screen:') || this.now() - this.lastBeat > 4000) return { error: 'Сначала включите демонстрацию всего экрана' };
    this.pending = true; const epoch = this.epoch;
    try {
      const ttlSeconds = await this.consent();
      if (!Number.isInteger(ttlSeconds) || ttlSeconds < 1 || ttlSeconds > 300 || epoch !== this.epoch || this.source() !== selected || this.now() - this.lastBeat > 4000) return { error: 'Доступ не разрешён или демонстрация завершена' };
      this.selected = selected; this.active = true; this.changed(true); return { result: true, ttlSeconds };
    } catch { return { error: 'Не удалось разрешить управление' }; }
    finally { this.pending = false; }
  }
  heartbeat(sharing) { if (sharing) this.lastBeat = this.now(); else this.stop(); }
  tick() { if (this.active && this.now() - this.lastBeat > 4000) this.stop(); }
  stop() {
    this.cancelConsent?.();
    this.epoch++; this.active = false; this.selected = null;
    for (const key of this.keys) { try { this.robot.keyToggle(key, 'up'); } catch {} }
    for (const button of this.buttons) { try { this.robot.mouseToggle('up', button); } catch {} }
    this.keys.clear(); this.buttons.clear(); this.changed(false);
  }
  event(data) {
    this.tick();
    if (!this.active || this.source() !== this.selected || !validEvent(data)) return false;
    const now = this.now(); if (now - this.rateStart >= 1000) { this.rateStart = now; this.rateCount = 0; }
    if (++this.rateCount > 300) { this.stop(); return false; }
    try {
      const robot = this.robot;
      if (data.type === 'mousemove') {
        const b = this.selected.bounds;
        const p = this.point({ x: Math.round(b.x + data.x * (b.width - 1)), y: Math.round(b.y + data.y * (b.height - 1)) });
        if (this.buttons.size) robot.dragMouse(p.x, p.y); else robot.moveMouse(p.x, p.y);
      } else if (data.type === 'mousescroll') robot.scrollMouse(data.x, data.y);
      else if (data.type === 'mousedblclick') robot.mouseClick(MOUSE_BUTTONS[data.button] || 'left', true);
      else if (['mousedown', 'mouseup'].includes(data.type)) {
        const button = MOUSE_BUTTONS[data.button] || 'left';
        robot.mouseToggle(data.type === 'mousedown' ? 'down' : 'up', button);
        if (data.type === 'mousedown') this.buttons.add(button); else this.buttons.delete(button);
      } else {
        const key = data.key === 'caps_lock' ? 'capslock' : data.key;
        const modifiers = (data.modifiers || []).filter(value => value !== 'none');
        if (data.type === 'keydown') { this.keys.add(key); for (const modifier of modifiers) this.keys.add(modifier); }
        robot.keyToggle(key, data.type === 'keydown' ? 'down' : 'up', modifiers);
        if (data.type === 'keyup') { this.keys.delete(key); for (const modifier of modifiers) { robot.keyToggle(modifier, 'up'); this.keys.delete(modifier); } }
      }
      return true;
    } catch { this.stop(); return false; }
  }
}
module.exports = { RemoteInput, validEvent };
