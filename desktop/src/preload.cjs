'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('voiceMind', Object.freeze({
  addServer: url => ipcRenderer.invoke('vm:add-server', url),
  status: () => ipcRenderer.invoke('vm:status'),
  start: () => ipcRenderer.invoke('vm:start'),
  chooseRuntime: () => ipcRenderer.invoke('vm:choose-runtime'),
  openNotes: () => ipcRenderer.invoke('vm:notes'),
  createRoom: host => ipcRenderer.invoke('vm:create-room', host),
  copyInvitation: room => ipcRenderer.invoke('vm:copy-invitation', room),
  openCall: room => ipcRenderer.invoke('vm:call', room)
}));
