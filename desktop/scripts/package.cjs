'use strict';
const path = require('node:path');
(async () => {
  const { packager } = await import('@electron/packager');
  const outputs = await packager({
    dir: path.resolve(__dirname, '..'), out: path.resolve(__dirname, '../dist'),
    name: 'VoiceMind Meet', appBundleId: 'ru.voicemind.meet.desktop.preview', appVersion: '0.1.0',
    executableName: 'VoiceMind Meet', platform: process.platform, arch: process.arch,
    asar: true, overwrite: true, prune: true,
    ignore: [/^\/node_modules(?:\/|$)/, /^\/test(?:\/|$)/, /^\/scripts(?:\/|$)/, /^\/artifacts(?:\/|$)/, /^\/dist(?:\/|$)/, /^\/\.cache(?:\/|$)/,
      /^\/pnpm-lock\.yaml$/, /^\/pnpm-workspace\.yaml$/],
    extendInfo: { NSMicrophoneUsageDescription: 'Микрофон используется только в звонке, к которому вы подключаетесь.',
      NSCameraUsageDescription: 'Камера используется только после вашего разрешения во время видеовстречи.' }
  });
  for (const output of outputs) console.log(output);
})().catch(error => { console.error(error.message); process.exitCode = 1; });
