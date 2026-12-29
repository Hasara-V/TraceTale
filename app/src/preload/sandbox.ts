// Preload for the hidden sandbox window. Its only job: hand the message port
// from the main process to the sandbox page. The page gets nothing else.

import { ipcRenderer } from 'electron'

ipcRenderer.once('sandbox-port', (event) => {
  window.postMessage('tt-sandbox-port', '*', event.ports)
})
