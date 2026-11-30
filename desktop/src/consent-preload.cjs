'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('consent', Object.freeze({
  details: () => ipcRenderer.invoke('vm:consent-details'),
  decide: seconds => ipcRenderer.send('vm:consent-decision', seconds)
}));
