'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('voiceMind', Object.freeze({
  addServer: url => ipcRenderer.invoke('vm:add-server', url),
  connectionSettings: () => ipcRenderer.invoke('vm:connection-settings'),
  callState: () => ipcRenderer.invoke('vm:call-state'),
  focusCall: () => ipcRenderer.invoke('vm:focus-call'),
  onCallState: callback => {
    if (typeof callback !== 'function') throw new TypeError('Expected callback');
    const listener = (_event, state) => callback(state);
    ipcRenderer.on('vm:call-state-changed', listener);
    return () => ipcRenderer.removeListener('vm:call-state-changed', listener);
  },
  status: () => ipcRenderer.invoke('vm:status'),
  start: () => ipcRenderer.invoke('vm:start'),
  chooseRuntime: () => ipcRenderer.invoke('vm:choose-runtime'),
  openNotes: () => ipcRenderer.invoke('vm:notes'),
  createRoom: host => ipcRenderer.invoke('vm:create-room', host),
  copyInvitation: room => ipcRenderer.invoke('vm:copy-invitation', room),
  openCall: room => ipcRenderer.invoke('vm:call', room)
}));
