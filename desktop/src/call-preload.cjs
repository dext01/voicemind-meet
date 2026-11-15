'use strict';
const { contextBridge, ipcRenderer } = require('electron');
const { install } = require('@jitsi/electron-sdk/preload');
if (process.isMainFrame && location.href === 'voicemind-app://desktop/call.html') {
  install();
  contextBridge.exposeInMainWorld('meeting', Object.freeze({
    settings: () => ipcRenderer.invoke('vm:meeting-settings'),
    close: () => ipcRenderer.send('vm:meeting-close'),
    revoke: () => ipcRenderer.send('vm:meeting-revoke'),
    mirror: value => ipcRenderer.invoke('vm:meeting-mirror', value),
    sharing: value => ipcRenderer.send('vm:meeting-sharing', value)
  }));
}
