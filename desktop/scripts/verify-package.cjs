'use strict';
// Verify the actual distributable boundary, not just the source ignore patterns.
const path = require('node:path');
const fs = require('node:fs');
(async () => {
  const { listPackage } = await import('@electron/asar');
  const bundle = process.argv[2] ? path.resolve(process.argv[2])
    : path.resolve(__dirname, '../dist/VoiceMind Meet-darwin-arm64/VoiceMind Meet.app');
  const archive = path.join(bundle, bundle.endsWith('.app') ? 'Contents/Resources/app.asar' : 'resources/app.asar');
  const files = listPackage(archive);
  const forbidden = files.filter(name => /(^|\/)(\.env|\.secrets|models|data-pilot|node_modules|artifacts|test)(\/|$)/.test(name));
  if (forbidden.length) throw new Error('Unexpected package contents: ' + forbidden.join(', '));
  for (const file of ['/src/main.cjs', '/src/preload.cjs', '/ui/index.html', '/NOTICE.md']) {
    if (!files.includes(file)) throw new Error('Missing ' + file);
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
