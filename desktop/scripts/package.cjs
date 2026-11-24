'use strict';
const path = require('node:path');
const os = require('node:os');
const { execFileSync } = require('node:child_process');
(async () => {
  execFileSync(process.execPath, [path.join(__dirname, 'build.cjs')], { stdio: 'inherit' });
  const { packager } = await import('@electron/packager');
  const platform = process.argv[2] || process.platform;
  const arch = process.argv[3] || process.arch;
  if (!['darwin', 'win32'].includes(platform) || !['arm64', 'x64'].includes(arch)) {
    throw new Error('Usage: node scripts/package.cjs [darwin|win32] [arm64|x64]');
  }
  const { version, devDependencies } = require('../package.json');
  const outputs = await packager({
    dir: path.resolve(__dirname, '..'), out: path.resolve(__dirname, '../dist'),
    name: 'VoiceMind Meet', appBundleId: 'ru.voicemind.meet.desktop.preview', appVersion: version,
    executableName: 'VoiceMind Meet', platform, arch,
    tmpdir: path.join(os.tmpdir(), `voicemind-packager-${platform}-${arch}`),
    electronVersion: devDependencies.electron,
    asar: { unpack: '**/*.node' }, overwrite: true, prune: true,
    // Renaming Electron invalidates its original bundle seal. Preview builds need
    // a fresh ad-hoc signature; this is not Developer ID signing or notarization.
    ...(platform === 'darwin' ? { osxSign: {
      identity: '-', identityValidation: false, preAutoEntitlements: false,
      preEmbedProvisioningProfile: false,
      optionsForFile: () => ({ hardenedRuntime: true, entitlements: [
        'com.apple.security.cs.allow-jit',
        'com.apple.security.cs.disable-library-validation',
        'com.apple.security.device.audio-input',
        'com.apple.security.device.camera'
      ] })
    } } : {}),
    ignore: [/^\/p2p(?:\/|$)/, /^\/test(?:\/|$)/, /^\/scripts(?:\/|$)/, /^\/artifacts(?:\/|$)/, /^\/dist(?:\/|$)/, /^\/\.cache(?:\/|$)/,
      /\/node_modules\/.*\/(test|tests|\.github|examples)(\/|$)/,
      /^\/pnpm-lock\.yaml$/, /^\/pnpm-workspace\.yaml$/],
    extendInfo: { NSMicrophoneUsageDescription: 'Микрофон используется только в звонке, к которому вы подключаетесь.',
      NSCameraUsageDescription: 'Камера используется только после вашего разрешения во время видеовстречи.' }
  });
  for (const output of outputs) {
    if (platform === 'darwin') execFileSync('/usr/bin/codesign', ['--verify', '--deep', '--strict', '--verbose=2', path.join(output, 'VoiceMind Meet.app')], { stdio: 'inherit' });
    console.log(output);
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
