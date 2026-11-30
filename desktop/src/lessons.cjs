'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const config = require('../config/mvp.json');
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const fields = ['topic', 'outcome', 'homework'];

class Lessons {
  constructor(directory) { this.directory = directory; this.queue = Promise.resolve(); }
  serialize(work) {
    const result = this.queue.then(work);
    this.queue = result.catch(() => {});
    return result;
  }
  file(id) {
    if (typeof id !== 'string' || !uuid.test(id)) throw Error('Неверный номер урока');
    return path.join(this.directory, id + '.json');
  }
  async read(id) { return JSON.parse(await fs.readFile(this.file(id), 'utf8')); }
  async write(lesson) {
    await fs.mkdir(this.directory, { recursive: true, mode: 0o700 });
    const file = this.file(lesson.id), tmp = file + '.' + randomUUID() + '.tmp';
    try {
      await fs.writeFile(tmp, JSON.stringify(lesson), { mode: 0o600, flag: 'wx', flush: true });
      await fs.rename(tmp, file);
    } finally { await fs.rm(tmp, { force: true }); }
    return lesson;
  }
  create(role = 'tutor') {
    if (!['tutor', 'student'].includes(role)) throw Error('Неверная роль');
    return this.serialize(async () => {
      await fs.mkdir(this.directory, { recursive: true, mode: 0o700 });
      const file = path.join(this.directory, 'owner-id');
      let ownerId;
      try { ownerId = await fs.readFile(file, 'utf8'); }
      catch (error) {
        if (error.code !== 'ENOENT') throw error;
        ownerId = randomUUID(); await fs.writeFile(file, ownerId, { mode: 0o600, flag: 'wx' });
      }
      return this.write({ id: randomUUID(), ownerId, participants: [], createdAt: Date.now(), startedAt: null,
      endedAt: null, role, status: 'draft', topic: '', outcome: '', homework: '', revision: 0, updatedAt: null });
    });
  }
  participants(id, present) {
    return this.serialize(async () => {
      const lesson = await this.read(id);
      if (lesson.endedAt) return;
      const records = lesson.participants || [];
      for (const person of records) {
        if (!person.leftAt && !present.some(p => p.id === person.id)) person.leftAt = Date.now();
      }
      for (const person of present) {
        const saved = records.find(p => p.id === person.id && !p.leftAt);
        if (saved) saved.name = person.name;
        else records.push({ ...person, joinedAt: Date.now(), leftAt: null });
      }
      lesson.participants = records;
      await this.write(lesson);
    });
  }
  transition(id, status) {
    return this.serialize(async () => {
      const lesson = await this.read(id);
      if (lesson.endedAt || lesson.status === status) return;
      lesson.status = status;
      if (status === 'active') lesson.startedAt = Date.now(); else {
        lesson.endedAt = Date.now();
        for (const person of lesson.participants || []) if (!person.leftAt) person.leftAt = lesson.endedAt;
      }
      await this.write(lesson);
    });
  }
  async list() {
    let names;
    try { names = await fs.readdir(this.directory); } catch (error) { if (error.code === 'ENOENT') return []; throw error; }
    const items = [];
    for (const name of names) {
      if (!name.endsWith('.json') || !uuid.test(name.slice(0, -5))) continue;
      try {
        const record = await this.read(name.slice(0, -5));
        if (!record || typeof record !== 'object' || fields.some(key => typeof record[key] !== 'string') ||
          !Number.isSafeInteger(record.revision) || record.revision < 0 ||
          (record.participants !== undefined && (!Array.isArray(record.participants) ||
            record.participants.some(person => !person || typeof person !== 'object')))) continue;
        const { id, createdAt, topic, status } = record;
        if (id === name.slice(0, -5) && typeof topic === 'string' && Number.isFinite(createdAt)) items.push({ id, createdAt, topic, status });
      } catch (error) {
        // A damaged or concurrently deleted lesson must not block previously saved work.
        if (!(error instanceof SyntaxError) && error.code !== 'ENOENT') throw error;
      }
    }
    return items.sort((a, b) => b.createdAt - a.createdAt);
  }
  save(data) {
    return this.serialize(async () => {
      const lesson = await this.read(data?.id);
      if (lesson.role === 'student') throw Error('Итоги оформляет преподаватель');
      if (lesson.revision !== data.revision) {
        const error = Error('Итоги уже изменились. Сбросьте черновик и внесите правки заново.');
        error.vmCode = 'CONFLICT'; throw error;
      }
      if (fields.some(key => typeof data[key] !== 'string') ||
        fields.reduce((sum, key) => sum + data[key].length, 0) > config.max_notes_chars) throw Error('Максимум 50 000 символов на урок');
      if (!fields.some(key => data[key].trim())) throw Error('Заполните хотя бы одно поле');
      for (const key of fields) lesson[key] = data[key].trim();
      lesson.updatedAt = Date.now(); lesson.revision++;
      return this.write(lesson);
    });
  }
  remove(id) { return this.serialize(() => fs.unlink(this.file(id))); }
}
function lessonText(lesson) {
  return [lesson.topic || 'Итоги урока', new Date(lesson.createdAt).toLocaleDateString('ru-RU'),
    '', 'Что сделали', lesson.outcome || '—', '', 'Домашнее задание', lesson.homework || '—', ''].join('\n');
}
module.exports = { Lessons, lessonText, uuid };
