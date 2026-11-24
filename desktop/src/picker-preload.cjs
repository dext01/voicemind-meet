'use strict';
const { contextBridge, ipcRenderer } = require('electron');
if (process.isMainFrame && location.href === 'voicemind-app://desktop/picker.html') {
  contextBridge.exposeInMainWorld('screenPicker', {
    sources: () => ipcRenderer.invoke('vm:screen-sources'),
    choose: id => ipcRenderer.send('vm:screen-choice', id)
  });
}
