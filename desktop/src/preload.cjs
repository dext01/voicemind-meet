'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('voiceMind', Object.freeze({
  status: () => ipcRenderer.invoke('vm:status'),
  start: () => ipcRenderer.invoke('vm:start'),
  chooseRuntime: () => ipcRenderer.invoke('vm:choose-runtime'),
  openNotes: () => ipcRenderer.invoke('vm:notes'),
  openCall: room => ipcRenderer.invoke('vm:call', room)
}));
