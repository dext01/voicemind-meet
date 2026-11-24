'use strict';
const path = require('node:path');
const esbuild = require('esbuild');
const root = path.resolve(__dirname, '..');
Promise.all([
  esbuild.build({ entryPoints: [path.join(root, 'src/call-preload.cjs')], outfile: path.join(root, 'build/call-preload.cjs'), bundle: true, platform: 'node', external: ['electron'] }),
  esbuild.build({ entryPoints: [path.join(root, 'src/call-renderer.js')], outfile: path.join(root, 'ui/call.js'), bundle: true, platform: 'browser' })
]).catch(error => { console.error(error); process.exitCode = 1; });
