// Runs in the page's isolated world: the only thing the page gets from the shell is where the
// Python sidecar listens and the token that proves this window is allowed to talk to it.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("openhood", {
  endpoint: () => ipcRenderer.invoke("endpoint"),
  pickFolder: (title) => ipcRenderer.invoke("pick-folder", title),
  openFolder: (folder) => ipcRenderer.invoke("open-folder", folder),
  titleBar: (colours) => ipcRenderer.invoke("title-bar", colours),
});
