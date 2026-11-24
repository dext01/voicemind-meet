const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('access', { stop: () => ipcRenderer.send('vm:access-stop') });
