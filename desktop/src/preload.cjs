'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('voiceMind', Object.freeze({
  lessons: () => ipcRenderer.invoke('vm:lessons'),
  lesson: id => ipcRenderer.invoke('vm:lesson', id),
  saveLesson: data => ipcRenderer.invoke('vm:save-lesson', data),
  exportLesson: id => ipcRenderer.invoke('vm:export-lesson', id),
  deleteLesson: id => ipcRenderer.invoke('vm:delete-lesson', id),
  onLessonEnded: callback => {
    const listener = (_event, id) => callback(id);
    ipcRenderer.on('vm:lesson-ended', listener);
    return () => ipcRenderer.removeListener('vm:lesson-ended', listener);
  },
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
  permissions: () => ipcRenderer.invoke('vm:permissions'),
  status: () => ipcRenderer.invoke('vm:status'),
  start: () => ipcRenderer.invoke('vm:start'),
  chooseRuntime: () => ipcRenderer.invoke('vm:choose-runtime'),
  openNotes: () => ipcRenderer.invoke('vm:notes'),
  createRoom: host => ipcRenderer.invoke('vm:create-room', host),
  copyInvitation: room => ipcRenderer.invoke('vm:copy-invitation', room),
  openCall: room => ipcRenderer.invoke('vm:call', room)
}));
