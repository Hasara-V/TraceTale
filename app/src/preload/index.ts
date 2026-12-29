// The small bridge between the window and the main process.
// The window can ask for engine status and for named, allow-listed engine calls.
// It never receives the token, the port or the API key.

import { contextBridge, ipcRenderer, IpcRendererEvent } from 'electron'

export interface EngineStatus {
  state: 'starting' | 'connected' | 'stopped'
  message: string
}

const api = {
  engineStatus: (): Promise<EngineStatus | null> => ipcRenderer.invoke('engine:status'),
  engineRequest: (name: 'health' | 'llmTest'): Promise<unknown> => ipcRenderer.invoke('engine:request', name),
  onEngineStatus: (callback: (s: EngineStatus) => void): (() => void) => {
    const listener = (_e: IpcRendererEvent, s: EngineStatus): void => callback(s)
    ipcRenderer.on('engine:status', listener)
    return () => ipcRenderer.removeListener('engine:status', listener)
  }
}

export type TraceTaleApi = typeof api

contextBridge.exposeInMainWorld('tracetale', api)
