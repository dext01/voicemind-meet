'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const http = require('node:http');
const { spawn } = require('node:child_process');
const { hostList, localOrigin } = require('./policy.cjs');

async function configuration(root) {
  if (!path.isAbsolute(root)) throw new Error('Нужен абсолютный путь к локальному ядру');
  root = await fs.realpath(root);
  for (const file of ['scripts/pilot.py', 'meetbot/server.py']) await fs.access(path.join(root, file));
  const file = path.join(root, '.env');
  const stat = await fs.stat(file);
  if (stat.size > 65536) throw new Error('Файл настроек слишком большой');
  if (process.platform !== 'win32' && (stat.mode & 0o077)) throw new Error('Настройки .env должны быть доступны только владельцу (chmod 600)');
  const env = {};
  for (const line of (await fs.readFile(file, 'utf8')).split(/\r?\n/)) {
    if (!line.trim() || line.trimStart().startsWith('#')) continue;
    const i = line.indexOf('=');
    if (i > 0) env[line.slice(0, i).trim()] = line.slice(i + 1).trim().replace(/^(['"])(.*)\1$/, '$2');
  }
  if (env.VM_HOST && env.VM_HOST !== '127.0.0.1') throw new Error('Desktop подключается только к ядру на этом компьютере');
  if (!env.VM_PASSWORD) throw new Error('В локальном ядре не настроен пароль');
  const origin = localOrigin(env.VM_PORT || '8700');
  return { root, origin, password: env.VM_PASSWORD,
    hosts: hostList(env.VM_ALLOWED_HOSTS, ['meet.ffmuc.net', 'meet.jit.si']),
    resources: hostList(env.VM_RESOURCE_HOSTS, ['web-cdn.jitsi.net']) };
}

function request(config, route, method = 'GET', timeout = 5000) {
  // No caller-provided URL, host, headers or body can reach this transport.
  if (!['/api/health', '/api/session', '/api/admin/launch-ticket'].includes(route)) return Promise.reject(new Error('Unsupported local operation'));
  let deadline;
  return new Promise((resolve, reject) => {
    const req = http.request(config.origin + route, { method,
      headers: { Authorization: 'Basic ' + Buffer.from('desktop:' + config.password).toString('base64'), 'Content-Type': 'application/json' } }, res => {
      const chunks = []; let length = 0;
      res.on('data', chunk => {
        length += chunk.length;
        if (length > 1024 * 1024) { reject(new Error('Local response too large')); res.destroy(); }
        else chunks.push(chunk);
      });
      res.on('error', reject);
      res.on('end', () => {
        if (res.statusCode !== 200) return reject(new Error(res.statusCode === 401 ? 'Пароль ядра изменился. Переподключите установку.' : `Локальное ядро вернуло ${res.statusCode}`));
        try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))); } catch { reject(new Error('Некорректный ответ локального ядра')); }
      });
    });
    req.on('error', () => reject(new Error('Локальное ядро не отвечает')));
    // A socket inactivity timeout can be kept alive indefinitely by partial data.
    deadline = setTimeout(() => {
      reject(new Error('Локальное ядро не отвечает'));
      req.destroy();
    }, timeout);
    req.end(method === 'POST' ? '{}' : undefined);
  }).finally(() => clearTimeout(deadline));
}

class Runtime {
  constructor(root) { this.root = root; this.config = null; this.starting = null; }
  async read() {
    try { this.config = await configuration(this.root); return this.config; }
    catch (error) { this.config = null; throw error; }
  }
  async callConfiguration() {
    // Calling and sharing invitations must not wait for optional AI health checks.
    try { const { hosts, resources } = await this.read(); return { hosts, resources }; }
    catch { return { hosts: ['meet.ffmuc.net', 'meet.jit.si'], resources: ['web-cdn.jitsi.net'] }; }
  }
  async status() {
    try {
      const config = await this.read();
      const [health, session] = await Promise.all([request(config, '/api/health'), request(config, '/api/session')]);
      if (!Array.isArray(health.features) || session.role !== 'editor') throw new Error('Подключена неподходящая установка VoiceMind');
      const local = session.local_inference === true;
      return { connected: true, ready: health.status === 'ok' && local, notes_available: local,
        message: local ? '' : 'Ядро не подтвердило локальные адреса моделей. Обновите его или исправьте настройки обработки.',
        root: config.root, workspace: session.workspace,
        whisper: health.whisper === true, llm: health.llm === true, browser: health.browser === true,
        busy: health.live + health.joining + health.processing, hosts: config.hosts,
        encryption: 'not-verified', capture: 'not-integrated', version: require('../package.json').version };
    } catch (error) {
      return { connected: false, ready: false, root: this.root, message: error.message,
        hosts: this.config?.hosts || ['meet.ffmuc.net', 'meet.jit.si'], capture: 'not-integrated', encryption: 'not-verified' };
    }
  }
  async notesURL() {
    const config = await this.read();
    const session = await request(config, '/api/session');
    if (session.local_inference !== true) throw new Error('Desktop требует локальную обработку. Ядро не подтвердило локальные модели.');
    const response = await request(config, '/api/admin/launch-ticket', 'POST');
    if (!/^[\w-]{40,100}$/.test(response.token || '')) throw new Error('Ядро не поддерживает одноразовый вход');
    return config.origin + '/login#ticket=' + response.token;
  }
  async start() {
    if (this.starting) return this.starting;
    this.starting = this._start().finally(() => { this.starting = null; });
    return this.starting;
  }
  async _start() {
    if (process.platform !== 'darwin') throw new Error('Автозапуск этого каркаса проверен на macOS. Переносимый runtime — следующий этап.');
    if ((await this.status()).connected) return this.status();
    const config = await this.read();
    const python = path.join(config.root, '.venv/bin/python'); await fs.access(python);
    await new Promise((resolve, reject) => {
      const child = spawn(python, [path.join(config.root, 'scripts/pilot.py'), 'start'], { cwd: config.root, shell: false, stdio: 'ignore' });
      const timer = setTimeout(() => { child.kill(); reject(new Error('Запуск ядра не завершён; откройте диагностику пилота')); }, 15000);
      child.once('error', () => { clearTimeout(timer); reject(new Error('Не удалось запустить локальное ядро')); });
      child.once('exit', code => { clearTimeout(timer); code === 0 ? resolve() : reject(new Error('Ошибка запуска: проверьте .runtime/stack.log')); });
    });
    const deadline = Date.now() + 180000;
    while (Date.now() < deadline) {
      const result = await this.status(); if (result.ready) return result;
      await new Promise(resolve => setTimeout(resolve, 2000));
    }
    throw new Error('Ядро ещё не готово. Повторите проверку; уже начатые процессы не остановлены.');
  }
}
module.exports = { configuration, request, Runtime };
