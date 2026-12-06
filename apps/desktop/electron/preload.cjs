const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('monitor', {
  call: (action, data = {}) => ipcRenderer.invoke('monitor:call', action, data),
  settings: () => ipcRenderer.invoke('monitor:settings'),
  openSettingsFolder: (kind) => ipcRenderer.invoke('monitor:openSettingsFolder', kind),
  copy: (text) => ipcRenderer.invoke('monitor:copy', text),
  readClipboard: () => ipcRenderer.invoke('monitor:paste'),
  exportFile: (kind, data) => ipcRenderer.invoke('monitor:export', kind, data),
  importFile: () => ipcRenderer.invoke('monitor:import'),
  saveConnection: (connection) => ipcRenderer.invoke('monitor:saveConnection', connection),
  chooseLocalDirectory: () => ipcRenderer.invoke('monitor:chooseLocalDirectory'),
  unlockConnections: () => ipcRenderer.invoke('monitor:unlockConnections'),
  connections: () => ipcRenderer.invoke('monitor:connections'),
  discoverConnection: (client) => ipcRenderer.invoke('monitor:discoverConnection', client),
  prepareClientConnection: (data) => ipcRenderer.invoke('monitor:prepareClientConnection', data),
});
