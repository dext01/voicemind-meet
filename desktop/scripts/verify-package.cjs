'use strict';
// Verify the actual distributable boundary, not just the source ignore patterns.
const path = require('node:path');
const fs = require('node:fs');
(async () => {
  const { listPackage, extractFile } = await import('@electron/asar');
  const output = path.resolve(__dirname, '../dist', 'VoiceMind Meet-' + process.platform + '-' + process.arch);
  const bundle = process.argv[2] ? path.resolve(process.argv[2])
    : process.platform === 'darwin' ? path.join(output, 'VoiceMind Meet.app') : output;
  const archive = path.join(bundle, bundle.endsWith('.app') ? 'Contents/Resources/app.asar' : 'resources/app.asar');
  const files = listPackage(archive).map(name => name.replaceAll('\\', '/'));
  const metadata = JSON.parse(extractFile(archive, 'package.json').toString('utf8'));
  if (metadata.version !== require('../package.json').version) throw new Error('Stale application version: ' + metadata.version);
  const platformDir = path.basename(bundle.endsWith('.app') ? path.dirname(bundle) : bundle);
  const nativePlatform = bundle.endsWith('.app') ? 'darwin-x64+arm64' : 'win32-' + platformDir.split('-').at(-1);
  const native = path.join(archive + '.unpacked', 'node_modules/@jitsi/robotjs/prebuilds', nativePlatform, '@jitsi+robotjs.node');
  if (!fs.statSync(native).size) throw new Error('Empty native input module');

  const forbidden = files.filter(name => /(^|\/)(\.env|\.secrets|models|data-pilot|artifacts|test)(\/|$)/.test(name));
  if (forbidden.length) throw new Error('Unexpected package contents: ' + forbidden.join(', '));
  for (const file of ['/src/main.cjs', '/src/lessons.cjs', '/src/lesson-control.cjs', '/src/classroom-page.js', '/src/access-preload.cjs', '/config/mvp.json', '/ui/lesson.js', '/ui/access.html', '/ui/access.js', '/src/preload.cjs', '/build/call-preload.cjs', '/ui/call.js', '/ui/index.html', '/NOTICE.md', '/node_modules/@jitsi/robotjs/package.json', '/node_modules/@jitsi/electron-sdk/LICENSE']) {
    if (!files.includes(file)) throw new Error('Missing ' + file);
  }
  for (const dev of ['electron', '@electron/packager', 'playwright-core', 'esbuild']) {
    if (files.includes('/node_modules/' + dev + '/package.json')) throw new Error('Development dependency in package: ' + dev);
  }
  // Optional local check; never prints the credential or hashes of credentials.
  const envPath = path.resolve(__dirname, '../../.env');
  if (fs.existsSync(envPath)) {
    const line = fs.readFileSync(envPath, 'utf8').split('\n').find(x => x.startsWith('VM_PASSWORD='));
    const password = line?.slice('VM_PASSWORD='.length);
    if (password && fs.readFileSync(archive).includes(Buffer.from(password))) throw new Error('Private credential in package');
  }
  console.log(JSON.stringify({ archive, files: files.length, no_private_data: true }, null, 2));
})().catch(error => { console.error(error.message); process.exitCode = 1; });
